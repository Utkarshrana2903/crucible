from __future__ import annotations

from collections import deque
from typing import Any

from crucible.compiler.journey_builder import (
    _assemble_steps,
    _find_auth_mint_endpoint,
    synthesize_value_from_schema,
    topological_order_endpoints,
)
from crucible.compiler.schemas import (
    ChaosAttackType,
    ChaosMission,
    JourneyStep,
    PersonaProfile,
)
from crucible.core.graph_schema import (
    AuthSchemeType,
    CanonicalAPIGraph,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
)


def _collect_prerequisite_steps(
    target_ep: EndpointNode,
    graph: CanonicalAPIGraph,
    auth_mint: EndpointNode | None,
) -> list[JourneyStep]:
    """Collect ordered prerequisite steps (auth mint + upstream dataflow producers) for a target."""
    by_id = {ep.id: ep for ep in graph.endpoints}
    upstream_ids: set[str] = set()
    queue: deque[str] = deque([target_ep.id])

    while queue:
        curr = queue.popleft()
        for edge in graph.edges:
            if edge.target_endpoint_id != curr:
                continue
            if edge.edge_type == EdgeType.AUTH_PREREQUISITE:
                continue
            src = edge.source_endpoint_id
            if src in by_id and src != target_ep.id and src not in upstream_ids:
                upstream_ids.add(src)
                queue.append(src)

    prereq_eps = [by_id[eid] for eid in upstream_ids]
    ordered = topological_order_endpoints(prereq_eps, graph.edges)

    needs_auth = target_ep.auth.scheme != AuthSchemeType.NONE or any(
        ep.auth.scheme != AuthSchemeType.NONE for ep in ordered
    )
    if (
        needs_auth
        and auth_mint is not None
        and auth_mint.id != target_ep.id
        and all(ep.id != auth_mint.id for ep in ordered)
    ):
        ordered.insert(0, auth_mint)

    if not ordered:
        return []
    return _assemble_steps(ordered, graph.edges, auth_mint if needs_auth else None)


def _build_race_mutations(ep: EndpointNode) -> list[dict[str, Any]]:
    """Produce competing payloads intended to collide on concurrent write workers."""
    if not isinstance(ep.request_body_schema, dict):
        return [
            {"_race_variant": "worker_a"},
            {"_race_variant": "worker_b"},
        ]

    base = synthesize_value_from_schema(ep.request_body_schema)
    if not isinstance(base, dict):
        return [{"_payload": base}, {"_payload": base}]

    variant_a = dict(base)
    variant_b = dict(base)
    props = ep.request_body_schema.get("properties") or {}

    for key, prop in props.items():
        if not isinstance(prop, dict):
            continue
        ptype = prop.get("type")
        if ptype in {"number", "integer"}:
            lo = prop.get("minimum")
            hi = prop.get("maximum")
            if lo is not None and hi is not None and lo != hi:
                variant_a[key] = lo
                variant_b[key] = hi
            elif key.lower() not in {"id", "movie_id", "user_id", "seat_id", "item_id"}:
                variant_b[key] = (base[key] + 1) if isinstance(base.get(key), (int, float)) else 2
        elif ptype == "boolean" and isinstance(base.get(key), bool):
            variant_b[key] = not base[key]

    return [variant_a, variant_b]


def _build_boundary_mutations(ep: EndpointNode, *, max_mutations: int = 6) -> list[dict[str, Any]]:
    """Generate schema-grounded boundary, missing-field, and malformed-type mutations."""
    mutations: list[dict[str, Any]] = []

    if isinstance(ep.request_body_schema, dict) and isinstance(
        ep.request_body_schema.get("properties"), dict
    ):
        props: dict[str, Any] = ep.request_body_schema["properties"]
        required_fields = set(ep.request_body_schema.get("required") or [])
        base = synthesize_value_from_schema(ep.request_body_schema)
        if not isinstance(base, dict):
            base = {}

        for field_name, prop in list(props.items())[:4]:
            if len(mutations) >= max_mutations:
                break
            if not isinstance(prop, dict):
                continue
            ptype = prop.get("type")

            if ptype in {"integer", "number"}:
                low_val = (prop["minimum"] - 1) if "minimum" in prop else -1
                mutations.append({**base, field_name: low_val, "_mutation": f"{field_name}_below_min"})
                if len(mutations) < max_mutations:
                    high_val = (prop["maximum"] + 1) if "maximum" in prop else 999_999_999
                    mutations.append({**base, field_name: high_val, "_mutation": f"{field_name}_above_max"})
            elif ptype == "string":
                if isinstance(prop.get("enum"), list) and prop["enum"]:
                    mutations.append(
                        {**base, field_name: "__crucible_invalid_enum__", "_mutation": f"{field_name}_bad_enum"}
                    )
                else:
                    mutations.append({**base, field_name: "", "_mutation": f"{field_name}_empty"})
                    if len(mutations) < max_mutations:
                        max_len = int(prop.get("maxLength") or 1024)
                        mutations.append(
                            {**base, field_name: "x" * min(max_len + 64, 4096), "_mutation": f"{field_name}_oversized"}
                        )
            elif ptype == "array":
                mutations.append({**base, field_name: [], "_mutation": f"{field_name}_empty_array"})

            if field_name in required_fields and len(mutations) < max_mutations:
                omitted = {k: v for k, v in base.items() if k != field_name}
                omitted["_mutation"] = f"missing_required_{field_name}"
                mutations.append(omitted)

    if not mutations and ep.parameters:
        for param in ep.parameters[:3]:
            if len(mutations) >= max_mutations:
                break
            ptype = (param.json_schema or {}).get("type", "string")
            if ptype in {"integer", "number"}:
                mutations.append(
                    {"_param_overrides": {param.name: -1}, "_mutation": f"param_{param.name}_negative"}
                )
                if len(mutations) < max_mutations:
                    mutations.append(
                        {"_param_overrides": {param.name: "not_a_number"}, "_mutation": f"param_{param.name}_wrong_type"}
                    )
            else:
                mutations.append(
                    {"_param_overrides": {param.name: ""}, "_mutation": f"param_{param.name}_empty"}
                )

    return mutations[:max_mutations]


def _pick_persona_id(
    personas: list[PersonaProfile],
    preferred_archetypes: tuple[str, ...],
) -> str | None:
    if not personas:
        return None
    for arch in preferred_archetypes:
        for p in personas:
            if p.archetype == arch:
                return p.id
    return personas[0].id


def plan_chaos_missions(
    graph: CanonicalAPIGraph,
    personas: list[PersonaProfile] | None = None,
    *,
    max_missions: int = 20,
    race_concurrency: int = 5,
) -> list[ChaosMission]:
    """Synthesize grounded adversarial ChaosMissions from a CanonicalAPIGraph."""
    if not graph.endpoints:
        return []

    persona_list = personas or []
    auth_mint = _find_auth_mint_endpoint(graph)
    gremlin_id = _pick_persona_id(persona_list, ("chaos_prober", "fast_churner"))
    explorer_id = _pick_persona_id(persona_list, ("onboarding_journey", "selective_evaluator"))
    power_id = _pick_persona_id(persona_list, ("stateful_crud", "selective_evaluator"))

    missions: list[ChaosMission] = []
    by_id = {ep.id: ep for ep in graph.endpoints}

    # 1. Concurrent race-condition attacks on concurrency-sensitive write endpoints
    race_targets = [ep for ep in graph.endpoints if ep.chaos.concurrency_sensitive]
    for idx, ep in enumerate(race_targets[:5], start=1):
        prereqs = _collect_prerequisite_steps(ep, graph, auth_mint)
        missions.append(
            ChaosMission(
                id=f"chaos_race_{idx:02d}",
                name=f"Concurrent Race on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.RACE_CONDITION,
                target_endpoint_id=ep.id,
                prerequisite_steps=prereqs,
                objective=(
                    f"Fire {race_concurrency} simultaneous conflicting write requests to {ep.id} "
                    f"to expose lost updates, duplicate allocations, or unhandled 5xx lock errors."
                ),
                concurrency=race_concurrency,
                payload_mutations=_build_race_mutations(ep),
                persona_id=gremlin_id,
            )
        )

    # 2. Idempotency replay attacks on key-required or non-idempotent POST endpoints
    idem_targets = [
        ep
        for ep in graph.endpoints
        if ep.chaos.idempotency == "key_required"
        or (
            ep.method == HTTPMethod.POST
            and ep.chaos.is_write
            and (auth_mint is None or ep.id != auth_mint.id)
            and "/register" not in ep.path.lower()
            and "/signup" not in ep.path.lower()
        )
    ]
    idem_targets.sort(key=lambda ep: (ep.chaos.idempotency != "key_required", not ep.chaos.concurrency_sensitive, ep.path))
    for idx, ep in enumerate(idem_targets[:3], start=1):
        prereqs = _collect_prerequisite_steps(ep, graph, auth_mint)
        base_payload = (
            synthesize_value_from_schema(ep.request_body_schema)
            if isinstance(ep.request_body_schema, dict)
            else {}
        )
        idem_header = ep.chaos.idempotency_header or "Idempotency-Key"
        missions.append(
            ChaosMission(
                id=f"chaos_idem_{idx:02d}",
                name=f"Idempotency Replay on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.IDEMPOTENCY_REPLAY,
                target_endpoint_id=ep.id,
                prerequisite_steps=prereqs,
                objective=(
                    f"Replay the exact same request to {ep.id} concurrently with identical "
                    f"{idem_header} to verify no duplicate side effects or 5xx failures occur."
                ),
                concurrency=3,
                payload_mutations=[
                    {
                        "_replay_header": {idem_header: f"crucible-replay-{idx:02d}"},
                        "_payload": base_payload,
                    }
                ],
                persona_id=gremlin_id,
            )
        )

    # 3. Boundary & malformed payload attacks on write or parameterized endpoints
    boundary_candidates = [
        ep
        for ep in graph.endpoints
        if (ep.request_body_schema is not None or ep.parameters)
        and (auth_mint is None or ep.id != auth_mint.id)
    ]
    boundary_candidates.sort(key=lambda ep: (not ep.chaos.is_write, ep.request_body_schema is None, ep.path))
    b_idx = 0
    for ep in boundary_candidates:
        if b_idx >= 4:
            break
        mutations = _build_boundary_mutations(ep)
        if not mutations:
            continue
        b_idx += 1
        prereqs = _collect_prerequisite_steps(ep, graph, auth_mint)
        missions.append(
            ChaosMission(
                id=f"chaos_boundary_{b_idx:02d}",
                name=f"Boundary Fuzzing on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.BOUNDARY_VALUES,
                target_endpoint_id=ep.id,
                prerequisite_steps=prereqs,
                objective=(
                    f"Send out-of-range, empty, oversized, and missing-field inputs to {ep.id} "
                    f"to verify strict 4xx validation without 5xx crashes."
                ),
                concurrency=1,
                payload_mutations=mutations,
                persona_id=gremlin_id,
            )
        )

    # 4. Auth boundary bypass checks on protected endpoints (intentionally zero auth prereqs)
    protected_targets = [
        ep for ep in graph.endpoints if ep.auth.scheme != AuthSchemeType.NONE
    ]
    protected_targets.sort(key=lambda ep: (not ep.chaos.is_write, not ep.chaos.concurrency_sensitive, ep.path))
    for idx, ep in enumerate(protected_targets[:3], start=1):
        header_name = ep.auth.header_or_cookie_name or "Authorization"
        missions.append(
            ChaosMission(
                id=f"chaos_auth_{idx:02d}",
                name=f"Auth Bypass Probe on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.AUTH_BYPASS,
                target_endpoint_id=ep.id,
                prerequisite_steps=[],
                objective=(
                    f"Invoke protected endpoint {ep.id} without credentials and with malformed "
                    f"tokens to confirm strict 401/403 enforcement (no data or write leak)."
                ),
                concurrency=1,
                payload_mutations=[
                    {"_header_override": {}, "_mutation": "missing_auth"},
                    {"_header_override": {header_name: "Bearer invalid.crucible.token"}, "_mutation": "malformed_jwt"},
                    {"_header_override": {header_name: ""}, "_mutation": "empty_auth_header"},
                ],
                persona_id=gremlin_id,
            )
        )

    # 5. Out-of-order state transition probes (skip producers / hit nonexistent resource IDs)
    ooo_targets: list[EndpointNode] = []
    seen_ooo: set[str] = set()
    for edge in graph.edges:
        if edge.edge_type in {EdgeType.PRODUCES_VALUE, EdgeType.STATE_PRECONDITION}:
            target = by_id.get(edge.target_endpoint_id)
            if target is not None and target.id not in seen_ooo:
                seen_ooo.add(target.id)
                ooo_targets.append(target)
    if not ooo_targets:
        for ep in graph.endpoints:
            has_path_param = any(p.location == ParameterLocation.PATH for p in ep.parameters)
            if has_path_param and ep.chaos.is_write and ep.id not in seen_ooo:
                seen_ooo.add(ep.id)
                ooo_targets.append(ep)

    for idx, ep in enumerate(ooo_targets[:3], start=1):
        # Include only auth prerequisite (if needed) while deliberately skipping resource creation
        auth_only_prereqs = (
            _assemble_steps([auth_mint], graph.edges, auth_mint)
            if ep.auth.scheme != AuthSchemeType.NONE and auth_mint is not None and auth_mint.id != ep.id
            else []
        )
        fake_params = {
            p.name: 999_999_999 if (p.json_schema or {}).get("type") in {"integer", "number"} else "nonexistent-crucible-id"
            for p in ep.parameters
            if p.location == ParameterLocation.PATH
        }
        missions.append(
            ChaosMission(
                id=f"chaos_order_{idx:02d}",
                name=f"Out-of-Order Call on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.OUT_OF_ORDER,
                target_endpoint_id=ep.id,
                prerequisite_steps=auth_only_prereqs,
                objective=(
                    f"Call {ep.id} before its upstream state/resource exists to verify graceful "
                    f"400/404/409 handling instead of unhandled 5xx or orphan state."
                ),
                concurrency=1,
                payload_mutations=[{"_param_overrides": fake_params, "_mutation": "skip_upstream_state"}],
                persona_id=power_id,
            )
        )

    # 6. Multi-round stateful exploration (grounded in candidate invariants or personalized reads)
    exploration_targets: list[EndpointNode] = []
    seen_exp: set[str] = set()
    for inv in graph.candidate_invariants:
        for eid in inv.target_endpoint_ids:
            ep = by_id.get(eid)
            if ep is not None and ep.id not in seen_exp:
                seen_exp.add(ep.id)
                exploration_targets.append(ep)
    if not exploration_targets:
        for ep in graph.endpoints:
            if not ep.chaos.is_write and ep.auth.scheme != AuthSchemeType.NONE and ep.id not in seen_exp:
                seen_exp.add(ep.id)
                exploration_targets.append(ep)

    for idx, ep in enumerate(exploration_targets[:2], start=1):
        prereqs = _collect_prerequisite_steps(ep, graph, auth_mint)
        missions.append(
            ChaosMission(
                id=f"chaos_state_{idx:02d}",
                name=f"Stateful Multi-Round Exploration on {ep.method.value} {ep.path}",
                attack_type=ChaosAttackType.STATE_EXPLORATION,
                target_endpoint_id=ep.id,
                prerequisite_steps=prereqs,
                objective=(
                    f"Run multi-round stateful user sessions observing {ep.id} across repeated "
                    f"writes to detect state drift, filter-bubble collapse, or broken transitions."
                ),
                concurrency=1,
                payload_mutations=[],
                persona_id=explorer_id,
            )
        )

    return missions[:max_missions]