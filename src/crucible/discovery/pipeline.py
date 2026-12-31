from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from crucible.ast_core.indexer import index_repository
from crucible.ast_core.parser import ASTParser
from crucible.config import CrucibleSettings, get_settings
from crucible.core.graph_schema import (
    CandidateInvariant,
    CanonicalAPIGraph,
    EndpointNode,
    RepoMetadata,
)
from crucible.core.llm_client import CrucibleLLMClient
from crucible.discovery.ast_extractor import extract_api_from_ast
from crucible.discovery.grounding import GroundingReport
from crucible.discovery.llm_synthesizer import synthesize_graph_semantics
from crucible.discovery.openapi_loader import (
    OpenAPIDiscoveryResult,
    fetch_live_openapi,
    load_openapi_file,
)


@dataclass(slots=True)
class DiscoveryRunResult:
    """Full summary of a Stage 1 discovery run."""

    graph: CanonicalAPIGraph
    graph_path: Path
    invariants_path: Path
    openapi_source: str | None = None
    openapi_endpoint_count: int = 0
    ast_endpoint_count: int = 0
    grounding_report: GroundingReport = field(default_factory=GroundingReport)
    llm_used: bool = False
    notes: list[str] = field(default_factory=list)


_PARAM_TEMPLATE_RE = re.compile(r"\{[^}]+\}")


def _normalize_path_template(path: str) -> str:
    return _PARAM_TEMPLATE_RE.sub("{}", path.rstrip("/") or "/")


def _enrich_openapi_node(existing: EndpointNode, ast_ep: EndpointNode) -> EndpointNode:
    """Attach AST file/line coordinates onto an OpenAPI EndpointNode without clobbering existing coords."""
    should_attach = existing.provenance.file_path is None
    if (
        not should_attach
        and existing.provenance.symbol_name
        and ast_ep.provenance.symbol_name
        and ast_ep.provenance.symbol_name in existing.provenance.symbol_name
    ):
        should_attach = True

    if not should_attach:
        return existing

    enriched_prov = existing.provenance.model_copy(
        update={
            "file_path": ast_ep.provenance.file_path or existing.provenance.file_path,
            "line_start": ast_ep.provenance.line_start or existing.provenance.line_start,
            "line_end": ast_ep.provenance.line_end or existing.provenance.line_end,
            "symbol_name": existing.provenance.symbol_name or ast_ep.provenance.symbol_name,
        }
    )
    return existing.model_copy(update={"provenance": enriched_prov})


def _merge_endpoints(
    openapi_endpoints: list[EndpointNode],
    ast_endpoints: list[EndpointNode],
) -> list[EndpointNode]:
    """Merge Layer 1 (OpenAPI) and Layer 2 (AST), suffix-matching mounted router prefixes."""
    merged: dict[str, EndpointNode] = {ep.id: ep for ep in openapi_endpoints}
    openapi_ids = set(merged.keys())

    # Pass 1: exact METHOD:/path matches
    unmatched_ast: list[EndpointNode] = []
    for ast_ep in ast_endpoints:
        existing = merged.get(ast_ep.id)
        if existing is not None:
            merged[ast_ep.id] = _enrich_openapi_node(existing, ast_ep)
        else:
            unmatched_ast.append(ast_ep)

    # Pass 2: segment-boundary suffix match (e.g., PUT:/ratings -> PUT:/api/v1/ratings)
    for ast_ep in unmatched_ast:
        ast_norm = _normalize_path_template(ast_ep.path)
        suffix = "/" + ast_norm.lstrip("/")
        candidates: list[EndpointNode] = []

        if ast_norm != "/":
            for oid in openapi_ids:
                oep = merged[oid]
                if oep.method != ast_ep.method:
                    continue
                o_norm = _normalize_path_template(oep.path)
                if o_norm == ast_norm or o_norm.endswith(suffix):
                    candidates.append(oep)

        if candidates:
            # Prefer OpenAPI node matching handler symbol_name, then unenriched node, then shortest path
            ast_sym = (ast_ep.provenance.symbol_name or "").lower()
            candidates.sort(
                key=lambda ep: (
                    not (ast_sym and ep.provenance.symbol_name and ast_sym in ep.provenance.symbol_name.lower()),
                    ep.provenance.file_path is not None,
                    len(ep.path),
                )
            )
            best = candidates[0]
            merged[best.id] = _enrich_openapi_node(best, ast_ep)
        else:
            merged[ast_ep.id] = ast_ep

    return sorted(merged.values(), key=lambda ep: (ep.path, ep.method.value))


def _load_existing_approvals(invariants_path: Path) -> set[str]:
    """Read previously human-approved invariant IDs so re-runs never wipe approvals."""
    if not invariants_path.is_file():
        return set()
    try:
        data = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return set()
    if not isinstance(data, dict):
        return set()
    approved_ids: set[str] = set()
    for item in data.get("invariants") or []:
        if isinstance(item, dict) and item.get("approved") is True and item.get("id"):
            approved_ids.add(str(item["id"]))
    return approved_ids


def _apply_existing_approvals(
    invariants: list[CandidateInvariant],
    approved_ids: set[str],
) -> list[CandidateInvariant]:
    if not approved_ids:
        return invariants
    return [
        inv.model_copy(update={"approved": True}) if inv.id in approved_ids else inv
        for inv in invariants
    ]


def _load_discovery_auth_headers(workspace: Path) -> dict[str, str]:
    """Read static auth headers from `.crucible/roles.yaml` if configured."""
    roles_file = workspace / "roles.yaml"
    if not roles_file.is_file():
        return {}
    try:
        data = yaml.safe_load(roles_file.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    roles = data.get("roles")
    entries = roles.values() if isinstance(roles, dict) else (roles if isinstance(roles, list) else [])
    for role in entries:
        if not isinstance(role, dict):
            continue
        tok = str(role.get("static_token") or "").strip()
        if not tok:
            continue
        hdr = str(role.get("static_header") or "Authorization").strip() or "Authorization"
        if hdr.lower() == "authorization" and not tok.lower().startswith(("bearer ", "basic ", "token ")):
            tok = f"Bearer {tok}"
        return {hdr: tok}
    return {}


def _find_workspace_openapi_files(workspace: Path) -> list[Path]:
    """Locate manually exported or cached OpenAPI specs inside `.crucible/`."""
    found: list[Path] = []
    for name in ("openapi.json", "openapi.yaml", "openapi.yml", "swagger.json", "swagger.yaml", "swagger.yml"):
        cand = workspace / name
        if cand.is_file():
            found.append(cand)
    return found


async def run_discovery_pipeline(
    repo_path: Path,
    *,
    target_base_url: str = "http://localhost:8000",
    use_llm: bool = True,
    probe_live: bool = True,
    settings: CrucibleSettings | None = None,
    llm_client: CrucibleLLMClient | None = None,
    http_client: httpx.AsyncClient | None = None,
    auth_headers: dict[str, str] | None = None,
) -> DiscoveryRunResult:
    """Execute the 3-layer Stage 1 discovery waterfall and write `.crucible/` artifacts."""
    cfg = settings or get_settings()
    resolved_repo = repo_path.resolve()
    workspace = cfg.ensure_workspace(resolved_repo)
    notes: list[str] = []

    # Index repository once and reuse across Layer 1 (local spec lookup) and Layer 2 (AST)
    parser = ASTParser()
    repo_index = index_repository(resolved_repo, parser=parser)

    # Layer 1 ? OpenAPI/Swagger fast path (authenticated live server first, then `.crucible/` & repo specs)
    openapi_result: OpenAPIDiscoveryResult | None = None
    eff_auth_headers = dict(auth_headers) if auth_headers else _load_discovery_auth_headers(workspace)
    live_statuses: list[str] = []
    if probe_live and target_base_url:
        openapi_result = await fetch_live_openapi(
            target_base_url,
            timeout_seconds=min(cfg.http_timeout_seconds, 5.0),
            client=http_client,
            headers=eff_auth_headers or None,
            status_log=live_statuses,
        )
        if openapi_result is None and live_statuses:
            auth_gated = [s for s in live_statuses if "HTTP 401" in s or "HTTP 403" in s]
            if auth_gated:
                notes.append(
                    "Live OpenAPI spec is auth-gated ("
                    + ", ".join(auth_gated[:4])
                    + "). Save a Static Token in roles.yaml or place openapi.json in .crucible/."
                )

    if openapi_result is None:
        local_specs: list[Path] = _find_workspace_openapi_files(workspace) + [
            p for p in repo_index.openapi_files if p not in _find_workspace_openapi_files(workspace)
        ]
        for spec_file in local_specs:
            try:
                openapi_result = load_openapi_file(spec_file, repo_root=resolved_repo)
                break
            except Exception as exc:
                notes.append(f"Skipped local spec {spec_file.name}: {exc}")

    # Layer 2 — Static Tree-sitter AST extraction
    ast_result = extract_api_from_ast(
        resolved_repo,
        repo_index=repo_index,
        parser=parser,
    )

    openapi_endpoints = openapi_result.endpoints if openapi_result else []
    merged_endpoints = _merge_endpoints(openapi_endpoints, ast_result.endpoints)

    merged_models: dict[str, dict[str, Any]] = dict(ast_result.models)
    if openapi_result:
        merged_models.update(openapi_result.models)

    # Layer 3 — Grounded LLM synthesis (with graceful deterministic fallback)
    active_llm_client: CrucibleLLMClient | None = None
    llm_enabled = False
    if use_llm:
        if llm_client is not None:
            active_llm_client = llm_client
            llm_enabled = True
        elif cfg.llm_api_key.strip():
            active_llm_client = CrucibleLLMClient(cfg)
            llm_enabled = True
        else:
            notes.append(
                "CRUCIBLE_LLM_API_KEY not set — ran deterministic edge inference only."
            )

    grounding_report = await synthesize_graph_semantics(
        merged_endpoints,
        merged_models,
        llm_client=active_llm_client,
        repo_root=resolved_repo,
        use_llm=llm_enabled,
    )

    invariants_path = workspace / "invariants.yaml"
    existing_approvals = _load_existing_approvals(invariants_path)
    final_invariants = _apply_existing_approvals(
        grounding_report.valid_invariants,
        existing_approvals,
    )

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name=resolved_repo.name,
            repo_path=str(resolved_repo),
            target_base_url=target_base_url,
            detected_languages=ast_result.detected_languages,
            detected_frameworks=ast_result.detected_frameworks,
        ),
        models=merged_models,
        endpoints=merged_endpoints,
        edges=grounding_report.valid_edges,
        candidate_invariants=final_invariants,
    )

    graph_path = workspace / "api_graph.json"
    graph.save_json(graph_path)
    graph.export_invariants_yaml(invariants_path)

    return DiscoveryRunResult(
        graph=graph,
        graph_path=graph_path,
        invariants_path=invariants_path,
        openapi_source=openapi_result.source if openapi_result else None,
        openapi_endpoint_count=len(openapi_endpoints),
        ast_endpoint_count=len(ast_result.endpoints),
        grounding_report=grounding_report,
        llm_used=llm_enabled,
        notes=notes,
    )