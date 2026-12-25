from pathlib import Path

import pytest
import yaml

from crucible.core.graph_schema import (
    CandidateInvariant,
    DiscoveryLayer,
    HTTPMethod,
    InvariantScope,
    SourceProvenance,
)
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.invariant_runner import (
    UnsafeExpressionError,
    load_invariants_yaml,
    run_domain_invariants,
    safe_eval_expression,
)
from crucible.verifier.schemas import CheckSeverity, FindingCategory


def _prov() -> SourceProvenance:
    return SourceProvenance(layer=DiscoveryLayer.LLM_INFERRED, confidence=0.9)


def test_safe_eval_expression_supports_dot_access_comprehensions_and_blocks_sandbox_escape() -> None:
    ctx = {
        "status": 200,
        "body": {
            "alpha_u": 0.72,
            "items": [
                {"movie_id": 10, "rating": 4.5},
                {"movie_id": 20, "rating": 3.5},
            ],
        },
    }

    assert safe_eval_expression("0.0 <= body.alpha_u <= 1.0", ctx) is True
    # JSON key `items` must resolve to the list, not dict.items method
    assert safe_eval_expression("len(body.items) == 2", ctx) is True
    assert safe_eval_expression("all(1.0 <= x.rating <= 5.0 for x in body.items)", ctx) is True
    assert safe_eval_expression("len({x.movie_id for x in body.items}) == len(body.items)", ctx) is True
    assert safe_eval_expression("body.get('missing', 0) == 0", ctx) is True

    # Sandbox escape attempts must raise UnsafeExpressionError
    for dangerous in (
        "__import__('os').system('echo pwned')",
        "body.__class__.__bases__",
        "(lambda x: x)(1)",
        "open('pyproject.toml')",
        "2 ** 999999",
    ):
        with pytest.raises(UnsafeExpressionError):
            safe_eval_expression(dangerous, ctx)


def test_load_invariants_yaml_and_respect_approval_gate(tmp_path: Path) -> None:
    yaml_path = tmp_path / "invariants.yaml"
    yaml_path.write_text(
        yaml.safe_dump(
            {
                "repo_name": "sieve",
                "invariants": [
                    {
                        "id": "inv_approved",
                        "name": "A5 Gate Range",
                        "description": "alpha_u must stay inside [0.0, 1.0]",
                        "scope": "per_response",
                        "target_endpoint_ids": ["GET:/api/v1/recommendations"],
                        "expression": "0.0 <= body.alpha_u <= 1.0",
                        "approved": True,
                    },
                    {
                        "id": "inv_unapproved",
                        "name": "Draft Unapproved Rule",
                        "description": "Should be skipped unless approved: true",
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

    loaded = load_invariants_yaml(yaml_path)
    assert len(loaded) == 2

    events = [
        # 401 auth bypass should NOT trigger per-response body invariant when `status` isn't referenced
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_auth",
            step_index=0,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            status_code=401,
            response_body={"detail": "Not authenticated"},
            latency_ms=10.0,
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            status_code=200,
            response_body={"alpha_u": 0.45, "items": [{"movie_id": 1}]},
            latency_ms=40.0,
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=2,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            status_code=200,
            response_body={"alpha_u": 1.35, "items": [{"movie_id": 2}]},
            latency_ms=42.0,
        ),
    ]

    res = run_domain_invariants(events, loaded)
    assert res.skipped_unapproved_count == 1
    assert res.evaluated_count == 1
    assert res.passed_count == 0
    assert res.failed_count == 1
    assert len(res.findings) == 1

    finding = res.findings[0]
    assert finding.category == FindingCategory.DOMAIN_INVARIANT
    assert finding.severity == CheckSeverity.HIGH
    assert finding.invariant_id == "inv_approved"
    assert finding.agent_id == "agent_01"
    assert finding.step_indices == [2]


def test_stateful_sequence_and_post_run_aggregate_invariants() -> None:
    prov = _prov()
    invariants = [
        CandidateInvariant(
            id="inv_a5_monotonic",
            name="A5 Gate Non-Decreasing",
            description="alpha_u should not drop across consecutive rounds after adding ratings",
            scope=InvariantScope.STATEFUL_SEQUENCE,
            target_endpoint_ids=["GET:/api/v1/recommendations"],
            expression="body.alpha_u >= prev_body.alpha_u",
            approved=True,
            provenance=prov,
        ),
        CandidateInvariant(
            id="inv_no_double_booking",
            name="Single Seat Owner",
            description="At most one concurrent seat lock should succeed",
            scope=InvariantScope.POST_RUN_AGGREGATE,
            target_endpoint_ids=["POST:/api/v1/seats/lock"],
            expression="sum(1 for b in bodies if b.locked) <= 1",
            approved=True,
            provenance=prov,
        ),
        CandidateInvariant(
            id="inv_passing_aggregate",
            name="Zero 5xx on Recommendations",
            description="Recommendations endpoint never returns 5xx",
            scope=InvariantScope.POST_RUN_AGGREGATE,
            target_endpoint_ids=["GET:/api/v1/recommendations"],
            expression="error_5xx_count == 0",
            approved=True,
            provenance=prov,
        ),
    ]

    events = [
        # Agent 1: alpha_u drops from 0.60 -> 0.40 (violates inv_a5_monotonic)
        HTTPTraceEvent(
            run_id="r2",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            status_code=200,
            response_body={"alpha_u": 0.60},
            latency_ms=30.0,
        ),
        HTTPTraceEvent(
            run_id="r2",
            agent_id="agent_01",
            step_index=3,
            endpoint_id="GET:/api/v1/recommendations",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/recommendations",
            status_code=200,
            response_body={"alpha_u": 0.40},
            latency_ms=32.0,
        ),
        # Double-booking race: two workers both get locked=True (violates inv_no_double_booking)
        HTTPTraceEvent(
            run_id="r2",
            agent_id="agent_02",
            step_index=1,
            endpoint_id="POST:/api/v1/seats/lock",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/seats/lock",
            status_code=200,
            response_body={"locked": True, "seat_id": "A1"},
            latency_ms=15.0,
        ),
        HTTPTraceEvent(
            run_id="r2",
            agent_id="agent_02",
            step_index=2,
            endpoint_id="POST:/api/v1/seats/lock",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/seats/lock",
            status_code=200,
            response_body={"locked": True, "seat_id": "A1"},
            latency_ms=16.0,
        ),
    ]

    res = run_domain_invariants(events, invariants)
    assert res.evaluated_count == 3
    assert res.passed_count == 1
    assert res.failed_count == 2

    failed_ids = {f.invariant_id for f in res.findings}
    assert failed_ids == {"inv_a5_monotonic", "inv_no_double_booking"}

    seq_finding = next(f for f in res.findings if f.invariant_id == "inv_a5_monotonic")
    assert seq_finding.step_indices == [1, 3]