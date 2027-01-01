# Crucible

**Stateful API chaos testing and behavioral verification.**

Discover your backend. Simulate its real-world actors. Find failures in state transitions, concurrency, ownership, and business invariants. Reproduce and audit the results.

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![uv](https://img.shields.io/badge/uv-managed-emerald) [![CI](https://github.com/Utkarshrana2903/crucible/actions/workflows/ci.yml/badge.svg)](https://github.com/Utkarshrana2903/crucible/actions/workflows/ci.yml) ![Protocol](https://img.shields.io/badge/benchmark%20protocol-v1.0-informational)

[Why Crucible](#why-crucible) | [60-Second Quickstart](#60-second-quickstart) | [How It Works](#how-it-works) | [Finding & Reproducer](#what-a-finding--reproducer-looks-like) | [Benchmarks](#benchmarks) | [Compatibility](docs/COMPATIBILITY.md) | [Limitations](docs/LIMITATIONS.md) | [Security](SECURITY.md)

---

## Why Crucible?

Load testers hammer isolated endpoints. Contract tests check single request/response schemas. **Real production failures hide in multi-actor state**: two customers booking the last seat, a user mutating another tenant's resource, a webhook firing twice, or an order stalling between merchant and rider queues.

Crucible sits at the intersection of discovery, stateful simulation, invariant verification, and auditable reproduction:

| Category | What Existing Tools Focus On | What Crucible Adds |
| :--- | :--- | :--- |
| **Load Testing** | Throughput & latency under static scripts | Stateful multi-actor journeys with chained resource IDs under load |
| **API / Contract Testing** | Single-endpoint schema checks | Cross-endpoint workflows & multi-role event handoffs (`WorldBus`) |
| **Chaos Engineering** | Infrastructure fault injection | Business-invariant checks across concurrent state transitions |
| **Security Testing** | Static or isolated endpoint probes | Auth & ownership boundary checks embedded inside live workflows |

---

## 60-Second Quickstart

**Prerequisites:** Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Clone and install dependencies
git clone https://github.com/Utkarshrana2903/crucible.git
cd crucible
uv sync --extra dev

# 2. Launch the local Web Control Plane (recommended)
uv run crucible ui
```

Or run the 4-stage CLI pipeline directly against any local target:

```bash
# Stage 1: Discover endpoints & auth from OpenAPI + Tree-sitter AST
uv run crucible discover --repo ./path/to/backend --target http://127.0.0.1:8000

# Stage 2 & 3: Simulate stateful actors and run Stage 4 invariant verification
uv run crucible simulate \
  --repo ./path/to/backend \
  --target http://127.0.0.1:8000 \
  --roles "user=100" \
  --rounds 2 \
  --concurrency 10 \
  --rps 50 \
  --seed 42 \
  --verify
```

---


> **5-Minute Turnkey Demo (5 Seeded Bugs):** Want to see Crucible discover, reproduce, and confirm real defects (auth bypass, broken idempotency, invalid state-transition 500, IDOR, and a `Hot Pool K=1` inventory oversell race) without installing an external repo? Run `uv run pytest -v tests/test_seeded_defect_benchmark.py` or follow [`examples/order-booking-demo/README.md`](examples/order-booking-demo/README.md).

## How It Works

```mermaid
flowchart LR
    A[Discover<br/>OpenAPI + Tree-sitter AST] --> B[Model<br/>Canonical API Graph<br/>Roles & Workflows]
    B --> C[Simulate<br/>Stateful Actor Swarm<br/>+ Partitioned WorldBus]
    C --> D[Verify<br/>Stage 4 Invariants<br/>& Anomaly Detectors]
    D --> E[Reproduce<br/>Minimal cURL / pytest<br/>Evidence Bundles]
    E --> F[Audit<br/>Canonical Ledger &<br/>SHA-256 Verified PDFs]
```

1. **Discover (`crucible discover`)** -- Parses OpenAPI specs and runs Tree-sitter AST extraction (Python, TypeScript/JS, Go, Java, C#) into `.crucible/api_graph.json`, supporting dynamic registration, seeded account pools, static tokens, and HTTP Basic auth.
2. **Model (`roles.yaml` + `workflows.yaml`)** -- Compiles single-role or multi-role workflows with dynamic response extraction (chaining created IDs/slugs) and partitioned `WorldBus` event handoffs (e.g., Customer -> Merchant -> Rider).
3. **Simulate (`crucible simulate`)** -- Executes deterministic high-concurrency actor waves (with optional LLM policy mixing via `--llm-ratio` and shared-entity contention via Hot Pool `K`), recording every request in `traces.jsonl`.
4. **Verify, Reproduce & Audit** -- Evaluates universal checks (5xx faults, network failures, auth leaks, latency spikes) and custom domain invariants, exporting minimal `curl`/`pytest` reproducers, canonical reconciliation checks, and SHA-256-sealed audit PDFs.

---

## What a Finding & Reproducer Looks Like

Every Stage 4 alert is deduplicated across runs and tracked through an explicit validation lifecycle (**Observed -> Deduplicated -> Reproducer Generated -> Reproducer Executed -> Confirmed / False Positive / Inconclusive**):

```json
{
  "finding_id": "FINDING-006",
  "workspace": "sieve",
  "severity": "CRITICAL",
  "category": "unhandled_5xx",
  "endpoint": "GET:/api/v1/movies/{movie_id}",
  "status": "reproducer_exported",
  "evidence": {
    "status_codes": [500],
    "trace_source": ".crucible/runs/sim_20261226_071200/traces.jsonl"
  }
}
```

Crucible exports both a standalone `curl` command and a `pytest` reproducer into `.crucible/runs/<run_id>/reproducers/` so engineers can inspect and run the failure in isolation before marking it `confirmed` or `false_positive`.

---

## Benchmarks

<!-- BENCHMARK:START -->
<!-- Auto-generated from benchmarks/ledger.json | Protocol v1.0 | Crucible 72a9b754 | 2027-01-01T19:29:02+00:00 -->

Auto-synced from [`benchmarks/ledger.json`](benchmarks/ledger.json) (Protocol v1.0, Crucible commit `72a9b754`). See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) for the complete 52-run audit log and [`docs/BENCHMARK_METHODOLOGY.md`](docs/BENCHMARK_METHODOLOGY.md) for protocol rules.

| Metric | Value |
| :--- | :--- |
| **Repositories Tested** | **9** (6 external open-source backends + 3 reference apps) |
| **Total Simulation Runs** | **52** (47 `COMPLETED`, 1 `DEGRADED`, 4 `ABORTED`) |
| **Cumulative HTTP Requests** | **1,002,104** across **68,481** synthetic actor instances |
| **Workflows Completed / Abandoned** | **145,933** / **23,475** (WorldBus events processed: **58,029**) |
| **Stage 4 Findings Lifecycle** | **103** unique (221 observations) -> **103** reproducers exported, **5** adjudicated false positives, **0** confirmed defects (execution validation pending) |

### Track B -- Representative Scale & Capability Runs (Per Target)

> **Comparability Note:** These flagship runs use workload configurations tailored to each application's architecture and single-host Docker limits (rounds, concurrency, and RPS caps vary). Treat this table as **capability & scale evidence**, not an apples-to-apples speed ranking. Controlled Track A parity runs and Hot Pool `K > 0` contention benchmarks are defined in [`docs/BENCHMARK_METHODOLOGY.md`](docs/BENCHMARK_METHODOLOGY.md).

| Repository | Run ID | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 (ms) | Err % | WorldBus | Stage 4 (Raw) | Stage 4 (Post-Triage) | Target SHA |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- | :--- |
| **aspnetcore-realworld** | `sim_20270101_223259` | 20r / c20 / 200rps / 0% | 500 | 64,450 | 54.94 | 57.82 / 385.66 | 0.6% | N/A | FAILED (5c/1h/1w) | FAILED (0c/1h/1w, 5 fp) | `94e18d8c` |
| **dromikos** | `sim_20261228_094336` | 1r / c30 / 80rps / 0% | 1,069 | 14,269 | 30.25 | 674.91 / 3273.92 | 0.0% | 1800/1800 (drop 0) | PASSED (0c/0h/3w) | PASSED (0c/0h/3w) | `47211640` |
| **fastapi-template** | `sim_20261229_113532` | 3r / c40 / 120rps / 0% | 7,000 | 91,523 | 45.71 | 565.78 / 2808.45 | 0.0% | N/A | FAILED (0c/2h/2w) | FAILED (0c/2h/2w) | `7578e890` |
| **go-gin-realworld** | `sim_20261230_184402` | 2r / c25 / 150rps / 0% | 9,000 | 138,627 | 47.21 | 157.92 / 2905.04 | 0.01% | N/A | PASSED (0c/0h/1w) | PASSED (0c/0h/1w) | `de2be2ab` |
| **jhipster-sample-app** | `sim_20261231_231738` | 35r / c10 / 250rps / 0% | 1,000 | 105,994 | 37.98 | 18.8 / 52.79 | 0.0% | 52493/52499 (drop 0) | FAILED (0c/2h/1w) | FAILED (0c/2h/1w) | `cd6f935f` |
| **logeon** | `sim_20261227_121606` | 1r / c8 / 25rps / 0% | 1,000 | 8,391 | 4.73 | 754.81 / 2845.53 | 0.04% | N/A | FAILED (0c/3h/15w) | FAILED (0c/3h/15w) | `b554ffbe` |
| **node-express-realworld** | `sim_20261230_131242` | 2r / c40 / 150rps / 5% | 9,000 | 165,209 | 42.14 | 456.22 / 4324.78 | 0.0% | N/A | FAILED (0c/1h/2w) | FAILED (0c/1h/2w) | `30b68e1e` |
| **sieve** | `sim_20261229_132657` | 1r / c40 / 120rps / 0% | 9,000 | 87,540 | 10.84 | 2993.18 / 10001.67 | 6.18% | N/A | FAILED (0c/18h/21w) | FAILED (0c/18h/21w) | `92a61740` |
| **spring-petclinic-rest** | `sim_20261231_115412` | 3r / c40 / 180rps / 0% | 8,000 | 134,196 | 100.11 | 14.17 / 69.34 | 0.0% | N/A | PASSED (0c/0h/0w) | PASSED (0c/0h/0w) | `04e7c085` |

<!-- BENCHMARK:END -->

---

## Web Control Plane

`uv run crucible ui` serves a localhost-only React + FastAPI control plane (`127.0.0.1:8787`) organized into six views:

- **Workspaces & Runtime Intake** -- Open local repos or clone GitHub sandboxes, probe `/health` and `/openapi.json`, and manage Docker/native targets.
- **Discovery & Auth Studio** -- Inspect discovered routes, configure auth modes, and run a 1-agent auth check before simulating.
- **Workflow Builder** -- Edit YAML workflows, configure extractors and `WorldBus` handoffs, and run 5-agent dry runs.
- **Mission Control** -- Launch/abort simulations with live 250 ms SSE telemetry (RPS, p50/p95 latency, status breakdown, WorldBus queue depths).
- **Run History & Central Ledger** -- Filter cross-workspace runs, inspect Stage 4 findings, and export Markdown/CSV/JSON ledgers.
- **Audit Reports & Verification** -- Generate Grouped/Full Audit PDFs, check 12+17 canonical/PDF integrity gates, and verify uploaded PDFs against embedded SHA-256 ledger digests.

---

## Documentation

| Document | Scope |
| :--- | :--- |
| [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) | Complete 52-run audit ledger, flagship scorecard, and deduplicated finding register (auto-generated) |
| [`docs/BENCHMARK_METHODOLOGY.md`](docs/BENCHMARK_METHODOLOGY.md) | Protocol v1.0, Track A vs. Track B separation, finding lifecycle, and Hot Pool `K` contention design |
| [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) | Evidence-backed framework, language, and auth-mode support matrix |
| [`docs/LIMITATIONS.md`](docs/LIMITATIONS.md) | Explicit detection boundaries, single-host caveats, and known edge cases |
| [`SECURITY.md`](SECURITY.md) | Local threat model, target safety boundaries, and responsible disclosure |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Bounded contribution areas (adapters, workflows, seeded-defect suites, detectors) |

---

## Development & Verification

```bash
# Run the full test suite (including the live 5-bug ground-truth benchmark)
uv run pytest -q

# Verify benchmark docs match benchmarks/ledger.json (runs in CI)
python scripts/sync_benchmark_docs.py --check
```
