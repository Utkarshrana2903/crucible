from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class CheckSeverity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingCategory(StrEnum):
    UNHANDLED_5XX = "unhandled_5xx"
    NETWORK_ERROR = "network_error"
    AUTH_BYPASS_LEAK = "auth_bypass_leak"
    SCHEMA_DRIFT = "schema_drift"
    LATENCY_SPIKE = "latency_spike"
    LOAD_THRESHOLD = "load_threshold"
    BROKEN_IDEMPOTENCY = "broken_idempotency"
    DOMAIN_INVARIANT = "domain_invariant"


SEVERITY_RANK: dict[CheckSeverity, int] = {
    CheckSeverity.CRITICAL: 0,
    CheckSeverity.HIGH: 1,
    CheckSeverity.MEDIUM: 2,
    CheckSeverity.LOW: 3,
    CheckSeverity.INFO: 4,
}


class VerificationFinding(BaseModel):
    """A single grouped failure or anomaly detected during Stage 4 verification."""

    id: str
    category: FindingCategory
    severity: CheckSeverity
    title: str
    description: str
    endpoint_id: str | None = None
    agent_id: str | None = None
    attack_type: str | None = None
    step_indices: list[int] = Field(default_factory=list)
    invariant_id: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class VerificationReport(BaseModel):
    """Complete Stage 4 verification output saved to `.crucible/runs/<run_id>/verification.json`."""

    schema_version: str = "1.0.0"
    run_id: str
    repo_name: str
    target_base_url: str
    verified_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    total_trace_events: int = 0
    checks_executed: list[str] = Field(default_factory=list)
    findings: list[VerificationFinding] = Field(default_factory=list)
    invariants_evaluated: int = 0
    invariants_passed: int = 0
    invariants_failed: int = 0
    reproducer_paths: list[str] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        """A run passes verification when zero CRITICAL or HIGH findings exist."""
        return not any(
            f.severity in {CheckSeverity.CRITICAL, CheckSeverity.HIGH}
            for f in self.findings
        )

    @property
    def counts_by_severity(self) -> dict[str, int]:
        counts: Counter[str] = Counter(f.severity.value for f in self.findings)
        return {sev.value: counts.get(sev.value, 0) for sev in CheckSeverity}

    def sorted_findings(self) -> list[VerificationFinding]:
        return sorted(
            self.findings,
            key=lambda f: (SEVERITY_RANK.get(f.severity, 99), f.category.value, f.id),
        )

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> VerificationReport:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))