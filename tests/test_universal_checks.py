from pathlib import Path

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
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.schemas import (
    CheckSeverity,
    FindingCategory,
    VerificationReport,
)
from crucible.verifier.universal_checks import (
    UniversalCheckConfig,
    run_universal_checks,
)


def _sample_graph() -> CanonicalAPIGraph:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    return CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path="/tmp/sieve",
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                response_schemas={
                    200: {
                        "type": "object",
                        "required": ["movie_id", "rating"],
                        "properties": {
                            "movie_id": {"type": "integer"},
                            "rating": {"type": "number"},
                        },
                    }
                },
                provenance=prov,
            ),
            EndpointNode(
                id="POST:/api/v1/charges",
                method=HTTPMethod.POST,
                path="/api/v1/charges",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/api/v1/health",
                method=HTTPMethod.GET,
                path="/api/v1/health",
                provenance=prov,
            ),
        ],
    )


def test_universal_checks_catch_5xx_network_auth_drift_latency_and_idempotency(tmp_path: Path) -> None:
    graph = _sample_graph()
    events = [
        # 1. Race burst producing 2x 500s on PUT:/api/v1/ratings
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer valid_tok"},
            request_body={"movie_id": 2, "rating": 5.0},
            status_code=500,
            response_body="Internal Server Error",
            latency_ms=42.0,
            agent_thought="[chaos_race_01] race burst worker 1/5",
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=2,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer valid_tok"},
            request_body={"movie_id": 2, "rating": 1.0},
            status_code=500,
            response_body="Internal Server Error",
            latency_ms=51.0,
            agent_thought="[chaos_race_01] race burst worker 2/5",
        ),
        # 2. Network transport error
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_02",
            step_index=0,
            endpoint_id="GET:/api/v1/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/health",
            status_code=None,
            error="ConnectError: connection refused",
            latency_ms=10.0,
        ),
        # 3. Auth bypass leak (200 OK with missing auth header)
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_03",
            step_index=0,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={},
            status_code=200,
            response_body={"movie_id": 2, "rating": 4.0},
            latency_ms=12.0,
            agent_thought="[chaos_auth_01] auth bypass probe: missing_auth",
        ),
        # 4. Schema drift (missing required 'rating' field + wrong type on 'movie_id')
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_04",
            step_index=1,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer valid_tok"},
            status_code=200,
            response_body={"movie_id": "not_an_int"},
            latency_ms=20.0,
        ),
        # 5. Broken idempotency (same Idempotency-Key creates two different charge IDs)
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_05",
            step_index=1,
            endpoint_id="POST:/api/v1/charges",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/charges",
            request_headers={"Authorization": "Bearer valid_tok", "Idempotency-Key": "replay-key-1"},
            status_code=201,
            response_body={"charge_id": "ch_001"},
            latency_ms=30.0,
            agent_thought="[chaos_idem_01] idempotency replay 1/2",
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_05",
            step_index=2,
            endpoint_id="POST:/api/v1/charges",
            method=HTTPMethod.POST,
            url="http://localhost:8000/api/v1/charges",
            request_headers={"Authorization": "Bearer valid_tok", "Idempotency-Key": "replay-key-1"},
            status_code=201,
            response_body={"charge_id": "ch_002"},
            latency_ms=31.0,
            agent_thought="[chaos_idem_01] idempotency replay 2/2",
        ),
        # 6. Per-endpoint latency spike (3 samples > 1500ms)
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_06",
            step_index=0,
            endpoint_id="GET:/api/v1/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/health",
            status_code=200,
            latency_ms=1600.0,
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_06",
            step_index=1,
            endpoint_id="GET:/api/v1/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/health",
            status_code=200,
            latency_ms=1800.0,
        ),
        HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_06",
            step_index=2,
            endpoint_id="GET:/api/v1/health",
            method=HTTPMethod.GET,
            url="http://localhost:8000/api/v1/health",
            status_code=200,
            latency_ms=2100.0,
        ),
    ]

    k6_summary = {
        "metrics": {
            "http_reqs": {"values": {"count": 100, "rate": 6.66}},
            "http_req_duration": {"values": {"avg": 459.0, "p(95)": 1697.4, "p(99)": 2928.7}},
            "http_req_failed": {"values": {"rate": 0.11}},
            "crucible_5xx_rate": {"values": {"rate": 0.0}},
        }
    }

    findings, checks = run_universal_checks(events, graph, k6_summary=k6_summary)
    assert len(checks) == 5

    categories = {f.category for f in findings}
    assert {
        FindingCategory.UNHANDLED_5XX,
        FindingCategory.NETWORK_ERROR,
        FindingCategory.AUTH_BYPASS_LEAK,
        FindingCategory.SCHEMA_DRIFT,
        FindingCategory.BROKEN_IDEMPOTENCY,
        FindingCategory.LATENCY_SPIKE,
        FindingCategory.LOAD_THRESHOLD,
    }.issubset(categories)

    # 5xx burst grouped into 1 finding with both step_indices preserved
    f_5xx = next(f for f in findings if f.category == FindingCategory.UNHANDLED_5XX)
    assert f_5xx.severity == CheckSeverity.CRITICAL
    assert f_5xx.step_indices == [1, 2]
    assert f_5xx.attack_type == "race_condition"

    # Report serialization round-trip
    report = VerificationReport(
        run_id="r1",
        repo_name="sieve",
        target_base_url="http://localhost:8000",
        total_trace_events=len(events),
        checks_executed=checks,
        findings=findings,
    )
    assert report.passed is False
    assert report.counts_by_severity["critical"] >= 3

    out = tmp_path / "verification.json"
    report.save_json(out)
    reloaded = VerificationReport.load_json(out)
    assert len(reloaded.findings) == len(findings)


def test_universal_checks_pass_clean_run() -> None:
    graph = _sample_graph()
    events = [
        HTTPTraceEvent(
            run_id="clean",
            agent_id="agent_01",
            step_index=0,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer valid_tok", "Idempotency-Key": "idem-ok"},
            status_code=200,
            response_body={"movie_id": 2, "rating": 4.5},
            latency_ms=45.0,
        ),
        HTTPTraceEvent(
            run_id="clean",
            agent_id="agent_01",
            step_index=1,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={"Authorization": "Bearer valid_tok", "Idempotency-Key": "idem-ok"},
            status_code=200,
            response_body={"movie_id": 2, "rating": 4.5},
            latency_ms=40.0,
        ),
        HTTPTraceEvent(
            run_id="clean",
            agent_id="agent_02",
            step_index=0,
            endpoint_id="PUT:/api/v1/ratings",
            method=HTTPMethod.PUT,
            url="http://localhost:8000/api/v1/ratings",
            request_headers={},
            status_code=401,
            response_body={"detail": "unauthorized"},
            latency_ms=10.0,
            agent_thought="[chaos_auth_01] auth bypass probe: missing_auth",
        ),
    ]
    k6_summary = {
        "metrics": {
            "http_reqs": {"values": {"count": 50, "rate": 10.0}},
            "http_req_duration": {"values": {"avg": 30.0, "p(95)": 85.0, "p(99)": 120.0}},
            "http_req_failed": {"values": {"rate": 0.0}},
            "crucible_5xx_rate": {"values": {"rate": 0.0}},
        }
    }

    findings, _checks = run_universal_checks(
        events,
        graph,
        k6_summary=k6_summary,
        config=UniversalCheckConfig(),
    )
    assert findings == []


def test_universal_checks_deduplicates_errors_across_large_actor_populations() -> None:
    """500 simulated actors failing on the same endpoint must emit 1 grouped finding, not 500."""
    from crucible.core.graph_schema import (
        CanonicalAPIGraph,
        DiscoveryLayer,
        EndpointNode,
        HTTPMethod,
        RepoMetadata,
        SourceProvenance,
    )
    from crucible.core.trace_schema import HTTPTraceEvent
    from crucible.verifier.schemas import FindingCategory
    from crucible.verifier.universal_checks import run_universal_checks

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="scale_app", repo_path="/tmp/scale", target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
            EndpointNode(
                id="GET:/api/v1/movies/genres",
                method=HTTPMethod.GET,
                path="/api/v1/movies/genres",
                provenance=SourceProvenance(layer=DiscoveryLayer.OPENAPI),
            ),
        ],
    )

    events: list[HTTPTraceEvent] = []
    for i in range(500):
        events.append(
            HTTPTraceEvent(
                run_id="sim_scale",
                agent_id=f"user_{i:04d}",
                step_index=3,
                endpoint_id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                url="http://localhost:8000/api/v1/ratings",
                status_code=500,
                latency_ms=40.0,
                response_body={"detail": "database is locked"},
            )
        )
        events.append(
            HTTPTraceEvent(
                run_id="sim_scale",
                agent_id=f"user_{i:04d}",
                step_index=4,
                endpoint_id="GET:/api/v1/movies/genres",
                method=HTTPMethod.GET,
                url="http://localhost:8000/api/v1/movies/genres",
                status_code=None,
                latency_ms=15000.0,
                error="ReadTimeout",
            )
        )

    findings, _checks = run_universal_checks(events, graph)
    f5xx = [f for f in findings if f.category == FindingCategory.UNHANDLED_5XX]
    fnet = [f for f in findings if f.category == FindingCategory.NETWORK_ERROR]

    assert len(f5xx) == 1
    assert f5xx[0].evidence["count"] == 500
    assert f5xx[0].evidence["affected_agents"] == 500
    assert f5xx[0].step_indices == [3]

    assert len(fnet) == 1
    assert fnet[0].evidence["count"] == 500
    assert fnet[0].evidence["affected_agents"] == 500
    assert fnet[0].step_indices == [4]
