from __future__ import annotations

import heapq
import re
from collections import defaultdict
from typing import Any

from crucible.compiler.schemas import JourneyStep, UserJourney, ValueExtractor
from crucible.core.graph_schema import (
    AuthSchemeType,
    CanonicalAPIGraph,
    DataFlowEdge,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
)

AUTH_MINT_HINTS: tuple[str, ...] = (
    "/auth/login",
    "/login",
    "/signin",
    "/sign-in",
    "/token",
    "/sessions",
)

JSONPATH_LEAF_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*$")


# --- Deterministic JSON Schema Synthetic Value Generator ---


def synthesize_value_from_schema(
    schema: dict[str, Any] | None,
    *,
    field_name: str = "",
    depth: int = 0,
) -> Any:
    """Deterministically generate a valid synthetic value from a JSON Schema snippet."""
    if depth > 4:
        return "sample"

    schema = schema or {}
    if "example" in schema and schema["example"] is not None:
        return schema["example"]
    if "default" in schema and schema["default"] is not None:
        return schema["default"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]

    for union_key in ("anyOf", "oneOf"):
        variants = schema.get(union_key)
        if isinstance(variants, list) and variants:
            non_null = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
            if non_null:
                return synthesize_value_from_schema(non_null[0], field_name=field_name, depth=depth + 1)

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = next((t for t in schema_type if t != "null"), "string")

    if not schema_type:
        if "properties" in schema:
            schema_type = "object"
        elif "items" in schema:
            schema_type = "array"
        else:
            schema_type = _infer_type_from_field_name(field_name)

    if schema_type == "object":
        props = schema.get("properties")
        if not isinstance(props, dict) or not props:
            return {}
        return {
            key: synthesize_value_from_schema(
                prop_schema if isinstance(prop_schema, dict) else {},
                field_name=str(key),
                depth=depth + 1,
            )
            for key, prop_schema in props.items()
        }

    if schema_type == "array":
        item_schema = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        min_items = max(int(schema.get("minItems", 1)), 1)
        count = min(min_items, 2)
        return [
            synthesize_value_from_schema(item_schema, field_name=field_name, depth=depth + 1)
            for _ in range(count)
        ]

    if schema_type == "boolean":
        return True

    if schema_type == "integer":
        return _synthesize_number(schema, field_name=field_name, as_int=True)

    if schema_type == "number":
        return _synthesize_number(schema, field_name=field_name, as_int=False)

    return _synthesize_string(schema, field_name=field_name)


def _infer_type_from_field_name(field_name: str) -> str:
    low = field_name.lower()
    if low == "id" or low.endswith("_id") or low in {"limit", "offset", "page", "count", "quantity"}:
        return "integer"
    if low in {"rating", "score", "price", "amount", "alpha", "lambda"}:
        return "number"
    if low.startswith("is_") or low.startswith("has_"):
        return "boolean"
    return "string"


def _synthesize_number(schema: dict[str, Any], *, field_name: str, as_int: bool) -> int | float:
    low_bound = schema.get("minimum")
    if low_bound is None and "exclusiveMinimum" in schema:
        low_bound = schema["exclusiveMinimum"] + (1 if as_int else 0.5)
    high_bound = schema.get("maximum")
    if high_bound is None and "exclusiveMaximum" in schema:
        high_bound = schema["exclusiveMaximum"] - (1 if as_int else 0.5)

    if low_bound is not None and high_bound is not None:
        val = (low_bound + high_bound) / 2
    elif low_bound is not None:
        val = low_bound + (1 if as_int else 0.5)
    elif high_bound is not None:
        val = max(1, high_bound - 1) if high_bound > 1 else high_bound
    else:
        name_low = field_name.lower()
        if "rating" in name_low:
            val = 4.0 if not as_int else 4
        elif "limit" in name_low:
            val = 10
        elif "offset" in name_low:
            val = 0
        elif "page" in name_low:
            val = 1
        elif "amount" in name_low or "price" in name_low:
            val = 100
        else:
            val = 1 if as_int else 1.0

    return int(round(val)) if as_int else round(float(val), 2)


def _synthesize_string(schema: dict[str, Any], *, field_name: str) -> str:
    fmt = str(schema.get("format", "")).lower()
    name_low = field_name.lower()

    if fmt == "email" or "email" in name_low:
        value = "crucible_user@example.com"
    elif fmt == "uuid" or "uuid" in name_low:
        value = "00000000-0000-4000-8000-000000000001"
    elif fmt == "date-time":
        value = "2026-12-25T12:00:00Z"
    elif fmt == "date":
        value = "2026-12-25"
    elif fmt in {"uri", "url"} or "url" in name_low:
        value = "https://example.com/resource"
    elif "password" in name_low:
        value = "CruciblePass123!"
    elif "username" in name_low or name_low == "user":
        value = "crucible_tester"
    elif "currency" in name_low:
        value = "USD"
    elif "genre" in name_low:
        value = "Drama"
    elif name_low in {"q", "query", "search"}:
        value = "inception"
    elif "review" in name_low or "comment" in name_low or "note" in name_low:
        value = "Great pacing and cinematography."
    else:
        value = f"sample_{name_low}" if name_low else "sample"

    min_len = int(schema.get("minLength", 0) or 0)
    max_len = schema.get("maxLength")
    if min_len and len(value) < min_len:
        value = value + ("x" * (min_len - len(value)))
    if isinstance(max_len, int) and max_len > 0 and len(value) > max_len:
        value = value[:max_len]
    return value


# --- Dependency Graph Ordering & Step Construction ---


def _endpoint_sort_key(ep: EndpointNode) -> tuple[int, str, str]:
    path_low = ep.path.lower()
    if ep.method == HTTPMethod.POST and ep.auth.scheme == AuthSchemeType.NONE and any(
        hint in path_low for hint in AUTH_MINT_HINTS
    ):
        priority = 0
    elif ep.method == HTTPMethod.GET and ep.auth.scheme == AuthSchemeType.NONE:
        priority = 1
    elif ep.method == HTTPMethod.POST:
        priority = 2
    elif ep.method in {HTTPMethod.PUT, HTTPMethod.PATCH}:
        priority = 3
    elif ep.method == HTTPMethod.GET:
        priority = 4
    else:
        priority = 5
    return (priority, ep.path, ep.method.value)


def topological_order_endpoints(
    endpoints: list[EndpointNode],
    edges: list[DataFlowEdge],
) -> list[EndpointNode]:
    """Return endpoints in cycle-safe topological order respecting DataFlowEdges."""
    by_id = {ep.id: ep for ep in endpoints}
    in_degree: dict[str, int] = {ep.id: 0 for ep in endpoints}
    adjacency: dict[str, list[str]] = defaultdict(list)
    seen_pairs: set[tuple[str, str]] = set()

    for edge in edges:
        src, dst = edge.source_endpoint_id, edge.target_endpoint_id
        if src not in by_id or dst not in by_id or src == dst:
            continue
        if (src, dst) in seen_pairs:
            continue
        seen_pairs.add((src, dst))
        adjacency[src].append(dst)
        in_degree[dst] += 1

    ready: list[tuple[tuple[int, str, str], str]] = [
        (_endpoint_sort_key(ep), ep.id)
        for ep in endpoints
        if in_degree[ep.id] == 0
    ]
    heapq.heapify(ready)

    ordered: list[EndpointNode] = []
    visited: set[str] = set()

    while len(ordered) < len(endpoints):
        if not ready:
            # Break cycles deterministically by picking the highest-priority unvisited node
            remaining = [ep for ep in endpoints if ep.id not in visited]
            remaining.sort(key=lambda ep: (in_degree[ep.id], _endpoint_sort_key(ep)))
            chosen = remaining[0]
            heapq.heappush(ready, (_endpoint_sort_key(chosen), chosen.id))

        _prio, ep_id = heapq.heappop(ready)
        if ep_id in visited:
            continue
        visited.add(ep_id)
        ordered.append(by_id[ep_id])

        for nxt in adjacency.get(ep_id, ()):
            if nxt in visited:
                continue
            in_degree[nxt] = max(0, in_degree[nxt] - 1)
            if in_degree[nxt] == 0:
                heapq.heappush(ready, (_endpoint_sort_key(by_id[nxt]), nxt))

    return ordered


def _var_name_for_edge(edge: DataFlowEdge) -> str:
    if edge.edge_type == EdgeType.AUTH_PREREQUISITE:
        return "auth_token"
    if edge.source_jsonpath:
        match = JSONPATH_LEAF_RE.search(edge.source_jsonpath.strip())
        if match:
            return match.group(1)
    if edge.target_field and "." in edge.target_field:
        return edge.target_field.split(".", 1)[1].split(".", 1)[0]
    return "captured_val"


def _find_auth_mint_endpoint(graph: CanonicalAPIGraph) -> EndpointNode | None:
    by_id = {ep.id: ep for ep in graph.endpoints}
    for edge in graph.edges:
        if edge.edge_type == EdgeType.AUTH_PREREQUISITE and edge.source_endpoint_id in by_id:
            return by_id[edge.source_endpoint_id]

    for hint in AUTH_MINT_HINTS:
        for ep in graph.endpoints:
            if (
                ep.method == HTTPMethod.POST
                and ep.auth.scheme == AuthSchemeType.NONE
                and hint in ep.path.lower()
            ):
                return ep
    return None


def _build_step(
    ep: EndpointNode,
    *,
    incoming_edges: list[DataFlowEdge],
    outgoing_edges: list[DataFlowEdge],
    available_vars: set[str],
    is_auth_step: bool = False,
) -> JourneyStep:
    headers: dict[str, str] = {}
    path_params: dict[str, Any] = {}
    query_params: dict[str, Any] = {}

    # Map incoming edge bindings whose source variable is already captured
    bound_targets: dict[tuple[str, str], str] = {}
    for edge in incoming_edges:
        if not edge.target_field or "." not in edge.target_field:
            continue
        var_name = _var_name_for_edge(edge)
        if var_name not in available_vars:
            continue
        loc, field = edge.target_field.split(".", 1)
        bound_targets[(loc.lower(), field.split(".", 1)[0])] = var_name

    # Auth header / cookie injection
    if ep.auth.scheme != AuthSchemeType.NONE and "auth_token" in available_vars:
        header_name = ep.auth.header_or_cookie_name or "Authorization"
        if ep.auth.scheme == AuthSchemeType.BEARER_JWT:
            headers[header_name] = "Bearer {{auth_token}}"
        elif ep.auth.scheme == AuthSchemeType.API_KEY_HEADER:
            headers[header_name] = "{{auth_token}}"
        elif ep.auth.scheme == AuthSchemeType.COOKIE_SESSION:
            headers["Cookie"] = f"{header_name}={{{{auth_token}}}}"
        elif ep.auth.scheme == AuthSchemeType.BASIC:
            headers[header_name] = "Basic {{auth_token}}"

    # Idempotency header for key-required write endpoints
    if ep.chaos.idempotency == "key_required":
        idem_header = ep.chaos.idempotency_header or "Idempotency-Key"
        headers[idem_header] = "{{idempotency_key}}"

    # Parameters
    for param in ep.parameters:
        bound_var = bound_targets.get((param.location.value, param.name))
        if param.location == ParameterLocation.PATH:
            if bound_var:
                path_params[param.name] = f"{{{{{bound_var}}}}}"
            else:
                val = (
                    param.example
                    if param.example is not None
                    else synthesize_value_from_schema(param.json_schema, field_name=param.name)
                )
                path_params[param.name] = val
        elif param.location == ParameterLocation.QUERY and (param.required or bound_var):
            if bound_var:
                query_params[param.name] = f"{{{{{bound_var}}}}}"
            else:
                val = (
                    param.example
                    if param.example is not None
                    else synthesize_value_from_schema(param.json_schema, field_name=param.name)
                )
                query_params[param.name] = val
        elif param.location == ParameterLocation.HEADER and param.required and param.name not in headers:
            if bound_var:
                headers[param.name] = f"{{{{{bound_var}}}}}"
            else:
                headers[param.name] = str(
                    synthesize_value_from_schema(param.json_schema, field_name=param.name)
                )

    # Request body
    body: Any = None
    if ep.request_body_schema is not None:
        body = synthesize_value_from_schema(ep.request_body_schema)
        if isinstance(body, dict):
            for (loc, field), var_name in bound_targets.items():
                if loc == "body":
                    body[field] = f"{{{{{var_name}}}}}"
    elif is_auth_step:
        body = {
            "email": "crucible_user@example.com",
            "password": "CruciblePass123!",
        }
    elif ep.method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
        body = {}

    if body is not None:
        headers.setdefault("Content-Type", "application/json")

    # Response extractors for downstream steps
    extractors: list[ValueExtractor] = []
    seen_vars: set[str] = set()
    for edge in outgoing_edges:
        if edge.edge_type not in {EdgeType.PRODUCES_VALUE, EdgeType.AUTH_PREREQUISITE}:
            continue
        if not edge.source_jsonpath:
            continue
        var_name = _var_name_for_edge(edge)
        if var_name in seen_vars:
            continue
        seen_vars.add(var_name)
        extractors.append(
            ValueExtractor(
                var_name=var_name,
                jsonpath=edge.source_jsonpath,
                fallback="crucible-test-token" if var_name == "auth_token" else "1",
            )
        )

    if is_auth_step and "auth_token" not in seen_vars:
        extractors.append(
            ValueExtractor(
                var_name="auth_token",
                jsonpath="$.access_token",
                fallback="crucible-test-token",
            )
        )
        seen_vars.add("auth_token")

    expected = sorted(code for code in ep.response_schemas if 200 <= code < 300)
    if not expected:
        expected = [200, 201, 204] if ep.chaos.is_write else [200]

    step_slug = re.sub(r"[^a-zA-Z0-9]+", "_", f"{ep.method.value.lower()}_{ep.path}").strip("_")
    return JourneyStep(
        step_name=step_slug or ep.method.value.lower(),
        endpoint_id=ep.id,
        method=ep.method,
        path=ep.path,
        auth_scheme=ep.auth.scheme,
        headers=headers,
        path_params=path_params,
        query_params=query_params,
        body=body,
        extractors=extractors,
        expected_statuses=expected,
        is_auth_step=is_auth_step,
        is_write=ep.chaos.is_write,
        concurrency_sensitive=ep.chaos.concurrency_sensitive,
        think_time_ms=100 if is_auth_step else 300,
    )


def _assemble_steps(
    ordered_endpoints: list[EndpointNode],
    edges: list[DataFlowEdge],
    auth_mint: EndpointNode | None,
) -> list[JourneyStep]:
    incoming_by_id: dict[str, list[DataFlowEdge]] = defaultdict(list)
    outgoing_by_id: dict[str, list[DataFlowEdge]] = defaultdict(list)
    for edge in edges:
        incoming_by_id[edge.target_endpoint_id].append(edge)
        outgoing_by_id[edge.source_endpoint_id].append(edge)

    needs_auth = any(ep.auth.scheme != AuthSchemeType.NONE for ep in ordered_endpoints)
    sequence = list(ordered_endpoints)
    if needs_auth and auth_mint is not None and all(ep.id != auth_mint.id for ep in sequence):
        sequence.insert(0, auth_mint)

    available_vars: set[str] = set()
    steps: list[JourneyStep] = []
    for ep in sequence:
        is_auth = auth_mint is not None and ep.id == auth_mint.id
        step = _build_step(
            ep,
            incoming_edges=incoming_by_id.get(ep.id, []),
            outgoing_edges=outgoing_by_id.get(ep.id, []),
            available_vars=available_vars,
            is_auth_step=is_auth,
        )
        steps.append(step)
        for ext in step.extractors:
            available_vars.add(ext.var_name)
    return steps


def _normalize_weights(journeys: list[UserJourney]) -> list[UserJourney]:
    if not journeys:
        return journeys
    total = sum(j.weight for j in journeys)
    if total <= 0:
        even = max(1, 100 // len(journeys))
        scaled = [even] * len(journeys)
    else:
        scaled = [max(1, round((j.weight / total) * 100)) for j in journeys]

    diff = 100 - sum(scaled)
    scaled[0] = max(1, scaled[0] + diff)
    return [j.model_copy(update={"weight": w}) for j, w in zip(journeys, scaled)]


def build_user_journeys(
    graph: CanonicalAPIGraph,
    *,
    max_steps_per_journey: int = 8,
) -> list[UserJourney]:
    """Synthesize ordered, variable-chained deterministic UserJourneys from a CanonicalAPIGraph."""
    if not graph.endpoints:
        return []

    ordered_all = topological_order_endpoints(graph.endpoints, graph.edges)
    auth_mint = _find_auth_mint_endpoint(graph)
    auth_mint_id = auth_mint.id if auth_mint else None
    journeys: list[UserJourney] = []

    # 1. Explicit stateful dependency flow (non-auth PRODUCES_VALUE / STATE_PRECONDITION edges)
    non_auth_edges = [
        e for e in graph.edges if e.edge_type != EdgeType.AUTH_PREREQUISITE
    ]
    if non_auth_edges:
        chain_ids: set[str] = set()
        for e in non_auth_edges:
            chain_ids.add(e.source_endpoint_id)
            chain_ids.add(e.target_endpoint_id)
        chain_eps = [ep for ep in ordered_all if ep.id in chain_ids][:max_steps_per_journey]
        if chain_eps:
            steps = _assemble_steps(chain_eps, graph.edges, auth_mint)
            journeys.append(
                UserJourney(
                    id="journey_stateful_chain",
                    name="Stateful Resource Lifecycle",
                    description="Executes producer-to-consumer API dependencies in topological order.",
                    weight=40,
                    requires_auth=any(s.auth_scheme != AuthSchemeType.NONE for s in steps),
                    steps=steps,
                    tags=["stateful", "dataflow"],
                )
            )

    # 2. Public browse / read journey
    public_reads = [
        ep
        for ep in ordered_all
        if ep.auth.scheme == AuthSchemeType.NONE and not ep.chaos.is_write
    ][:max_steps_per_journey]
    if public_reads:
        steps = _assemble_steps(public_reads, graph.edges, auth_mint=None)
        journeys.append(
            UserJourney(
                id="journey_public_browse",
                name="Public Browse & Discovery",
                description="High-throughput read traffic across unauthenticated endpoints.",
                weight=35,
                requires_auth=False,
                steps=steps,
                tags=["public", "read"],
            )
        )

    # 3. Authenticated core write + read journey
    protected_eps = [
        ep
        for ep in ordered_all
        if ep.auth.scheme != AuthSchemeType.NONE and ep.id != auth_mint_id
    ]
    if protected_eps:
        # Prioritize concurrency-sensitive writes, then regular writes, then reads for realistic contention
        protected_writes = [
            ep for ep in protected_eps if ep.chaos.is_write and ep.method != HTTPMethod.DELETE
        ]
        protected_writes.sort(key=lambda ep: (not ep.chaos.concurrency_sensitive, ep.path))
        protected_reads = [ep for ep in protected_eps if not ep.chaos.is_write]

        budget = max(1, max_steps_per_journey - (1 if auth_mint else 0))
        selected: list[EndpointNode] = []
        # Interleave: initial read -> writes -> verification reads
        if protected_reads:
            selected.append(protected_reads[0])
        for w_ep in protected_writes[: max(1, budget // 2)]:
            if len(selected) < budget and w_ep not in selected:
                selected.append(w_ep)
        for r_ep in protected_reads[1:]:
            if len(selected) < budget and r_ep not in selected:
                selected.append(r_ep)

        selected_ordered = topological_order_endpoints(selected, graph.edges)
        steps = _assemble_steps(selected_ordered, graph.edges, auth_mint)
        journeys.append(
            UserJourney(
                id="journey_authenticated_core",
                name="Authenticated User Write & Read Flow",
                description="Authenticates, executes state-mutating writes, and reads updated state.",
                weight=45,
                requires_auth=True,
                steps=steps,
                tags=["authenticated", "write", "contention"],
            )
        )

    # 4. Public non-auth write endpoints (e.g., direct ML inference POST /v1/recommend)
    covered_ids = {step.endpoint_id for j in journeys for step in j.steps}
    public_writes = [
        ep
        for ep in ordered_all
        if ep.auth.scheme == AuthSchemeType.NONE
        and ep.chaos.is_write
        and ep.id != auth_mint_id
        and "/register" not in ep.path.lower()
        and "/signup" not in ep.path.lower()
        and ep.id not in covered_ids
    ][:max_steps_per_journey]
    if public_writes:
        steps = _assemble_steps(public_writes, graph.edges, auth_mint=None)
        journeys.append(
            UserJourney(
                id="journey_public_actions",
                name="Public Action & Compute Flow",
                description="Exercises unauthenticated write/compute endpoints.",
                weight=20,
                requires_auth=False,
                steps=steps,
                tags=["public", "write"],
            )
        )

    # Fallback if only auth/delete endpoints exist
    if not journeys:
        steps = _assemble_steps(ordered_all[:max_steps_per_journey], graph.edges, auth_mint)
        journeys.append(
            UserJourney(
                id="journey_default",
                name="Default Endpoint Sweep",
                description="Sequential sweep across discovered endpoints.",
                weight=100,
                requires_auth=any(s.auth_scheme != AuthSchemeType.NONE for s in steps),
                steps=steps,
                tags=["default"],
            )
        )

    return _normalize_weights(journeys)