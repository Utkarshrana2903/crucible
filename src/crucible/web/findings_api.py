from __future__ import annotations

import csv
import heapq
import threading
import time
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from crucible.reporting.model import build_canonical_report_model
from crucible.web.reports_api import generate_reports_sync, parse_verification_report
from crucible.web.workspaces import _find_disk_run_dir, _safe_load_json

STAGE4_P95_BUDGET_MS = 1500.0

FINDINGS_CACHE_VERSION = 1
_PROGRESS_LOCK = threading.Lock()
_FINDINGS_PROGRESS: dict[str, dict[str, Any]] = {}


def _set_findings_progress(
    run_id: str,
    percent: int,
    stage: str,
    detail: str = "",
) -> None:
    with _PROGRESS_LOCK:
        prev = _FINDINGS_PROGRESS.get(run_id, {})
        started = float(prev.get("started_at") or time.monotonic())
        _FINDINGS_PROGRESS[run_id] = {
            "run_id": run_id,
            "percent": max(0, min(100, int(percent))),
            "stage": stage,
            "detail": detail,
            "started_at": started,
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "done": percent >= 100,
        }


def get_findings_progress(run_id: str) -> dict[str, Any]:
    with _PROGRESS_LOCK:
        cur = _FINDINGS_PROGRESS.get(run_id)
        if not cur:
            return {
                "run_id": run_id,
                "percent": 0,
                "stage": "Waiting to start...",
                "detail": "",
                "elapsed_seconds": 0.0,
                "done": False,
            }
        out = dict(cur)
        if not out.get("done"):
            out["elapsed_seconds"] = round(time.monotonic() - float(out["started_at"]), 1)
        out.pop("started_at", None)
        return out


def _findings_cache_fingerprint(run_dir: Path) -> dict[str, Any]:
    fp: dict[str, Any] = {"v": FINDINGS_CACHE_VERSION}
    for name in ("traces.jsonl", "sim_manifest.json", "report.md"):
        p = run_dir / name
        if p.is_file():
            st = p.stat()
            fp[name] = [st.st_size, int(st.st_mtime_ns)]
        else:
            fp[name] = None
    return fp


def _load_findings_cache(run_dir: Path) -> dict[str, Any] | None:
    cp = run_dir / "findings_cache.json"
    if not cp.is_file():
        return None
    try:
        raw = json.loads(cp.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("_fingerprint") == _findings_cache_fingerprint(run_dir):
            data = raw.get("data")
            if isinstance(data, dict):
                return data
    except Exception:
        return None
    return None


def _save_findings_cache(run_dir: Path, data: dict[str, Any]) -> None:
    cp = run_dir / "findings_cache.json"
    tmp = run_dir / "findings_cache.json.tmp"
    try:
        payload = {"_fingerprint": _findings_cache_fingerprint(run_dir), "data": data}
        tmp.write_text(json.dumps(payload, default=str), encoding="utf-8")
        tmp.replace(cp)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _pct_sorted(s: list[float], p: float) -> float:
    if not s:
        return 0.0
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _parse_iso(ts: Any) -> float | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _role_from_agent_id(agent_id: str) -> str:
    if "_" in agent_id:
        return agent_id.rsplit("_", 1)[0]
    return agent_id or "unknown"


def _load_traces(run_dir: Path, run_id: str | None = None) -> list[dict[str, Any]]:
    tp = run_dir / "traces.jsonl"
    if not tp.is_file():
        return []
    total_bytes = max(1, tp.stat().st_size)
    size_mb = total_bytes / (1024 * 1024)
    rows: list[dict[str, Any]] = []
    read_bytes = 0
    with tp.open("rb") as fh:
        for idx, raw_line in enumerate(fh, 1):
            read_bytes += len(raw_line)
            line = raw_line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                if isinstance(ev, dict):
                    rows.append(ev)
            except Exception:
                continue
            if run_id and idx % 2500 == 0:
                frac = min(1.0, read_bytes / total_bytes)
                _set_findings_progress(
                    run_id,
                    10 + int(frac * 35),
                    "Streaming traces.jsonl",
                    f"{len(rows):,} events parsed ({size_mb:.1f} MB file)",
                )
    return rows


def _extract_action_endpoint_map(repo_path: Path) -> dict[str, str]:
    roles_path = repo_path / ".crucible" / "roles.yaml"
    if not roles_path.is_file():
        return {}
    try:
        doc = yaml.safe_load(roles_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    actions = doc.get("actions")
    mapping: dict[str, str] = {}
    if isinstance(actions, dict):
        for aid, cfg in actions.items():
            if isinstance(cfg, dict) and cfg.get("endpoint_id"):
                mapping[str(aid)] = str(cfg["endpoint_id"])
    elif isinstance(actions, list):
        for item in actions:
            if isinstance(item, dict) and item.get("action_id") and item.get("endpoint_id"):
                mapping[str(item["action_id"])] = str(item["endpoint_id"])
    return mapping


def _load_workflows_defs(repo_path: Path) -> list[dict[str, Any]]:
    wf_path = repo_path / ".crucible" / "workflows.yaml"
    if not wf_path.is_file():
        return []
    try:
        raw = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(raw, dict) and isinstance(raw.get("workflows"), list):
        return [w for w in raw["workflows"] if isinstance(w, dict)]
    if isinstance(raw, list):
        return [w for w in raw if isinstance(w, dict)]
    return []


def _snippet(val: Any, limit: int = 220) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        try:
            s = json.dumps(val)
        except Exception:
            s = str(val)
    else:
        s = str(val)
    return s[:limit] + ("..." if len(s) > limit else "")


def build_test_findings_sync(run_id: str, *, force_refresh: bool = False) -> dict[str, Any] | None:
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    _, run_dir = found

    with _PROGRESS_LOCK:
        _FINDINGS_PROGRESS.pop(run_id, None)

    if not force_refresh:
        cached = _load_findings_cache(run_dir)
        if cached is not None:
            _set_findings_progress(run_id, 100, "Loaded from cache", "findings_cache.json")
            return cached

    _set_findings_progress(run_id, 5, "Loading manifest & metadata", run_id)
    data = _build_test_findings_uncached(run_id)
    if data is not None:
        _set_findings_progress(run_id, 96, "Caching findings to disk", "Writing findings_cache.json")
        _save_findings_cache(run_dir, data)
        _set_findings_progress(run_id, 100, "Complete", f"{data.get('scorecard', {}).get('total_requests', 0):,} requests analyzed")
    return data


def _build_test_findings_uncached(run_id: str) -> dict[str, Any] | None:
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    ws, run_dir = found
    repo_path = Path(ws.repo_path)

    manifest = _safe_load_json(run_dir / "sim_manifest.json")
    metrics = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    actors_list = manifest.get("actors") if isinstance(manifest.get("actors"), list) else []
    traces = _load_traces(run_dir, run_id=run_id)
    verif = parse_verification_report(run_id) or {"has_report": False, "stage4_status": None, "findings": []}

    _set_findings_progress(run_id, 48, "Building canonical domain model", f"{len(traces):,} traces loaded")
    canonical: dict[str, Any] = {}
    try:
        canonical = build_canonical_report_model(run_dir)
    except Exception:
        canonical = {}

    _set_findings_progress(run_id, 65, "Computing endpoint latency percentiles", f"{len(traces):,} traces")
    # --- 1. Endpoint Tail-Latency Anatomy & Outliers ---
    ep_groups: dict[str, list[dict[str, Any]]] = {}
    total_lat_sum = 0.0
    all_lats: list[float] = []
    status_2xx = status_3xx = status_4xx = status_5xx = net_errs = 0

    for ev in traces:
        ep = str(ev.get("endpoint_id") or ev.get("path") or "unknown")
        ep_groups.setdefault(ep, []).append(ev)
        lat = ev.get("latency_ms")
        if isinstance(lat, (int, float)):
            lv = float(lat)
            all_lats.append(lv)
            total_lat_sum += lv
        st = ev.get("status_code")
        if isinstance(st, int):
            if 200 <= st < 300:
                status_2xx += 1
            elif 300 <= st < 400:
                status_3xx += 1
            elif 400 <= st < 500:
                status_4xx += 1
            elif st >= 500:
                status_5xx += 1
        else:
            net_errs += 1

    endpoints_anatomy: list[dict[str, Any]] = []
    for ep, evs in ep_groups.items():
        lats = [float(e["latency_ms"]) for e in evs if isinstance(e.get("latency_ms"), (int, float))]
        s2 = sum(1 for e in evs if isinstance(e.get("status_code"), int) and 200 <= e["status_code"] < 300)
        s4 = sum(1 for e in evs if isinstance(e.get("status_code"), int) and 400 <= e["status_code"] < 500)
        s5 = sum(1 for e in evs if isinstance(e.get("status_code"), int) and e["status_code"] >= 500)
        ne = sum(1 for e in evs if not isinstance(e.get("status_code"), int))
        lats_sorted = sorted(lats)
        p50 = _pct_sorted(lats_sorted, 50)
        p90 = _pct_sorted(lats_sorted, 90)
        p95 = _pct_sorted(lats_sorted, 95)
        p99 = _pct_sorted(lats_sorted, 99)
        mx = round(lats_sorted[-1], 2) if lats_sorted else 0.0
        cum_ms = sum(lats_sorted)
        share_pct = round((cum_ms / total_lat_sum) * 100.0, 1) if total_lat_sum > 0 else 0.0
        jitter = round(p99 / p50, 2) if p50 > 0 else 0.0

        slowest = heapq.nlargest(
            5,
            (e for e in evs if isinstance(e.get("latency_ms"), (int, float))),
            key=lambda e: float(e["latency_ms"]),
        )
        slowest_rows = [
            {
                "timestamp": e.get("timestamp"),
                "agent_id": e.get("agent_id"),
                "status_code": e.get("status_code"),
                "latency_ms": round(float(e["latency_ms"]), 1),
                "thought": e.get("agent_thought"),
                "response_snippet": _snippet(e.get("response_body") or e.get("error"), 180),
            }
            for e in slowest
        ]
        endpoints_anatomy.append({
            "endpoint": ep,
            "hits": len(evs),
            "share_of_time_pct": share_pct,
            "p50_ms": p50,
            "p90_ms": p90,
            "p95_ms": p95,
            "p99_ms": p99,
            "max_ms": mx,
            "jitter_ratio": jitter,
            "s2xx": s2,
            "s4xx": s4,
            "s5xx": s5,
            "net_err": ne,
            "slowest_traces": slowest_rows,
        })

    endpoints_anatomy.sort(key=lambda x: x["p95_ms"], reverse=True)

    # --- 2. Executive Scorecard & Near-Miss Headroom ---
    overall_p50 = float(metrics.get("p50_ms") or _pct(all_lats, 50))
    overall_p95 = float(metrics.get("p95_ms") or _pct(all_lats, 95))
    overall_p99 = _pct(all_lats, 99)
    overall_max = round(max(all_lats), 2) if all_lats else 0.0
    achieved_rps = float(metrics.get("achieved_rps") or 0.0)
    rps_limit = float(metrics.get("rps_limit") or manifest.get("rps_limit") or 0.0)
    throughput_eff_pct = round((achieved_rps / rps_limit) * 100.0, 1) if rps_limit > 0 else None

    slowest_ep = endpoints_anatomy[0] if endpoints_anatomy else None
    heaviest_ep = max(endpoints_anatomy, key=lambda x: x["share_of_time_pct"]) if endpoints_anatomy else None
    highest_p95 = slowest_ep["p95_ms"] if slowest_ep else overall_p95
    budget_used_pct = round((highest_p95 / STAGE4_P95_BUDGET_MS) * 100.0, 1) if STAGE4_P95_BUDGET_MS > 0 else 0.0
    overall_jitter = round(overall_p99 / overall_p50, 2) if overall_p50 > 0 else 0.0
    high_jitter_routes = [e["endpoint"] for e in endpoints_anatomy if e["jitter_ratio"] >= 5.0 and e["hits"] >= 5]

    scorecard = {
        "stage4_status": verif.get("stage4_status") or "PASSED",
        "total_requests": int(metrics.get("total_requests") or len(traces)),
        "elapsed_seconds": round(float(metrics.get("elapsed_seconds") or 0.0), 2),
        "achieved_rps": round(achieved_rps, 2),
        "rps_limit": rps_limit,
        "throughput_efficiency_pct": throughput_eff_pct,
        "rate_limit_wait_seconds": round(float(metrics.get("rate_limit_wait_seconds") or 0.0), 2),
        "p50_ms": round(overall_p50, 2),
        "p95_ms": round(overall_p95, 2),
        "p99_ms": overall_p99,
        "max_ms": overall_max,
        "jitter_ratio": overall_jitter,
        "high_jitter_routes": high_jitter_routes,
        "p95_budget_ms": STAGE4_P95_BUDGET_MS,
        "highest_ep_p95_ms": highest_p95,
        "p95_budget_used_pct": budget_used_pct,
        "slowest_endpoint": slowest_ep["endpoint"] if slowest_ep else None,
        "heaviest_endpoint": heaviest_ep["endpoint"] if heaviest_ep else None,
        "heaviest_endpoint_share_pct": heaviest_ep["share_of_time_pct"] if heaviest_ep else 0.0,
        "status_2xx": status_2xx,
        "status_3xx": status_3xx,
        "status_4xx": status_4xx,
        "status_5xx": status_5xx,
        "network_errors": net_errs,
        "workflows_started": int(metrics.get("workflows_started") or 0),
        "workflows_completed": int(metrics.get("workflows_completed") or 0),
        "workflows_failed": int(metrics.get("workflows_failed") or 0),
        "action_failure_rate": round(float(metrics.get("action_failure_rate") or 0.0) * 100.0, 2),
        "findings_count": len(verif.get("findings") or []),
    }

    _set_findings_progress(run_id, 78, "Analyzing workflow funnels & branches", "")
    # --- 3. Workflow Step Funnel & Branch Split ---
    action_to_ep = _extract_action_endpoint_map(repo_path)
    wf_defs = _load_workflows_defs(repo_path)
    active_wf_ids = set(canonical.get("workflows") or [])
    chosen_wfs = [w for w in wf_defs if not active_wf_ids or w.get("id") in active_wf_ids] or wf_defs[:1]

    # Pre-index non-auth traces by (role, endpoint_id)
    non_auth_traces = [
        e for e in traces
        if not str(e.get("agent_thought") or "").startswith(("[sim:register]", "[sim:auth]"))
    ]

    workflow_funnels: list[dict[str, Any]] = []
    for wf in chosen_wfs:
        steps_out: list[dict[str, Any]] = []
        for st in wf.get("steps") or []:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("step_id") or "step")
            role = str(st.get("role") or "")
            action = str(st.get("action") or "")
            ep_id = action_to_ep.get(action, "")
            body_ov = st.get("body_override") if isinstance(st.get("body_override"), dict) else {}
            target_status = body_ov.get("to_status")

            matched: list[dict[str, Any]] = []
            for e in non_auth_traces:
                thought = str(e.get("agent_thought") or "")
                aid = str(e.get("agent_id") or "")
                erole = _role_from_agent_id(aid)
                if sid in thought:
                    matched.append(e)
                    continue
                if erole == role and ep_id and str(e.get("endpoint_id") or "") == ep_id:
                    if target_status:
                        req_b = e.get("request_body")
                        if isinstance(req_b, dict) and req_b.get("to_status") == target_status:
                            matched.append(e)
                        elif isinstance(req_b, str) and str(target_status) in req_b:
                            matched.append(e)
                    else:
                        matched.append(e)

            lats = [float(e["latency_ms"]) for e in matched if isinstance(e.get("latency_ms"), (int, float))]
            exp_codes = set(int(c) for c in (st.get("expected_statuses") or [200, 201]) if isinstance(c, int))
            ok_cnt = sum(1 for e in matched if isinstance(e.get("status_code"), int) and (e["status_code"] in exp_codes or 200 <= e["status_code"] < 300))
            fail_cnt = len(matched) - ok_cnt

            samples = sorted(
                matched,
                key=lambda e: (0 if not (isinstance(e.get("status_code"), int) and 200 <= e["status_code"] < 300) else 1, -float(e.get("latency_ms") or 0.0)),
            )[:3]
            sample_rows = [
                {
                    "agent_id": e.get("agent_id"),
                    "status_code": e.get("status_code"),
                    "latency_ms": round(float(e["latency_ms"]), 1) if isinstance(e.get("latency_ms"), (int, float)) else None,
                    "endpoint_id": e.get("endpoint_id"),
                    "response_snippet": _snippet(e.get("response_body") or e.get("error"), 180),
                }
                for e in samples
            ]

            steps_out.append({
                "step_id": sid,
                "role": role,
                "action": action,
                "endpoint_id": ep_id,
                "preconditions": list(st.get("preconditions") or []),
                "waits_for_event": st.get("waits_for_event"),
                "emits_event": st.get("emits_event"),
                "partition_by": st.get("partition_by"),
                "to_status": target_status,
                "hits": len(matched),
                "succeeded": ok_cnt,
                "failed": fail_cnt,
                "p50_ms": _pct(lats, 50),
                "p95_ms": _pct(lats, 95),
                "samples": sample_rows,
            })

        workflow_funnels.append({
            "workflow_id": str(wf.get("id") or "workflow"),
            "name": str(wf.get("name") or wf.get("id") or "Workflow"),
            "roles": list(wf.get("roles") or []),
            "steps": steps_out,
        })

    _set_findings_progress(run_id, 84, "Computing role utilization", "")
    # --- 4. Role Breakdown & Worker Utilization ---
    actor_meta_by_id: dict[str, dict[str, Any]] = {}
    merchant_label_by_id: dict[str, str] = {}
    role_agg: dict[str, dict[str, Any]] = {}

    for a in actors_list:
        if not isinstance(a, dict):
            continue
        aid = str(a.get("actor_id") or "")
        role = str(a.get("role") or _role_from_agent_id(aid))
        ss = a.get("session_state") if isinstance(a.get("session_state"), dict) else {}
        actor_meta_by_id[aid] = {"role": role, "display_name": ss.get("display_name") or aid, **ss}
        if ss.get("merchant_id"):
            merchant_label_by_id[str(ss["merchant_id"])] = str(ss.get("display_name") or aid)

        bucket = role_agg.setdefault(role, {
            "role": role,
            "provisioned": 0,
            "authenticated": 0,
            "seeded": 0,
            "active_workers": 0,
            "idle_workers": 0,
            "total_requests": 0,
            "error_4xx": 0,
            "error_5xx": 0,
            "net_errors": 0,
        })
        bucket["provisioned"] += 1
        if ss.get("authenticated"):
            bucket["authenticated"] += 1
        if ss.get("seeded_account"):
            bucket["seeded"] += 1
        bucket["total_requests"] += int(ss.get("total_requests") or 0)
        bucket["error_4xx"] += int(ss.get("error_4xx_count") or 0)
        bucket["error_5xx"] += int(ss.get("error_5xx_count") or 0)
        bucket["net_errors"] += int(ss.get("network_error_count") or 0)

    # Determine which actors performed non-auth domain work
    active_actor_ids: set[str] = set()
    for e in non_auth_traces:
        if e.get("agent_id"):
            active_actor_ids.add(str(e["agent_id"]))

    for aid, meta in actor_meta_by_id.items():
        r = meta["role"]
        if r in role_agg:
            if aid in active_actor_ids:
                role_agg[r]["active_workers"] += 1
            else:
                role_agg[r]["idle_workers"] += 1

    roles_breakdown: list[dict[str, Any]] = []
    for rname, b in role_agg.items():
        prov = max(1, b["provisioned"])
        reqs = max(1, b["total_requests"])
        errs = b["error_4xx"] + b["error_5xx"] + b["net_errors"]
        roles_breakdown.append({
            **b,
            "auth_pct": round((b["authenticated"] / prov) * 100.0, 1),
            "utilization_pct": round((b["active_workers"] / prov) * 100.0, 1),
            "avg_reqs_per_actor": round(b["total_requests"] / prov, 1),
            "error_rate_pct": round((errs / reqs) * 100.0, 2) if b["total_requests"] > 0 else 0.0,
        })

    _set_findings_progress(run_id, 90, "Correlating journeys & WorldBus handoffs", "")
    # --- 5. Correlated End-to-End Journeys & WorldBus Handoff Wait / Partition Balance ---
    canonical_actions = canonical.get("actions") if isinstance(canonical.get("actions"), list) else []
    by_entity: dict[str, list[dict[str, Any]]] = {}
    for act in canonical_actions:
        if not isinstance(act, dict):
            continue
        eid = act.get("entity_id")
        if not eid:
            continue
        by_entity.setdefault(str(eid), []).append(act)

    journeys: list[dict[str, Any]] = []
    handoff_waits_ms: list[float] = []
    handoff_by_pair: dict[str, list[float]] = {}

    for eid, acts in by_entity.items():
        sorted_acts = sorted(acts, key=lambda x: (_parse_iso(x.get("timestamp")) or 0.0, int(x.get("step_index") or 0)))
        roles_seq = list(dict.fromkeys(str(a.get("role") or "") for a in sorted_acts if a.get("role")))
        t0 = _parse_iso(sorted_acts[0].get("timestamp"))
        t_last = _parse_iso(sorted_acts[-1].get("timestamp"))
        total_span = round((t_last - t0) * 1000.0, 1) if (t0 is not None and t_last is not None) else 0.0

        # Measure cross-role handoff waits
        for prev, curr in zip(sorted_acts, sorted_acts[1:]):
            r_prev = str(prev.get("role") or "")
            r_curr = str(curr.get("role") or "")
            if r_prev and r_curr and r_prev != r_curr:
                tp = _parse_iso(prev.get("timestamp"))
                tc = _parse_iso(curr.get("timestamp"))
                if tp is not None and tc is not None and tc >= tp:
                    wait_ms = round((tc - tp) * 1000.0, 1)
                    handoff_waits_ms.append(wait_ms)
                    pair = f"{r_prev} -> {r_curr}"
                    handoff_by_pair.setdefault(pair, []).append(wait_ms)

        # Determine final status if present in action details
        final_status = None
        for a in reversed(sorted_acts):
            det = a.get("details") if isinstance(a.get("details"), dict) else {}
            st_val = det.get("to_status") or det.get("status")
            if st_val:
                final_status = str(st_val)
                break

        events_out = []
        for a in sorted_acts:
            ta = _parse_iso(a.get("timestamp"))
            offset = round((ta - t0) * 1000.0, 1) if (t0 is not None and ta is not None) else 0.0
            det = a.get("details") if isinstance(a.get("details"), dict) else {}
            events_out.append({
                "timestamp": a.get("timestamp"),
                "offset_ms": offset,
                "actor_id": a.get("actor_id"),
                "role": a.get("role"),
                "display_name": a.get("display_name") or a.get("actor_id"),
                "method": a.get("method"),
                "endpoint_id": a.get("endpoint_id"),
                "action_kind": a.get("action_kind"),
                "status_code": a.get("status_code"),
                "latency_ms": round(float(a["latency_ms"]), 1) if isinstance(a.get("latency_ms"), (int, float)) else None,
                "status_tag": det.get("to_status") or det.get("status"),
                "details": det,
            })

        journeys.append({
            "entity_id": eid,
            "entity_label": str(sorted_acts[0].get("entity_label") or eid),
            "roles_involved": roles_seq,
            "role_count": len(roles_seq),
            "step_count": len(events_out),
            "total_span_ms": total_span,
            "final_status": final_status,
            "events": events_out,
        })

    # Prefer multi-role journeys first, then richest step count
    journeys.sort(key=lambda j: (j["role_count"], j["step_count"], j["total_span_ms"]), reverse=True)

    # Partition load balance (e.g. per merchant_id from merchant actors' domain actions)
    wb_raw = metrics.get("world_bus") if isinstance(metrics.get("world_bus"), dict) else {}
    q_depths = wb_raw.get("queue_depths") if isinstance(wb_raw.get("queue_depths"), dict) else {}
    partition_counts: dict[str, dict[str, Any]] = {}

    for qkey in q_depths.keys():
        if "::" in str(qkey):
            chan, pkey = str(qkey).split("::", 1)
            partition_counts[pkey] = {
                "partition_key": pkey,
                "channel": chan,
                "label": merchant_label_by_id.get(pkey, pkey[:12]),
                "actions": 0,
                "distinct_entities": set(),
            }

    for act in canonical_actions:
        if not isinstance(act, dict):
            continue
        aid = str(act.get("actor_id") or "")
        ameta = actor_meta_by_id.get(aid) or {}
        pkey = ameta.get("merchant_id")
        if pkey and str(pkey) in partition_counts:
            partition_counts[str(pkey)]["actions"] += 1
            if act.get("entity_id"):
                partition_counts[str(pkey)]["distinct_entities"].add(str(act["entity_id"]))

    partitions_out = [
        {
            "partition_key": p["partition_key"],
            "channel": p["channel"],
            "label": p["label"],
            "actions": p["actions"],
            "distinct_entities": len(p["distinct_entities"]),
        }
        for p in partition_counts.values()
    ]
    partitions_out.sort(key=lambda x: x["distinct_entities"], reverse=True)

    handoff_pairs_out = [
        {
            "handoff": pair,
            "count": len(vals),
            "p50_ms": _pct(vals, 50),
            "p95_ms": _pct(vals, 95),
            "max_ms": round(max(vals), 1) if vals else 0.0,
        }
        for pair, vals in handoff_by_pair.items()
    ]

    world_bus_analysis = {
        "published": int(wb_raw.get("published_count") or wb_raw.get("published") or 0),
        "delivered": int(wb_raw.get("delivered_count") or wb_raw.get("delivered") or 0),
        "processed": int(wb_raw.get("processed_count") or wb_raw.get("processed") or 0),
        "dropped": int(wb_raw.get("dropped_count") or wb_raw.get("dropped") or 0),
        "expired": int(wb_raw.get("expired_count") or wb_raw.get("expired") or 0),
        "handoff_p50_ms": _pct(handoff_waits_ms, 50),
        "handoff_p95_ms": _pct(handoff_waits_ms, 95),
        "handoff_max_ms": round(max(handoff_waits_ms), 1) if handoff_waits_ms else 0.0,
        "handoff_pairs": handoff_pairs_out,
        "partitions": partitions_out,
    }

    # --- 6. Domain Outcomes ---
    top_entities = []
    for ent in (canonical.get("entity_summary") or [])[:15]:
        if isinstance(ent, dict):
            top_entities.append({
                "entity_id": ent.get("entity_id"),
                "entity_label": ent.get("entity_label") or ent.get("entity_id"),
                "unique_agents": ent.get("unique_agents", 0),
                "total_actions": ent.get("total_actions", 0),
                "avg_rating": ent.get("avg_rating"),
                "status_distribution": ent.get("status_distribution") or {},
                "by_action_kind": ent.get("by_action_kind") or {},
            })

    domain_outcomes = {
        "total_recorded_actions": int(canonical.get("total_recorded_actions") or 0),
        "distinct_entities": int(canonical.get("distinct_entities") or 0),
        "action_kind_summary": canonical.get("action_kind_summary") or {},
        "categorical_distribution": canonical.get("global_categorical_distribution") or {},
        "persona_summary": (canonical.get("persona_summary") or [])[:12],
        "intelligence": canonical.get("intelligence") or metrics.get("intelligence") or {},
        "top_entities": top_entities,
    }

    return {
        "run_id": run_id,
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "target_url": manifest.get("target_base_url") or ws.target_url,
        "started_at": manifest.get("started_at"),
        "finished_at": manifest.get("finished_at"),
        "seed": manifest.get("seed"),
        "scorecard": scorecard,
        "endpoints": endpoints_anatomy,
        "roles": roles_breakdown,
        "workflow_funnels": workflow_funnels,
        "world_bus": world_bus_analysis,
        "journeys": journeys[:35],
        "domain_outcomes": domain_outcomes,
        "verification": verif,
    }


def compare_runs_sync(current_run_id: str, baseline_run_id: str) -> dict[str, Any]:
    curr = build_test_findings_sync(current_run_id)
    base = build_test_findings_sync(baseline_run_id)
    if curr is None:
        raise FileNotFoundError(f"Run not found: {current_run_id}")
    if base is None:
        raise FileNotFoundError(f"Baseline run not found: {baseline_run_id}")

    cs = curr["scorecard"]
    bs = base["scorecard"]

    def _delta(c_val: float, b_val: float) -> dict[str, Any]:
        diff = round(c_val - b_val, 2)
        pct = round(((c_val - b_val) / b_val) * 100.0, 1) if b_val else None
        return {"current": c_val, "baseline": b_val, "diff": diff, "pct": pct}

    base_eps = {e["endpoint"]: e for e in base["endpoints"]}
    ep_diffs: list[dict[str, Any]] = []
    for ce in curr["endpoints"]:
        be = base_eps.get(ce["endpoint"])
        b_p95 = be["p95_ms"] if be else None
        diff_ms = round(ce["p95_ms"] - b_p95, 2) if b_p95 is not None else None
        pct = round(((ce["p95_ms"] - b_p95) / b_p95) * 100.0, 1) if (b_p95 and b_p95 > 0) else None
        regressed = bool(pct is not None and pct > 20.0 and ce["p95_ms"] >= 50.0)
        improved = bool(pct is not None and pct < -15.0)
        ep_diffs.append({
            "endpoint": ce["endpoint"],
            "curr_hits": ce["hits"],
            "base_hits": be["hits"] if be else 0,
            "curr_p50_ms": ce["p50_ms"],
            "base_p50_ms": be["p50_ms"] if be else None,
            "curr_p95_ms": ce["p95_ms"],
            "base_p95_ms": b_p95,
            "p95_diff_ms": diff_ms,
            "p95_diff_pct": pct,
            "regressed": regressed,
            "improved": improved,
        })
    ep_diffs.sort(key=lambda x: (0 if x["regressed"] else 1, -(x["p95_diff_pct"] or -9999.0)))

    return {
        "current_run_id": current_run_id,
        "baseline_run_id": baseline_run_id,
        "kpis": {
            "p50_ms": _delta(cs["p50_ms"], bs["p50_ms"]),
            "p95_ms": _delta(cs["p95_ms"], bs["p95_ms"]),
            "achieved_rps": _delta(cs["achieved_rps"], bs["achieved_rps"]),
            "total_requests": _delta(float(cs["total_requests"]), float(bs["total_requests"])),
            "workflows_completed": _delta(float(cs["workflows_completed"]), float(bs["workflows_completed"])),
            "findings_count": _delta(float(cs["findings_count"]), float(bs["findings_count"])),
        },
        "regressed_count": sum(1 for e in ep_diffs if e["regressed"]),
        "improved_count": sum(1 for e in ep_diffs if e["improved"]),
        "endpoints": ep_diffs,
    }


def export_findings_csv_sync(run_id: str) -> tuple[str, bytes]:
    data = build_test_findings_sync(run_id)
    if data is None:
        raise FileNotFoundError(f"Run not found: {run_id}")

    buf = io.StringIO()
    w = csv.writer(buf)
    sc = data["scorecard"]

    w.writerow(["SECTION", "METRIC_OR_KEY", "VALUE_1", "VALUE_2", "VALUE_3", "VALUE_4", "VALUE_5", "VALUE_6"])
    w.writerow(["SUMMARY", "run_id", run_id, "workspace", data["workspace_name"], "stage4", sc["stage4_status"], ""])
    w.writerow(["SUMMARY", "requests", sc["total_requests"], "achieved_rps", sc["achieved_rps"], "p50_ms", sc["p50_ms"], f"p95_ms={sc['p95_ms']}"])
    w.writerow(["SUMMARY", "p99_ms", sc["p99_ms"], "max_ms", sc["max_ms"], "jitter_ratio", sc["jitter_ratio"], f"budget_used_pct={sc['p95_budget_used_pct']}"])
    w.writerow([])

    w.writerow(["ENDPOINTS", "endpoint", "hits", "share_time_pct", "p50_ms", "p95_ms", "p99_ms", "errors_4xx_5xx"])
    for ep in data["endpoints"]:
        w.writerow(["ENDPOINT", ep["endpoint"], ep["hits"], ep["share_of_time_pct"], ep["p50_ms"], ep["p95_ms"], ep["p99_ms"], ep["s4xx"] + ep["s5xx"] + ep["net_err"]])
    w.writerow([])

    w.writerow(["ROLES", "role", "provisioned", "authenticated", "active_workers", "utilization_pct", "total_requests", "error_rate_pct"])
    for r in data["roles"]:
        w.writerow(["ROLE", r["role"], r["provisioned"], r["authenticated"], r["active_workers"], r["utilization_pct"], r["total_requests"], r["error_rate_pct"]])
    w.writerow([])

    w.writerow(["WORKFLOW_STEPS", "step_id", "role", "action", "hits", "succeeded", "failed", "p95_ms"])
    for wf in data["workflow_funnels"]:
        for st in wf["steps"]:
            w.writerow(["STEP", st["step_id"], st["role"], st["action"], st["hits"], st["succeeded"], st["failed"], st["p95_ms"]])

    return f"{run_id}_test_findings.csv", buf.getvalue().encode("utf-8")


def export_findings_pdf_path_sync(run_id: str) -> Path:
    found = _find_disk_run_dir(run_id)
    if not found:
        raise FileNotFoundError(f"Run not found: {run_id}")
    _, run_dir = found
    grouped = run_dir / f"{run_id}_grouped_report.pdf"
    if grouped.is_file():
        return grouped
    generate_reports_sync(run_id, mode="grouped")
    if grouped.is_file():
        return grouped
    any_pdfs = sorted(run_dir.glob("*.pdf"))
    if any_pdfs:
        return any_pdfs[0]
    raise FileNotFoundError("Could not generate Audit PDF for this run.")
