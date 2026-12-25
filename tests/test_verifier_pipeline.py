import ast
import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from crucible.cli import app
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
from crucible.core.trace_schema import HTTPTraceEvent, append_trace_event
from crucible.verifier.pipeline import run_verify_pipeline
from crucible.verifier.schemas import FindingCategory, VerificationReport

runner = CliRunner()


def _seed_repo_with_runs(tmp_path: Path) -> Path:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path=str(tmp_path),
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                provenance=prov,
            ),
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/api/v1/recommendations",
                method=HTTPMethod.GET,
                path="/api/v1/recommendations",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
        ],
    )
    workspace = tmp_path / ".crucible"
    graph.save_json(workspace / "api_graph.json")

    (workspace / "invariants.yaml").write_text(
        yaml.safe_dump(
            {
                "repo_name": "sieve",
                "invariants": [
                    {
                        "id": "inv_alpha_bounds",
                        "name": "A5 Gate Bounds",
                        "description": "alpha_u stays within [0.0, 1.0]",
                        "scope": "per_response",
                        "target_endpoint_ids": ["GET:/api/v1/recommendations"],
                        "expression": "0.0 <= body.alpha_u <= 1.0",
                        "approved": True,
                    },
                    {
                        "id": "inv_draft_ignored",
                        "name": "Unapproved Draft",
                        "description": "Must be skipped by default",
                        "scope": "per_response",
                        "target_endpoint_ids": ["GET:/api/v1/recommendations"],
                        "expression": "False",
                        "approved": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    # Failing run (earlier timestamp)
    fail_dir = workspace / "runs" / "20261225_141610"
    fail_dir.mkdir(parents=True, exist_ok=True)
    fail_traces = fail_dir / "traces.jsonl"
    for ev in [
        HTTPTraceEvent(
            run_id="20261225_141610",
            agent_id="agent_01",
            step_index=0,
            endpoint_id="POST:/api/v1/auth/login",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/auth/login",
            request_headers={"Content-Type": "application/json"},
            request_body={"email": "crucible_user@example.com", "password": "CruciblePass123!"},
            status_code=200,
            response_body={"access_token": "jwt_live_token"},
            latency_ms=15.0,
            agent_thought="[chaos_race_01] prerequisite: login",
        ),
        HTTPTraceEvent(
            run_id="20261225_141610",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer jwt_live_token", "Content-Type": "application/json"},
            request_body={"movie_id": 2, "rating": 5.0},
            status_code=200,
            response_body={"movie_id": 2, "rating": 5.0},
            latency_ms=25.0,
            agent_thought="[chaos_race_01] race burst worker 1/2",
        ),
        HTTPTraceEvent(
            run_id="20261225_141610",
            agent_id="agent_01",
            step_index=2,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer jwt_live_token", "Content-Type": "application/json"},
            request_body={"movie_id": 2, "rating": 1.0},
            status_code=500,
            response_body="Internal Server Error",
            latency_ms=28.0,
            agent_thought="[chaos_race_01] race burst worker 2/2",
        ),
        HTTPTraceEvent(
            run_id="20261225_141610",
            agent_id="agent_02",
            step_index=0,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            request_headers={"Authorization": "Bearer jwt_live_token"},
            status_code=200,
            response_body={"alpha_u": 1.4},
            latency_ms=30.0,
        ),
    ]:
        append_trace_event(fail_traces, ev)

    (fail_dir / "k6_summary.json").write_text(
        json.dumps(
            {
                "engine": "python_fallback",
                "metrics": {
                    "http_reqs": {"values": {"count": 100, "rate": 6.66}},
                    "http_req_duration": {"values": {"avg": 120.0, "med": 80.0, "p(95)": 1697.4, "p(99)": 2400.0}},
                    "http_req_failed": {"values": {"rate": 0.02}},
                    "crucible_5xx_rate": {"values": {"rate": 0.0}},
                },
            }
        ),
        encoding="utf-8",
    )
    (fail_dir / "run_meta.json").write_text(
        json.dumps({"run_id": "20261225_141610", "target_base_url": "http://localhost:8000"}),
        encoding="utf-8",
    )

    return tmp_path


def test_verify_pipeline_end_to_end_exports_report_json_and_reproducers(tmp_path: Path) -> None:
    repo = _seed_repo_with_runs(tmp_path)
    res = run_verify_pipeline(repo, run_id="20261225_141610")

    assert res.report.passed is False
    assert res.report.invariants_evaluated == 1
    assert res.report.invariants_failed == 1
    assert res.invariant_result is not None
    assert res.invariant_result.skipped_unapproved_count == 1

    categories = {f.category for f in res.report.findings}
    assert {
        FindingCategory.UNHANDLED_5XX,
        FindingCategory.DOMAIN_INVARIANT,
        FindingCategory.LATENCY_SPIKE,
    }.issubset(categories)

    # verification.json round-trips cleanly
    assert res.verification_json_path.is_file()
    reloaded = VerificationReport.load_json(res.verification_json_path)
    assert reloaded.run_id == "20261225_141610"
    assert len(reloaded.findings) == len(res.report.findings)

    # report.md contains verdict, background load stats, findings, and reproducer paths
    assert res.report_md_path.is_file()
    md = res.report_md_path.read_text(encoding="utf-8")
    assert "**Verdict:** **FAILED**" in md
    assert "Background Load Summary" in md
    assert "PUT:/api/v1/ratings" in md
    assert "Exported Minimal Reproducers" in md

    # Both trace-backed findings (5xx race + domain invariant) exported .sh and valid .py files
    py_files = [p for p in res.reproducer_paths if p.suffix == ".py"]
    sh_files = [p for p in res.reproducer_paths if p.suffix == ".sh"]
    assert len(py_files) == 2
    assert len(sh_files) == 2
    for py_file in py_files:
        ast.parse(py_file.read_text(encoding="utf-8"))


def test_verify_pipeline_resolves_latest_run_and_passes_clean_run(tmp_path: Path) -> None:
    repo = _seed_repo_with_runs(tmp_path)

    # Add a newer clean run (later timestamp -> auto-selected when run_id=None)
    clean_dir = repo / ".crucible" / "runs" / "20261225_150000"
    clean_dir.mkdir(parents=True, exist_ok=True)
    append_trace_event(
        clean_dir / "traces.jsonl",
        HTTPTraceEvent(
            run_id="20261225_150000",
            agent_id="agent_01",
            step_index=0,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            request_headers={"Authorization": "Bearer valid_tok"},
            status_code=200,
            response_body={"alpha_u": 0.65},
            latency_ms=40.0,
        ),
    )

    res = run_verify_pipeline(repo)
    assert res.report.run_id == "20261225_150000"
    assert res.report.passed is True
    assert res.report.findings == []
    assert res.report.invariants_passed == 1
    assert res.reproducer_paths == []
    assert "**Verdict:** **PASSED**" in res.report_md_path.read_text(encoding="utf-8")


def test_cli_verify_handles_missing_runs_and_strict_ci_exit_code(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    missing_res = runner.invoke(app, ["verify", "--repo", str(empty)])
    assert missing_res.exit_code == 1
    assert "api_graph.json" in missing_res.output

    repo = _seed_repo_with_runs(tmp_path / "sieve")

    # Non-strict mode exits 0 while printing FAILED verdict and findings table
    normal_res = runner.invoke(
        app,
        ["verify", "--repo", str(repo), "--run-id", "20261225_141610"],
        env={"COLUMNS": "160"},
    )
    assert normal_res.exit_code == 0, normal_res.output
    assert "Verification Findings" in normal_res.output
    assert "FAILED" in normal_res.output
    assert "report.md" in normal_res.output

    # Strict CI mode exits 1 on CRITICAL/HIGH findings
    strict_res = runner.invoke(
        app,
        ["verify", "--repo", str(repo), "--run-id", "20261225_141610", "--strict"],
        env={"COLUMNS": "160"},
    )
    assert strict_res.exit_code == 1