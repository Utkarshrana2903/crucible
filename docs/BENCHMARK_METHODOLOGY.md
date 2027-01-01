# Crucible Benchmark Methodology (Protocol v1.0 / Ledger Schema v2.0)

## 1. Single Source of Truth

All published metrics in `README.md` and `docs/BENCHMARKS.md` are generated deterministically from [`benchmarks/ledger.json`](../benchmarks/ledger.json) via `scripts/sync_benchmark_docs.py`. CI runs `python scripts/sync_benchmark_docs.py --check` to reject stale documentation, unreconciled totals, or encoding artifacts.

## 2. Two Benchmark Tracks

Crucible separates **controlled comparability** from **capacity exploration**:

| Track | Purpose | Protocol |
| :--- | :--- | :--- |
| **Track A -- Controlled Comparability** *(v2.0 Roadmap)* | Fair cross-target comparison under identical settings | Fixed `1,000` actors, `2` rounds, `c20`, `80 RPS` cap, `LLM 0%`, `Hot Pool K=0`, repeated across seeds `42, 43, 44` |
| **Track B -- Scale & Capability Runs** *(Published Today)* | Measure how Crucible discovers, models, and scales across heterogeneous architectures | Per-target configurations (`500`-`9,000` actors, `1`-`35` rounds, single-role & multi-role `WorldBus`) |

Track B flagship runs are **never** presented as an apples-to-apples framework speed leaderboard.

## 3. Execution vs. Verification Status Taxonomy

Execution health and Stage 4 verification health are recorded independently:

- **Execution Status:**
  - `COMPLETED` -- Simulation ran to completion with measured throughput and `< 25%` error rate.
  - `DEGRADED` -- Completed with `>= 25%` HTTP/transport error rate.
  - `ABORTED` -- Interrupted or terminated before final throughput flush (`achieved_rps: null`, displayed as `N/A (unmeasured)` rather than `0.0`).
- **Verification Status (Raw vs. Post-Triage):**
  - `PASSED` -- Zero `CRITICAL` and zero `HIGH` findings in raw `verification.json`.
  - `PASSED_POST_TRIAGE` -- Raw run had `CRITICAL`/`HIGH` alerts, all of which were adjudicated as `false_positive`.
  - `FAILED` -- One or more non-false-positive `CRITICAL` or `HIGH` findings remain.

## 4. Finding Validation Lifecycle

Crucible distinguishes **anomaly surfacing** from **confirmed defect detection**:

```text
OBSERVED -> DEDUPLICATED -> REPRODUCER_GENERATED -> REPRODUCER_EXECUTED -> CONFIRMED | FALSE_POSITIVE | INCONCLUSIVE
```

A finding cannot be marked `confirmed` in `benchmarks/ledger.json` without recorded `validation_evidence` (enforced by `scripts/sync_benchmark_docs.py --check`).

## 5. Contention Benchmarking (`Hot Pool K`)

Baseline Track B runs isolate entities per actor (`Hot Pool K = 0`), exercising authentication, write scaling, and DB locking without forcing deliberate entity collisions. Controlled contention runs evaluate `K` in `{0, 1, 10, 50, 100}` to measure overlapping writes, lost updates, and race-condition reproduction separately.
