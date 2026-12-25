import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from crucible.cli import app
from crucible.compiler.pipeline import run_compile_pipeline
from crucible.config import CrucibleSettings
from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    ChaosMetadata,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
    ParameterSpec,
    RepoMetadata,
    SourceProvenance,
)
from crucible.core.trace_schema import read_trace_events
from crucible.engine.agent import AgentDecision
from crucible.engine.orchestrator import run_hybrid_engine

runner = CliRunner()


def _seed_compiled_repo(tmp_path: Path) -> Path:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve-hybrid",
            repo_path=str(tmp_path),
            target_base_url="http://localhost:8000",
            detected_languages=["python"],
            detected_frameworks=["fastapi"],
        ),
        endpoints=[
            EndpointNode(
                id="POST:/auth/login",
                method=HTTPMethod.POST,
                path="/auth/login",
                response_schemas={200: {"type": "object", "properties": {"access_token": {"type": "string"}}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/movies",
                method=HTTPMethod.GET,
                path="/movies",
                tags=["movies"],
                provenance=prov,
            ),
            EndpointNode(
                id="PUT:/ratings",
                method=HTTPMethod.PUT,
                path="/ratings",
                tags=["ratings"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                request_body_schema={
                    "type": "object",
                    "required": ["movie_id", "rating"],
                    "properties": {
                        "movie_id": {"type": "integer", "minimum": 1},
                        "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0},
                    },
                },
                chaos=ChaosMetadata(
                    is_write=True,
                    idempotency="key_required",
                    idempotency_header="Idempotency-Key",
                    concurrency_sensitive=True,
                ),
                provenance=prov,
            ),
            EndpointNode(
                id="DELETE:/ratings/{movie_id}",
                method=HTTPMethod.DELETE,
                path="/ratings/{movie_id}",
                tags=["ratings"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                parameters=[
                    ParameterSpec(
                        name="movie_id",
                        location=ParameterLocation.PATH,
                        required=True,
                        json_schema={"type": "integer"},
                    )
                ],
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/recommendations",
                method=HTTPMethod.GET,
                path="/recommendations",
                tags=["recommendations"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
        ],
        edges=[
            DataFlowEdge(
                source_endpoint_id="POST:/auth/login",
                target_endpoint_id="PUT:/ratings",
                edge_type=EdgeType.AUTH_PREREQUISITE,
                source_jsonpath="$.access_token",
                target_field="header.Authorization",
                provenance=prov,
            ),
            DataFlowEdge(
                source_endpoint_id="POST:/auth/login",
                target_endpoint_id="GET:/recommendations",
                edge_type=EdgeType.AUTH_PREREQUISITE,
                source_jsonpath="$.access_token",
                target_field="header.Authorization",
                provenance=prov,
            ),
            DataFlowEdge(
                source_endpoint_id="PUT:/ratings",
                target_endpoint_id="GET:/recommendations",
                edge_type=EdgeType.STATE_PRECONDITION,
                provenance=prov,
            ),
        ],
    )
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")
    run_compile_pipeline(tmp_path, vus=5, duration="10s", persona_count=5, race_concurrency=3)
    return tmp_path


def _mock_sieve_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/auth/login":
        return httpx.Response(200, json={"access_token": "jwt_hybrid_ok"})
    if request.url.path == "/movies":
        return httpx.Response(200, json={"items": [{"movie_id": 1}, {"movie_id": 2}]})
    if request.url.path == "/ratings":
        if request.headers.get("authorization") != "Bearer jwt_hybrid_ok":
            return httpx.Response(401, json={"detail": "unauthorized"})
        try:
            body = json.loads(request.content.decode("utf-8"))
        except ValueError:
            return httpx.Response(400, json={"detail": "bad json"})
        rating = body.get("rating")
        if not isinstance(rating, (int, float)) or rating < 1.0 or rating > 5.0:
            return httpx.Response(422, json={"detail": "rating out of bounds"})
        return httpx.Response(200, json={"saved": True})
    if request.url.path.startswith("/ratings/"):
        if request.headers.get("authorization") != "Bearer jwt_hybrid_ok":
            return httpx.Response(401, json={"detail": "unauthorized"})
        if request.url.path.endswith("/999999999"):
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(200, json={"deleted": True})
    if request.url.path == "/recommendations":
        if request.headers.get("authorization") != "Bearer jwt_hybrid_ok":
            return httpx.Response(401, json={"detail": "unauthorized"})
        return httpx.Response(200, json={"alpha_u": 0.55, "items": [{"movie_id": 10}]})
    return httpx.Response(404, json={"detail": "unknown"})


@pytest.mark.asyncio
async def test_orchestrator_runs_hybrid_load_and_swarm_concurrently(tmp_path: Path) -> None:
    repo = _seed_compiled_repo(tmp_path)
    transport = httpx.MockTransport(_mock_sieve_handler)

    async with httpx.AsyncClient(transport=transport) as client:
        result = await run_hybrid_engine(
            repo,
            agents=4,
            vus=2,
            duration="5s",
            use_llm=False,
            run_id="run_test_01",
            think_time_scale=0.0,
            max_load_iterations=2,
            http_client=client,
        )

    assert result.run_id == "run_test_01"
    assert result.traces_path.is_file()
    assert result.summary_path is not None and result.summary_path.is_file()
    assert result.meta_path.is_file()

    assert result.load_result is not None
    assert result.load_result.engine == "python_fallback"
    assert result.load_result.total_requests > 0

    assert len(result.agent_reports) >= 6
    assert result.total_agent_requests > 0
    assert result.total_agent_5xx == 0

    traces = read_trace_events(result.traces_path)
    assert len(traces) == result.total_agent_requests

    meta = json.loads(result.meta_path.read_text(encoding="utf-8"))
    assert meta["run_id"] == "run_test_01"
    assert meta["swarm"]["total_requests"] == result.total_agent_requests
    assert meta["background_load"]["total_requests"] == result.load_result.total_requests


@pytest.mark.asyncio
async def test_orchestrator_skip_load_and_missing_artifacts_errors(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="api_graph.json"):
        await run_hybrid_engine(empty)

    repo = _seed_compiled_repo(tmp_path / "compiled")
    (repo / ".crucible" / "workloads" / "missions.json").unlink()
    with pytest.raises(FileNotFoundError, match="missions.json"):
        await run_hybrid_engine(repo)

    # Re-compile and run with skip_load=True
    run_compile_pipeline(repo, vus=2, duration="5s")
    transport = httpx.MockTransport(_mock_sieve_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await run_hybrid_engine(
            repo,
            agents=3,
            skip_load=True,
            use_llm=False,
            run_id="run_skip_load",
            http_client=client,
        )

    assert result.load_result is None
    assert result.summary_path is None
    assert result.total_agent_requests > 0
    assert result.traces_path.is_file()


@pytest.mark.asyncio
async def test_orchestrator_llm_fallback_and_mocked_llm_execution(tmp_path: Path) -> None:
    repo = _seed_compiled_repo(tmp_path)
    transport = httpx.MockTransport(_mock_sieve_handler)

    # 1. Missing API key falls back gracefully without crashing
    async with httpx.AsyncClient(transport=transport) as client:
        fallback_res = await run_hybrid_engine(
            repo,
            agents=2,
            skip_load=True,
            use_llm=True,
            run_id="run_no_key",
            settings=CrucibleSettings(llm_api_key=""),
            http_client=client,
        )
    assert fallback_res.llm_used is False
    assert any("CRUCIBLE_LLM_API_KEY not set" in n for n in fallback_res.notes)

    # 2. Injected LLM client drives state_exploration missions
    class FakeLLMClient:
        async def complete_structured(self, *, system_prompt, user_prompt, response_model, temperature=0.2):
            return AgentDecision(
                action="stop",
                thought="Observed healthy recommendations.",
            )

    async with httpx.AsyncClient(transport=transport) as client:
        llm_res = await run_hybrid_engine(
            repo,
            agents=2,
            skip_load=True,
            use_llm=True,
            run_id="run_with_llm",
            llm_client=FakeLLMClient(),  # type: ignore[arg-type]
            http_client=client,
        )
    assert llm_res.llm_used is True
    assert any(r.llm_steps_used > 0 for r in llm_res.agent_reports)


def test_cli_run_missing_workloads_and_end_to_end_mocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    err_res = runner.invoke(app, ["run", "--repo", str(empty)])
    assert err_res.exit_code == 1
    assert "api_graph.json" in err_res.output

    repo = _seed_compiled_repo(tmp_path / "app")
    transport = httpx.MockTransport(_mock_sieve_handler)
    real_async_client = httpx.AsyncClient

    def _patched_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("crucible.engine.orchestrator.httpx.AsyncClient", _patched_async_client)
    monkeypatch.setattr("crucible.engine.load_runner.httpx.AsyncClient", _patched_async_client)

    ok_res = runner.invoke(
        app,
        [
            "run",
            "--repo",
            str(repo),
            "--agents",
            "3",
            "--vus",
            "2",
            "--duration",
            "200ms",
            "--no-llm",
            "--python-load",
            "--run-id",
            "cli_smoke",
        ],
        env={"COLUMNS": "160"},
    )
    assert ok_res.exit_code == 0, ok_res.output
    assert "Chaos Agent Swarm Results" in ok_res.output
    assert "Background Load Summary" in ok_res.output
    assert "cli_smoke" in ok_res.output

    run_dir = repo / ".crucible" / "runs" / "cli_smoke"
    assert (run_dir / "traces.jsonl").is_file()
    assert (run_dir / "k6_summary.json").is_file()
    assert (run_dir / "run_meta.json").is_file()