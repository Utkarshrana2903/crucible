from pathlib import Path

import yaml
from typer.testing import CliRunner

from crucible.cli import app
from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CandidateInvariant,
    CanonicalAPIGraph,
    ChaosMetadata,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    InvariantScope,
    ParameterLocation,
    ParameterSpec,
    RepoMetadata,
    SourceProvenance,
)
from crucible.core.trace_schema import (
    HTTPTraceEvent,
    append_trace_event,
    read_trace_events,
)

runner = CliRunner()


def _sample_graph() -> CanonicalAPIGraph:
    prov = SourceProvenance(
        layer=DiscoveryLayer.OPENAPI,
        file_path="app/routes/recommend.py",
        line_start=18,
        line_end=42,
        symbol_name="get_recommendations",
    )
    return CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path="/tmp/sieve",
            target_base_url="http://localhost:8000",
            detected_languages=["python"],
            detected_frameworks=["fastapi"],
        ),
        endpoints=[
            EndpointNode(
                id="POST:/users/{user_id}/ratings",
                method=HTTPMethod.POST,
                path="/users/{user_id}/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.NONE),
                parameters=[
                    ParameterSpec(
                        name="user_id",
                        location=ParameterLocation.PATH,
                        required=True,
                        json_schema={"type": "integer"},
                    )
                ],
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/users/{user_id}/recommendations",
                method=HTTPMethod.GET,
                path="/users/{user_id}/recommendations",
                provenance=prov,
            ),
        ],
        edges=[
            DataFlowEdge(
                source_endpoint_id="POST:/users/{user_id}/ratings",
                target_endpoint_id="GET:/users/{user_id}/recommendations",
                edge_type=EdgeType.STATE_PRECONDITION,
                rationale="Rating movies updates collaborative alpha_u weight.",
                provenance=SourceProvenance(layer=DiscoveryLayer.LLM_INFERRED, confidence=0.92),
            )
        ],
        candidate_invariants=[
            CandidateInvariant(
                id="inv_alpha_bounds",
                name="A5 Gate Weight Bounds",
                description="Hybrid gate alpha_u must always remain in [0.0, 1.0].",
                scope=InvariantScope.PER_RESPONSE,
                target_endpoint_ids=["GET:/users/{user_id}/recommendations"],
                expression="0.0 <= body.alpha_u <= 1.0",
                provenance=SourceProvenance(layer=DiscoveryLayer.LLM_INFERRED, confidence=0.95),
            )
        ],
    )


def test_graph_json_roundtrip_and_invariants_export(tmp_path: Path) -> None:
    graph = _sample_graph()
    graph_file = tmp_path / "api_graph.json"
    invariants_file = tmp_path / "invariants.yaml"

    graph.save_json(graph_file)
    reloaded = CanonicalAPIGraph.load_json(graph_file)

    assert reloaded.metadata.repo_name == "sieve"
    assert reloaded.get_endpoint("POST:/users/{user_id}/ratings") is not None
    assert len(reloaded.edges) == 1

    reloaded.export_invariants_yaml(invariants_file)
    exported = yaml.safe_load(invariants_file.read_text(encoding="utf-8"))
    assert exported["repo_name"] == "sieve"
    assert exported["invariants"][0]["approved"] is False


def test_trace_jsonl_roundtrip(tmp_path: Path) -> None:
    trace_file = tmp_path / "traces.jsonl"
    ev1 = HTTPTraceEvent(
        run_id="run_001",
        agent_id="agent_1",
        step_index=0,
        method=HTTPMethod.GET,
        url="http://localhost:8000/health",
        status_code=200,
        latency_ms=12.4,
    )
    ev2 = HTTPTraceEvent(
        run_id="run_001",
        agent_id="agent_1",
        step_index=1,
        method=HTTPMethod.POST,
        url="http://localhost:8000/users/1/ratings",
        request_body={"movie_id": 42, "rating": 5.0},
        status_code=201,
        latency_ms=38.1,
    )
    append_trace_event(trace_file, ev1)
    append_trace_event(trace_file, ev2)

    loaded = read_trace_events(trace_file)
    assert len(loaded) == 2
    assert loaded[1].request_body == {"movie_id": 42, "rating": 5.0}


def test_cli_help_and_version() -> None:
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    for cmd in ("discover", "compile", "run", "verify"):
        assert cmd in help_res.output

    ver_res = runner.invoke(app, ["version"])
    assert ver_res.exit_code == 0
    assert "crucible" in ver_res.output