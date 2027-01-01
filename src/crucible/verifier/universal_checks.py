from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from crucible.core.graph_schema import AuthSchemeType, CanonicalAPIGraph
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.schemas import (
    CheckSeverity,
    FindingCategory,
    VerificationFinding,
)

IDEMPOTENCY_HEADERS: frozenset[str] = frozenset(
    {"idempotency-key", "x-idempotency-key", "x-request-id"}
)

RESOURCE_ID_KEYS: tuple[str, ...] = (
    "id",
    "order_id",
    "charge_id",
    "payment_id",
    "booking_id",
    "reservation_id",
    "transaction_id",
    "rating_id",
    "review_id",
    "event_id",
    "uuid",
)


@dataclass(slots=True)
class UniversalCheckConfig:
    """Thresholds for Stage 4 zero-config universal verification checks."""

    bg_p95_threshold_ms: float = 500.0
    bg_max_error_rate: float = 0.05
    trace_p95_threshold_ms: float = 1500.0
    min_samples_for_trace_p95: int = 3
    check_schema_drift: bool = True


def _infer_attack_type(thought: str | None) -> str | None:
    if not thought:
        return None
    low = thought.lower()
    if "race burst" in low:
        return "race_condition"
    if "idempotency replay" in low:
        return "idempotency_replay"
    if "boundary fuzz" in low:
        return "boundary_values"
    if "auth bypass" in low:
        return "auth_bypass"
    if "out-of-order" in low:
        return "out_of_order"
    if "state round" in low or "llm round" in low:
        return "state_exploration"
    return None


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = rank - lo
    return round(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac, 2)


def _sample_body(body: Any, max_chars: int = 240) -> Any:
    if body is None:
        return None
    if isinstance(body, str):
        return body[:max_chars]
    text = str(body)
    return body if len(text) <= max_chars else text[:max_chars] + "..."


def _header_lookup(headers: dict[str, str], target_lower: str) -> str | None:
    for k, v in headers.items():
        if k.lower() == target_lower:
            return v
    return None


# --- Check 1: Unhandled 5xx & Network Crashes ---


def check_unhandled_5xx_and_network(
    events: list[HTTPTraceEvent],
) -> list[VerificationFinding]:
    """Group unhandled 5xx responses and transport/network failures by (endpoint_id, attack_type)."""
    groups_5xx: dict[tuple[str, str], list[HTTPTraceEvent]] = defaultdict(list)
    groups_net: dict[tuple[str, str], list[HTTPTraceEvent]] = defaultdict(list)

    for ev in events:
        ep_key = ev.endpoint_id or f"{ev.method.value}:{ev.url}"
        attack_key = _infer_attack_type(ev.agent_thought) or ""
        if ev.error is not None or ev.status_code is None:
            groups_net[(ep_key, attack_key)].append(ev)
        elif ev.status_code >= 500:
            groups_5xx[(ep_key, attack_key)].append(ev)

    def _pick_representative_agent(evs: list[HTTPTraceEvent]) -> tuple[str, list[HTTPTraceEvent]]:
        by_agent: dict[str, list[HTTPTraceEvent]] = defaultdict(list)
        for e in evs:
            by_agent[e.agent_id].append(e)
        # Prefer the agent with the most matching events (preserves full race bursts), tie-break by id
        rep_agent_id = sorted(by_agent.keys(), key=lambda aid: (-len(by_agent[aid]), aid))[0]
        rep_evs = sorted(by_agent[rep_agent_id], key=lambda e: e.step_index)
        return rep_agent_id, rep_evs

    findings: list[VerificationFinding] = []

    for idx, ((ep_id, attack_key), evs) in enumerate(sorted(groups_5xx.items()), start=1):
        rep_agent_id, rep_evs = _pick_representative_agent(evs)
        unique_agents = sorted({e.agent_id for e in evs})
        statuses = sorted({e.status_code for e in evs if e.status_code is not None})
        attack_type = attack_key or None
        actor_label = (
            f"Agent {rep_agent_id}"
            if len(unique_agents) == 1
            else f"{len(unique_agents)} agents (e.g. {rep_agent_id})"
        )
        findings.append(
            VerificationFinding(
                id=f"univ_5xx_{idx:03d}",
                category=FindingCategory.UNHANDLED_5XX,
                severity=CheckSeverity.CRITICAL,
                title=f"Unhandled {statuses[0]} Server Error on {ep_id} ({len(evs)}x)",
                description=(
                    f"{actor_label} triggered {len(evs)} unhandled 5xx response(s) "
                    f"(statuses={statuses}) against {ep_id}"
                    + (f" during {attack_type}." if attack_type else ".")
                ),
                endpoint_id=ep_id,
                agent_id=rep_agent_id,
                attack_type=attack_type,
                step_indices=[e.step_index for e in rep_evs],
                evidence={
                    "count": len(evs),
                    "affected_agents": len(unique_agents),
                    "sample_agent_ids": unique_agents[:10],
                    "status_codes": statuses,
                    "sample_url": rep_evs[0].url,
                    "sample_request_body": _sample_body(rep_evs[0].request_body),
                    "sample_response_body": _sample_body(rep_evs[0].response_body),
                    "agent_thought": rep_evs[0].agent_thought,
                },
            )
        )

    for idx, ((ep_id, attack_key), evs) in enumerate(sorted(groups_net.items()), start=1):
        rep_agent_id, rep_evs = _pick_representative_agent(evs)
        unique_agents = sorted({e.agent_id for e in evs})
        attack_type = attack_key or None
        actor_label = (
            f"Agent {rep_agent_id}"
            if len(unique_agents) == 1
            else f"{len(unique_agents)} agents (e.g. {rep_agent_id})"
        )
        findings.append(
            VerificationFinding(
                id=f"univ_net_{idx:03d}",
                category=FindingCategory.NETWORK_ERROR,
                severity=CheckSeverity.HIGH,
                title=f"Network / Transport Failure on {ep_id} ({len(evs)}x)",
                description=(
                    f"{actor_label} experienced {len(evs)} transport error(s) "
                    f"calling {ep_id}: {rep_evs[0].error}"
                ),
                endpoint_id=ep_id,
                agent_id=rep_agent_id,
                attack_type=attack_type,
                step_indices=[e.step_index for e in rep_evs],
                evidence={
                    "count": len(evs),
                    "affected_agents": len(unique_agents),
                    "sample_agent_ids": unique_agents[:10],
                    "sample_url": rep_evs[0].url,
                    "error": rep_evs[0].error,
                },
            )
        )

    return findings



# --- Check 2: Auth Boundary Leaks ---


_AUTH_BOOTSTRAP_SUFFIXES = (
    "/login",
    "/signin",
    "/sign-in",
    "/authenticate",
    "/register",
    "/signup",
    "/sign-up",
    "/token",
    "/oauth/token",
)


def _is_auth_bootstrap_route(method: str, path_or_url: str) -> bool:
    if method.upper() != "POST":
        return False
    clean = path_or_url.split("?", 1)[0].rstrip("/").lower()
    return any(clean.endswith(sfx) for sfx in _AUTH_BOOTSTRAP_SUFFIXES)


def check_auth_boundary_leaks(
    events: list[HTTPTraceEvent],
    graph: CanonicalAPIGraph,
) -> list[VerificationFinding]:
    """Flag protected endpoints that returned 2xx without valid credentials or during auth_bypass."""
    leaks_by_ep: dict[str, list[HTTPTraceEvent]] = defaultdict(list)

    for ev in events:
        if ev.status_code is None or not (200 <= ev.status_code < 300):
            continue

        ep = graph.get_endpoint(ev.endpoint_id) if ev.endpoint_id else None
        thought_is_bypass = _infer_attack_type(ev.agent_thought) == "auth_bypass"

        missing_or_forged_creds = False
        ev_method = str(ev.method.value if hasattr(ev.method, 'value') else ev.method)
        ev_path = (ep.path if ep is not None else ev.url) or ''
        if ep is not None and ep.auth.scheme != AuthSchemeType.NONE and not _is_auth_bootstrap_route(ev_method, ev_path):
            header_name = (ep.auth.header_or_cookie_name or "Authorization").lower()
            hdr_val = _header_lookup(ev.request_headers, header_name)
            cookie_val = _header_lookup(ev.request_headers, "cookie")

            if ep.auth.scheme == AuthSchemeType.COOKIE_SESSION:
                if not cookie_val or not cookie_val.strip():
                    missing_or_forged_creds = True
            else:
                if hdr_val is None or not hdr_val.strip() or "invalid.crucible.token" in hdr_val:
                    missing_or_forged_creds = True

        if thought_is_bypass or missing_or_forged_creds:
            ep_key = ev.endpoint_id or f"{ev.method.value}:{ev.url}"
            leaks_by_ep[ep_key].append(ev)

    findings: list[VerificationFinding] = []
    for idx, (ep_id, evs) in enumerate(sorted(leaks_by_ep.items()), start=1):
        unique_agents = sorted({e.agent_id for e in evs})
        rep_agent_id = unique_agents[0]
        rep_evs = sorted((e for e in evs if e.agent_id == rep_agent_id), key=lambda e: e.step_index)
        findings.append(
            VerificationFinding(
                id=f"univ_auth_{idx:03d}",
                category=FindingCategory.AUTH_BYPASS_LEAK,
                severity=CheckSeverity.CRITICAL,
                title=f"Auth Boundary Leak on {ep_id}",
                description=(
                    f"Protected endpoint {ep_id} returned HTTP {rep_evs[0].status_code} "
                    f"without valid authentication credentials ({len(evs)}x across {len(unique_agents)} actor(s))."
                ),
                endpoint_id=ep_id,
                agent_id=rep_agent_id,
                attack_type="auth_bypass",
                step_indices=[e.step_index for e in rep_evs],
                evidence={
                    "count": len(evs),
                    "affected_agents": len(unique_agents),
                    "status_codes": sorted({e.status_code for e in evs if e.status_code is not None}),
                    "sample_url": rep_evs[0].url,
                    "sample_response_body": _sample_body(rep_evs[0].response_body),
                },
            )
        )
    return findings



# --- Check 3: Response Schema Drift ---


def _matches_json_type(value: Any, schema_type: str) -> bool:
    if schema_type == "null":
        return value is None
    if schema_type == "boolean":
        return isinstance(value, bool)
    if schema_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if schema_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if schema_type == "string":
        return isinstance(value, str)
    if schema_type == "array":
        return isinstance(value, list)
    if schema_type == "object":
        return isinstance(value, dict)
    return True


def _validate_value_against_schema(
    value: Any,
    schema: dict[str, Any],
    *,
    path: str = "$",
    depth: int = 0,
) -> list[str]:
    if depth > 4 or not isinstance(schema, dict):
        return []

    # Handle OpenAPI 3.1 nullable / union schemas
    for union_key in ("anyOf", "oneOf"):
        variants = schema.get(union_key)
        if isinstance(variants, list) and variants:
            if any(
                not _validate_value_against_schema(value, v, path=path, depth=depth + 1)
                for v in variants
                if isinstance(v, dict)
            ):
                return []
            return [f"{path} did not match any variant in {union_key}"]

    if value is None and schema.get("nullable") is True:
        return []

    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        if not any(_matches_json_type(value, str(t)) for t in expected_type):
            return [f"{path} expected one of {expected_type}, got {type(value).__name__}"]
        return []

    if isinstance(expected_type, str):
        if not _matches_json_type(value, expected_type):
            return [f"{path} expected {expected_type}, got {type(value).__name__}"]

    issues: list[str] = []
    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for req_field in required:
                if req_field not in value:
                    issues.append(f"{path}.{req_field} missing required field")

        props = schema.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                if prop_name in value and isinstance(prop_schema, dict):
                    issues.extend(
                        _validate_value_against_schema(
                            value[prop_name],
                            prop_schema,
                            path=f"{path}.{prop_name}",
                            depth=depth + 1,
                        )
                    )
    elif isinstance(value, list) and isinstance(schema.get("items"), dict) and value:
        issues.extend(
            _validate_value_against_schema(
                value[0],
                schema["items"],
                path=f"{path}[0]",
                depth=depth + 1,
            )
        )

    return issues


def check_response_schema_drift(
    events: list[HTTPTraceEvent],
    graph: CanonicalAPIGraph,
) -> list[VerificationFinding]:
    """Validate 2xx response bodies against OpenAPI response schemas in CanonicalAPIGraph."""
    drift_groups: dict[tuple[str, int, str], list[HTTPTraceEvent]] = defaultdict(list)

    for ev in events:
        if ev.status_code is None or not (200 <= ev.status_code < 300) or not ev.endpoint_id:
            continue
        ep = graph.get_endpoint(ev.endpoint_id)
        if ep is None or not ep.response_schemas:
            continue
        schema = ep.response_schemas.get(ev.status_code)
        if not isinstance(schema, dict) or not schema:
            continue

        issues = _validate_value_against_schema(ev.response_body, schema)
        for issue in issues[:3]:
            drift_groups[(ep.id, ev.status_code, issue)].append(ev)

    findings: list[VerificationFinding] = []
    for idx, ((ep_id, status_code, issue), evs) in enumerate(sorted(drift_groups.items()), start=1):
        evs_sorted = sorted(evs, key=lambda e: (e.agent_id, e.step_index))
        first = evs_sorted[0]
        findings.append(
            VerificationFinding(
                id=f"univ_schema_{idx:03d}",
                category=FindingCategory.SCHEMA_DRIFT,
                severity=CheckSeverity.MEDIUM,
                title=f"Response Schema Drift on {ep_id} (HTTP {status_code})",
                description=(
                    f"Live response from {ep_id} ({status_code}) violated discovered contract: "
                    f"{issue} (observed {len(evs_sorted)}x)."
                ),
                endpoint_id=ep_id,
                agent_id=first.agent_id,
                step_indices=[e.step_index for e in evs_sorted if e.agent_id == first.agent_id],
                evidence={
                    "status_code": status_code,
                    "drift_issue": issue,
                    "occurrences": len(evs_sorted),
                    "sample_response_body": _sample_body(first.response_body),
                },
            )
        )
    return findings


# --- Check 4: Latency Spikes & Background Load Thresholds ---


def check_latency_and_load_summary(
    events: list[HTTPTraceEvent],
    k6_summary: dict[str, Any] | None,
    config: UniversalCheckConfig,
) -> list[VerificationFinding]:
    """Check background load metrics (k6_summary.json) and per-endpoint trace p95 latency."""
    findings: list[VerificationFinding] = []

    if isinstance(k6_summary, dict) and isinstance(k6_summary.get("metrics"), dict):
        metrics = k6_summary["metrics"]

        def _metric_vals(name: str) -> dict[str, Any]:
            entry = metrics.get(name)
            if isinstance(entry, dict):
                vals = entry.get("values")
                return vals if isinstance(vals, dict) else entry
            return {}

        dur_vals = _metric_vals("http_req_duration")
        failed_vals = _metric_vals("http_req_failed")
        rate_5xx_vals = _metric_vals("crucible_5xx_rate")
        reqs_vals = _metric_vals("http_reqs")

        p95_ms = float(dur_vals.get("p(95)", 0.0) or 0.0)
        err_rate = float(failed_vals.get("rate", failed_vals.get("value", 0.0)) or 0.0)
        rate_5xx = float(rate_5xx_vals.get("rate", rate_5xx_vals.get("value", 0.0)) or 0.0)
        total_reqs = int(reqs_vals.get("count", 0) or 0)

        if rate_5xx > 0.0:
            findings.append(
                VerificationFinding(
                    id="univ_load_5xx",
                    category=FindingCategory.LOAD_THRESHOLD,
                    severity=CheckSeverity.CRITICAL,
                    title=f"Background Load Hit {rate_5xx * 100:.2f}% 5xx Error Rate",
                    description=(
                        f"Background load generator observed {rate_5xx * 100:.2f}% 5xx/network "
                        f"failures across {total_reqs} requests (threshold: 0.00%)."
                    ),
                    evidence={
                        "rate_5xx": rate_5xx,
                        "total_requests": total_reqs,
                        "p95_ms": p95_ms,
                    },
                )
            )

        if p95_ms > config.bg_p95_threshold_ms:
            findings.append(
                VerificationFinding(
                    id="univ_load_p95",
                    category=FindingCategory.LATENCY_SPIKE,
                    severity=CheckSeverity.MEDIUM,
                    title=f"Background Load p95 Latency Breached ({p95_ms:.1f} ms > {config.bg_p95_threshold_ms:.0f} ms)",
                    description=(
                        f"Background load p95 latency reached {p95_ms:.2f} ms across "
                        f"{total_reqs} requests, exceeding the {config.bg_p95_threshold_ms:.0f} ms SLA."
                    ),
                    evidence={
                        "p95_ms": p95_ms,
                        "p99_ms": float(dur_vals.get("p(99)", 0.0) or 0.0),
                        "avg_ms": float(dur_vals.get("avg", 0.0) or 0.0),
                        "threshold_ms": config.bg_p95_threshold_ms,
                        "total_requests": total_reqs,
                    },
                )
            )

        if err_rate > config.bg_max_error_rate:
            findings.append(
                VerificationFinding(
                    id="univ_load_err_rate",
                    category=FindingCategory.LOAD_THRESHOLD,
                    severity=CheckSeverity.HIGH,
                    title=f"Background Load Error Rate Exceeded ({err_rate * 100:.2f}%)",
                    description=(
                        f"Background load 4xx+5xx error rate was {err_rate * 100:.2f}% across "
                        f"{total_reqs} requests (max allowed: {config.bg_max_error_rate * 100:.2f}%)."
                    ),
                    evidence={
                        "error_rate": err_rate,
                        "max_error_rate": config.bg_max_error_rate,
                        "total_requests": total_reqs,
                    },
                )
            )

    # Per-endpoint trace p95 latency spikes
    latencies_by_ep: dict[str, list[HTTPTraceEvent]] = defaultdict(list)
    for ev in events:
        if ev.endpoint_id and ev.latency_ms > 0:
            latencies_by_ep[ev.endpoint_id].append(ev)

    spike_idx = 0
    for ep_id, evs in sorted(latencies_by_ep.items()):
        if len(evs) < config.min_samples_for_trace_p95:
            continue
        sorted_lat = sorted(e.latency_ms for e in evs)
        ep_p95 = _percentile(sorted_lat, 95.0)
        if ep_p95 > config.trace_p95_threshold_ms:
            spike_idx += 1
            slowest = max(evs, key=lambda e: e.latency_ms)
            findings.append(
                VerificationFinding(
                    id=f"univ_lat_{spike_idx:03d}",
                    category=FindingCategory.LATENCY_SPIKE,
                    severity=CheckSeverity.MEDIUM,
                    title=f"High p95 Latency on {ep_id} ({ep_p95:.1f} ms)",
                    description=(
                        f"Swarm calls to {ep_id} reached p95={ep_p95:.2f} ms "
                        f"(max={slowest.latency_ms:.2f} ms across {len(evs)} samples, "
                        f"threshold={config.trace_p95_threshold_ms:.0f} ms)."
                    ),
                    endpoint_id=ep_id,
                    agent_id=slowest.agent_id,
                    step_indices=[slowest.step_index],
                    evidence={
                        "p95_ms": ep_p95,
                        "max_ms": round(slowest.latency_ms, 2),
                        "samples": len(evs),
                        "threshold_ms": config.trace_p95_threshold_ms,
                    },
                )
            )

    return findings


# --- Check 5: Broken Idempotency ---


def _extract_resource_id(body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    for key in RESOURCE_ID_KEYS:
        if body.get(key) is not None:
            return body[key]
    data = body.get("data")
    if isinstance(data, dict):
        for key in RESOURCE_ID_KEYS:
            if data.get(key) is not None:
                return data[key]
    return None


def check_broken_idempotency(
    events: list[HTTPTraceEvent],
) -> list[VerificationFinding]:
    """Detect divergent side effects or 5xx errors when replaying the exact same Idempotency-Key."""
    replay_groups: dict[tuple[str, str, str], list[HTTPTraceEvent]] = defaultdict(list)

    for ev in events:
        ep_key = ev.endpoint_id or f"{ev.method.value}:{ev.url}"
        idem_val: str | None = None
        for h_name, h_val in ev.request_headers.items():
            if h_name.lower() in IDEMPOTENCY_HEADERS and h_val.strip():
                idem_val = h_val.strip()
                break

        if idem_val is not None:
            replay_groups[(ev.agent_id, ep_key, idem_val)].append(ev)
        elif _infer_attack_type(ev.agent_thought) == "idempotency_replay":
            replay_groups[(ev.agent_id, ep_key, "__thought_replay__")].append(ev)

    findings: list[VerificationFinding] = []
    idx = 0

    for (agent_id, ep_id, idem_key), evs in sorted(replay_groups.items()):
        if len(evs) < 2:
            continue
        evs_sorted = sorted(evs, key=lambda e: e.step_index)
        statuses = [e.status_code for e in evs_sorted]

        # 1. Check divergent created resource IDs across 2xx replays
        success_ids: list[Any] = []
        for ev in evs_sorted:
            if ev.status_code is not None and 200 <= ev.status_code < 300:
                rid = _extract_resource_id(ev.response_body)
                if rid is not None:
                    success_ids.append(rid)

        unique_ids = list(dict.fromkeys(success_ids))
        if len(unique_ids) > 1:
            idx += 1
            findings.append(
                VerificationFinding(
                    id=f"univ_idem_{idx:03d}",
                    category=FindingCategory.BROKEN_IDEMPOTENCY,
                    severity=CheckSeverity.CRITICAL,
                    title=f"Broken Idempotency on {ep_id} (Duplicate Resources Created)",
                    description=(
                        f"Replaying {len(evs_sorted)} identical requests to {ep_id} with key "
                        f"'{idem_key}' returned divergent resource IDs: {unique_ids}."
                    ),
                    endpoint_id=ep_id,
                    agent_id=agent_id,
                    attack_type="idempotency_replay",
                    step_indices=[e.step_index for e in evs_sorted],
                    evidence={
                        "idempotency_key": idem_key,
                        "resource_ids": unique_ids,
                        "status_codes": statuses,
                    },
                )
            )
            continue

        # 2. Check 5xx crash during idempotency replay
        if any(s is not None and s >= 500 for s in statuses):
            idx += 1
            findings.append(
                VerificationFinding(
                    id=f"univ_idem_{idx:03d}",
                    category=FindingCategory.BROKEN_IDEMPOTENCY,
                    severity=CheckSeverity.HIGH,
                    title=f"Idempotency Replay Crashed with 5xx on {ep_id}",
                    description=(
                        f"Replaying {len(evs_sorted)} identical requests to {ep_id} with key "
                        f"'{idem_key}' produced unstable server errors (statuses={statuses})."
                    ),
                    endpoint_id=ep_id,
                    agent_id=agent_id,
                    attack_type="idempotency_replay",
                    step_indices=[e.step_index for e in evs_sorted],
                    evidence={
                        "idempotency_key": idem_key,
                        "status_codes": statuses,
                        "sample_response_body": _sample_body(
                            next(
                                (e.response_body for e in evs_sorted if e.status_code and e.status_code >= 500),
                                None,
                            )
                        ),
                    },
                )
            )

    return findings


def run_universal_checks(
    events: list[HTTPTraceEvent],
    graph: CanonicalAPIGraph,
    *,
    k6_summary: dict[str, Any] | None = None,
    config: UniversalCheckConfig | None = None,
) -> tuple[list[VerificationFinding], list[str]]:
    """Run all zero-config Stage 4 universal checks and return (findings, checks_executed)."""
    cfg = config or UniversalCheckConfig()
    findings: list[VerificationFinding] = []
    checks_executed = [
        "unhandled_5xx_and_network",
        "auth_boundary_leaks",
        "latency_and_load_thresholds",
        "broken_idempotency",
    ]

    findings.extend(check_unhandled_5xx_and_network(events))
    findings.extend(check_auth_boundary_leaks(events, graph))
    if cfg.check_schema_drift:
        checks_executed.append("response_schema_drift")
        findings.extend(check_response_schema_drift(events, graph))
    findings.extend(check_latency_and_load_summary(events, k6_summary, cfg))
    findings.extend(check_broken_idempotency(events))

    return findings, checks_executed