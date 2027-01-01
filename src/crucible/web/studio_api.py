from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from crucible.cli import get_settings
from crucible.core.graph_schema import CanonicalAPIGraph
from crucible.discovery.pipeline import run_discovery_pipeline
from crucible.sim.population import PopulationFactory
from crucible.sim.roles import load_or_infer_role_catalog
from crucible.sim.scheduler import RateLimitedHTTPToolkit, run_simulation_pipeline
from crucible.sim.schemas import RoleCatalog, SimTargetGuardrail
from crucible.sim.workflows import load_or_synthesize_workflows
from crucible.web.workspaces import is_localhost_url, open_workspace

SANDBOX_ROOT = Path.home() / ".crucible" / "sandboxes"


def _slug_from_git_url(repo_url: str) -> str:
    parsed = urlparse(repo_url.strip())
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    raw = "-".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "repo")
    raw = re.sub(r"\.git$", "", raw, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-").lower()
    return slug or "repo"


def clone_github_repo_sync(
    repo_url: str,
    *,
    target_url: str = "http://127.0.0.1:8000",
    branch: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    url = repo_url.strip()
    if not re.match(r"^https://[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$", url):
        raise ValueError("Provide a valid HTTPS Git repository URL (e.g. https://github.com/owner/repo).")

    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    slug = _slug_from_git_url(url)
    dest = SANDBOX_ROOT / slug

    if dest.is_dir() and (dest / ".git").exists():
        cmd = ["git", "-C", str(dest), "pull", "--ff-only"]
        action = "pulled"
    else:
        cmd = ["git", "clone", "--depth", "1"]
        if branch and branch.strip():
            cmd.extend(["--branch", branch.strip()])
        cmd.extend([url, str(dest)])
        action = "cloned"

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "git command failed").strip()
        raise RuntimeError(f"Git {action} failed: {err_msg[:500]}")

    ws = open_workspace(str(dest), target_url=target_url, label=(label or slug))
    return {
        "action": action,
        "sandbox_path": str(dest),
        "workspace": ws.model_dump(),
    }


def _load_graph(repo_path: Path) -> CanonicalAPIGraph:
    graph_path = repo_path / ".crucible" / "api_graph.json"
    if not graph_path.is_file():
        raise FileNotFoundError("No .crucible/api_graph.json found yet. Run Discovery first.")
    return CanonicalAPIGraph.model_validate_json(graph_path.read_text(encoding="utf-8"))



def _normalize_edge(ed: Any) -> dict[str, Any]:
    if not isinstance(ed, dict):
        return {"source_label": str(ed), "target_label": "", "field_label": "data"}

    def _first(keys: tuple[str, ...]) -> str:
        for k in keys:
            v = ed.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""

    src = _first((
        "source_endpoint_id", "from_endpoint_id", "producer_endpoint_id",
        "source_endpoint", "from_endpoint", "producer_endpoint",
        "source_id", "from_id", "source", "from", "producer",
    ))
    dst = _first((
        "target_endpoint_id", "to_endpoint_id", "consumer_endpoint_id",
        "target_endpoint", "to_endpoint", "consumer_endpoint",
        "target_id", "to_id", "target", "to", "consumer",
    ))

    # Fallback: pick endpoint-shaped strings like "POST:/orders" if custom keys were used
    if not src or not dst:
        ep_vals = [
            str(v).strip()
            for v in ed.values()
            if isinstance(v, str) and ":/" in v
        ]
        if not src and len(ep_vals) >= 1:
            src = ep_vals[0]
        if not dst and len(ep_vals) >= 2:
            dst = ep_vals[1]

    src_field = _first((
        "source_field", "from_field", "producer_field", "response_field",
        "extracted_field", "output_field", "field_name", "field",
    ))
    dst_field = _first((
        "target_field", "to_field", "consumer_field", "request_field",
        "target_param", "param_name", "input_field", "parameter", "key",
    ))

    if src_field and dst_field and src_field != dst_field:
        field_label = f"{src_field} -> {dst_field}"
    else:
        field_label = src_field or dst_field or _first(("edge_type", "relation", "kind", "label")) or "dependency"

    edge_type = _first(("edge_type", "relation", "kind", "layer", "source_layer"))
    reason = _first(("reason", "description", "evidence"))
    conf = ed.get("confidence")

    return {
        **ed,
        "source_label": src or "(unknown source)",
        "target_label": dst or "(unknown target)",
        "field_label": field_label,
        "edge_type_label": edge_type,
        "reason_label": reason,
        "confidence_val": float(conf) if isinstance(conf, (int, float)) else None,
    }


def get_api_graph_payload(repo_path: Path) -> dict[str, Any]:
    graph_path = repo_path / ".crucible" / "api_graph.json"
    if not graph_path.is_file():
        return {"exists": False, "endpoints": [], "edges": [], "invariants": [], "repo": {}}
    raw = json.loads(graph_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {"exists": False, "endpoints": [], "edges": [], "invariants": [], "repo": {}}
    raw_edges = raw.get("edges") or []
    return {
        "exists": True,
        "repo": raw.get("repo") or {},
        "endpoints": raw.get("endpoints") or [],
        "edges": [_normalize_edge(e) for e in raw_edges],
        "invariants": raw.get("invariants") or [],
        "generated_at": raw.get("generated_at"),
    }


async def run_workspace_discovery(
    repo_path: Path,
    *,
    target_url: str,
    use_llm: bool = False,
    probe_live: bool = True,
    refresh_roles: bool = False,
    refresh_workflows: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    t0 = time.perf_counter()
    result = await run_discovery_pipeline(
        repo_path,
        target_base_url=target_url,
        use_llm=use_llm,
        probe_live=probe_live,
        settings=settings,
    )
    graph = result.graph
    roles_path = repo_path / ".crucible" / "roles.yaml"
    wf_path = repo_path / ".crucible" / "workflows.yaml"

    role_catalog = load_or_infer_role_catalog(graph, roles_path, force_refresh=refresh_roles)
    auto_refreshed_roles = False
    if graph.endpoints and not role_catalog.actions:
        role_catalog = load_or_infer_role_catalog(graph, roles_path, force_refresh=True)
        auto_refreshed_roles = True
    wf_catalog = load_or_synthesize_workflows(
        graph,
        role_catalog,
        wf_path,
        force_refresh=(refresh_workflows or auto_refreshed_roles),
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    return {
        "elapsed_ms": elapsed_ms,
        "endpoint_count": len(graph.endpoints),
        "edge_count": len(getattr(graph, "edges", []) or []),
        "invariant_count": len(getattr(graph, "invariants", []) or []),
        "role_count": len(role_catalog.roles),
        "workflow_count": len(getattr(wf_catalog, "workflows", []) or []),
        "openapi_source": getattr(result, "openapi_source", None),
        "notes": list(getattr(result, "notes", []) or []),
        "graph": get_api_graph_payload(repo_path),
    }


def _normalize_roles_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Ensure consistent dict shape for UI regardless of whether roles.yaml used dict or list."""
    roles_node = raw.get("roles")
    roles_list: list[dict[str, Any]] = []
    if isinstance(roles_node, dict):
        for rname, cfg in roles_node.items():
            item = dict(cfg) if isinstance(cfg, dict) else {}
            item.setdefault("name", str(rname))
            roles_list.append(item)
    elif isinstance(roles_node, list):
        for item in roles_node:
            if isinstance(item, dict):
                roles_list.append(dict(item))
    actions_node = raw.get("actions")
    actions_list: list[dict[str, Any]] = []
    if isinstance(actions_node, dict):
        for aid, cfg in actions_node.items():
            item = dict(cfg) if isinstance(cfg, dict) else {}
            item.setdefault("action_id", str(aid))
            actions_list.append(item)
    elif isinstance(actions_node, list):
        for item in actions_node:
            if isinstance(item, dict):
                actions_list.append(dict(item))
    return {
        "schema_version": raw.get("schema_version") or "1.0",
        "repo_name": raw.get("repo_name") or "",
        "generated_at": raw.get("generated_at"),
        "roles": roles_list,
        "actions": actions_list,
        "raw_format": "dict" if isinstance(roles_node, dict) else "list",
    }


def get_roles_payload(repo_path: Path) -> dict[str, Any]:
    roles_path = repo_path / ".crucible" / "roles.yaml"
    if not roles_path.is_file():
        graph_path = repo_path / ".crucible" / "api_graph.json"
        if graph_path.is_file():
            graph = _load_graph(repo_path)
            cat = load_or_infer_role_catalog(graph, roles_path, force_refresh=False)
            return {"exists": True, **_normalize_roles_payload(cat.model_dump(mode="json"))}
        from crucible.sim.roles import discover_seeded_credentials
        _auth_hints = discover_seeded_credentials(repo_path, graph)
        return {"exists": False, "roles": [], "actions": [], "schema_version": "1.0", "repo_name": repo_path.name}
    raw = yaml.safe_load(roles_path.read_text(encoding="utf-8")) or { "activation_gated_register": _auth_hints["activation_gated_register"], "activation_endpoints": _auth_hints["activation_endpoints"], "seeded_suggestions": _auth_hints["seeded_suggestions"], "seed_sources": _auth_hints["seed_sources"],}
    if not isinstance(raw, dict):
        raw = {}
    return {"exists": True, **_normalize_roles_payload(raw)}


def save_roles_payload(repo_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    roles_path = repo_path / ".crucible" / "roles.yaml"
    roles_path.parent.mkdir(parents=True, exist_ok=True)

    # Read existing to preserve schema_version / repo_name / actions if omitted
    existing: dict[str, Any] = {}
    if roles_path.is_file():
        loaded = yaml.safe_load(roles_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded

    merged = dict(existing)
    if "schema_version" in payload and payload["schema_version"]:
        merged["schema_version"] = payload["schema_version"]
    else:
        merged.setdefault("schema_version", "1.0")
    merged["repo_name"] = payload.get("repo_name") or existing.get("repo_name") or repo_path.name

    # Validate against RoleCatalog when possible, preserving dict/list shape expected by Pydantic
    roles_in = payload.get("roles")
    if isinstance(roles_in, list):
        # Convert to dict keyed by name if RoleCatalog expects dict, else keep list
        sample_field = RoleCatalog.model_fields["roles"].annotation
        wants_dict = "dict" in str(sample_field).lower()
        if wants_dict:
            merged["roles"] = {str(r["name"]): r for r in roles_in if isinstance(r, dict) and r.get("name")}
        else:
            merged["roles"] = roles_in
    elif isinstance(roles_in, dict):
        merged["roles"] = roles_in

    if "actions" in payload and payload["actions"] is not None:
        actions_in = payload["actions"]
        sample_act = RoleCatalog.model_fields["actions"].annotation
        wants_act_dict = "dict" in str(sample_act).lower()
        if isinstance(actions_in, list) and wants_act_dict:
            merged["actions"] = {str(a["action_id"]): a for a in actions_in if isinstance(a, dict) and a.get("action_id")}
        else:
            merged["actions"] = actions_in

    catalog = RoleCatalog.model_validate(merged)
    dumped = catalog.model_dump(mode="json")
    roles_path.write_text(
        yaml.safe_dump(dumped, sort_keys=False, allow_unicode=False),
        encoding="utf-8",
        newline="\n",
    )
    return {"exists": True, **_normalize_roles_payload(dumped)}



def _preflight_tcp_check(target_url: str, timeout: float = 1.0) -> None:
    """Fast TCP reachability check so offline targets fail in ~1s instead of 4.6s retry loops."""
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(target_url)
    host = parsed.hostname
    if not host:
        return
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return
    except OSError as exc:
        raise ValueError(f"Port unreachable at {host}:{port} ({target_url}) ? start the target service first.") from exc


async def test_role_auth(
    repo_path: Path,
    *,
    role_name: str,
    target_url: str,
    auth_mode: str = "dynamic",
    static_token: str | None = None,
    static_header: str = "Authorization",
    verify_profile: bool = True,
    allow_non_localhost: bool = False,
) -> dict[str, Any]:
    url = target_url.strip().rstrip("/")
    if not is_localhost_url(url) and not allow_non_localhost:
        raise ValueError("Non-localhost auth test blocked unless allow_non_localhost=true.")
    _preflight_tcp_check(url)

    graph = _load_graph(repo_path)
    roles_path = repo_path / ".crucible" / "roles.yaml"
    catalog = load_or_infer_role_catalog(graph, roles_path, force_refresh=False)

    # Locate role definition
    role_def = None
    if isinstance(catalog.roles, dict):
        role_def = catalog.roles.get(role_name)
    elif isinstance(catalog.roles, list):
        role_def = next((r for r in catalog.roles if getattr(r, "name", None) == role_name), None)
    if role_def is None:
        raise ValueError(f"Role '{role_name}' not found in roles.yaml.")

    t0 = time.perf_counter()
    steps: list[dict[str, Any]] = []

    # Static token or no-auth direct probe mode
    if auth_mode in {"static_token", "no_auth"}:
        eff_token = (static_token or getattr(role_def, "static_token", None) or "").strip()
        eff_header = (static_header or getattr(role_def, "static_header", None) or "Authorization").strip() or "Authorization"

        if auth_mode == "static_token" and not eff_token:
            steps.append({
                "step": "validate_token",
                "status_code": 0,
                "ok": False,
                "snippet": "Static Token mode requires a non-empty token. Enter Bearer <jwt> or API key and save roles.yaml.",
            })
            return {
                "role": role_name,
                "auth_mode": auth_mode,
                "target_url": url,
                "passed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "actor_id": f"{role_name}_probe",
                "has_token": False,
                "steps": steps,
            }

        profile_ep_id = getattr(role_def, "profile_endpoint_id", None)
        ep_node = next((e for e in graph.endpoints if e.id == profile_ep_id), None) if profile_ep_id else None
        if ep_node is None and auth_mode == "static_token":
            ep_node = next(
                (
                    e
                    for e in graph.endpoints
                    if str(e.method).upper().endswith("GET")
                    and e.path != "/"
                    and "{" not in e.path
                    and str(getattr(getattr(e, "auth", None), "scheme", "none")).lower() != "none"
                ),
                None,
            )
        if ep_node is None:
            ep_node = next(
                (
                    e
                    for e in graph.endpoints
                    if str(e.method).upper().endswith("GET") and e.path != "/" and "{" not in e.path
                ),
                None,
            ) or next((e for e in graph.endpoints if str(e.method).upper().endswith("GET")), None)

        if auth_mode == "static_token" and ep_node is None:
            steps.append({
                "step": "select_protected_endpoint",
                "status_code": 0,
                "ok": False,
                "snippet": "No API endpoints discovered yet; refusing to pass Static Token check against public /health. Run Discovery first.",
            })
            return {
                "role": role_name,
                "auth_mode": auth_mode,
                "target_url": url,
                "passed": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "actor_id": f"{role_name}_probe",
                "has_token": bool(eff_token),
                "steps": steps,
            }

        probe_path = ep_node.path if ep_node else "/health"
        headers: dict[str, str] = {}
        if auth_mode == "static_token" and eff_token:
            val = eff_token
            if eff_header.lower() == "authorization" and not val.lower().startswith(("bearer ", "basic ", "token ")):
                val = f"Bearer {val}"
            headers[eff_header] = val

        async with httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(10.0), follow_redirects=True) as client:
            resp = await client.get(probe_path, headers=headers)
            body_head = resp.text.lstrip()[:64].lower()
            is_html_shell = body_head.startswith(("<!doctype html", "<html"))
            ok = (200 <= resp.status_code < 400) and not (auth_mode == "static_token" and is_html_shell)
            snippet = (
                "Rejected HTML SPA fallback page as API auth proof ? set a JSON Profile Endpoint (e.g., /api/account)."
                if (auth_mode == "static_token" and is_html_shell)
                else resp.text[:400]
            )
            steps.append({
                "step": f"GET {probe_path}",
                "status_code": resp.status_code,
                "ok": ok,
                "snippet": snippet,
            })
        return {
            "role": role_name,
            "auth_mode": auth_mode,
            "target_url": url,
            "passed": all(s["ok"] for s in steps),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "actor_id": f"{role_name}_probe",
            "has_token": bool(eff_token) if auth_mode == "static_token" else False,
            "steps": steps,
        }

    # Dynamic or seeded Pool mode: use real PopulationFactory
    parsed = urlparse(url)
    allowed = ["localhost", "127.0.0.1", "::1"]
    if parsed.hostname and parsed.hostname not in allowed:
        allowed.append(parsed.hostname)
    guardrail = SimTargetGuardrail(
        allow_non_localhost=allow_non_localhost,
        allowed_hosts=allowed,
        max_total_accounts=5,
    )

    run_id = f"authtest_{datetime.now().strftime('%H%M%S')}"
    async with httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(15.0), follow_redirects=True) as client:
        toolkit = RateLimitedHTTPToolkit(run_id=run_id, base_url=url, client=client)
        factory = PopulationFactory(
            run_id=run_id,
            graph=graph,
            role_catalog=catalog,
            toolkit=toolkit,
            guardrail=guardrail,
            seed=777,
        )
        sessions = factory.generate_actors({role_name: 1})
        if not sessions:
            raise RuntimeError(f"PopulationFactory generated 0 actors for role '{role_name}'.")
        session = sessions[0]

        reg_ok = await factory.register_actor(session)
        steps.append({
            "step": "register_actor",
            "ok": bool(reg_ok),
            "detail": f"register_endpoint={getattr(role_def, 'register_endpoint_id', None)}" + (f" | {getattr(session.record, 'error', None) or getattr(session.record, 'failure_reason', None) or (getattr(session.record, 'session_state', None) or {}).get('last_error') or (getattr(session.record, 'session_state', None) or {}).get('last_error', '')}" if (getattr(session.record, 'error', None) or getattr(session.record, 'failure_reason', None) or (getattr(session.record, 'session_state', None) or {}).get('last_error')) else ""),
        })

        auth_ok = await factory.authenticate_actor(session, always_login=True, verify_profile=False)
        token_present = bool(session.memory.get_var("auth_token") or getattr(session, "token", None) or getattr(session, "access_token", None))
        steps.append({
            "step": "authenticate_actor",
            "ok": bool(auth_ok),
            "detail": f"login_endpoint={getattr(role_def, 'login_endpoint_id', None)} | status={getattr(session.record, 'status', None)}" + (f" | {getattr(session.record, 'error', None) or getattr(session.record, 'failure_reason', None) or (getattr(session.record, 'session_state', None) or {}).get('last_error') or (getattr(session.record, 'session_state', None) or {}).get('last_error', '')}" if (getattr(session.record, 'error', None) or getattr(session.record, 'failure_reason', None) or (getattr(session.record, 'session_state', None) or {}).get('last_error')) else ""),
        })

        profile_data = None
        if auth_ok and verify_profile and getattr(role_def, "profile_endpoint_id", None):
            profile_data = await factory.verify_actor_profile(session)
            steps.append({
                "step": "verify_actor_profile",
                "ok": profile_data is not None,
                "detail": json.dumps(profile_data)[:300] if profile_data else "Profile check returned None",
            })

        return {
            "role": role_name,
            "auth_mode": auth_mode,
            "target_url": url,
            "passed": bool(auth_ok),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "actor_id": session.record.actor_id,
            "has_token": token_present,
            "profile": profile_data,
            "steps": steps,
        }


def get_workflows_payload(repo_path: Path) -> dict[str, Any]:
    wf_path = repo_path / ".crucible" / "workflows.yaml"
    if not wf_path.is_file():
        graph_path = repo_path / ".crucible" / "api_graph.json"
        if graph_path.is_file():
            graph = _load_graph(repo_path)
            role_cat = load_or_infer_role_catalog(graph, repo_path / ".crucible" / "roles.yaml", force_refresh=False)
            wf_cat = load_or_synthesize_workflows(graph, role_cat, wf_path, force_refresh=False)
            dumped = wf_cat.model_dump(mode="json")
            return {"exists": True, **dumped}
        return {"exists": False, "schema_version": "1.0", "repo_name": repo_path.name, "workflows": []}

    raw = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return {"exists": True, "schema_version": "1.0", "repo_name": repo_path.name, "workflows": raw}
    if isinstance(raw, dict):
        return {
            "exists": True,
            "schema_version": raw.get("schema_version") or "1.0",
            "repo_name": raw.get("repo_name") or repo_path.name,
            "workflows": raw.get("workflows") if isinstance(raw.get("workflows"), list) else [],
        }
    return {"exists": False, "schema_version": "1.0", "repo_name": repo_path.name, "workflows": []}


def save_workflows_payload(repo_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    wf_path = repo_path / ".crucible" / "workflows.yaml"
    wf_path.parent.mkdir(parents=True, exist_ok=True)
    workflows = payload.get("workflows")
    if not isinstance(workflows, list):
        raise ValueError("Payload must include a 'workflows' list.")

    # Validate each workflow via WorkflowDefinition
    from crucible.sim.schemas import WorkflowDefinition

    validated = [WorkflowDefinition.model_validate(w).model_dump(mode="json") for w in workflows]
    doc = {
        "schema_version": payload.get("schema_version") or "1.0",
        "repo_name": payload.get("repo_name") or repo_path.name,
        "workflows": validated,
    }
    wf_path.write_text(
        yaml.safe_dump(doc, sort_keys=False, allow_unicode=False),
        encoding="utf-8",
        newline="\n",
    )
    return {"exists": True, **doc}


def resynthesize_workflows_sync(repo_path: Path) -> dict[str, Any]:
    graph = _load_graph(repo_path)
    roles_path = repo_path / ".crucible" / "roles.yaml"
    role_cat = load_or_infer_role_catalog(graph, roles_path, force_refresh=False)
    if graph.endpoints and not role_cat.actions:
        role_cat = load_or_infer_role_catalog(graph, roles_path, force_refresh=True)
    wf_path = repo_path / ".crucible" / "workflows.yaml"
    wf_cat = load_or_synthesize_workflows(graph, role_cat, wf_path, force_refresh=True)
    return {"exists": True, **wf_cat.model_dump(mode="json")}


async def run_workflow_dry_run(
    repo_path: Path,
    *,
    target_url: str,
    workflow_id: str | None = None,
    primary_count: int = 5,
    allow_non_localhost: bool = False,
) -> dict[str, Any]:
    url = target_url.strip().rstrip("/")
    if not is_localhost_url(url) and not allow_non_localhost:
        raise ValueError("Non-localhost dry-run blocked unless allow_non_localhost=true.")
    _preflight_tcp_check(url)

    roles_data = get_roles_payload(repo_path)
    wf_data = get_workflows_payload(repo_path)
    workflows = wf_data.get("workflows") or []

    chosen_roles: list[str] = []
    if workflow_id:
        match = next((w for w in workflows if w.get("id") == workflow_id), None)
        if match:
            chosen_roles = list(match.get("roles") or [])
    if not chosen_roles:
        chosen_roles = [str(r.get("name")) for r in (roles_data.get("roles") or []) if r.get("name")] or ["user"]

    role_counts: dict[str, int] = {}
    role_lookup = {str(r.get("name")): r for r in (roles_data.get("roles") or []) if isinstance(r, dict)}
    for idx, rname in enumerate(chosen_roles):
        rdef = role_lookup.get(rname) or {}
        seeded = rdef.get("seeded_accounts")
        if idx == 0:
            role_counts[rname] = max(1, min(primary_count, 10))
        elif isinstance(seeded, list) and seeded:
            # Keep all partitioned owner accounts (e.g. 9 kitchens) while capping large worker fleets to 3
            role_counts[rname] = len(seeded) if len(seeded) <= 15 else 3
        else:
            role_counts[rname] = 2

    parsed = urlparse(url)
    allowed = ["localhost", "127.0.0.1", "::1"]
    if parsed.hostname and parsed.hostname not in allowed:
        allowed.append(parsed.hostname)
    guardrail = SimTargetGuardrail(
        allow_non_localhost=allow_non_localhost,
        allowed_hosts=allowed,
        max_total_accounts=50,
    )

    run_id = f"dryrun_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    t0 = time.perf_counter()
    sim_result = await run_simulation_pipeline(
        repo_path,
        role_counts=role_counts,
        target_override=url,
        concurrency=min(10, sum(role_counts.values())),
        rps=30.0,
        rounds=1,
        seed=int(time.time() * 1000) % 1_000_000,
        llm_ratio=0.0,
        llm_budget=0,
        workflow_id=(workflow_id or None),
        guardrail=guardrail,
        run_id=run_id,
        cleanup_via_api=True,
        verify=False,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    # Aggregate step-level pass/fail & surface failing HTTP payloads from traces.jsonl
    step_stats: dict[str, dict[str, Any]] = {}
    for wf_res in getattr(sim_result, "workflow_results", []) or []:
        step_results = getattr(wf_res, "step_results", None) or getattr(wf_res, "steps", None) or []
        for sr in step_results:
            sid = str(getattr(sr, "step_id", None) or (sr.get("step_id") if isinstance(sr, dict) else "step"))
            st = step_stats.setdefault(sid, {"step_id": sid, "passed": 0, "failed": 0, "skipped": 0, "sample_error": None})
            skipped = bool(getattr(sr, "skipped", False) if not isinstance(sr, dict) else sr.get("skipped", False))
            ok = bool(getattr(sr, "success", True) if not isinstance(sr, dict) else sr.get("success", True))
            if skipped:
                st["skipped"] += 1
            elif ok:
                st["passed"] += 1
            else:
                st["failed"] += 1
                err = getattr(sr, "error", None) if not isinstance(sr, dict) else sr.get("error")
                if err and not st["sample_error"]:
                    st["sample_error"] = str(err)[:300]

    http_failures: list[dict[str, Any]] = []
    recovered_failures: list[dict[str, Any]] = []
    if sim_result.traces_path and Path(sim_result.traces_path).is_file():
        events: list[dict[str, Any]] = []
        with Path(sim_result.traces_path).open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except Exception:
                    continue
        healed_keys = {
            (ev.get("agent_id"), ev.get("endpoint_id") or ev.get("path"))
            for ev in events
            if isinstance(ev.get("status_code"), int)
            and 200 <= ev["status_code"] < 300
            and ev.get("healed_from_status") is not None
        }
        for ev in events:
            code = ev.get("status_code")
            if code is None or (isinstance(code, int) and code >= 400):
                ep = ev.get("endpoint_id") or ev.get("path")
                rec = {
                    "agent_id": ev.get("agent_id"),
                    "method": ev.get("method"),
                    "endpoint_id": ep,
                    "status_code": code,
                    "latency_ms": ev.get("latency_ms"),
                    "request_body": ev.get("request_body"),
                    "response_body": str(ev.get("response_body") or ev.get("error") or "")[:400],
                }
                if ev.get("healed_from_status") is not None or (ev.get("agent_id"), ep) in healed_keys:
                    if len(recovered_failures) < 25:
                        recovered_failures.append(rec)
                else:
                    http_failures.append(rec)
                    if len(http_failures) >= 25:
                        break

    met = sim_result.metrics.model_dump(mode="json") if hasattr(sim_result.metrics, "model_dump") else {}
    wf_failed = int(met.get("workflows_failed") or 0)
    return {
        "run_id": sim_result.run_id,
        "role_counts": role_counts,
        "elapsed_ms": elapsed_ms,
        "total_requests": int(met.get("total_requests") or 0),
        "workflows_started": int(met.get("workflows_started") or 0),
        "workflows_completed": int(met.get("workflows_completed") or 0),
        "workflows_failed": wf_failed,
        "step_stats": list(step_stats.values()),
        "http_failures": http_failures,
        "recovered_failures": recovered_failures,
        "passed": len(http_failures) == 0 and wf_failed == 0,
    }
