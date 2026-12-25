from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from crucible.verifier.invariant_runner import InvariantRunResult
from crucible.verifier.schemas import CheckSeverity, VerificationReport

SEVERITY_LABELS: dict[CheckSeverity, str] = {
    CheckSeverity.CRITICAL: "CRITICAL",
    CheckSeverity.HIGH: "HIGH",
    CheckSeverity.MEDIUM: "MEDIUM",
    CheckSeverity.LOW: "LOW",
    CheckSeverity.INFO: "INFO",
}


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _metric_values(k6_summary: dict[str, Any], name: str) -> dict[str, Any]:
    metrics = k6_summary.get("metrics")
    if not isinstance(metrics, dict):
        return {}
    entry = metrics.get(name)
    if isinstance(entry, dict):
        vals = entry.get("values")
        return vals if isinstance(vals, dict) else entry
    return {}


def render_markdown_report(
    report: VerificationReport,
    *,
    k6_summary: dict[str, Any] | None = None,
    invariant_result: InvariantRunResult | None = None,
    notes: list[str] | None = None,
) -> str:
    """Render a human-readable Markdown verification report (`report.md`)."""
    verdict = "PASSED" if report.passed else "FAILED"
    counts = report.counts_by_severity
    sorted_findings = report.sorted_findings()

    lines: list[str] = [
        f"# Crucible Verification Report — `{report.repo_name}`",
        "",
        f"**Verdict:** **{verdict}**",
        "",
        "## Run Overview",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| Run ID | `{_md_cell(report.run_id)}` |",
        f"| Target Base URL | `{_md_cell(report.target_base_url)}` |",
        f"| Verified At (UTC) | `{report.verified_at.strftime('%Y-%m-%d %H:%M:%S UTC')}` |",
        f"| Agent Trace Events | `{report.total_trace_events}` |",
        f"| Checks Executed | `{', '.join(report.checks_executed) or 'none'}` |",
        f"| Total Findings | `{len(report.findings)}` |",
        f"| Exported Reproducers | `{len(report.reproducer_paths)}` |",
        "",
        "## Severity Breakdown",
        "",
        "| Severity | Count |",
        "| :--- | ---: |",
        f"| CRITICAL | {counts.get('critical', 0)} |",
        f"| HIGH | {counts.get('high', 0)} |",
        f"| MEDIUM | {counts.get('medium', 0)} |",
        f"| LOW | {counts.get('low', 0)} |",
        f"| INFO | {counts.get('info', 0)} |",
        "",
    ]

    if isinstance(k6_summary, dict) and isinstance(k6_summary.get("metrics"), dict):
        reqs = _metric_values(k6_summary, "http_reqs")
        dur = _metric_values(k6_summary, "http_req_duration")
        failed = _metric_values(k6_summary, "http_req_failed")
        rate_5xx = _metric_values(k6_summary, "crucible_5xx_rate")

        total_reqs = int(reqs.get("count", 0) or 0)
        rps = float(reqs.get("rate", 0.0) or 0.0)
        avg_ms = float(dur.get("avg", 0.0) or 0.0)
        p50_ms = float(dur.get("med", dur.get("p(50)", 0.0)) or 0.0)
        p95_ms = float(dur.get("p(95)", 0.0) or 0.0)
        p99_ms = float(dur.get("p(99)", 0.0) or 0.0)
        err_rate = float(failed.get("rate", failed.get("value", 0.0)) or 0.0)
        r5xx = float(rate_5xx.get("rate", rate_5xx.get("value", 0.0)) or 0.0)
        engine_label = str(k6_summary.get("engine", "k6"))

        lines.extend(
            [
                f"## Background Load Summary (`{engine_label}`)",
                "",
                "| Metric | Value |",
                "| :--- | ---: |",
                f"| Total Requests | {total_reqs} |",
                f"| Throughput | {rps:.2f} req/s |",
                f"| Avg / p50 Latency | {avg_ms:.2f} ms / {p50_ms:.2f} ms |",
                f"| p95 / p99 Latency | {p95_ms:.2f} ms / {p99_ms:.2f} ms |",
                f"| Error Rate (4xx+5xx) | {err_rate * 100:.2f}% |",
                f"| 5xx Rate | {r5xx * 100:.2f}% |",
                "",
            ]
        )

    lines.extend(
        [
            "## Domain Invariants Summary",
            "",
            "| Metric | Count |",
            "| :--- | ---: |",
            f"| Evaluated | {report.invariants_evaluated} |",
            f"| Passed | {report.invariants_passed} |",
            f"| Failed | {report.invariants_failed} |",
        ]
    )
    if invariant_result is not None:
        lines.append(f"| Skipped (Unapproved) | {invariant_result.skipped_unapproved_count} |")
        lines.append(f"| Skipped (No Matching Traffic) | {invariant_result.skipped_no_data_count} |")
    lines.append("")

    lines.extend(["## Findings", ""])
    if not sorted_findings:
        lines.extend(["No failures or anomalies detected in this run.", ""])
    else:
        lines.extend(
            [
                "| ID | Severity | Category | Endpoint | Agent | Title |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for f in sorted_findings:
            lines.append(
                f"| `{_md_cell(f.id)}` "
                f"| **{SEVERITY_LABELS.get(f.severity, f.severity.value.upper())}** "
                f"| `{_md_cell(f.category.value)}` "
                f"| `{_md_cell(f.endpoint_id or '-')}` "
                f"| `{_md_cell(f.agent_id or '-')}` "
                f"| {_md_cell(f.title)} |"
            )
        lines.append("")

        for f in sorted_findings:
            lines.extend(
                [
                    f"### `{f.id}` — {f.title}",
                    "",
                    f"- **Severity:** `{f.severity.value}` | **Category:** `{f.category.value}`",
                ]
            )
            if f.endpoint_id:
                lines.append(f"- **Endpoint:** `{f.endpoint_id}`")
            if f.agent_id:
                steps_str = ", ".join(str(s) for s in f.step_indices) if f.step_indices else "-"
                lines.append(f"- **Agent:** `{f.agent_id}` (trace steps: `{steps_str}`)")
            if f.attack_type:
                lines.append(f"- **Attack Class:** `{f.attack_type}`")
            if f.invariant_id:
                lines.append(f"- **Invariant ID:** `{f.invariant_id}`")
            lines.extend(["", f.description, ""])
            if f.evidence:
                evidence_json = json.dumps(f.evidence, indent=2, default=str)
                lines.extend(["```json", evidence_json, "```", ""])

    if report.reproducer_paths:
        lines.extend(["## Exported Minimal Reproducers", ""])
        py_files = [p for p in report.reproducer_paths if p.endswith(".py")]
        sh_files = [p for p in report.reproducer_paths if p.endswith(".sh")]

        for rel_path in report.reproducer_paths:
            lines.append(f"- `{rel_path}`")
        lines.append("")

        if py_files:
            lines.extend(
                [
                    "Run regression tests against the target server:",
                    "",
                    "```bash",
                    f"CRUCIBLE_TARGET_URL={report.target_base_url} pytest -v reproducers/",
                    "```",
                    "",
                ]
            )
        if sh_files:
            lines.extend(
                [
                    "Or execute an individual curl reproducer:",
                    "",
                    "```bash",
                    f"CRUCIBLE_TARGET_URL={report.target_base_url} bash {sh_files[0]}",
                    "```",
                    "",
                ]
            )

    if notes:
        lines.extend(["## Notes", ""])
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_markdown_report(
    report: VerificationReport,
    output_path: Path,
    *,
    k6_summary: dict[str, Any] | None = None,
    invariant_result: InvariantRunResult | None = None,
    notes: list[str] | None = None,
) -> Path:
    """Render and write `report.md` to disk."""
    markdown = render_markdown_report(
        report,
        k6_summary=k6_summary,
        invariant_result=invariant_result,
        notes=notes,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown, encoding="utf-8")
    return output_path