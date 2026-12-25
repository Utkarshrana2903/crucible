from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from crucible.config import CrucibleSettings, get_settings
from crucible.core.graph_schema import CanonicalAPIGraph
from crucible.core.trace_schema import read_trace_events
from crucible.verifier.invariant_runner import (
    InvariantRunResult,
    load_invariants_yaml,
    run_domain_invariants,
)
from crucible.verifier.reporter import write_markdown_report
from crucible.verifier.reproducer import export_reproducers
from crucible.verifier.schemas import VerificationReport
from crucible.verifier.universal_checks import (
    UniversalCheckConfig,
    run_universal_checks,
)


@dataclass(slots=True)
class VerifyRunResult:
    """Complete summary and artifact paths produced by Stage 4 verification."""

    report: VerificationReport
    run_dir: Path
    verification_json_path: Path
    report_md_path: Path
    reproducers_dir: Path
    reproducer_paths: list[Path] = field(default_factory=list)
    invariant_result: InvariantRunResult | None = None
    notes: list[str] = field(default_factory=list)


def resolve_run_dir(runs_dir: Path, run_id: str | None = None) -> Path:
    """Locate a specific run directory or automatically select the latest run."""
    if not runs_dir.is_dir():
        raise FileNotFoundError(
            f"No runs directory found at {runs_dir}. Run `crucible run` first."
        )

    if run_id:
        candidate = runs_dir / run_id
        if not candidate.is_dir():
            raise FileNotFoundError(f"Run directory not found: {candidate}")
        return candidate

    subdirs = [p for p in runs_dir.iterdir() if p.is_dir()]
    if not subdirs:
        raise FileNotFoundError(
            f"No run folders found in {runs_dir}. Run `crucible run` first."
        )

    with_traces = [p for p in subdirs if (p / "traces.jsonl").is_file()]
    pool = with_traces or subdirs
    # Timestamp run IDs (YYYYMMDD_HHMMSS) sort chronologically by name
    pool.sort(key=lambda p: (p.name, p.stat().st_mtime))
    return pool[-1]


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def run_verify_pipeline(
    repo_path: Path,
    *,
    run_id: str | None = None,
    include_unapproved: bool = False,
    skip_reproducers: bool = False,
    check_config: UniversalCheckConfig | None = None,
    settings: CrucibleSettings | None = None,
    templates_dir: Path | None = None,
) -> VerifyRunResult:
    """Evaluate universal + domain invariants for a run and export minimal reproducers and report.md."""
    cfg = settings or get_settings()
    resolved_repo = repo_path.resolve()
    workspace = cfg.workspace_path(resolved_repo)

    graph_path = workspace / "api_graph.json"
    if not graph_path.is_file():
        raise FileNotFoundError(
            f"Missing {graph_path}. Run `crucible discover --repo {resolved_repo}` first."
        )

    runs_dir = workspace / "runs"
    run_dir = resolve_run_dir(runs_dir, run_id=run_id)
    traces_path = run_dir / "traces.jsonl"
    if not traces_path.is_file():
        raise FileNotFoundError(f"Missing agent trace log: {traces_path}")

    graph = CanonicalAPIGraph.load_json(graph_path)
    events = read_trace_events(traces_path)
    k6_summary = _load_optional_json(run_dir / "k6_summary.json")
    run_meta = _load_optional_json(run_dir / "run_meta.json")

    effective_run_id = (
        str(run_meta["run_id"])
        if run_meta and run_meta.get("run_id")
        else run_dir.name
    )
    target_url = (
        str(run_meta["target_base_url"])
        if run_meta and run_meta.get("target_base_url")
        else graph.metadata.target_base_url
    ).rstrip("/")

    notes: list[str] = []
    if k6_summary is None:
        notes.append("No k6_summary.json found for this run — skipped background load threshold checks.")

    # 1. Zero-config universal checks
    univ_findings, checks_executed = run_universal_checks(
        events,
        graph,
        k6_summary=k6_summary,
        config=check_config,
    )

    # 2. AST-sandboxed domain invariants (.crucible/invariants.yaml)
    invariants_path = workspace / "invariants.yaml"
    if invariants_path.is_file():
        invariants = load_invariants_yaml(invariants_path)
    else:
        invariants = list(graph.candidate_invariants)

    inv_result = run_domain_invariants(
        events,
        invariants,
        k6_summary=k6_summary,
        include_unapproved=include_unapproved,
    )
    checks_executed.append("domain_invariants")

    if inv_result.skipped_unapproved_count > 0:
        notes.append(
            f"Skipped {inv_result.skipped_unapproved_count} unapproved draft invariant(s) in invariants.yaml "
            f"(set `approved: true` or pass `--include-unapproved`)."
        )

    all_findings = univ_findings + inv_result.findings

    # 3. Delta-stripped minimal reproducers (curl + pytest)
    reproducers_dir = run_dir / "reproducers"
    reproducer_paths: list[Path] = []
    if skip_reproducers:
        notes.append("Reproducer export skipped (--skip-reproducers).")
    else:
        reproducer_paths = export_reproducers(
            all_findings,
            events,
            reproducers_dir,
            graph=graph,
            target_base_url=target_url,
            templates_dir=templates_dir,
        )

    rel_repro_paths = [
        p.relative_to(run_dir).as_posix() for p in reproducer_paths
    ]

    report = VerificationReport(
        run_id=effective_run_id,
        repo_name=graph.metadata.repo_name,
        target_base_url=target_url,
        total_trace_events=len(events),
        checks_executed=checks_executed,
        findings=all_findings,
        invariants_evaluated=inv_result.evaluated_count,
        invariants_passed=inv_result.passed_count,
        invariants_failed=inv_result.failed_count,
        reproducer_paths=rel_repro_paths,
    )

    verification_json_path = run_dir / "verification.json"
    report.save_json(verification_json_path)

    report_md_path = run_dir / "report.md"
    write_markdown_report(
        report,
        report_md_path,
        k6_summary=k6_summary,
        invariant_result=inv_result,
        notes=notes,
    )

    return VerifyRunResult(
        report=report,
        run_dir=run_dir,
        verification_json_path=verification_json_path,
        report_md_path=report_md_path,
        reproducers_dir=reproducers_dir,
        reproducer_paths=reproducer_paths,
        invariant_result=inv_result,
        notes=notes,
    )