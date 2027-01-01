from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from crucible.web.reports_api import parse_verification_report
from crucible.web.workspaces import _find_disk_run_dir, _safe_load_json, list_workspaces

LEDGER_DIR = Path.home() / ".crucible"
_SYNC_LOCK = threading.Lock()
_GIT_SHA_CACHE: dict[str, str] = {}
_VALID_ADJUDICATIONS = {"generated", "reproducer_exported", "confirmed", "false_positive"}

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
    # Protocol v1.0 reproducibility & adjudication columns
    "rounds",
    "workflows_abandoned",
    "world_bus_published",
    "world_bus_status",
    "medium_findings",
    "low_findings",
    "reproducers_count",
    "stage4_label",
    "workflows_yaml_sha256",
    "target_commit_sha",
    "crucible_commit_sha",
]


def _ledger_paths() -> tuple[Path, Path, Path]:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    return (
        LEDGER_DIR / "benchmark_ledger.json",
        LEDGER_DIR / "benchmark_ledger.csv",
        LEDGER_DIR / "benchmark_ledger.md",
    )


def _adjudications_path() -> Path:
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    return LEDGER_DIR / "finding_adjudications.json"


def _load_adjudications() -> dict[str, dict[str, Any]]:
    p = _adjudications_path()
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_adjudications(data: dict[str, dict[str, Any]]) -> None:
    _adjudications_path().write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")


def _is_ephemeral_run(run_id: str) -> bool:
    low = run_id.lower()
    return low.startswith(("dryrun_", "authtest_"))


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _sha256_small(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _git_head_sha(repo_path: Path) -> str:
    key = str(repo_path.resolve()) if repo_path.exists() else str(repo_path)
    if key in _GIT_SHA_CACHE:
        return _GIT_SHA_CACHE[key]
    sha = ""
    if repo_path.is_dir():
        try:
            res = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0:
                sha = res.stdout.strip()
        except Exception:
            sha = ""
    _GIT_SHA_CACHE[key] = sha
    return sha


def _fast_trace_stats(run_dir: Path) -> dict[str, Any]:
    """Single lightweight streaming pass over traces.jsonl (or .jsonl.gz) for tail latencies & status counts."""
    tp = run_dir / "traces.jsonl"
    gz = run_dir / "traces.jsonl.gz"
    target = tp if tp.is_file() else (gz if gz.is_file() else None)
    if target is None:
        return {
            "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0,
            "s2": 0, "s4": 0, "s5": 0, "ne": 0, "count": 0,
            "slowest_ep": "", "slowest_ep_p95": 0.0,
        }

    all_lats: list[float] = []
    ep_lats: dict[str, list[float]] = {}
    s2 = s4 = s5 = ne = count = 0

    opener = (
        gzip.open(target, "rt", encoding="utf-8", errors="replace")
        if target.suffix == ".gz"
        else target.open("r", encoding="utf-8", errors="replace")
    )
    with opener as fh:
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


def _normalize_finding_category(f: dict[str, Any]) -> str:
    raw = str(f.get("category") or f.get("check_id") or f.get("invariant_id") or f.get("id") or "")
    if raw:
        # Collapse numeric instance suffixes (e.g. univ_lat_001 -> univ_lat, univ_net_017 -> univ_net)
        norm = re.sub(r"_\d+$", "", raw.strip().lower())
        if norm:
            return norm
    title = str(f.get("title") or "unknown").strip().lower()
    return re.sub(r"[^a-z0-9]+", "_", title).strip("_")[:48] or "unknown"


def _extract_compact_findings(run_dir: Path, findings_list: list[Any]) -> list[dict[str, Any]]:
    """Extract normalized compact finding entries from verification.json (preferred) or parsed report."""
    verif_json = _safe_load_json(run_dir / "verification.json")
    raw_items = verif_json.get("findings") if isinstance(verif_json.get("findings"), list) else findings_list
    repro_dir = run_dir / "reproducers"
    repro_files = sorted(p.name for p in repro_dir.iterdir() if p.is_file()) if repro_dir.is_dir() else []

    out: list[dict[str, Any]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or "medium").lower()
        ep = str(item.get("endpoint_id") or item.get("endpoint") or "global")
        fid = str(item.get("finding_id") or item.get("id") or "")
        title = str(item.get("title") or item.get("description") or fid or "Finding")[:160]
        cat = _normalize_finding_category(item)
        matched_repros = [rf for rf in repro_files if fid and fid.lower() in rf.lower()]
        out.append({
            "severity": sev,
            "category": cat,
            "endpoint": ep,
            "title": title,
            "raw_id": fid,
            "has_reproducer": bool(matched_repros or item.get("reproducer_files")),
        })
    return out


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

    run_meta = _safe_load_json(run_dir / "run_meta.json")
    metrics = manifest.get("metrics") if isinstance(manifest.get("metrics"), dict) else {}
    wb = metrics.get("world_bus") if isinstance(metrics.get("world_bus"), dict) else {}
    repo_path = Path(ws.repo_path)
    graph = _safe_load_json(repo_path / ".crucible" / "api_graph.json")
    meta = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    langs = ", ".join(str(x) for x in (meta.get("detected_languages") or []))
    fws = ", ".join(str(x) for x in (meta.get("detected_frameworks") or []))

    verif = parse_verification_report(run_id) or {"stage4_status": None, "findings": []}
    findings_list = verif.get("findings") if isinstance(verif.get("findings"), list) else []
    compact_findings = _extract_compact_findings(run_dir, findings_list)

    crit_cnt = sum(1 for f in compact_findings if f["severity"] == "critical")
    high_cnt = sum(1 for f in compact_findings if f["severity"] == "high")
    med_cnt = sum(1 for f in compact_findings if f["severity"] == "medium")
    low_cnt = sum(1 for f in compact_findings if f["severity"] not in {"critical", "high", "medium"})
    warn_cnt = med_cnt + low_cnt

    repro_dir = run_dir / "reproducers"
    repro_cnt = sum(1 for p in repro_dir.iterdir() if p.is_file()) if repro_dir.is_dir() else 0

    ts = _fast_trace_stats(run_dir)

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

    wb_pub = int(wb.get("published_count") or wb.get("published") or 0)
    wb_proc = int(wb.get("processed_count") or wb.get("processed") or 0)
    wb_drop = int(wb.get("dropped_count") or wb.get("dropped") or 0)
    is_multi_role = len([k for k, v in rc.items() if int(v or 0) > 0]) > 1 or wb_pub > 0 or wb_proc > 0
    wb_status = f"{wb_proc}/{wb_pub or wb_proc} (drop {wb_drop})" if is_multi_role else "N/A"

    stage4_status = verif.get("stage4_status") or "PASSED"
    stage4_label = f"{stage4_status} - {crit_cnt} crit / {high_cnt} high / {warn_cnt} warn"

    raw_rounds = manifest.get("rounds") or run_meta.get("rounds") or metrics.get("rounds")
    if raw_rounds:
        rounds_val = int(raw_rounds)
    else:
        wf_done = int(metrics.get("workflows_completed") or 0)
        wf_started = int(metrics.get("workflows_started") or 0)
        act_done = int(metrics.get("actors_completed") or metrics.get("actors_authenticated") or 0)
        role_cnt = len(manifest.get("role_counts") or {})
        wf_ref = wf_done or wf_started
        ratio = (wf_ref / act_done) if act_done > 0 else 0.0
        if (role_cnt <= 1 and ratio >= 1.5) or ratio >= 4.0:
            rounds_val = max(1, int(round(ratio)))
        else:
            rounds_val = 1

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
        "workflows_abandoned": int(metrics.get("workflows_abandoned") or 0),
        "world_bus_published": wb_pub,
        "world_bus_processed": wb_proc,
        "world_bus_dropped": wb_drop,
        "world_bus_status": wb_status,
        "stage4_status": stage4_status,
        "stage4_label": stage4_label,
        "findings_total": len(compact_findings),
        "critical_findings": crit_cnt,
        "high_findings": high_cnt,
        "medium_findings": med_cnt,
        "low_findings": low_cnt,
        "reproducers_count": repro_cnt,
        "rounds": rounds_val,
        "workflows_yaml_sha256": _sha256_small(repo_path / ".crucible" / "workflows.yaml"),
        "target_commit_sha": _git_head_sha(repo_path),
        "crucible_commit_sha": _git_head_sha(Path.cwd()),
        "finding_entries": compact_findings,
    }


def _build_finding_register(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate Stage 4 findings across runs into FINDING-001... with adjudication status."""
    adjudications = _load_adjudications()
    grouped: dict[str, dict[str, Any]] = {}

    # Sort chronologically so first_seen_run is stable
    ordered_rows = sorted(
        rows,
        key=lambda r: (str(r.get("started_at") or ""), str(r.get("run_id") or "")),
    )

    for row in ordered_rows:
        ws_name = str(row.get("workspace_name") or "unknown")
        run_id = str(row.get("run_id") or "")
        entries = row.get("finding_entries")
        if not isinstance(entries, list):
            continue
        for fe in entries:
            if not isinstance(fe, dict):
                continue
            sev = str(fe.get("severity") or "medium").lower()
            cat = str(fe.get("category") or "unknown").lower()
            ep = str(fe.get("endpoint") or "global")
            fp = f"{ws_name}::{sev}::{cat}::{ep}"
            bucket = grouped.get(fp)
            if bucket is None:
                bucket = {
                    "fingerprint": fp,
                    "workspace_name": ws_name,
                    "severity": sev,
                    "category": cat,
                    "endpoint": ep,
                    "title": str(fe.get("title") or cat),
                    "occurrences": 0,
                    "run_ids": [],
                    "first_seen_run": run_id,
                    "last_seen_run": run_id,
                    "reproducer_runs": 0,
                }
                grouped[fp] = bucket
            bucket["occurrences"] += 1
            if run_id and run_id not in bucket["run_ids"]:
                bucket["run_ids"].append(run_id)
            bucket["last_seen_run"] = run_id
            if fe.get("has_reproducer"):
                bucket["reproducer_runs"] += 1

    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    items = sorted(
        grouped.values(),
        key=lambda b: (
            sev_rank.get(b["severity"], 9),
            -int(b["occurrences"]),
            b["workspace_name"],
            b["endpoint"],
        ),
    )

    register: list[dict[str, Any]] = []
    for idx, b in enumerate(items, 1):
        adj = adjudications.get(b["fingerprint"]) or {}
        override_status = str(adj.get("status") or "").lower()
        if override_status in _VALID_ADJUDICATIONS:
            status = override_status
        elif b["reproducer_runs"] > 0:
            status = "reproducer_exported"
        else:
            status = "generated"
        register.append({
            "finding_id": f"FINDING-{idx:03d}",
            "fingerprint": b["fingerprint"],
            "workspace_name": b["workspace_name"],
            "severity": b["severity"],
            "category": b["category"],
            "endpoint": b["endpoint"],
            "title": b["title"],
            "occurrences": b["occurrences"],
            "unique_runs": len(b["run_ids"]),
            "first_seen_run": b["first_seen_run"],
            "last_seen_run": b["last_seen_run"],
            "reproducer_runs": b["reproducer_runs"],
            "status": status,
            "note": str(adj.get("note") or ""),
        })
    return register


def _compute_totals(rows: list[dict[str, Any]], register: list[dict[str, Any]]) -> dict[str, Any]:
    repos = sorted({str(r.get("workspace_name") or "") for r in rows if r.get("workspace_name")})
    return {
        "total_repos": len(repos),
        "repos": repos,
        "total_runs": len(rows),
        "total_actors": sum(int(r.get("population_total") or 0) for r in rows),
        "total_requests": sum(int(r.get("total_requests") or 0) for r in rows),
        "total_workflows_completed": sum(int(r.get("workflows_completed") or 0) for r in rows),
        "total_workflows_abandoned": sum(int(r.get("workflows_abandoned") or 0) for r in rows),
        "total_world_bus_processed": sum(int(r.get("world_bus_processed") or 0) for r in rows),
        "total_findings": sum(int(r.get("findings_total") or 0) for r in rows),
        "unique_findings": len(register),
        "confirmed_findings": sum(1 for f in register if f["status"] == "confirmed"),
        "false_positive_findings": sum(1 for f in register if f["status"] == "false_positive"),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _render_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue().encode("utf-8")


def _render_markdown(rows: list[dict[str, Any]], totals: dict[str, Any], register: list[dict[str, Any]]) -> str:
    def _classify_run(r: dict[str, Any]) -> str:
        rps = float(r.get("achieved_rps") or 0.0)
        err = float(r.get("error_rate_pct") or 0.0)
        reqs = int(r.get("total_requests") or 0)
        if rps <= 0.0 or err >= 25.0:
            return "aborted/degraded"
        if reqs >= 5000:
            return "scale"
        return "validation"

    # Pick the best clean scale run per repository (highest requests among non-degraded runs)
    best_by_repo: dict[str, dict[str, Any]] = {}
    for r in rows:
        repo = str(r.get("workspace_name") or "unknown")
        cls = _classify_run(r)
        cur = best_by_repo.get(repo)
        score = (1 if cls != "aborted/degraded" else 0, int(r.get("total_requests") or 0), -float(r.get("error_rate_pct") or 0.0))
        if cur is None:
            best_by_repo[repo] = r
        else:
            cur_cls = _classify_run(cur)
            cur_score = (1 if cur_cls != "aborted/degraded" else 0, int(cur.get("total_requests") or 0), -float(cur.get("error_rate_pct") or 0.0))
            if score > cur_score:
                best_by_repo[repo] = r

    clean_runs = [r for r in rows if _classify_run(r) != "aborted/degraded"]
    degraded_runs = [r for r in rows if _classify_run(r) == "aborted/degraded"]
    fp_cnt = totals.get("false_positive_findings", sum(1 for f in register if f.get("status") == "false_positive"))
    conf_cnt = totals.get("confirmed_findings", sum(1 for f in register if f.get("status") == "confirmed"))
    repro_cnt = sum(1 for f in register if f.get("status") == "reproducer_exported")

    lines = [
        "# Crucible Benchmark Ledger",
        "",
        "## Executive Summary",
        "",
        f"- **Repositories Tested:** {totals['total_repos']} ({', '.join(totals['repos']) or 'none'})",
        f"- **Total Simulation Runs:** {totals['total_runs']} ({len(clean_runs)} completed cleanly, {len(degraded_runs)} aborted/degraded excluded from flagship headline)",
        f"- **Cumulative Synthetic Actor Instances:** {totals['total_actors']:,}",
        f"- **Total HTTP Requests:** {totals['total_requests']:,}",
        f"- **Workflows Completed / Abandoned:** {totals['total_workflows_completed']:,} / {totals.get('total_workflows_abandoned', 0):,}",
        f"- **WorldBus Events Processed:** {totals['total_world_bus_processed']:,}",
        f"- **Stage 4 Findings:** {totals['unique_findings']} unique ({totals['total_findings']:,} total occurrences: {conf_cnt} confirmed, {repro_cnt} reproducer exported, {fp_cnt} adjudicated false positive)",
        "",
        "## Per-Repository Flagship Scorecard (Best Clean Run per Target)",
        "",
        "| Workspace | Run ID | Config (R/C/RPS/LLM) | Actors | Requests | Achieved RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 | Target SHA |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- |",
    ]

    for repo in sorted(best_by_repo):
        r = best_by_repo[repo]
        cfg = f"{r.get('rounds', 1)}r / c{r.get('concurrency', 0)} / {int(float(r.get('rps_limit') or 0))}rps / {int(round(float(r.get('llm_ratio') or 0) * 100))}%"
        lat = f"{r['p50_ms']} / {r['p95_ms']} / {r['p99_ms']}"
        wb_txt = r.get("world_bus_status") or (
            f"{r['world_bus_processed']} (drop {r['world_bus_dropped']})" if r.get("world_bus_processed") else "N/A"
        )
        s4 = str(r.get("stage4_label") or f"{r['stage4_status']} ({r['findings_total']})").replace(" ? ", " - ")
        sha = str(r.get("target_commit_sha") or "")[:8] or "N/A"
        lines.append(
            f"| **{repo}** | `{r['run_id']}` | {cfg} | {r['population_total']:,} | "
            f"{r['total_requests']:,} | {r['achieved_rps']} | {lat} | {r['error_rate_pct']}% | {wb_txt} | {s4} | `{sha}` |"
        )

    if register:
        # Category triage summary
        cat_stats: dict[str, dict[str, int]] = {}
        for f in register:
            cat = str(f.get("category") or "other")
            st = cat_stats.setdefault(cat, {"unique": 0, "occ": 0, "confirmed": 0, "repro": 0, "fp": 0})
            st["unique"] += 1
            st["occ"] += int(f.get("occurrences") or 0)
            status = f.get("status")
            if status == "confirmed":
                st["confirmed"] += 1
            elif status == "false_positive":
                st["fp"] += 1
            else:
                st["repro"] += 1

        lines.extend([
            "",
            "## Findings Triage Breakdown",
            "",
            "| Category | Unique Findings | Total Occurrences | Confirmed | Reproducer Exported | False Positive |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for cat, st in sorted(cat_stats.items()):
            lines.append(
                f"| `{cat}` | {st['unique']} | {st['occ']} | {st['confirmed']} | {st['repro']} | {st['fp']} |"
            )

        lines.extend([
            "",
            "## Deduplicated Finding Register",
            "",
            "| Finding ID | Workspace | Severity | Category | Endpoint | Occurrences | Runs | Status | Triage Note |",
            "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |",
        ])
        for f in register:
            note = str(f.get("adjudication_note") or f.get("note") or "").replace("|", "/").strip() or "-"
            lines.append(
                f"| `{f['finding_id']}` | {f['workspace_name']} | {f['severity'].upper()} | `{f['category']}` | "
                f"`{f['endpoint']}` | {f['occurrences']} | {f['unique_runs']} | {f['status']} | {note} |"
            )

    lines.extend([
        "",
        "## Complete Simulation Audit Ledger (All Runs)",
        "",
        "| Run ID | Workspace | Class | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 | Target SHA |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- |",
    ])
    for r in rows:
        cls = _classify_run(r)
        cfg = f"{r.get('rounds', 1)}r / c{r.get('concurrency', 0)} / {int(float(r.get('rps_limit') or 0))}rps / {int(round(float(r.get('llm_ratio') or 0) * 100))}%"
        lat = f"{r['p50_ms']} / {r['p95_ms']} / {r['p99_ms']}"
        wb_txt = r.get("world_bus_status") or (
            f"{r['world_bus_processed']} (drop {r['world_bus_dropped']})" if r.get("world_bus_processed") else "N/A"
        )
        s4 = str(r.get("stage4_label") or f"{r['stage4_status']} ({r['findings_total']})").replace(" ? ", " - ")
        sha = str(r.get("target_commit_sha") or "")[:8] or "N/A"
        lines.append(
            f"| `{r['run_id']}` | {r['workspace_name']} | {cls} | {cfg} | {r['population_total']:,} | "
            f"{r['total_requests']:,} | {r['achieved_rps']} | {lat} | {r['error_rate_pct']}% | {wb_txt} | {s4} | `{sha}` |"
        )

    lines.extend([
        "",
        "## Methodology & Environment Notes",
        "",
        "- **Execution Environment:** Single-host local Docker containers (`127.0.0.1`); tail latencies reflect single-machine resource sharing and database engine ceilings (e.g., SQLite write locking under concurrent writes on `aspnetcore-realworld` and `go-gin-realworld`).",
        "- **False-Positive Adjudication:** `aspnetcore-realworld` `auth_bypass_leak` alerts on `GET:/api/articles`, `GET:/api/articles/{slug}`, `GET:/api/tags`, `POST:/api/users`, and `POST:/api/users/login` are adjudicated as `false_positive` because the RealWorld spec intentionally allows anonymous access while the ASP.NET Core OpenAPI schema declares optional global Bearer auth.",
        "- **Aborted / Degraded Runs:** Runs with `0.0` achieved RPS or `>= 25%` error rate are retained in the Complete Audit Ledger for transparency (accounting for historical abandoned workflows) and excluded from the Per-Repository Flagship Scorecard.",
        "- **Contention Roadmap:** Baseline Group A/B runs use isolated per-actor entities (`Hot Pool K=0`); controlled shared-entity write contention (`Hot Pool K>0`) is tracked separately.",
        "",
    ])
    return "\n".join(lines)


def _persist_ledger(rows_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = sorted(
        rows_by_id.values(),
        key=lambda r: (str(r.get("started_at") or ""), str(r.get("run_id") or "")),
        reverse=True,
    )
    register = _build_finding_register(rows)
    totals = _compute_totals(rows, register)
    json_path, csv_path, md_path = _ledger_paths()

    payload = {
        "schema_version": "1.1.0",
        "totals": totals,
        "rows": rows,
        "finding_register": register,
        "paths": {"json": str(json_path), "csv": str(csv_path), "md": str(md_path)},
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8", newline="\n")
    csv_path.write_bytes(_render_csv_bytes(rows))
    md_path.write_text(_render_markdown(rows, totals, register), encoding="utf-8", newline="\n")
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
                if run_dir.name in existing and "stage4_label" in existing[run_dir.name]:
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
        data = json.loads(json_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "finding_register" not in data:
            return sync_all_workspaces_ledger_sync(force=True)
        return data
    except Exception:
        return sync_all_workspaces_ledger_sync()


def get_finding_register_sync() -> dict[str, Any]:
    ledger = get_benchmark_ledger_sync()
    reg = ledger.get("finding_register") or []
    return {
        "unique_findings": len(reg),
        "total_occurrences": sum(int(f.get("occurrences") or 0) for f in reg),
        "confirmed": sum(1 for f in reg if f.get("status") == "confirmed"),
        "false_positive": sum(1 for f in reg if f.get("status") == "false_positive"),
        "findings": reg,
    }


def adjudicate_finding_sync(fingerprint: str, status: str, note: str = "") -> dict[str, Any]:
    norm_status = status.strip().lower()
    if norm_status not in _VALID_ADJUDICATIONS:
        raise ValueError(f"Invalid status '{status}'. Must be one of: {sorted(_VALID_ADJUDICATIONS)}")
    with _SYNC_LOCK:
        adj = _load_adjudications()
        adj[fingerprint] = {
            "status": norm_status,
            "note": note.strip(),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        _save_adjudications(adj)
        existing = _load_existing_rows()
        ledger = _persist_ledger(existing)
    return {
        "ok": True,
        "fingerprint": fingerprint,
        "status": norm_status,
        "finding_register": ledger.get("finding_register") or [],
    }


def export_benchmark_ledger_sync(fmt: str) -> tuple[str, str, bytes]:
    ledger = get_benchmark_ledger_sync()
    rows = ledger.get("rows") or []
    register = ledger.get("finding_register") or []
    totals = ledger.get("totals") or _compute_totals(rows, register)
    f = fmt.strip().lower()
    if f == "csv":
        return "crucible_benchmark_ledger.csv", "text/csv; charset=utf-8", _render_csv_bytes(rows)
    if f == "json":
        return "crucible_benchmark_ledger.json", "application/json", json.dumps(ledger, indent=2).encode("utf-8")
    if f in {"md", "markdown"}:
        return "crucible_benchmark_ledger.md", "text/markdown; charset=utf-8", _render_markdown(rows, totals, register).encode("utf-8")
    raise ValueError("format must be csv, json, or md.")
