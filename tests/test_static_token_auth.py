from __future__ import annotations

from pathlib import Path

import httpx
import pytest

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
from crucible.core.trace_schema import read_trace_events
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.sim.population import PopulationFactory
from crucible.sim.schemas import RoleCatalog, RoleDefinition


@pytest.mark.asyncio
async def test_static_basic_auth_injects_on_auth_none_and_redacts_traces(tmp_path: Path) -> None:
    seen_auth: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        if request.headers.get("authorization") != "Basic YWRtaW46YWRtaW4=":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(200, json=[{"id": 1, "firstName": "George"}])

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="petclinic-test",
            repo_path=".",
            target_base_url="http://127.0.0.1:9966",
        ),
        endpoints=[
            EndpointNode(
                id="GET:/api/owners",
                method=HTTPMethod.GET,
                path="/api/owners",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            )
        ],
    )
    role = RoleDefinition(
        name="user",
        static_token="Basic YWRtaW46YWRtaW4=",
        static_header="Authorization",
        endpoint_ids=["GET:/api/owners"],
    )
    catalog = RoleCatalog(repo_name="petclinic-test", roles={"user": role})

    trace_file = tmp_path / "traces.jsonl"
    writer = AsyncTraceWriter(trace_file, redact_credentials=True)
    transport = httpx.MockTransport(handler)

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:9966") as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_basic_auth",
            base_url="http://127.0.0.1:9966",
            client=client,
            trace_writer=writer,
        )
        factory = PopulationFactory(
            run_id="sim_basic_auth",
            graph=graph,
            role_catalog=catalog,
            toolkit=toolkit,
            seed=42,
        )
        sessions = factory.generate_actors({"user": 1})
        assert len(sessions) == 1
        session = sessions[0]

        assert await factory.register_actor(session) is True
        assert await factory.authenticate_actor(session) is True
        assert session.record.session_state["authenticated"] is True
        assert session.record.session_state["auth_mode"] == "static_token"

        # Snapshot must redact static_auth_token_value & auth_token
        snap = session.memory.snapshot()
        assert "YWRtaW46YWRtaW4=" not in str(snap)

        ev = await toolkit.execute_request(
            method=HTTPMethod.GET,
            path="/api/owners",
            memory=session.memory,
            endpoint_id="GET:/api/owners",
            auth_scheme=AuthSchemeType.NONE,
        )
        assert ev.status_code == 200
        assert seen_auth == ["Basic YWRtaW46YWRtaW4="]

    events = read_trace_events(trace_file)
    assert len(events) == 1
    assert events[0].request_headers["Authorization"] == "Basic [REDACTED]"


@pytest.mark.asyncio
async def test_static_custom_header_and_default_bearer_prefix() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="api-key-test",
            repo_path=".",
            target_base_url="http://127.0.0.1:8000",
        ),
        endpoints=[
            EndpointNode(
                id="GET:/api/items",
                method=HTTPMethod.GET,
                path="/api/items",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            )
        ],
    )
    catalog = RoleCatalog(
        repo_name="api-key-test",
        roles={
            "key_user": RoleDefinition(
                name="key_user",
                static_token="sk-live-12345",
                static_header="X-API-Key",
            ),
            "jwt_user": RoleDefinition(
                name="jwt_user",
                static_token="eyJhbGciOiJIUzI1NiJ9.payload.sig",
                static_header="Authorization",
            ),
        },
    )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        toolkit = CrucibleHTTPToolkit(run_id="sim_hdrs", base_url="http://127.0.0.1:8000", client=client)
        factory = PopulationFactory(run_id="sim_hdrs", graph=graph, role_catalog=catalog, toolkit=toolkit, seed=7)

        s_key = factory.generate_actors({"key_user": 1})[0]
        await factory.authenticate_actor(s_key)
        await toolkit.execute_request(
            method=HTTPMethod.GET,
            path="/api/items",
            memory=s_key.memory,
            endpoint_id="GET:/api/items",
            auth_scheme=AuthSchemeType.NONE,
        )

        s_jwt = factory.generate_actors({"jwt_user": 1})[0]
        await factory.authenticate_actor(s_jwt)
        await toolkit.execute_request(
            method=HTTPMethod.GET,
            path="/api/items",
            memory=s_jwt.memory,
            endpoint_id="GET:/api/items",
            auth_scheme=AuthSchemeType.NONE,
        )

    assert seen_headers[0]["x-api-key"] == "sk-live-12345"
    assert seen_headers[1]["authorization"] == "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"
