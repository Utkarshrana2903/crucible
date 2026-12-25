import ast
from pathlib import Path

from crucible.core.graph_schema import (
    CanonicalAPIGraph,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    RepoMetadata,
    SourceProvenance,
)
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.reproducer import (
    export_reproducers,
    minimize_finding_trace,
    render_curl_reproducer,
    render_pytest_reproducer,
)
from crucible.verifier.schemas import (
    CheckSeverity,
    FindingCategory,
    VerificationFinding,
)


def test_race_condition_reproducer_strips_noise_preserves_burst_and_remints_token() -> None:
    events = [
        # Step 0: login
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=0,
            endpoint_id="POST:/api/v1/auth/login",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/auth/login",
            request_headers={"Content-Type": "application/json"},
            request_body={"email": "crucible_user@example.com", "password": "CruciblePass123!"},
            status_code=200,
            response_body={"access_token": "stale_secret_jwt_xyz"},
            latency_ms=20.0,
            agent_thought="[chaos_race_01] prerequisite: post_api_v1_auth_login",
        ),
        # Step 1: unrelated noise GET (should be stripped)
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="GET:/api/v1/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/health",
            status_code=200,
            response_body={"status": "ok"},
            latency_ms=5.0,
        ),
        # Steps 2..4: concurrent race burst (1 winner 200 + 2 crashers 500)
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=2,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer stale_secret_jwt_xyz", "Content-Type": "application/json"},
            request_body={"movie_id": 2, "rating": 5.0},
            status_code=200,
            response_body={"movie_id": 2, "rating": 5.0},
            latency_ms=30.0,
            agent_thought="[chaos_race_01] race burst worker 1/3",
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=3,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer stale_secret_jwt_xyz", "Content-Type": "application/json"},
            request_body={"movie_id": 2, "rating": 1.0},
            status_code=500,
            response_body="Internal Server Error",
            latency_ms=31.0,
            agent_thought="[chaos_race_01] race burst worker 2/3",
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=4,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer stale_secret_jwt_xyz", "Content-Type": "application/json"},
            request_body={"movie_id": 2, "rating": 5.0},
            status_code=500,
            response_body="Internal Server Error",
            latency_ms=32.0,
            agent_thought="[chaos_race_01] race burst worker 3/3",
        ),
    ]

    finding = VerificationFinding(
        id="univ_5xx_001",
        category=FindingCategory.UNHANDLED_5XX,
        severity=CheckSeverity.CRITICAL,
        title="Unhandled 500 Server Error on PUT:/api/v1/ratings (2x)",
        description="Race burst triggered 2x 500s.",
        endpoint_id="PUT:/api/v1/ratings",
        agent_id="agent_01",
        attack_type="race_condition",
        step_indices=[3, 4],
    )

    case = minimize_finding_trace(finding, events)
    assert case is not None
    assert case.is_concurrent is True
    assert case.has_auth_setup is True
    assert case.dropped_step_count == 1
    assert len(case.setup_steps) == 1
    assert case.setup_steps[0].is_auth_setup is True
    # Full burst preserved (winning 200 + both 500s)
    assert [s.step_index for s in case.trigger_steps] == [2, 3, 4]
    assert all(s.headers["Authorization"] == "Bearer {{auth_token}}" for s in case.trigger_steps)

    curl_script = render_curl_reproducer(case)
    assert "#!/usr/bin/env bash" in curl_script
    assert "stale_secret_jwt_xyz" not in curl_script
    assert "${ACCESS_TOKEN}" in curl_script
    assert "wait" in curl_script

    pytest_code = render_pytest_reproducer(case)
    # Must parse as valid Python with asyncio.gather and zero hardcoded stale tokens
    ast.parse(pytest_code)
    assert "stale_secret_jwt_xyz" not in pytest_code
    assert "asyncio.gather" in pytest_code
    assert f"def test_repro_{case.slug}()" in pytest_code


def test_auth_bypass_reproducer_omits_login_and_asserts_401_403() -> None:
    events = [
        HTTPTraceEvent(
            run_id="r2",
            agent_id="agent_auth",
            step_index=0,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer invalid.crucible.token"},
            request_body={"movie_id": 1, "rating": 4.0},
            status_code=200,
            response_body={"saved": True},
            latency_ms=10.0,
            agent_thought="[chaos_auth_01] auth bypass probe: malformed_jwt",
        ),
    ]
    finding = VerificationFinding(
        id="univ_auth_001",
        category=FindingCategory.AUTH_BYPASS_LEAK,
        severity=CheckSeverity.CRITICAL,
        title="Auth Boundary Leak on PUT:/api/v1/ratings",
        description="Endpoint accepted forged token.",
        endpoint_id="PUT:/api/v1/ratings",
        agent_id="agent_auth",
        attack_type="auth_bypass",
        step_indices=[0],
    )

    case = minimize_finding_trace(finding, events)
    assert case is not None
    assert case.is_concurrent is False
    assert case.has_auth_setup is False
    assert case.setup_steps == []
    assert case.trigger_steps[0].headers["Authorization"] == "Bearer invalid.crucible.token"

    pytest_code = render_pytest_reproducer(case)
    ast.parse(pytest_code)
    assert "code in (401, 403)" in pytest_code


def test_export_reproducers_keeps_dataflow_producer_and_skips_aggregate_findings(tmp_path: Path) -> None:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="shop", repo_path="/tmp/shop", target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(id="POST:/orders", method=HTTPMethod.POST, path="/orders", provenance=prov),
            EndpointNode(id="POST:/orders/{order_id}/pay", method=HTTPMethod.POST, path="/orders/{order_id}/pay", provenance=prov),
        ],
        edges=[
            DataFlowEdge(
                source_endpoint_id="POST:/orders",
                target_endpoint_id="POST:/orders/{order_id}/pay",
                edge_type=EdgeType.PRODUCES_VALUE,
                source_jsonpath="$.order_id",
                target_field="path.order_id",
                provenance=prov,
            )
        ],
    )

    events = [
        HTTPTraceEvent(
            run_id="r3",
            agent_id="agent_02",
            step_index=0,
            endpoint_id="POST:/orders",
            method=HTTPMethod.POST,
            url="http://localhost:8000/orders",
            request_body={"item_id": 5},
            status_code=201,
            response_body={"order_id": "ord_99"},
            latency_ms=15.0,
        ),
        HTTPTraceEvent(
            run_id="r3",
            agent_id="agent_02",
            step_index=1,
            endpoint_id="GET:/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/health",
            status_code=200,
            response_body={"ok": True},
            latency_ms=3.0,
        ),
        HTTPTraceEvent(
            run_id="r3",
            agent_id="agent_02",
            step_index=2,
            endpoint_id="POST:/orders/{order_id}/pay",
            method=HTTPMethod.POST,
            url="http://localhost:8000/orders/ord_99/pay",
            request_headers={"Idempotency-Key": "pay-key-1"},
            request_body={"amount": 500},
            status_code=200,
            response_body={"payment_id": "pay_01"},
            latency_ms=25.0,
            agent_thought="[chaos_idem_01] idempotency replay 1/2",
        ),
        HTTPTraceEvent(
            run_id="r3",
            agent_id="agent_02",
            step_index=3,
            endpoint_id="POST:/orders/{order_id}/pay",
            method=HTTPMethod.POST,
            url="http://localhost:8000/orders/ord_99/pay",
            request_headers={"Idempotency-Key": "pay-key-1"},
            request_body={"amount": 500},
            status_code=200,
            response_body={"payment_id": "pay_02"},
            latency_ms=26.0,
            agent_thought="[chaos_idem_01] idempotency replay 2/2",
        ),
    ]

    findings = [
        VerificationFinding(
            id="univ_idem_001",
            category=FindingCategory.BROKEN_IDEMPOTENCY,
            severity=CheckSeverity.CRITICAL,
            title="Broken Idempotency on POST:/orders/{order_id}/pay",
            description="Duplicate payments created.",
            endpoint_id="POST:/orders/{order_id}/pay",
            agent_id="agent_02",
            attack_type="idempotency_replay",
            step_indices=[2, 3],
        ),
        # Aggregate load finding has no agent_id -> should be skipped gracefully
        VerificationFinding(
            id="univ_load_p95",
            category=FindingCategory.LATENCY_SPIKE,
            severity=CheckSeverity.MEDIUM,
            title="Background Load p95 Breached",
            description="High p95 latency.",
        ),
    ]

    out_dir = tmp_path / "reproducers"
    paths = export_reproducers(findings, events, out_dir, graph=graph)
    assert len(paths) == 2

    sh_file = next(p for p in paths if p.suffix == ".sh")
    py_file = next(p for p in paths if p.suffix == ".py")
    assert sh_file.is_file() and py_file.is_file()

    py_text = py_file.read_text(encoding="utf-8")
    ast.parse(py_text)
    assert "/orders" in py_text
    assert "/health" not in py_text
    assert "unique_ids" in py_text