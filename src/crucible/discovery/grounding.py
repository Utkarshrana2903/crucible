from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from crucible.core.graph_schema import (
    CandidateInvariant,
    DataFlowEdge,
    DiscoveryLayer,
    EndpointNode,
    ParameterLocation,
)

JSONPATH_TOP_KEY_RE = re.compile(
    r"^\$(?:\.([A-Za-z_][A-Za-z0-9_]*)|\[['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\])"
)

ALLOWED_TARGET_LOCATIONS: frozenset[str] = frozenset(
    {"path", "query", "header", "cookie", "body"}
)

UNSAFE_EXPR_TOKENS: tuple[str, ...] = (
    "__import__",
    "eval(",
    "exec(",
    "compile(",
    "open(",
    "os.",
    "sys.",
    "subprocess",
    "shutil",
    "globals(",
    "locals(",
    "__subclasses__",
    "__class__",
    "__builtins__",
)


@dataclass(slots=True)
class GroundingReport:
    """Audit trail of grounded vs. dropped Layer 3 synthesis proposals."""

    valid_edges: list[DataFlowEdge] = field(default_factory=list)
    dropped_edges: list[tuple[DataFlowEdge, str]] = field(default_factory=list)
    valid_invariants: list[CandidateInvariant] = field(default_factory=list)
    dropped_invariants: list[tuple[CandidateInvariant, str]] = field(default_factory=list)

    @property
    def total_dropped(self) -> int:
        return len(self.dropped_edges) + len(self.dropped_invariants)


def _schema_top_level_properties(schema: dict[str, Any] | None) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    props = schema.get("properties")
    if isinstance(props, dict):
        return {str(k) for k in props}
    return set()


def _is_valid_jsonpath_syntax(jsonpath: str) -> bool:
    stripped = jsonpath.strip()
    if len(stripped) < 3 or any(ch.isspace() for ch in stripped):
        return False
    return stripped.startswith("$.") or stripped.startswith("$[")


def _extract_jsonpath_root_key(jsonpath: str) -> str | None:
    match = JSONPATH_TOP_KEY_RE.match(jsonpath.strip())
    if not match:
        return None
    return match.group(1) or match.group(2)


def _validate_edge(
    edge: DataFlowEdge,
    endpoints_by_id: dict[str, EndpointNode],
) -> str | None:
    source = endpoints_by_id.get(edge.source_endpoint_id)
    if source is None:
        return f"Unknown source endpoint: {edge.source_endpoint_id}"

    target = endpoints_by_id.get(edge.target_endpoint_id)
    if target is None:
        return f"Unknown target endpoint: {edge.target_endpoint_id}"

    if edge.source_endpoint_id == edge.target_endpoint_id:
        return "Self-loop data-flow edge is not allowed"

    if edge.source_jsonpath:
        if not _is_valid_jsonpath_syntax(edge.source_jsonpath):
            return f"Invalid source_jsonpath syntax: {edge.source_jsonpath}"

        known_resp_keys: set[str] = set()
        for status_code, schema in source.response_schemas.items():
            if 200 <= status_code < 300:
                known_resp_keys.update(_schema_top_level_properties(schema))

        if known_resp_keys:
            root_key = _extract_jsonpath_root_key(edge.source_jsonpath)
            if root_key is not None and root_key not in known_resp_keys:
                return (
                    f"Source field '{root_key}' not found in 2xx response schema "
                    f"of {source.id}"
                )

    if edge.target_field:
        raw_target = edge.target_field.strip()
        if "." not in raw_target:
            return f"Invalid target_field format (expected '<loc>.<name>'): {raw_target}"

        loc, remainder = raw_target.split(".", 1)
        loc_lower = loc.lower()
        top_field = remainder.split(".", 1)[0].split("[", 1)[0].strip()

        if loc_lower not in ALLOWED_TARGET_LOCATIONS or not top_field:
            return f"Unsupported target_field '{raw_target}'"

        if loc_lower == "path":
            path_params = {
                p.name for p in target.parameters if p.location == ParameterLocation.PATH
            }
            if top_field not in path_params:
                return f"Target path parameter '{top_field}' does not exist on {target.id}"

        elif loc_lower == "body":
            body_keys = _schema_top_level_properties(target.request_body_schema)
            if body_keys and top_field not in body_keys:
                return (
                    f"Target body field '{top_field}' not found in request_body_schema "
                    f"of {target.id}"
                )

        elif loc_lower in {"query", "cookie"}:
            if target.provenance.layer == DiscoveryLayer.OPENAPI:
                loc_enum = ParameterLocation(loc_lower)
                known_params = {
                    p.name for p in target.parameters if p.location == loc_enum
                }
                if known_params and top_field not in known_params:
                    return (
                        f"Target {loc_lower} parameter '{top_field}' not found on "
                        f"{target.id}"
                    )

    return None


def _validate_invariant(
    inv: CandidateInvariant,
    endpoints_by_id: dict[str, EndpointNode],
) -> str | None:
    if not inv.target_endpoint_ids:
        return "Invariant must reference at least one target endpoint"

    for ep_id in inv.target_endpoint_ids:
        if ep_id not in endpoints_by_id:
            return f"Unknown target endpoint in invariant: {ep_id}"

    if inv.verification_endpoint_id is not None:
        if inv.verification_endpoint_id not in endpoints_by_id:
            return (
                f"Unknown verification endpoint in invariant: "
                f"{inv.verification_endpoint_id}"
            )

    expr = inv.expression.strip()
    if not expr:
        return "Invariant expression is empty"

    expr_lower = expr.lower()
    for bad_token in UNSAFE_EXPR_TOKENS:
        if bad_token in expr_lower:
            return f"Unsafe token '{bad_token}' rejected in invariant expression"

    return None


def validate_and_ground(
    endpoints: list[EndpointNode],
    proposed_edges: list[DataFlowEdge],
    proposed_invariants: list[CandidateInvariant],
) -> GroundingReport:
    """Strictly validate edges and candidate invariants against Layer 1/2 endpoints."""
    endpoints_by_id = {ep.id: ep for ep in endpoints}
    report = GroundingReport()

    seen_edges: set[tuple[str, str, str, str | None, str | None]] = set()
    for edge in proposed_edges:
        reason = _validate_edge(edge, endpoints_by_id)
        if reason is not None:
            report.dropped_edges.append((edge, reason))
            continue

        dedupe_key = (
            edge.source_endpoint_id,
            edge.target_endpoint_id,
            edge.edge_type.value,
            edge.source_jsonpath,
            edge.target_field,
        )
        if dedupe_key in seen_edges:
            report.dropped_edges.append((edge, "Duplicate data-flow edge"))
            continue

        seen_edges.add(dedupe_key)
        report.valid_edges.append(edge)

    seen_inv_ids: set[str] = set()
    for inv in proposed_invariants:
        reason = _validate_invariant(inv, endpoints_by_id)
        if reason is not None:
            report.dropped_invariants.append((inv, reason))
            continue

        if inv.id in seen_inv_ids:
            report.dropped_invariants.append((inv, f"Duplicate invariant id: {inv.id}"))
            continue

        seen_inv_ids.add(inv.id)
        # Always require explicit human approval in invariants.yaml
        report.valid_invariants.append(inv.model_copy(update={"approved": False}))

    return report