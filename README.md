# Crucible

**Automated API discovery, stateful multi-role simulation, and verifiable audit reporting for backend systems.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![uv](https://img.shields.io/badge/uv-managed-5A4FCF) ![Tests](https://img.shields.io/badge/pytest-90%20passed-brightgreen) ![Benchmarks](https://img.shields.io/badge/verified-3,069%20actors%20%7C%2030,660%20reqs-orange)

[How It Works](#how-it-works) | [Proven at Scale](#proven-at-scale) | [Quickstart](#quickstart) | [Multi-Role Workflows](#multi-role-workflows) | [Artifacts](#artifacts--verification)

---

## Why Crucible?

Traditional load testers replay static HTTP scripts against isolated endpoints. Real production bugs hide in **cross-role state transitions**, **ownership boundaries**, **race conditions**, and **broken invariants**.

Point Crucible at any backend repository and live URL to:

- **Map your API automatically** from OpenAPI specs and Tree-sitter AST analysis.
- **Simulate realistic multi-role worlds** where customers, merchants, and workers hand off live domain events over a partitioned event bus.
- **Catch bugs and prove every number** with minimal `curl`/`pytest` reproducers and SHA-256-verified audit PDFs.

---

## How It Works

```mermaid
flowchart LR
    A[1. Discover] --> B[2. Compile]
    A --> C[3. Simulate]
    B --> C
    C --> D[4. Verify & Reproducers]
    C --> E[5. Audit PDFs]
```

1. **Discover (`crucible discover`)** -- Extracts routes, auth schemes, and resource dependencies into `.crucible/api_graph.json`.
2. **Compile (`crucible compile`)** -- Generates deterministic k6/Locust load scripts, personas, and chaos missions.
3. **Simulate (`crucible simulate`)** -- Runs high-scale single-role or multi-role actor swarms using `WaveSimulationScheduler` and `WorldBus`.
4. **Verify (`crucible verify`)** -- Flags 5xx errors, auth leaks, latency spikes, schema drift, and invariant breaks, exporting minimal `curl` and `pytest` reproducers.
5. **Audit (`crucible report`)** -- Produces Grouped Reports and paginated Full Audit Dossiers backed by an embedded, SHA-256-checked JSON ledger.

---

## Proven at Scale

Verified across **3 distinct backend architectures** (3,069 simulated accounts, 30,660 HTTP requests, 13,094 audited actions). Every run passed **12/12 canonical reconciliation checks** and **17/17 PDF integrity checks**.

| Target App | Workload | Scale | Workflows | Verification & PDFs |
| :--- | :--- | :--- | :--- | :--- |
| **Sieve** | Content, ratings & reviews (1 role) | 1,000 actors / 8,000 reqs | 1,000/1,000 (100%) | 12/12 gate, 21p / 115p (17/17) |
| **Logeon** | Ticketing & signed webhooks (1 role) | 1,000 actors / 8,391 reqs | 997/1,000 (99.7%) | 12/12 gate, 20p / 120p (17/17) |
| **Dromikos** | 3-role marketplace + WorldBus (90/10) | 1,069 actors / 14,269 reqs | 2,800/2,800 (100%) | 12/12 gate, 11p / 264p (17/17) |

### Spotlight: Dromikos 3-Role Marketplace

A full end-to-end food delivery simulation with **1,000 dynamic customers**, **9 dedicated kitchen merchants**, and **60 riders** across 3 zones (`sim_20261228_094336`):

| Dimension | Verified Result |
| :--- | :--- |
| **Reliability** | 1,069/1,069 accounts retired, 0 HTTP 4xx/5xx errors, 0.00% action failures (0/12,200), 122.6 MB peak RSS |
| **Cross-Role Coordination** | Partitioned `WorldBus` processed 1,800/1,800 events with 0 drops (900 delivered, 100 cancelled, 0 stuck) |
| **Fairness** | All 9 kitchens served 102-121 orders (5,530 units, 54/54 SKUs); all 60 riders delivered 14-16 orders each |
| **Ledger Reconciliation** | Realized GMV of INR 1,388,120.62 (INR 1,323,670 merchant + INR 64,450.62 rider) matched the Admin Dashboard 1:1 |
| **Findings Caught** | Stage 4 PASSED -- 0 critical, 0 high, 3 medium latency spikes (`/auth/register`, `/auth/login`, `/orders`), 6 reproducers |

See [**`docs/BENCHMARKS.md`**](docs/BENCHMARKS.md) for latency breakdowns, action tallies, and machine-readable JSON summaries across all three apps.

---

## Quickstart

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone [https://github.com/Utkarshrana2903/crucible.git](https://github.com/Utkarshrana2903/crucible.git)
cd crucible
uv sync
cp .env.example .env
```

### Standard 4-Step Pipeline

```bash
uv run crucible discover --repo /path/to/backend
uv run crucible compile  --repo /path/to/backend
uv run crucible run      --repo /path/to/backend --target [http://127.0.0.1:8000](http://127.0.0.1:8000)
uv run crucible verify   --repo /path/to/backend
```

### Multi-Role Simulation & Audit PDFs

```bash
# Run a 1,069-actor 3-role simulation with Stage 4 verification
uv run crucible simulate \
  --repo /path/to/backend \
  --target [http://127.0.0.1:8000](http://127.0.0.1:8000) \
  --roles customer=1000,merchant=9,rider=60 \
  --concurrency 30 --rps 80 --rounds 1 \
  --max-accounts 2000 --llm-ratio 0.0 --seed 5002 --verify

# Generate Grouped + Full Audit PDFs and validate integrity
uv run crucible report /path/to/run_dir --mode both
uv run crucible report validate /path/to/run_dir

# Query the embedded lossless ledger inside any Audit PDF
uv run crucible query /path/to/run_dir/<run_id>_grouped_report.pdf --top 12
```

---

## Multi-Role Workflows

Crucible models realistic multi-actor systems directly in `.crucible/roles.yaml` and `.crucible/workflows.yaml`:

- **Seeded + Dynamic Accounts:** Mix dynamically registered users with pre-seeded relational accounts (`seeded_accounts`) whose metadata (like `merchant_id` or `zone_id`) is injected straight into actor memory.
- **Partitioned `WorldBus`:** Set `partition_by: merchant_id` so ownership-scoped consumers only receive events for their own resources -- eliminating artificial `HTTP 403` collisions.
- **Fair Round-Robin Pooling:** Draining worker roles (like riders) cycle through a FIFO ring queue so concurrency limits never starve part of the fleet.
- **Deterministic Branching:** Use AST-sandboxed preconditions (such as `actor['index'] % 10 == 0`) to model exact cancel/refund/retry ratios without polluting action failure rates.

<details>
<summary><strong>View example 90/10 customer-to-merchant handoff YAML</strong></summary>

```yaml
- step_id: c5_dispatch_to_kitchen
  role: customer
  action: view_order_status
  preconditions: ["actor['index'] % 10 != 0"]
  emits_event: order_placed
  partition_by: merchant_id
  expected_statuses: [200]
  on_failure: skip

- step_id: c6_cancel_order_10pct
  role: customer
  action: transition_order
  preconditions: ["actor['index'] % 10 == 0"]
  body_override:
    to_status: CANCELLED
  expected_statuses: [200]
  on_failure: skip

- step_id: m1_accept_order
  role: merchant
  action: transition_order
  waits_for_event: order_placed
  partition_by: merchant_id
  body_override:
    to_status: ACCEPTED
  expected_statuses: [200]
  on_failure: abort
```

</details>

---

## Artifacts & Verification

Every run writes self-contained evidence to `<target-repo>/.crucible/runs/<run_id>/`:

| Artifact | What It Contains |
| :--- | :--- |
| `report.md` | Stage 4 verdict, findings breakdown, and reproducer commands |
| `reproducers/` | Standalone `repro_*.sh` (`curl`) and `test_repro_*.py` (`pytest`) regression scripts |
| `traces.jsonl` & `sim_manifest.json` | Redacted per-request HTTP traces and run telemetry |
| `<run_id>_grouped_report.pdf` | Compact executive audit PDF with embedded JSON ledger |
| `<run_id>_audit_dossier.pdf` | Paginated per-agent full audit dossier with embedded JSON ledger |

<details>
<summary><strong>What <code>crucible report validate</code> checks (12 canonical + 17 PDF gates)</strong></summary>

- **12 Canonical Reconciliation Checks:** Actor uniqueness, DB identity uniqueness, workflow totals, endpoint hit sums, actor request sums, action category sums, rating sums, raw-trace latency validity, `WorldBus` semantics, LLM accounting, executive metrics, and grounding audit.
- **17 PDF Integrity Checks (per file):** Embedded ledger SHA-256 verification, byte-size manifest match, bookmark hierarchy, pagination hygiene (no trailing blank pages), and zero unresolved template placeholders.

</details>

---

## Project Layout & Tests

```bash
uv run pytest -q   # 90 tests passing
```

<details>
<summary><strong>View repository structure</strong></summary>

```text
crucible/
|-- docs/                  # Cross-app benchmarks & JSON summaries
|-- src/crucible/
|   |-- ast_core/
|   |-- compiler/          # Deterministic k6/Locust script & persona compiler
|   |-- core/              # API graph schema, settings, and shared runtime types
|   |-- discovery/         # OpenAPI fast-path, Tree-sitter AST parser, edge synthesis
|   |-- engine/
|   |-- reporting/         # Canonical report model, paginated PDFs, SHA-256 gate
|   |-- sim/               # WorldBus, PopulationFactory, WorkflowEngine, WaveScheduler
|   |-- verifier/          # Universal checks, invariant runner, minimal reproducers
|   |-- cli.py             # Typer CLI entrypoint
|   \-- config.py
|-- templates/             # Jinja templates for load scripts & reproducers
|-- tests/                 # Pytest suite (90 tests)
\-- pyproject.toml
```

</details>

## Roadmap

- **Crucible Web Control Plane (`crucible ui`):** Local FastAPI + dark-mode React UI to launch simulations, watch live `WorldBus` telemetry, inspect Stage 4 findings, and query audit PDFs in the browser.
- **Expanded Multi-Role Regression Suite:** Dedicated automated tests for partitioned `WorldBus` routing, FIFO round-robin consumer pooling, and skipped-branch accounting.
