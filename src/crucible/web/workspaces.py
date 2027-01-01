from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from crucible.discovery.openapi_loader import DEFAULT_OPENAPI_PATHS
from crucible.web.schemas import (
    FindingItem,
    ProbeResult,
    RunArtifactInfo,
    RunDetail,
    RunSummary,
    WorkflowSummary,
    WorkspaceInfo,
)

REGISTRY_PATH = Path.home() / ".crucible" / "ui_workspaces.json"
DEFAULT_SIBLING_TARGETS = [
    ("dromikos", "http://127.0.0.1:8000"),
    ("logeon", "http://127.0.0.1:8000"),
    ("sieve", "http://127.0.0.1:8000"),
]


def workspace_id_for_path(repo_path: Path) -> str:
    norm = str(repo_path.resolve()).lower()
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^a-z0-9]+", "-", repo_path.name.lower()).strip("-") or "repo"
    return f"{slug}-{digest}"


def is_localhost_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback
    except ValueError:
        return False


def _load_registry_entries() -> list[dict[str, str]]:
    if not REGISTRY_PATH.exists():
        return []
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [e for e in data if isinstance(e, dict) and e.get("repo_path")]
    except Exception:
        return []
    return []


def _save_registry_entries(entries: list[dict[str, str]]) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(entries, indent=2), encoding="utf-8", newline="\n")

def update_workspace_target_url(workspace_id: str, target_url: str) -> bool:
    entries = _load_registry_entries()
    updated = False
    for entry in entries:
        rp = Path(entry["repo_path"])
        if workspace_id_for_path(rp) == workspace_id:
            if entry.get("target_url") != target_url:
                entry["target_url"] = target_url
                updated = True
            break
    if updated:
        _save_registry_entries(entries)
    return updated



def _seed_sibling_workspaces() -> list[dict[str, str]]:
    entries = _load_registry_entries()
    if entries:
        return entries
    # Auto-discover sibling repos next to crucible (e.g. Desktop/sieve, logeon, dromikos)
    parent = Path.cwd().resolve().parent
    seen: set[str] = set()
    for name, default_url in DEFAULT_SIBLING_TARGETS:
        candidate = parent / name
        if candidate.is_dir() and ((candidate / ".crucible").is_dir() or (candidate / "pyproject.toml").is_file()):
            resolved = str(candidate.resolve())
            if resolved.lower() not in seen:
                seen.add(resolved.lower())
                entries.append({"repo_path": resolved, "target_url": default_url, "label": candidate.name})
    if entries:
        _save_registry_entries(entries)
    return entries


def _safe_load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        val = json.loads(path.read_text(encoding="utf-8"))
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _safe_load_yaml(path: Path) -> dict[str, Any] | list[Any] | None:
    if not path.is_file():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _extract_roles(repo_path: Path) -> tuple[bool, list[str], dict[str, int]]:
    roles_file = repo_path / ".crucible" / "roles.yaml"
    data = _safe_load_yaml(roles_file)
    if not isinstance(data, dict):
        return roles_file.is_file(), [], {}
    roles_node = data.get("roles")
    names: list[str] = []
    defaults: dict[str, int] = {}
    if isinstance(roles_node, dict):
        for rname, cfg in roles_node.items():
            names.append(str(rname))
            seeded = cfg.get("seeded_accounts") if isinstance(cfg, dict) else None
            if isinstance(seeded, list) and seeded:
                defaults[str(rname)] = len(seeded)
            else:
                defaults[str(rname)] = 20 if str(rname) in {"user", "customer"} else 5
    elif isinstance(roles_node, list):
        for item in roles_node:
            if isinstance(item, dict) and item.get("name"):
                rname = str(item["name"])
                names.append(rname)
                seeded = item.get("seeded_accounts")
                defaults[rname] = len(seeded) if isinstance(seeded, list) and seeded else 10
    return True, names, defaults


def _extract_workflows(repo_path: Path) -> tuple[bool, list[WorkflowSummary]]:
    wf_file = repo_path / ".crucible" / "workflows.yaml"
    data = _safe_load_yaml(wf_file)
    if data is None:
        return False, []
    raw_list: list[Any] = []
    if isinstance(data, dict):
        raw_list = data.get("workflows") if isinstance(data.get("workflows"), list) else []
    elif isinstance(data, list):
        raw_list = data
    summaries: list[WorkflowSummary] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        steps = item.get("steps") if isinstance(item.get("steps"), list) else []
        uses_wb = any(
            isinstance(st, dict) and (st.get("emits_event") or st.get("waits_for_event"))
            for st in steps
        )
        roles = [str(r) for r in (item.get("roles") or []) if r]
        if not roles:
            seen_r: list[str] = []
            for st in steps:
                if isinstance(st, dict) and st.get("role") and str(st["role"]) not in seen_r:
                    seen_r.append(str(st["role"]))
            roles = seen_r
        summaries.append(
            WorkflowSummary(
                id=str(item.get("id") or "workflow"),
                name=str(item.get("name") or item.get("id") or "Workflow"),
                roles=roles,
                step_count=len(steps),
                approved=bool(item.get("approved", True)),
                uses_world_bus=uses_wb,
            )
        )
    return True, summaries


def build_workspace_info(entry: dict[str, str]) -> WorkspaceInfo:
    repo_path = Path(entry["repo_path"])
    wid = workspace_id_for_path(repo_path)
    name = entry.get("label") or repo_path.name
    target_url = entry.get("target_url") or "http://127.0.0.1:8000"
    exists = repo_path.is_dir()

    graph_file = repo_path / ".crucible" / "api_graph.json"
    graph_data = _safe_load_json(graph_file) if exists else {}
    endpoints = graph_data.get("endpoints") if isinstance(graph_data.get("endpoints"), list) else []

    has_roles, role_names, role_defaults = _extract_roles(repo_path) if exists else (False, [], {})
    has_workflows, wf_list = _extract_workflows(repo_path) if exists else (False, [])

    runs_dir = repo_path / ".crucible" / "runs"
    run_count = 0
    last_run_id: str | None = None
    last_run_at: str | None = None
    if runs_dir.is_dir():
        run_dirs = sorted(
            [p for p in runs_dir.iterdir() if p.is_dir() and (p / "sim_manifest.json").is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        run_count = len(run_dirs)
        if run_dirs:
            last_run_id = run_dirs[0].name
            last_run_at = datetime.fromtimestamp(run_dirs[0].stat().st_mtime).isoformat(timespec="seconds")

    return WorkspaceInfo(
        id=wid,
        name=name,
        repo_path=str(repo_path.resolve()) if exists else str(repo_path),
        target_url=target_url,
        exists=exists,
        has_api_graph=graph_file.is_file(),
        has_roles=has_roles,
        has_workflows=has_workflows,
        endpoint_count=len(endpoints),
        roles=role_names,
        role_defaults=role_defaults,
        workflows=wf_list,
        run_count=run_count,
        last_run_id=last_run_id,
        last_run_at=last_run_at,
    )


def list_workspaces() -> list[WorkspaceInfo]:
    entries = _seed_sibling_workspaces()
    return [build_workspace_info(e) for e in entries]



def _maybe_auto_init_benchmark_target(repo_path: Path, slug_hint: str | None = None) -> None:
    """Best-effort auto-registration in Protocol v1.0 suite when opening/cloning a workspace."""
    suite_dir = Path("crucible-benchmark-suite")
    if not suite_dir.is_dir():
        return
    try:
        slug = (slug_hint or repo_path.name).strip().lower().replace(" ", "-")
        if (suite_dir / "targets" / slug / "target_manifest.json").is_file():
            return
        from crucible.benchmark import init_target_core
        init_target_core(repo_path, name=slug, group="group_b_complexity", suite_dir=suite_dir)
    except Exception:
        pass


def open_workspace(repo_path_str: str, target_url: str = "http://127.0.0.1:8000", label: str | None = None) -> WorkspaceInfo:
    cleaned = repo_path_str.strip().strip('"').strip("'")
    repo_path = Path(cleaned).expanduser()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {repo_path}")
    resolved = str(repo_path.resolve())
    target_norm = (target_url or "http://127.0.0.1:8000").strip().rstrip("/")
    entries = _load_registry_entries()
    updated = False
    for e in entries:
        if Path(e["repo_path"]).resolve() == Path(resolved):
            e["target_url"] = target_norm
            if label:
                e["label"] = label.strip()
            updated = True
            entry = e
            break
    if not updated:
        entry = {"repo_path": resolved, "target_url": target_norm, "label": (label or repo_path.name).strip()}
        entries.insert(0, entry)
    _save_registry_entries(entries)
    _maybe_auto_init_benchmark_target(repo_path, entry.get('label'))
    return build_workspace_info(entry)


def get_workspace(workspace_id: str) -> WorkspaceInfo | None:
    for ws in list_workspaces():
        if ws.id == workspace_id:
            return ws
    return None


def remove_workspace(workspace_id: str) -> bool:
    entries = _load_registry_entries()
    kept = [e for e in entries if workspace_id_for_path(Path(e["repo_path"])) != workspace_id]
    if len(kept) == len(entries):
        return False
    _save_registry_entries(kept)
    return True


async def probe_target(target_url: str) -> ProbeResult:
    base = target_url.strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ProbeResult(
            target_url=base,
            is_localhost=False,
            reachable=False,
            error="Target URL must start with http:// or https://",
        )

    is_local = is_localhost_url(base)
    result = ProbeResult(target_url=base, is_localhost=is_local, reachable=False)

    async with httpx.AsyncClient(timeout=httpx.Timeout(2.5), follow_redirects=True) as client:
        for path in ("/health", "/api/v1/health", "/api/v1/utils/health-check/", "/api/health", "/docs", "/"):
            t0 = time.perf_counter()
            try:
                resp = await client.get(f"{base}{path}")
                result.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                result.reachable = True
                result.status_code = resp.status_code
                result.health_path = path
                result.health_ok = 200 <= resp.status_code < 400
                if result.health_ok:
                    break
            except Exception as exc:
                result.error = f"{type(exc).__name__}: {exc}"

        if result.reachable:
            result.error = None
            for oa_path_cand in DEFAULT_OPENAPI_PATHS:
                try:
                    oa = await client.get(f"{base}{oa_path_cand}")
                    if oa.status_code == 200:
                        payload = oa.json()
                        paths = payload.get("paths") if isinstance(payload, dict) else None
                        if isinstance(paths, dict) and ("openapi" in payload or "swagger" in payload):
                            count = 0
                            for methods in paths.values():
                                if isinstance(methods, dict):
                                    count += sum(1 for m in methods if m.lower() in {"get", "post", "put", "patch", "delete"})
                            result.openapi_ok = True
                            result.openapi_endpoint_count = count
                            break
                except Exception:
                    continue

    # Probe local Ollama daemon silently
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(1.2)) as oclient:
            oresp = await oclient.get("http://127.0.0.1:11434/api/tags")
            if oresp.status_code == 200:
                data = oresp.json()
                models = data.get("models") if isinstance(data, dict) else None
                if isinstance(models, list):
                    result.ollama_ok = True
                    result.ollama_models = [str(m.get("name")) for m in models if isinstance(m, dict) and m.get("name")][:12]
    except Exception:
        pass

    return result


def _parse_report_md_findings(report_path: Path) -> tuple[str | None, list[FindingItem]]:
    if not report_path.is_file():
        return None, []
    try:
        text = report_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None, []

    stage4: str | None = None
    m_status = re.search(r"(?:Verification|Status)[:*\s]+`?(PASSED|FAILED)`?", text, re.IGNORECASE)
    if m_status:
        stage4 = m_status.group(1).upper()

    findings: list[FindingItem] = []
    # Match Markdown rows: | `univ_lat_001` | **MEDIUM** | `latency_spike` | `POST:/...` | `agent` | Title |
    pat = re.compile(
        r"^\|\s*`([^`]+)`\s*\|\s*\**([A-Za-z]+)\**\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*(.+?)\s*\|$",
        re.MULTILINE,
    )
    for m in pat.finditer(text):
        sev = m.group(2).strip().lower()
        if sev in {"critical", "high", "medium", "low", "info"}:
            findings.append(
                FindingItem(
                    id=m.group(1).strip(),
                    severity=sev,
                    category=m.group(3).strip(),
                    endpoint=m.group(4).strip(),
                    agent=m.group(5).strip(),
                    title=m.group(6).strip(),
                )
            )
    return stage4, findings


def _pick(dicts: list[dict[str, Any]], keys: list[str], default: Any = None) -> Any:
    for d in dicts:
        if isinstance(d, dict):
            for k in keys:
                if d.get(k) is not None:
                    return d[k]
    return default


def _build_run_summary_from_dir(ws: WorkspaceInfo, run_dir: Path) -> RunSummary:
    manifest = _safe_load_json(run_dir / "sim_manifest.json")
    met = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    wb = met.get("world_bus") if isinstance(met.get("world_bus"), dict) else {}
    cfg = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
    stage4, findings = _parse_report_md_findings(run_dir / "report.md")

    crit = sum(1 for f in findings if f.severity == "critical")
    high = sum(1 for f in findings if f.severity == "high")
    med = sum(1 for f in findings if f.severity == "medium")

    if stage4 is None and (run_dir / "report.md").is_file():
        stage4 = "FAILED" if (crit > 0 or high > 0) else "PASSED"

    status_counts = met.get("status_counts") if isinstance(met.get("status_counts"), dict) else {}
    s2 = s3 = s4 = s5 = 0
    for code_str, cnt in status_counts.items():
        try:
            code = int(code_str)
            n = int(cnt)
        except Exception:
            continue
        if 200 <= code < 300:
            s2 += n
        elif 300 <= code < 400:
            s3 += n
        elif 400 <= code < 500:
            s4 += n
        elif 500 <= code < 600:
            s5 += n

    started_at = _pick([manifest, met], ["started_at", "created_at"])
    finished_at = _pick([manifest, met], ["finished_at", "completed_at"])
    if not started_at:
        started_at = datetime.fromtimestamp(run_dir.stat().st_mtime).isoformat(timespec="seconds")

    pop_total = int(_pick([met, manifest], ["population_total", "actors_total"], 0) or 0)
    auth_cnt = int(_pick([met], ["population_authenticated", "authenticated", "actors_authenticated"], pop_total) or 0)
    ret_cnt = int(_pick([met], ["population_retired", "retired", "actors_retired"], auth_cnt) or 0)
    fail_cnt = int(_pick([met], ["population_failed", "failed_actors", "actors_failed"], 0) or 0)

    return RunSummary(
        run_id=str(_pick([manifest], ["run_id"], run_dir.name)),
        workspace_id=ws.id,
        workspace_name=ws.name,
        repo_path=ws.repo_path,
        target_url=_pick([manifest, cfg], ["target_url", "target"], ws.target_url),
        status="completed",
        started_at=str(started_at),
        finished_at=str(finished_at) if finished_at else None,
        elapsed_seconds=float(_pick([met], ["duration_seconds", "elapsed_seconds"], 0.0) or 0.0),
        population_total=pop_total,
        authenticated=auth_cnt,
        retired=ret_cnt,
        failed_actors=fail_cnt,
        total_requests=int(_pick([met], ["total_requests", "requests_total"], 0) or 0),
        achieved_rps=float(_pick([met], ["achieved_rps", "rps_achieved"], 0.0) or 0.0),
        p50_ms=float(_pick([met], ["p50_ms", "latency_p50_ms"], 0.0) or 0.0),
        p95_ms=float(_pick([met], ["p95_ms", "latency_p95_ms"], 0.0) or 0.0),
        workflows_started=int(_pick([met], ["workflows_started"], 0) or 0),
        workflows_completed=int(_pick([met], ["workflows_completed"], 0) or 0),
        workflows_failed=int(_pick([met], ["workflows_failed"], 0) or 0),
        action_failure_rate=float(_pick([met], ["action_failure_rate"], 0.0) or 0.0),
        world_bus_published=int(_pick([wb], ["published", "events_published"], 0) or 0),
        world_bus_processed=int(_pick([wb], ["processed", "events_processed", "acked"], 0) or 0),
        world_bus_dropped=int(_pick([wb], ["dropped", "events_dropped", "expired"], 0) or 0),
        status_2xx=s2,
        status_3xx=s3,
        status_4xx=s4,
        status_5xx=s5,
        network_errors=int(_pick([met], ["network_errors"], 0) or 0),
        stage4_status=stage4,
        findings_critical=crit,
        findings_high=high,
        findings_medium=med,
        has_grouped_pdf=(run_dir / f"{run_dir.name}_grouped_report.pdf").is_file(),
        has_full_pdf=(run_dir / f"{run_dir.name}_audit_dossier.pdf").is_file(),
        has_reproducers=(run_dir / "reproducers").is_dir(),
        has_report_md=(run_dir / "report.md").is_file(),
        source="disk",
    )


def list_disk_runs(workspace_id: str | None = None) -> list[RunSummary]:
    workspaces = [w for w in list_workspaces() if workspace_id is None or w.id == workspace_id]
    results: list[RunSummary] = []
    for ws in workspaces:
        runs_dir = Path(ws.repo_path) / ".crucible" / "runs"
        if not runs_dir.is_dir():
            continue
        for run_dir in runs_dir.iterdir():
            if run_dir.is_dir() and (run_dir / "sim_manifest.json").is_file():
                results.append(_build_run_summary_from_dir(ws, run_dir))
    results.sort(key=lambda r: r.started_at or "", reverse=True)
    return results


def _find_disk_run_dir(run_id: str) -> tuple[WorkspaceInfo, Path] | None:
    for ws in list_workspaces():
        candidate = Path(ws.repo_path) / ".crucible" / "runs" / run_id
        if candidate.is_dir() and ((candidate / "sim_manifest.json").is_file() or (candidate / "traces.jsonl").is_file()):
            return ws, candidate
    return None


def _summarize_traces_file(traces_path: Path, max_recent: int = 40) -> tuple[dict[str, int], list[dict[str, Any]], list[dict[str, Any]]]:
    if not traces_path.is_file():
        return {}, [], []
    status_buckets = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0, "err": 0}
    ep_lats: dict[str, list[float]] = {}
    ep_errs: dict[str, int] = {}
    recent: list[dict[str, Any]] = []

    try:
        with traces_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                ep = str(ev.get("endpoint_id") or ev.get("path") or "unknown")
                st = ev.get("status_code")
                lat = ev.get("latency_ms")
                if isinstance(st, int):
                    if 200 <= st < 300:
                        status_buckets["2xx"] += 1
                    elif 300 <= st < 400:
                        status_buckets["3xx"] += 1
                    elif 400 <= st < 500:
                        status_buckets["4xx"] += 1
                    elif st >= 500:
                        status_buckets["5xx"] += 1
                        ep_errs[ep] = ep_errs.get(ep, 0) + 1
                    if st >= 400:
                        ep_errs[ep] = ep_errs.get(ep, 0) + 1
                else:
                    status_buckets["err"] += 1
                    ep_errs[ep] = ep_errs.get(ep, 0) + 1
                if isinstance(lat, (int, float)):
                    ep_lats.setdefault(ep, []).append(float(lat))
                recent.append({
                    "ts": ev.get("timestamp"),
                    "agent_id": ev.get("agent_id"),
                    "method": ev.get("method"),
                    "endpoint_id": ep,
                    "status_code": st,
                    "latency_ms": round(float(lat), 1) if isinstance(lat, (int, float)) else None,
                })
                if len(recent) > max_recent:
                    recent.pop(0)
    except Exception:
        return status_buckets, [], []

    def _pct(vals: list[float], p: float) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
        return round(s[idx], 1)

    endpoints = [
        {
            "endpoint": ep,
            "hits": len(vals),
            "errors": ep_errs.get(ep, 0),
            "p50_ms": _pct(vals, 50),
            "p95_ms": _pct(vals, 95),
            "max_ms": round(max(vals), 1) if vals else 0.0,
        }
        for ep, vals in ep_lats.items()
    ]
    endpoints.sort(key=lambda x: x["p95_ms"], reverse=True)
    recent.reverse()
    return status_buckets, endpoints[:20], recent


def get_disk_run_detail(run_id: str) -> RunDetail | None:
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    ws, run_dir = found
    summary = _build_run_summary_from_dir(ws, run_dir)
    manifest = _safe_load_json(run_dir / "sim_manifest.json")
    met = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    cfg = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
    _, findings = _parse_report_md_findings(run_dir / "report.md")
    buckets, endpoints, recent = _summarize_traces_file(run_dir / "traces.jsonl")

    if summary.status_2xx + summary.status_3xx + summary.status_4xx + summary.status_5xx == 0 and buckets:
        summary.status_2xx = buckets.get("2xx", 0)
        summary.status_3xx = buckets.get("3xx", 0)
        summary.status_4xx = buckets.get("4xx", 0)
        summary.status_5xx = buckets.get("5xx", 0)
        if summary.network_errors == 0:
            summary.network_errors = buckets.get("err", 0)

    artifacts: list[RunArtifactInfo] = []
    for p in sorted(run_dir.iterdir()):
        if p.is_file():
            kind = "pdf" if p.suffix.lower() == ".pdf" else ("jsonl" if p.suffix.lower() == ".jsonl" else p.suffix.lstrip("."))
            artifacts.append(RunArtifactInfo(name=p.name, kind=kind, size_bytes=p.stat().st_size))
    repro_dir = run_dir / "reproducers"
    if repro_dir.is_dir():
        for p in sorted(repro_dir.iterdir()):
            if p.is_file():
                artifacts.append(RunArtifactInfo(name=f"reproducers/{p.name}", kind="reproducer", size_bytes=p.stat().st_size))

    roles_cfg = _pick([manifest, cfg], ["roles", "role_counts"], {})
    roles_dict = {str(k): int(v) for k, v in roles_cfg.items()} if isinstance(roles_cfg, dict) else {}

    return RunDetail(
        **summary.model_dump(),
        roles=roles_dict,
        concurrency=_pick([manifest, cfg], ["concurrency"]),
        rps_cap=_pick([manifest, cfg], ["rps", "rps_limit"]),
        seed=_pick([manifest, cfg], ["seed"]),
        llm_ratio=_pick([manifest, cfg], ["llm_ratio"]),
        process_rss_mb=_pick([met], ["process_rss_mb"]),
        findings=findings,
        artifacts=artifacts,
        endpoints=endpoints,
        recent_traces=recent,
    )


def search_run_traces(run_id: str, *, q: str | None = None, status: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
    found = _find_disk_run_dir(run_id)
    if not found:
        return []
    _, run_dir = found
    traces_path = run_dir / "traces.jsonl"
    if not traces_path.is_file():
        return []
    q_low = (q or "").strip().lower()
    rows: list[dict[str, Any]] = []
    try:
        with traces_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                st = ev.get("status_code")
                if status == "errors" and not (st is None or (isinstance(st, int) and st >= 400)):
                    continue
                if status in {"2xx", "3xx", "4xx", "5xx"} and isinstance(st, int):
                    prefix = int(status[0])
                    if st // 100 != prefix:
                        continue
                elif status in {"2xx", "3xx", "4xx", "5xx"}:
                    continue
                if q_low:
                    hay = f"{ev.get('agent_id', '')} {ev.get('endpoint_id', '')} {ev.get('path', '')} {st}".lower()
                    if q_low not in hay:
                        continue
                rows.append({
                    "ts": ev.get("timestamp"),
                    "agent_id": ev.get("agent_id"),
                    "method": ev.get("method"),
                    "endpoint_id": ev.get("endpoint_id") or ev.get("path"),
                    "status_code": st,
                    "latency_ms": round(float(ev["latency_ms"]), 1) if isinstance(ev.get("latency_ms"), (int, float)) else None,
                })
                if len(rows) > max(1, min(limit, 300)):
                    rows.pop(0)
    except Exception:
        return []
    rows.reverse()
    return rows
