from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    DiscoveryLayer,
    EndpointNode,
    HTTPMethod,
    RepoMetadata,
    SourceProvenance,
)
from crucible.engine.http_tools import CrucibleHTTPToolkit
from crucible.sim.population import PopulationFactory
from crucible.sim.scheduler import WaveSimulationScheduler
from crucible.sim.schemas import ActorStatus, RoleCatalog, RoleDefinition, WorkflowDefinition, WorkflowStepSpec
from crucible.web.studio_api import resynthesize_workflows_sync
from crucible.web.target_runner import _bootstrap_env


@pytest.mark.asyncio
async def test_provision_reuses_registration_token_and_skips_redundant_login() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/users":
            return httpx.Response(201, json={"user": {"username": "u1", "token": "jwt-from-register"}})
        if request.url.path == "/api/users/login":
            return httpx.Response(200, json={"user": {"username": "u1", "token": "jwt-from-login"}})
        return httpx.Response(404)

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="rw", repo_path=".", target_base_url="http://127.0.0.1:8080"),
        endpoints=[
            EndpointNode(
                id="POST:/api/users",
                method=HTTPMethod.POST,
                path="/api/users",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
            EndpointNode(
                id="POST:/api/users/login",
                method=HTTPMethod.POST,
                path="/api/users/login",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
        ],
    )
    catalog = RoleCatalog(
        repo_name="rw",
        roles={
            "user": RoleDefinition(
                name="user",
                register_endpoint_id="POST:/api/users",
                login_endpoint_id="POST:/api/users/login",
            )
        },
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8080") as client:
        toolkit = CrucibleHTTPToolkit(run_id="sim_reuse", base_url="http://127.0.0.1:8080", client=client)
        factory = PopulationFactory(run_id="sim_reuse", graph=graph, role_catalog=catalog, toolkit=toolkit, seed=42)
        sessions = await factory.provision_population({"user": 2}, concurrency=2)

    assert len(sessions) == 2
    assert all(s.record.status == ActorStatus.AUTHENTICATED for s in sessions)
    assert calls.count("/api/users") == 2
    assert calls.count("/api/users/login") == 0


@pytest.mark.asyncio
async def test_scheduler_skips_failed_auth_actors() -> None:
    dispatched: list[str] = []

    class StubEngine:
        async def run_role_workflow(self, wf, session, **kwargs):
            dispatched.append(session.actor_id)
            return SimpleNamespace(actor_id=session.actor_id, succeeded=True, abandoned=False, step_results=[])

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="rw", repo_path=".", target_base_url="http://127.0.0.1:8080"),
        endpoints=[],
    )
    catalog = RoleCatalog(repo_name="rw", roles={"user": RoleDefinition(name="user")})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)), base_url="http://127.0.0.1:8080") as client:
        toolkit = CrucibleHTTPToolkit(run_id="sim_skip", base_url="http://127.0.0.1:8080", client=client)
        factory = PopulationFactory(run_id="sim_skip", graph=graph, role_catalog=catalog, toolkit=toolkit, seed=42)
        sessions = factory.generate_actors({"user": 2})

    sessions[0].record.status = ActorStatus.AUTHENTICATED
    sessions[1].mark_failed("ReadTimeout during register")

    wf = WorkflowDefinition(
        id="wf_user_core",
        name="User Core",
        roles=["user"],
        steps=[WorkflowStepSpec(step_id="s1", role="user", action="GET:/api/articles")],
    )
    scheduler = WaveSimulationScheduler(workflow_engine=StubEngine(), concurrency=2, rounds=2)
    results = await scheduler.execute_workflows([wf], sessions)

    assert len(results) == 2
    assert dispatched == [sessions[0].actor_id, sessions[0].actor_id]
    assert any("Skipped 1 actor(s)" in n for n in scheduler.notes)


def test_resynthesize_auto_refreshes_stale_empty_roles_yaml(tmp_path: Path) -> None:
    cdir = tmp_path / ".crucible"
    cdir.mkdir(parents=True)
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="demo", repo_path=str(tmp_path), target_base_url="http://127.0.0.1:8080"),
        endpoints=[
            EndpointNode(
                id="GET:/api/articles",
                method=HTTPMethod.GET,
                path="/api/articles",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
            EndpointNode(
                id="POST:/api/articles",
                method=HTTPMethod.POST,
                path="/api/articles",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
        ],
    )
    (cdir / "api_graph.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    (cdir / "roles.yaml").write_text(
        yaml.safe_dump({"schema_version": "1.0", "repo_name": "demo", "roles": {"user": {"name": "user"}}, "actions": {}}),
        encoding="utf-8",
    )

    out = resynthesize_workflows_sync(tmp_path)
    assert len(out.get("workflows") or []) >= 1
    reloaded = yaml.safe_load((cdir / "roles.yaml").read_text(encoding="utf-8"))
    assert len(reloaded.get("actions") or {}) >= 2


def test_bootstrap_env_autofills_required_compose_vars(tmp_path: Path) -> None:
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  app:\n    environment:\n      - Jwt__SigningKey=${Jwt__SigningKey:?Generate key first}\n",
        encoding="utf-8",
    )
    logs: list[str] = []
    assert _bootstrap_env(tmp_path, logs.append) is True
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "Jwt__SigningKey=" in env_text
    val = env_text.split("Jwt__SigningKey=", 1)[1].splitlines()[0].strip()
    assert len(val) == 64
