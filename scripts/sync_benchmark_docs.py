#!/usr/bin/env python3
"""Generate and validate docs/BENCHMARKS.md and README.md benchmark sections from benchmarks/ledger.json."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = ROOT / "benchmarks" / "ledger.json"
BENCHMARKS_MD = ROOT / "docs" / "BENCHMARKS.md"
README_MD = ROOT / "README.md"

START_MARKER = "<!-- BENCHMARK:START -->"
END_MARKER = "<!-- BENCHMARK:END -->"


def validate_ledger(data: dict) -> list[str]:
    errors: list[str] = []
    if not data.get("protocol_version"):
        errors.append("Missing protocol_version")
    if not data.get("crucible_commit_sha") or len(str(data["crucible_commit_sha"])) < 7:
        errors.append("Missing crucible_commit_sha")

    runs = data.get("runs") or []
    reg = data.get("finding_register") or []
    totals = data.get("totals") or {}

    seen_ids: set[str] = set()
    for r in runs:
        rid = r.get("run_id")
        if not rid:
            errors.append("Run missing run_id")
            continue
        if rid in seen_ids:
            errors.append(f"Duplicate run_id: {rid}")
        seen_ids.add(rid)
        if not r.get("target_commit_sha"):
            errors.append(f"{rid}: missing target_commit_sha")
        reqs = int(r.get("total_requests") or 0)
        rps = r.get("achieved_rps")
        if reqs > 0 and rps is not None and float(rps) <= 0.0:
            errors.append(f"{rid}: achieved_rps must be null (not 0.0) when unmeasured")
        wf = r.get("workflows") or {}
        if int(wf.get("started") or 0) > 0 and int(wf.get("completed") or 0) > int(wf.get("started") or 0):
            errors.append(f"{rid}: workflows.completed exceeds workflows.started")

    for fid in (data.get("flagship_run_ids") or []):
        if fid not in seen_ids:
            errors.append(f"flagship_run_id '{fid}' does not resolve to any run")

    if int(totals.get("total_runs") or 0) != len(runs):
        errors.append("totals.total_runs does not match len(runs)")
    if int(totals.get("total_requests") or 0) != sum(int(r.get("total_requests") or 0) for r in runs):
        errors.append("totals.total_requests does not match sum of run requests")

    f_tot = totals.get("findings") or {}
    if int(f_tot.get("unique_findings") or 0) != len(reg):
        errors.append("totals.findings.unique_findings does not match len(finding_register)")
    if int(f_tot.get("observations") or 0) != sum(int(f.get("occurrences") or 0) for f in reg):
        errors.append("totals.findings.observations does not match sum of finding occurrences")

    for f in reg:
        if f.get("status") == "confirmed" and not f.get("validation_evidence"):
            errors.append(f"{f.get('finding_id')}: confirmed defect missing validation_evidence")

    return errors


def _fmt_rps(run: dict) -> str:
    return "N/A (unmeasured)" if run.get("achieved_rps") is None else f"{run['achieved_rps']}"


def _fmt_cfg(run: dict) -> str:
    c = run["config"]
    return f"{c['rounds']}r / c{c['concurrency']} / {c['rps_limit']}rps / {int(round(c['llm_ratio'] * 100))}%"


def _fmt_s4_post(run: dict) -> str:
    v = run["verification"]
    pc = v["post_triage_counts"]
    fp = int(v.get("adjudicated_false_positives") or 0)
    fp_note = f", {fp} fp" if fp else ""
    return f"{v['post_triage_status']} ({pc['critical']}c/{pc['high']}h/{pc['warn']}w{fp_note})"


def _fmt_s4_raw(run: dict) -> str:
    v = run["verification"]
    rc = v["raw_counts"]
    return f"{v['raw_status']} ({rc['critical']}c/{rc['high']}h/{rc['warn']}w)"


def render_readme_block(data: dict) -> str:
    t = data["totals"]
    ft = t["findings"]
    runs_by_id = {r["run_id"]: r for r in data["runs"]}
    flagships = [runs_by_id[rid] for rid in data["flagship_run_ids"] if rid in runs_by_id]

    lines = [
        START_MARKER,
        f"<!-- Auto-generated from benchmarks/ledger.json | Protocol v{data['protocol_version']} | Crucible {data['crucible_commit_sha'][:8]} | {data['generated_at']} -->",
        "",
        f"Auto-synced from [`benchmarks/ledger.json`](benchmarks/ledger.json) (Protocol v{data['protocol_version']}, Crucible commit `{data['crucible_commit_sha'][:8]}`). See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) for the complete {t['total_runs']}-run audit log and [`docs/BENCHMARK_METHODOLOGY.md`](docs/BENCHMARK_METHODOLOGY.md) for protocol rules.",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| **Repositories Tested** | **{t['repositories_tested']}** ({t['external_repositories']} external open-source backends + {t['internal_repositories']} reference apps) |",
        f"| **Total Simulation Runs** | **{t['total_runs']}** ({t['completed_runs']} `COMPLETED`, {t['degraded_runs']} `DEGRADED`, {t['aborted_runs']} `ABORTED`) |",
        f"| **Cumulative HTTP Requests** | **{t['total_requests']:,}** across **{t['cumulative_actors']:,}** synthetic actor instances |",
        f"| **Workflows Completed / Abandoned** | **{t['workflows_completed']:,}** / **{t['workflows_abandoned']:,}** (WorldBus events processed: **{t['world_bus_events_processed']:,}**) |",
        f"| **Stage 4 Findings Lifecycle** | **{ft['unique_findings']}** unique ({ft['observations']:,} observations) -> **{ft['reproducers_generated']}** reproducers exported, **{ft['false_positives']}** adjudicated false positives, **{ft['confirmed_defects']}** confirmed defects (execution validation pending) |",
        "",
        "### Track B -- Representative Scale & Capability Runs (Per Target)",
        "",
        "> **Comparability Note:** These flagship runs use workload configurations tailored to each application's architecture and single-host Docker limits (rounds, concurrency, and RPS caps vary). Treat this table as **capability & scale evidence**, not an apples-to-apples speed ranking. Controlled Track A parity runs and Hot Pool `K > 0` contention benchmarks are defined in [`docs/BENCHMARK_METHODOLOGY.md`](docs/BENCHMARK_METHODOLOGY.md).",
        "",
        "| Repository | Run ID | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 (ms) | Err % | WorldBus | Stage 4 (Raw) | Stage 4 (Post-Triage) | Target SHA |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |",
    ]
    for r in flagships:
        lat = f"{r['latency_ms']['p50']} / {r['latency_ms']['p95']}"
        lines.append(
            f"| **{r['workspace_name']}** | `{r['run_id']}` | {_fmt_cfg(r)} | {r['actors']:,} | "
            f"{r['total_requests']:,} | {_fmt_rps(r)} | {lat} | {r['error_rate_pct']}% | "
            f"{r['world_bus']['summary']} | {_fmt_s4_raw(r)} | {_fmt_s4_post(r)} | `{r['target_commit_sha'][:8]}` |"
        )
    lines.extend(["", END_MARKER])
    return "\n".join(lines)


def render_benchmarks_md(data: dict) -> str:
    t = data["totals"]
    ft = t["findings"]
    env = data["environment"]
    runs_by_id = {r["run_id"]: r for r in data["runs"]}
    flagships = [runs_by_id[rid] for rid in data["flagship_run_ids"] if rid in runs_by_id]
    reg = data["finding_register"]

    lines = [
        "# Crucible Benchmark Results",
        "",
        f"> **Auto-generated** from [`benchmarks/ledger.json`](../benchmarks/ledger.json) | **Protocol:** v{data['protocol_version']} | **Crucible SHA:** `{data['crucible_commit_sha']}` | **Generated:** `{data['generated_at']}`",
        "",
        "## Executive Summary",
        "",
        f"- **Repositories Tested:** {t['repositories_tested']} ({t['external_repositories']} independently maintained external targets + {t['internal_repositories']} internal reference apps: {', '.join(t['repositories'])})",
        f"- **Total Simulation Runs:** {t['total_runs']} (`COMPLETED`: {t['completed_runs']}, `DEGRADED`: {t['degraded_runs']}, `ABORTED`: {t['aborted_runs']})",
        f"- **Cumulative Synthetic Actor Instances:** {t['cumulative_actors']:,}",
        f"- **Total HTTP Requests:** {t['total_requests']:,}",
        f"- **Workflows Completed / Abandoned:** {t['workflows_completed']:,} / {t['workflows_abandoned']:,}",
        f"- **WorldBus Events Processed:** {t['world_bus_events_processed']:,}",
        "",
        "## Execution Environment",
        "",
        "| Field | Recorded Value |",
        "| :--- | :--- |",
        f"| **Topology** | {env['topology']} |",
        f"| **Host OS / Arch** | `{env['os']}` ({env['machine']}) |",
        f"| **CPU** | {env['cpu_model']} ({env['cpu_logical_cores']} logical cores) |",
        f"| **System RAM** | {env['ram_gb']} GB |" if env.get("ram_gb") else "| **System RAM** | unavailable |",
        f"| **Python** | `{env['python_version']}` |",
        f"| **Docker** | `{env['docker_version']}` |",
        f"| **Crucible Commit** | `{data['crucible_commit_sha']}` |",
        "",
        "## Track B -- Representative Scale & Capability Scorecard (Best `COMPLETED` Run per Target)",
        "",
        "> Configurations intentionally vary across targets (`rounds`, `concurrency`, `rps_limit`) to explore architecture limits. Do not read this table as a normalized framework speed benchmark. See [`BENCHMARK_METHODOLOGY.md`](BENCHMARK_METHODOLOGY.md) for the standardized Track A protocol.",
        "",
        "| Workspace | Run ID | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 (Raw) | Stage 4 (Post-Triage) | Target SHA |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |",
    ]
    for r in flagships:
        lat = f"{r['latency_ms']['p50']} / {r['latency_ms']['p95']} / {r['latency_ms']['p99']}"
        lines.append(
            f"| **{r['workspace_name']}** | `{r['run_id']}` | {_fmt_cfg(r)} | {r['actors']:,} | "
            f"{r['total_requests']:,} | {_fmt_rps(r)} | {lat} | {r['error_rate_pct']}% | "
            f"{r['world_bus']['summary']} | {_fmt_s4_raw(r)} | {_fmt_s4_post(r)} | `{r['target_commit_sha'][:8]}` |"
        )

    lines.extend([
        "",
        "## Stage 4 Finding Lifecycle & Triage Breakdown",
        "",
        "Crucible separates **anomaly detection** from **defect confirmation**: an exported reproducer is not counted as a confirmed bug until executed and independently verified.",
        "",
        "| Lifecycle Stage | Count | Meaning |",
        "| :--- | ---: | :--- |",
        f"| **Observations** | {ft['observations']:,} | Raw anomaly occurrences recorded across all {t['total_runs']} runs |",
        f"| **Unique Findings** | {ft['unique_findings']} | Deduplicated by `(workspace, category, endpoint)` |",
        f"| **Reproducers Generated** | {ft['reproducers_generated']} | Minimal `curl`/`pytest` scripts exported |",
        f"| **Reproducers Executed** | {ft['reproducers_executed']} | Automated isolated execution runs completed |",
        f"| **Confirmed Defects** | {ft['confirmed_defects']} | Independently reproduced invariant violations |",
        f"| **Adjudicated False Positives** | {ft['false_positives']} | Verified invalid alerts retained as regression cases |",
        f"| **Pending Validation** | {ft['pending_validation']} | Exported reproducers awaiting isolated execution |",
        "",
    ])

    cat_stats: dict[str, dict[str, int]] = {}
    for f in reg:
        st = cat_stats.setdefault(f["category"], {"u": 0, "o": 0, "c": 0, "p": 0, "fp": 0})
        st["u"] += 1
        st["o"] += f["occurrences"]
        if f["status"] == "confirmed":
            st["c"] += 1
        elif f["status"] == "false_positive":
            st["fp"] += 1
        else:
            st["p"] += 1

    lines.extend([
        "| Category | Unique Findings | Total Occurrences | Confirmed | Pending Validation | False Positive |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for cat, st in sorted(cat_stats.items()):
        lines.append(f"| `{cat}` | {st['u']} | {st['o']} | {st['c']} | {st['p']} | {st['fp']} |")

    lines.extend([
        "",
        "## Deduplicated Finding Register",
        "",
        "| Finding ID | Workspace | Severity | Category | Endpoint | Occurrences | Runs | Repro Exported | Status | Triage Note |",
        "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | :---: | :--- | :--- |",
    ])
    for f in reg:
        note = f["triage_note"].replace("|", "/") or "-"
        repro_flag = "yes" if f["reproducer_generated"] else "no"
        lines.append(
            f"| `{f['finding_id']}` | {f['workspace_name']} | {f['severity']} | `{f['category']}` | "
            f"`{f['endpoint']}` | {f['occurrences']} | {f['unique_runs']} | {repro_flag} | {f['status']} | {note} |"
        )

    lines.extend([
        "",
        f"## Complete {t['total_runs']}-Run Simulation Audit Ledger",
        "",
        "All runs -- including `ABORTED` and `DEGRADED` experiments -- are preserved verbatim. Runs where requests were sent before throughput calculation flushed store `null` (`N/A (unmeasured)`) instead of a misleading `0.0` RPS.",
        "",
        "| Run ID | Workspace | Exec Status | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 (Raw) | Stage 4 (Post-Triage) | Target SHA |",
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |",
    ])
    for r in data["runs"]:
        lat = f"{r['latency_ms']['p50']} / {r['latency_ms']['p95']} / {r['latency_ms']['p99']}"
        lines.append(
            f"| `{r['run_id']}` | {r['workspace_name']} | `{r['execution_status']}` | {_fmt_cfg(r)} | {r['actors']:,} | "
            f"{r['total_requests']:,} | {_fmt_rps(r)} | {lat} | {r['error_rate_pct']}% | "
            f"{r['world_bus']['summary']} | {_fmt_s4_raw(r)} | {_fmt_s4_post(r)} | `{r['target_commit_sha'][:8]}` |"
        )

    lines.extend([
        "",
        "## Key Caveats & Observations",
        "",
        "- **ASP.NET Core False Positives (`FINDING-001`-`FINDING-005`):** Adjudicated as `false_positive` because the RealWorld API spec allows anonymous access on those 5 endpoints while the ASP.NET OpenAPI spec attaches an optional global `Authorization` security scheme. Raw vs. Post-Triage verdicts are shown side-by-side above.",
        "- **Spring PetClinic Variance:** High throughput (`100.11 RPS`, `69.34 ms` p95 at 8,000 actors) reflects warmed JVM + PostgreSQL execution; earlier 100-actor and aborted 5,000-actor runs exhibited multi-second cold-start/contention spikes (`760 ms`-`19,064 ms` p95) and remain visible in the full log.",
        "- **WorldBus Accounting:** On `jhipster-sample-app` (`sim_20261231_231738`), `52,493 / 52,499` events were processed with `0` drops; the remaining 6 events were in-flight/queued at shutdown.",
        "- **Shared-Entity Contention (`Hot Pool K`):** All 52 runs above executed with isolated per-actor entities (`Hot Pool K = 0`). Controlled contention experiments (`K = 1, 10, 50, 100`) are tracked separately.",
        "",
    ])
    return "\n".join(lines)


def update_readme(readme_text: str, block: str) -> str:
    pattern = re.compile(re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER), flags=re.S)
    if not pattern.search(readme_text):
        raise RuntimeError(f"README.md is missing {START_MARKER} ... {END_MARKER} markers")
    return pattern.sub(lambda _: block, readme_text, count=1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync or check benchmark docs against benchmarks/ledger.json")
    parser.add_argument("--check", action="store_true", help="Fail if ledger gates fail or docs are stale")
    args = parser.parse_args()

    data = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    errs = validate_ledger(data)
    if errs:
        print("BENCHMARK LEDGER VALIDATION FAILED:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 1

    expected_bench = render_benchmarks_md(data)
    readme_cur = README_MD.read_text(encoding="utf-8")
    expected_readme = update_readme(readme_cur, render_readme_block(data))

    if " ? " in expected_bench or " ? " in expected_readme:
        print("Encoding integrity gate failed: detected literal ' ? ' artifact", file=sys.stderr)
        return 1

    if args.check:
        cur_bench = BENCHMARKS_MD.read_text(encoding="utf-8") if BENCHMARKS_MD.is_file() else ""
        stale = []
        if cur_bench.replace("\r\n", "\n") != expected_bench.replace("\r\n", "\n"):
            stale.append("docs/BENCHMARKS.md")
        if readme_cur.replace("\r\n", "\n") != expected_readme.replace("\r\n", "\n"):
            stale.append("README.md")
        if stale:
            print(f"STALE DOCS (run `python scripts/sync_benchmark_docs.py`): {', '.join(stale)}", file=sys.stderr)
            return 1
        print(f"[OK] Ledger integrity gates passed & docs in sync ({len(data['runs'])} runs, {data['totals']['total_requests']:,} reqs)")
        return 0

    BENCHMARKS_MD.parent.mkdir(parents=True, exist_ok=True)
    BENCHMARKS_MD.write_text(expected_bench, encoding="utf-8", newline="\n")
    README_MD.write_text(expected_readme, encoding="utf-8", newline="\n")
    print(f"[OK] Regenerated docs/BENCHMARKS.md and synced README.md ({len(data['runs'])} runs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
