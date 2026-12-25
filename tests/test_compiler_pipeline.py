from pathlib import Path

import pytest
from typer.testing import CliRunner

from crucible.cli import app
from crucible.compiler.pipeline import run_compile_pipeline
from crucible.compiler.schemas import WorkloadPlan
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

runner = CliRunner()


def _seed_repo_with_graph(tmp_path: Path) -> Path:
    prov = SourceProvenance(layer=DiscoveryLayer.TREE_SITTER, file_path="app.py", line_start=10)
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve-test",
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
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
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
                target_field="header.Authorization",
                provenance=prov,
            ),
            DataFlowEdge(
                source_endpoint_id="POST:/auth/login",
                target_endpoint_id="GET:/recommendations",
                edge_type=EdgeType.AUTH_PREREQUISITE,
                target_field="header.Authorization",
                provenance=prov,
            ),
        ],
    )
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")
    return tmp_path


def test_run_compile_pipeline_writes_load_script_and_missions(tmp_path: Path) -> None:
    repo = _seed_repo_with_graph(tmp_path)
    result = run_compile_pipeline(
        repo,
        vus=25,
        duration="30s",
        persona_count=5,
        race_concurrency=4,
    )

    assert result.load_script_path.is_file()
    assert result.missions_path.is_file()
    assert '"target": 25' in result.load_script_path.read_text(encoding="utf-8")

    reloaded = WorkloadPlan.load_json(result.missions_path)
    assert reloaded.repo_name == "sieve-test"
    assert len(reloaded.journeys) >= 2
    assert len(reloaded.personas) == 5
    assert len(reloaded.chaos_missions) >= 4
    assert sum(j.weight for j in reloaded.journeys) == 100


def test_run_compile_pipeline_errors_when_graph_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="api_graph.json"):
        run_compile_pipeline(tmp_path)


def test_cli_compile_succeeds_and_fails_cleanly_without_graph(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    missing_res = runner.invoke(app, ["compile", "--repo", str(empty_dir)])
    assert missing_res.exit_code == 1
    assert "api_graph.json" in missing_res.output

    repo = _seed_repo_with_graph(tmp_path / "app")
    ok_res = runner.invoke(
        app,
        ["compile", "--repo", str(repo), "--vus", "15", "--duration", "20s", "--personas", "5"],
        env={"COLUMNS": "160"},
    )
    assert ok_res.exit_code == 0, ok_res.output
    assert "Compiled User Journeys" in ok_res.output
    assert "Planned Chaos Missions" in ok_res.output
    assert "PUT:/ratings" in ok_res.output
    assert (repo / ".crucible" / "workloads" / "load_test.js").is_file()
    assert (repo / ".crucible" / "workloads" / "missions.json").is_file()