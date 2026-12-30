from __future__ import annotations

import csv
import io
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from crucible.web.reports_api import parse_verification_report
from crucible.web.workspaces import _find_disk_run_dir, _safe_load_json, list_workspaces

LEDGER_DIR = Path.home() / ".crucible"
_SYNC_LOCK = threading.Lock()

CSV_COLUMNS: list[str] = [
    "run_id",
    "workspace_name",
    "languages",
    "frameworks",
    "started_at",
    "elapsed_seconds",
    "seed",
    "population_total",
    "actors_authenticated",
    "actors_failed",
    "role_counts",
    "concurrency",
    "rps_limit",
    "llm_ratio",
    "total_requests",
    "achieved_rps",
    "p50_ms",
    "p95_ms",
    "p99_ms",
    "max_ms",
    "jitter_ratio",
    "slowest_endpoint",
    "slowest_ep_p95_ms",
    "status_2xx",
    "status_4xx",
    "status_5xx",
    "network_errors",
    "error_rate_pct",
    "workflows_completed",
    "workflows_started",
    "world_bus_processed",
    "world_bus_dropped",
    "stage4_status",
    "findings_total",
    "critical_findings",
    "high_findings",
]


def _ledger_paths() -> tuple[Path, Path, Path]:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    return (
        LEDGER_DIR / "benchmark_ledger.json",
        LEDGER_DIR / "benchmark_ledger.csv",
        LEDGER_DIR / "benchmark_ledger.md",
    )


def _is_ephemeral_run(run_id: str) -> bool:
    low = run_id.lower()
    return low.startswith(("dryrun_", "authtest_"))


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _fast_trace_stats(run_dir: Path) -> dict[str, Any]:
    """Single lightweight streaming pass over traces.jsonl for tail latencies & status counts."""
    tp = run_dir / "traces.jsonl"
    if not tp.is_file():
        return {"p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0, "s2": 0, "s4": 0, "s5": 0, "ne": 0, "count": 0, "slowest_ep": "", "slowest_ep_p95": 0.0}

    all_lats: list[float] = []
    ep_lats: dict[str, list[float]] = {}
    s2 = s4 = s5 = ne = count = 0

    with tp.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line or line[0] != "{":
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            count += 1
            lat = ev.get("latency_ms")
            if isinstance(lat, (int, float)):
                lv = float(lat)
                all_lats.append(lv)
                ep = ev.get("endpoint_id") or ev.get("path")
                if ep:
                    ep_lats.setdefault(str(ep), []).append(lv)
            st = ev.get("status_code")
            if isinstance(st, int):
                if 200 <= st < 300:
                    s2 += 1
                elif 400 <= st < 500:
                    s4 += 1
                elif st >= 500:
                    s5 += 1
            else:
                ne += 1

    slowest_ep = ""
    slowest_ep_p95 = 0.0
    for ep, lats in ep_lats.items():
        p95 = _pct(lats, 95)
        if p95 > slowest_ep_p95:
            slowest_ep_p95 = p95
            slowest_ep = ep

    return {
        "p50": _pct(all_lats, 50),
        "p95": _pct(all_lats, 95),
        "p99": _pct(all_lats, 99),
        "max": round(max(all_lats), 2) if all_lats else 0.0,
        "s2": s2,
        "s4": s4,
        "s5": s5,
        "ne": ne,
        "count": count,
        "slowest_ep": slowest_ep,
        "slowest_ep_p95": slowest_ep_p95,
    }


def _build_ledger_row(run_id: str) -> dict[str, Any] | None:
    if _is_ephemeral_run(run_id):
        return None
    found = _find_disk_run_dir(run_id)
    if not found:
        return None
    ws, run_dir = found
    manifest = _safe_load_json(run_dir / "sim_manifest.json")
    if not manifest:
        return None

    metrics = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    wb = metrics.get("world_bus") if isinstance(metrics.get("world_bus"), dict) else {}
    graph = _safe_load_json(Path(ws.repo_path) / ".crucible" / "api_graph.json")
    meta = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    langs = ", ".join(str(x) for x in (meta.get("detected_languages") or []))
    fws = ", ".join(str(x) for x in (meta.get("detected_frameworks") or []))

    verif = parse_verification_report(run_id) or {"stage4_status": None, "findings": []}
    findings_list = verif.get("findings") if isinstance(verif.get("findings"), list) else []
    crit_cnt = sum(1 for f in findings_list if isinstance(f, dict) and str(f.get("severity", "")).lower() == "critical")
    high_cnt = sum(1 for f in findings_list if isinstance(f, dict) and str(f.get("severity", "")).lower() == "high")

    ts = _fast_trace_stats(run_dir)

    # Prefer manifest status_counts if present, fallback to trace scan
    sc_map = metrics.get("status_counts") if isinstance(metrics.get("status_counts"), dict) else {}
    if sc_map:
        s2 = sum(int(v) for k, v in sc_map.items() if str(k).isdigit() and 200 <= int(k) < 300)
        s4 = sum(int(v) for k, v in sc_map.items() if str(k).isdigit() and 400 <= int(k) < 500)
        s5 = sum(int(v) for k, v in sc_map.items() if str(k).isdigit() and int(k) >= 500)
    else:
        s2, s4, s5 = ts["s2"], ts["s4"], ts["s5"]
    ne = int(metrics.get("network_errors") if metrics.get("network_errors") is not None else ts["ne"])

    total_reqs = int(metrics.get("total_requests") or ts["count"] or 0)
    err_rate = round(((s4 + s5 + ne) / total_reqs) * 100.0, 2) if total_reqs > 0 else 0.0

    p50 = round(float(metrics.get("p50_ms") or ts["p50"] or 0.0), 2)
    p95 = round(float(metrics.get("p95_ms") or ts["p95"] or 0.0), 2)
    p99 = ts["p99"]
    jitter = round(p99 / p50, 2) if p50 > 0 else 0.0

    rc = manifest.get("role_counts") if isinstance(manifest.get("role_counts"), dict) else {}
    rc_str = ", ".join(f"{k}:{v}" for k, v in rc.items())

    return {
        "run_id": run_id,
        "workspace_name": ws.name,
        "languages": langs,
        "frameworks": fws,
        "started_at": manifest.get("started_at") or "",
        "elapsed_seconds": round(float(metrics.get("elapsed_seconds") or 0.0), 2),
        "seed": manifest.get("seed"),
        "population_total": int(metrics.get("population_total") or len(manifest.get("actors") or [])),
        "actors_authenticated": int(metrics.get("actors_authenticated") or 0),
        "actors_failed": int(metrics.get("actors_failed") or 0),
        "role_counts": rc_str,
        "concurrency": int(manifest.get("concurrency") or metrics.get("concurrency_limit") or 0),
        "rps_limit": float(manifest.get("rps_limit") or metrics.get("rps_limit") or 0.0),
        "llm_ratio": float(manifest.get("llm_ratio") or 0.0),
        "total_requests": total_reqs,
        "achieved_rps": round(float(metrics.get("achieved_rps") or 0.0), 2),
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
        "max_ms": ts["max"],
        "jitter_ratio": jitter,
        "slowest_endpoint": ts["slowest_ep"],
        "slowest_ep_p95_ms": ts["slowest_ep_p95"],
        "status_2xx": s2,
        "status_4xx": s4,
        "status_5xx": s5,
        "network_errors": ne,
        "error_rate_pct": err_rate,
        "workflows_completed": int(metrics.get("workflows_completed") or 0),
        "workflows_started": int(metrics.get("workflows_started") or 0),
        "world_bus_processed": int(wb.get("processed_count") or wb.get("processed") or 0),
        "world_bus_dropped": int(wb.get("dropped_count") or wb.get("dropped") or 0),
        "stage4_status": verif.get("stage4_status") or "PASSED",
        "findings_total": len(findings_list),
        "critical_findings": crit_cnt,
        "high_findings": high_cnt,
    }


def _compute_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    repos = sorted({str(r.get("workspace_name") or "") for r in rows if r.get("workspace_name")})
    return {
        "total_repos": len(repos),
        "repos": repos,
        "total_runs": len(rows),
        "total_actors": sum(int(r.get("population_total") or 0) for r in rows),
        "total_requests": sum(int(r.get("total_requests") or 0) for r in rows),
        "total_workflows_completed": sum(int(r.get("workflows_completed") or 0) for r in rows),
        "total_world_bus_processed": sum(int(r.get("world_bus_processed") or 0) for r in rows),
        "total_findings": sum(int(r.get("findings_total") or 0) for r in rows),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _render_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue().encode("utf-8")


def _render_markdown(rows: list[dict[str, Any]], totals: dict[str, Any]) -> str:
    lines = [
        "# Crucible Benchmark Ledger",
        "",
        f"- **Repositories Tested:** {totals['total_repos']} ({', '.join(totals['repos']) or 'none'})",
        f"- **Total Simulation Runs:** {totals['total_runs']}",
        f"- **Total Synthetic Actors:** {totals['total_actors']:,}",
        f"- **Total HTTP Requests:** {totals['total_requests']:,}",
        f"- **Workflows Completed:** {totals['total_workflows_completed']:,}",
        f"- **WorldBus Events Processed:** {totals['total_world_bus_processed']:,}",
        f"- **Stage 4 Findings Caught:** {totals['total_findings']:,}",
        "",
        "| Run ID | Workspace | Stack | Actors | Requests | RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for r in rows:
        stack = " / ".join(x for x in (r.get("languages"), r.get("frameworks")) if x) or "-"
        lat = f"{r['p50_ms']} / {r['p95_ms']} / {r['p99_ms']}"
        wb_txt = f"{r['world_bus_processed']} (drop {r['world_bus_dropped']})" if r["world_bus_processed"] else "-"
        s4 = f"{r['stage4_status']} ({r['findings_total']})"
        lines.append(
            f"| `{r['run_id']}` | {r['workspace_name']} | {stack} | {r['population_total']:,} | "
            f"{r['total_requests']:,} | {r['achieved_rps']} | {lat} | {r['error_rate_pct']}% | {wb_txt} | {s4} |"
        )
    lines.append("")
    return "\n".join(lines)


def _persist_ledger(rows_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = sorted(
        rows_by_id.values(),
        key=lambda r: (str(r.get("started_at") or ""), str(r.get("run_id") or "")),
        reverse=True,
    )
    totals = _compute_totals(rows)
    json_path, csv_path, md_path = _ledger_paths()

    payload = {
        "schema_version": "1.0.0",
        "totals": totals,
        "rows": rows,
        "paths": {"json": str(json_path), "csv": str(csv_path), "md": str(md_path)},
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8", newline="\n")
    csv_path.write_bytes(_render_csv_bytes(rows))
    md_path.write_text(_render_markdown(rows, totals), encoding="utf-8", newline="\n")
    return payload


def _load_existing_rows() -> dict[str, dict[str, Any]]:
    json_path, _, _ = _ledger_paths()
    if not json_path.is_file():
        return {}
    try:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        rows = doc.get("rows") if isinstance(doc, dict) else []
        return {str(r["run_id"]): r for r in rows if isinstance(r, dict) and r.get("run_id")}
    except Exception:
        return {}


def record_run_to_ledger_sync(run_id: str) -> dict[str, Any] | None:
    with _SYNC_LOCK:
        row = _build_ledger_row(run_id)
        if row is None:
            return None
        existing = _load_existing_rows()
        existing[run_id] = row
        return _persist_ledger(existing)


def sync_all_workspaces_ledger_sync(force: bool = False) -> dict[str, Any]:
    with _SYNC_LOCK:
        existing = {} if force else _load_existing_rows()
        for ws in list_workspaces():
            runs_dir = Path(ws.repo_path) / ".crucible" / "runs"
            if not runs_dir.is_dir():
                continue
            for run_dir in runs_dir.iterdir():
                if not run_dir.is_dir() or _is_ephemeral_run(run_dir.name):
                    continue
                if run_dir.name in existing:
                    continue
                if not (run_dir / "sim_manifest.json").is_file():
                    continue
                row = _build_ledger_row(run_dir.name)
                if row is not None:
                    existing[run_dir.name] = row
        return _persist_ledger(existing)


def get_benchmark_ledger_sync() -> dict[str, Any]:
    json_path, _, _ = _ledger_paths()
    if not json_path.is_file():
        return sync_all_workspaces_ledger_sync()
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except Exception:
        return sync_all_workspaces_ledger_sync()


def export_benchmark_ledger_sync(fmt: str) -> tuple[str, str, bytes]:
    ledger = get_benchmark_ledger_sync()
    rows = ledger.get("rows") or []
    totals = ledger.get("totals") or _compute_totals(rows)
    f = fmt.strip().lower()
    if f == "csv":
        return "crucible_benchmark_ledger.csv", "text/csv; charset=utf-8", _render_csv_bytes(rows)
    if f == "json":
        return "crucible_benchmark_ledger.json", "application/json", json.dumps(ledger, indent=2).encode("utf-8")
    if f in {"md", "markdown"}:
        return "crucible_benchmark_ledger.md", "text/markdown; charset=utf-8", _render_markdown(rows, totals).encode("utf-8")
    raise ValueError("format must be csv, json, or md.")
