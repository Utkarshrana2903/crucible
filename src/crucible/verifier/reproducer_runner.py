"""Isolated reproducer execution engine and ground-truth benchmark scorer."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from crucible.verifier.schemas import VerificationReport


class ReproducerExecutionOutcome(BaseModel):
    """Structured result of executing a single exported pytest reproducer in isolation."""

    reproducer_file: str
    finding_id: str | None = None
    category: str | None = None
    endpoint_id: str | None = None
    executed: bool = True
    outcome: str  # confirmed | not_reproduced | inconclusive
    exit_code: int
    duration_ms: float
    failure_excerpt: str = ""


class ReproductionValidationSummary(BaseModel):
    """Aggregated validation results persisted to reproduction_result.json."""

    executed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    target_url: str
    reproducers_found: int = 0
    reproducers_executed: int = 0
    confirmed: int = 0
    not_reproduced: int = 0
    inconclusive: int = 0
    outcomes: list[ReproducerExecutionOutcome] = Field(default_factory=list)


def _parse_reproducer_header(path: Path) -> tuple[str | None, str | None, str | None]:
    head = "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[:12])
    fid = m.group(1).strip() if (m := re.search(r"Finding ID:\s*(.+)", head)) else None
    cat = m.group(1).strip() if (m := re.search(r"Category:\s*([^\s(]+)", head)) else None
    ep = m.group(1).strip() if (m := re.search(r"Endpoint:\s*(.+)", head)) else None
    return fid, cat, ep


def _extract_failure_excerpt(stdout: str, stderr: str) -> str:
    combined = (stdout + "\n" + stderr).strip()
    for line in combined.splitlines():
        if line.startswith("E   ") or "AssertionError" in line:
            return line.strip()[:260]
    lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    return lines[-1][:260] if lines else ""


def execute_reproducers(
    reproducers_dir: Path,
    target_url: str,
    *,
    timeout_seconds: float = 30.0,
    reset_url: str | None = None,
    reset_payload: dict[str, Any] | None = None,
    output_path: Path | None = None,
) -> ReproductionValidationSummary:
    """Execute exported pytest reproducers in isolated subprocesses against a target URL.

    Semantics:
    - Reproducer pytest PASSES (exit 0) -> backend upheld the safety assertion -> `not_reproduced`
    - Reproducer pytest FAILS its safety assertion (exit 1) -> defect reproduced -> `confirmed`
    - Setup failure, timeout, or runner error -> `inconclusive`
    """
    summary = ReproductionValidationSummary(target_url=target_url.rstrip("/"))
    if not reproducers_dir.is_dir():
        return summary

    files = sorted(reproducers_dir.glob("test_repro_*.py"))
    summary.reproducers_found = len(files)

    env = dict(os.environ)
    env["CRUCIBLE_TARGET_URL"] = target_url.rstrip("/")

    for repro_file in files:
        fid, cat, ep = _parse_reproducer_header(repro_file)

        if reset_url:
            try:
                httpx.post(reset_url, json=reset_payload or {}, timeout=5.0)
            except Exception:
                pass

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "--tb=short", "-o", "addopts=", str(repro_file)],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            excerpt = _extract_failure_excerpt(proc.stdout, proc.stderr)
            combined = proc.stdout + "\n" + proc.stderr

            if proc.returncode == 0:
                outcome = "not_reproduced"
                summary.not_reproduced += 1
            elif proc.returncode == 1 and "Login setup failed" not in combined and "Could not extract access token" not in combined:
                outcome = "confirmed"
                summary.confirmed += 1
            else:
                outcome = "inconclusive"
                summary.inconclusive += 1

            summary.reproducers_executed += 1
            summary.outcomes.append(
                ReproducerExecutionOutcome(
                    reproducer_file=repro_file.name,
                    finding_id=fid,
                    category=cat,
                    endpoint_id=ep,
                    executed=True,
                    outcome=outcome,
                    exit_code=proc.returncode,
                    duration_ms=dur_ms,
                    failure_excerpt=excerpt,
                )
            )
        except subprocess.TimeoutExpired:
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            summary.reproducers_executed += 1
            summary.inconclusive += 1
            summary.outcomes.append(
                ReproducerExecutionOutcome(
                    reproducer_file=repro_file.name,
                    finding_id=fid,
                    category=cat,
                    endpoint_id=ep,
                    executed=True,
                    outcome="inconclusive",
                    exit_code=124,
                    duration_ms=dur_ms,
                    failure_excerpt=f"Timed out after {timeout_seconds}s",
                )
            )

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(summary.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")

    return summary


def evaluate_ground_truth(
    report: VerificationReport,
    validation: ReproductionValidationSummary,
    ground_truth_path: Path,
) -> dict[str, Any]:
    """Score Precision, Recall, F1, and Confirmed Reproduction Rate against ground_truth.json."""
    gt = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    defects = gt.get("defects") or []

    confirmed_ids = {o.finding_id for o in validation.outcomes if o.outcome == "confirmed" and o.finding_id}
    matched_finding_ids: set[str] = set()
    per_defect: list[dict[str, Any]] = []

    for d in defects:
        exp_cat = d["expected_category"]
        exp_ep = d["expected_endpoint"]
        exp_inv = d.get("expected_invariant_id")

        matches = [
            f
            for f in report.findings
            if f.category.value == exp_cat
            and f.endpoint_id == exp_ep
            and (not exp_inv or (f.invariant_id or f.evidence.get("invariant_id")) == exp_inv)
        ]
        detected = bool(matches)
        confirmed = any(f.id in confirmed_ids for f in matches)
        for f in matches:
            matched_finding_ids.add(f.id)

        per_defect.append({
            "defect_id": d["defect_id"],
            "name": d["name"],
            "expected_category": exp_cat,
            "expected_endpoint": exp_ep,
            "detected": detected,
            "confirmed": confirmed,
            "matched_finding_ids": [f.id for f in matches],
        })

    # Ignore non-functional latency advisories when grading functional defect precision
    functional_findings = [
        f for f in report.findings if f.category.value not in {"latency_spike"}
    ]
    tp = sum(1 for d in per_defect if d["detected"])
    fn = len(per_defect) - tp
    fp = sum(1 for f in functional_findings if f.id not in matched_finding_ids)
    confirmed_tp = sum(1 for d in per_defect if d["confirmed"])

    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 1.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 1.0
    f1 = round((2 * precision * recall) / (precision + recall), 4) if (precision + recall) > 0 else 0.0
    repro_rate = round(confirmed_tp / len(per_defect), 4) if per_defect else 0.0

    return {
        "benchmark_id": gt.get("benchmark_id"),
        "total_seeded_defects": len(per_defect),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "confirmed_defects": confirmed_tp,
        "reproduction_rate": repro_rate,
        "per_defect": per_defect,
    }
