from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from crucible.core.graph_schema import (
    AuthSchemeType,
    CandidateInvariant,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    InvariantScope,
    ParameterLocation,
    SourceProvenance,
)
from crucible.core.llm_client import CrucibleLLMClient
from crucible.discovery.grounding import GroundingReport, validate_and_ground

AUTH_MINT_KEYWORDS: tuple[str, ...] = (
    "/login",
    "/signin",
    "/sign-in",
    "/token",
    "/auth",
    "/sessions",
)

SYSTEM_PROMPT = """You are an API systems analyst for Crucible, a hybrid traffic & chaos testing engine.
Given a verified catalog of HTTP endpoints, data models, and short handler snippets, infer:
1. Stateful DataFlowEdges between endpoints (auth prerequisites, producer->consumer ID flows, state preconditions).
2. Candidate domain invariants (CandidateInvariants) that must hold under concurrent traffic and adversarial inputs.

STRICT GROUNDING RULES:
- Use ONLY exact endpoint IDs present in the provided catalog (e.g., "POST:/users/{user_id}/ratings").
- Never invent endpoints, path parameters, or response/request fields that do not exist in the catalog.
- For target_field, use "<location>.<field>" where location is one of: path, query, header, cookie, body.
- For source_jsonpath, use JSONPath starting with "$." (e.g., "$.session_id") matching the producer's 2xx response schema when present.
- Invariant expressions must be clean, side-effect-free boolean checks referencing `body`, `status`, or `prev_body` (e.g., "0.0 <= body.alpha_u <= 1.0").
- Prefer 3-8 high-signal edges and 2-6 high-signal invariants over noisy speculation.
"""


class SynthesizedEdgeDraft(BaseModel):
    source_endpoint_id: str
    target_endpoint_id: str
    edge_type: EdgeType
    source_jsonpath: str | None = None
    target_field: str | None = None
    rationale: str = ""
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)


class SynthesizedInvariantDraft(BaseModel):
    id: str
    name: str
    description: str
    scope: InvariantScope
    target_endpoint_ids: list[str]
    verification_endpoint_id: str | None = None
    expression: str
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class LLMSynthesisPayload(BaseModel):
    edges: list[SynthesizedEdgeDraft] = Field(default_factory=list)
    candidate_invariants: list[SynthesizedInvariantDraft] = Field(default_factory=list)


def _singularize(segment: str) -> str:
    cleaned = segment.lower().strip()
    if cleaned.endswith("ies") and len(cleaned) > 3:
        return cleaned[:-3] + "y"
    if cleaned.endswith("s") and not cleaned.endswith("ss") and len(cleaned) > 2:
        return cleaned[:-1]
    return cleaned


def _find_matching_response_key(
    endpoint: EndpointNode,
    candidate_names: tuple[str, ...],
) -> str | None:
    for status_code, schema in endpoint.response_schemas.items():
        if not (200 <= status_code < 300) or not isinstance(schema, dict):
            continue
        props = schema.get("properties")
        if not isinstance(props, dict):
            continue
        for cand in candidate_names:
            if cand in props:
                return cand
    return None


def infer_deterministic_edges(endpoints: list[EndpointNode]) -> list[DataFlowEdge]:
    """Infer high-confidence auth and resource-creation edges without calling an LLM."""
    edges: list[DataFlowEdge] = []

    # 1. Auth prerequisites: public POST login/token endpoints -> protected endpoints
    mint_endpoints = [
        ep
        for ep in endpoints
        if ep.method == HTTPMethod.POST
        and ep.auth.scheme == AuthSchemeType.NONE
        and any(kw in ep.path.lower() for kw in AUTH_MINT_KEYWORDS)
    ]
    if mint_endpoints:
        primary_mint = mint_endpoints[0]
        token_key = _find_matching_response_key(
            primary_mint, ("access_token", "token", "jwt", "session_id")
        )
        for target in endpoints:
            if target.id == primary_mint.id or target.auth.scheme == AuthSchemeType.NONE:
                continue
            header_name = target.auth.header_or_cookie_name or "Authorization"
            target_loc = (
                "cookie"
                if target.auth.scheme == AuthSchemeType.COOKIE_SESSION
                else "header"
            )
            edges.append(
                DataFlowEdge(
                    source_endpoint_id=primary_mint.id,
                    target_endpoint_id=target.id,
                    edge_type=EdgeType.AUTH_PREREQUISITE,
                    source_jsonpath=f"$.{token_key}" if token_key else None,
                    target_field=f"{target_loc}.{header_name}",
                    rationale=f"Authenticate via {primary_mint.id} before calling protected endpoint {target.id}.",
                    provenance=SourceProvenance(
                        layer=primary_mint.provenance.layer,
                        file_path=primary_mint.provenance.file_path,
                        confidence=0.85,
                    ),
                )
            )

    # 2. Collection POST producers -> downstream path-parameter consumers
    for producer in endpoints:
        if producer.method != HTTPMethod.POST:
            continue
        segments = [seg for seg in producer.path.strip("/").split("/") if seg]
        if not segments or segments[-1].startswith("{"):
            continue
        stem = _singularize(segments[-1])
        prefix = producer.path.rstrip("/") + "/"

        for consumer in endpoints:
            if consumer.id == producer.id or not consumer.path.startswith(prefix):
                continue
            path_params = [
                p.name for p in consumer.parameters if p.location == ParameterLocation.PATH
            ]
            matched_param = next(
                (
                    p
                    for p in path_params
                    if p.lower() in {f"{stem}_id", f"{stem}id", "id"}
                ),
                None,
            )
            if matched_param is None:
                continue

            resp_key = _find_matching_response_key(
                producer, (matched_param, f"{stem}_id", "id")
            )
            edges.append(
                DataFlowEdge(
                    source_endpoint_id=producer.id,
                    target_endpoint_id=consumer.id,
                    edge_type=(
                        EdgeType.PRODUCES_VALUE
                        if resp_key is not None
                        else EdgeType.STATE_PRECONDITION
                    ),
                    source_jsonpath=f"$.{resp_key}" if resp_key else None,
                    target_field=f"path.{matched_param}",
                    rationale=f"{producer.id} creates a {stem} resource consumed by {consumer.id}.",
                    provenance=SourceProvenance(
                        layer=producer.provenance.layer,
                        file_path=producer.provenance.file_path,
                        confidence=0.85,
                    ),
                )
            )

    return edges


def _read_handler_snippet(
    repo_root: Path | None,
    ep: EndpointNode,
    *,
    max_lines: int = 25,
) -> str | None:
    if (
        repo_root is None
        or not ep.provenance.file_path
        or ep.provenance.line_start is None
        or ep.provenance.line_end is None
    ):
        return None
    full_path = repo_root / ep.provenance.file_path
    if not full_path.is_file():
        return None
    lines = full_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    start_idx = max(ep.provenance.line_start - 1, 0)
    end_idx = min(ep.provenance.line_end, start_idx + max_lines)
    snippet = "\n".join(lines[start_idx:end_idx]).strip()
    return snippet or None


def build_synthesis_prompt(
    endpoints: list[EndpointNode],
    models: dict[str, dict[str, Any]],
    *,
    repo_root: Path | None = None,
    max_chars: int = 14_000,
) -> str:
    """Build a compact, token-bounded prompt containing only verified API metadata & snippets."""
    catalog: list[dict[str, Any]] = []
    for ep in endpoints:
        entry: dict[str, Any] = {
            "id": ep.id,
            "method": ep.method.value,
            "path": ep.path,
            "summary": ep.summary,
            "auth": ep.auth.scheme.value,
            "parameters": [
                {"name": p.name, "in": p.location.value, "required": p.required}
                for p in ep.parameters
            ],
            "chaos": {
                "is_write": ep.chaos.is_write,
                "idempotency": ep.chaos.idempotency,
                "concurrency_sensitive": ep.chaos.concurrency_sensitive,
            },
        }
        if ep.request_body_schema:
            entry["request_body_properties"] = list(
                (ep.request_body_schema.get("properties") or {}).keys()
            )
        if ep.response_schemas:
            entry["response_properties"] = {
                str(code): list((schema.get("properties") or {}).keys())
                for code, schema in ep.response_schemas.items()
                if isinstance(schema, dict)
            }
        snippet = _read_handler_snippet(repo_root, ep)
        if snippet:
            entry["handler_snippet"] = snippet
        catalog.append(entry)

    payload = {
        "endpoints": catalog,
        "models": {
            name: list((schema.get("properties") or {}).keys())
            for name, schema in models.items()
            if isinstance(schema, dict)
        },
    }
    serialized = json.dumps(payload, indent=2)
    if len(serialized) > max_chars:
        # Drop handler snippets first if we exceed the prompt budget
        for item in catalog:
            item.pop("handler_snippet", None)
        serialized = json.dumps(payload, indent=2)[:max_chars]

    return (
        "Analyze this verified API catalog and return grounded DataFlowEdges "
        "and CandidateInvariants:\n\n"
        f"{serialized}"
    )


async def synthesize_graph_semantics(
    endpoints: list[EndpointNode],
    models: dict[str, dict[str, Any]],
    *,
    llm_client: CrucibleLLMClient | None = None,
    repo_root: Path | None = None,
    use_llm: bool = True,
) -> GroundingReport:
    """Run deterministic edge heuristics + optional grounded LLM synthesis."""
    proposed_edges: list[DataFlowEdge] = infer_deterministic_edges(endpoints)
    proposed_invariants: list[CandidateInvariant] = []

    if use_llm and llm_client is not None and endpoints:
        user_prompt = build_synthesis_prompt(endpoints, models, repo_root=repo_root)
        llm_result = await llm_client.complete_structured(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=LLMSynthesisPayload,
            temperature=0.0,
        )

        for draft in llm_result.edges:
            proposed_edges.append(
                DataFlowEdge(
                    source_endpoint_id=draft.source_endpoint_id,
                    target_endpoint_id=draft.target_endpoint_id,
                    edge_type=draft.edge_type,
                    source_jsonpath=draft.source_jsonpath,
                    target_field=draft.target_field,
                    rationale=draft.rationale,
                    provenance=SourceProvenance(
                        layer=DiscoveryLayer.LLM_INFERRED,
                        confidence=draft.confidence,
                    ),
                )
            )

        for inv_draft in llm_result.candidate_invariants:
            proposed_invariants.append(
                CandidateInvariant(
                    id=inv_draft.id,
                    name=inv_draft.name,
                    description=inv_draft.description,
                    scope=inv_draft.scope,
                    target_endpoint_ids=inv_draft.target_endpoint_ids,
                    verification_endpoint_id=inv_draft.verification_endpoint_id,
                    expression=inv_draft.expression,
                    approved=False,
                    provenance=SourceProvenance(
                        layer=DiscoveryLayer.LLM_INFERRED,
                        confidence=inv_draft.confidence,
                    ),
                )
            )

    return validate_and_ground(endpoints, proposed_edges, proposed_invariants)