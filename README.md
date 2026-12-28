# Crucible

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Package Manager: uv](https://img.shields.io/badge/uv-managed-5A4FCF)
![Tests: 90 passing](https://img.shields.io/badge/pytest-90%20passed-brightgreen)
![Verified Scale](https://img.shields.io/badge/verified-3,069%20actors%20%7C%2030,660%20reqs-orange)

Repo-agnostic **Hybrid Traffic, Multi-Role World Simulation & Verification Engine**.

Point Crucible at any backend repository and a running base URL to discover APIs, compile deterministic load scripts (k6/Locust), run high-scale single-role or multi-role agent swarms, verify system invariants, emit minimal `curl` / `pytest` reproducers, and generate SHA-256-verified audit PDFs.

---

## Verified Scale Benchmarks

Benchmarked end-to-end across **3 production-style backend architectures** totaling **3,069 simulated accounts**, **30,660 HTTP requests**, **4,797/4,800 completed workflows**, and **13,094 audited domain actions** -- with **12/12 canonical reconciliation** and **17/17 PDF integrity checks** passing on every run. Full breakdown in [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).

| Target App | Workload Pattern | Scale | Workflows | Latency (p50 / p95) | Verification & PDFs |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Sieve**<br>`sim_20261226_121142` | Single-role (ratings & reviews) | 1,000 actors<br>8,000 reqs | 1,000 / 1,000<br>(100.0%) | 39.2 ms /<br>2,090.0 ms | Gate `12/12`<br>PDFs `21p / 115p (17/17)` |
| **Logeon**<br>`sim_20261227_121606` | Single-role (seat hold + webhook) | 1,000 actors<br>8,391 reqs | 997 / 1,000<br>(99.7%) | 754.8 ms /<br>2,845.5 ms | Gate `12/12`<br>PDFs `20p / 120p (17/17)` |
| **Dromikos**<br>`sim_20261228_094336` | 3-Role partitioned WorldBus (90/10) | 1,069 actors<br>14,269 reqs | 2,800 / 2,800<br>(100.0%) | 674.9 ms /<br>3,273.9 ms | Gate `12/12`<br>PDFs `11p / 264p (17/17)` |

> **Why WorldBus is only active on Dromikos:** `WorldBus` coordinates *cross-role* async handoffs (`emits_event` -> `waits_for_event`), such as `customer -> merchant -> rider`. Sieve and Logeon execute self-contained single-role lifecycles where no downstream worker role is waiting on an event queue.

### Benchmark Highlights

- **Sieve (`sim_20261226_121142`) -- Content, Catalog & Reviews:** `1,000` dynamic users completed `1,000/1,000` workflows across `8,000` requests (`p50 = 39.2 ms`, `p95 = 2,090.0 ms`, `1,998` audited actions: `rate`: 500, `watchlist_add`: 333, `event_log`: 333, `review`: 333). Grouped PDF `21p` (3.19 MB, 17/17 PASSED) and Full Dossier `115p` (3.49 MB, 17/17 PASSED).
- **Logeon (`sim_20261227_121606`) -- Ticketing & Signed Webhooks:** `1,000` dynamic users exercised seat-hold contention, HMAC-signed payment webhooks, and booking confirmation across `8,391` requests (`997/1,000` completed, `1,796` audited actions: `seat_hold`: 599, `checkout`: 399, `payment_webhook`: 398, `queue_join`: 200). Grouped PDF `20p` (3.23 MB, 17/17 PASSED) and Full Dossier `120p` (3.5 MB, 17/17 PASSED).
- **Dromikos (`sim_20261228_094336`) -- 3-Role Marketplace with Partitioned WorldBus:** `1,069` unique accounts (`1,000` dynamic customers + `9` dedicated kitchen owners + `60` riders across 3 zones) ran `14,269` requests (`30.25 req/s`, `122.6 MB` peak RSS) with **`0` HTTP 4xx/5xx errors**, **`0.00%` action failures (`0/12,200`)**, and **`WorldBus` `1,800` published / `1,800` processed / `0` dropped**.
  - **Fulfillment & Fairness:** `1,000` orders placed -> `900 DELIVERED` / `100 CANCELLED` / `0` stuck; all `9/9` kitchens served `102-121` orders (`5,530` units across `54/54` SKUs); all `60/60` riders delivered `14-16` orders each via FIFO round-robin consumer pooling.
  - **Ledger Reconciliation:** Realized GMV of `INR 1,388,120.62` (`INR 1,323,670` merchant food revenue + `INR 64,450.62` settled rider earnings; AOV `INR 1,542.35`) reconciled 1:1 with the Dromikos Admin Dashboard (`INR 1,528,884.72` gross placed incl. `100` cancelled orders).
  - **Stage 4 Verification & PDFs:** `PASSED` (`critical=0`, `high=0`, `medium=3` latency spikes on `/auth/register`, `/auth/login`, `/orders`; `6` exported reproducers). Grouped PDF `11p` (11.55 MB, 17/17 PASSED) and Full Dossier `264p` (12.12 MB, 17/17 PASSED).

---

## Architecture

```mermaid
flowchart LR
    Repo[Target Backend Repo & Base URL] --> Discover[1. Discover: OpenAPI + Tree-sitter AST]
    Discover --> Compile[2. Compile: k6 / Locust + Personas]
    Discover --> Sim[3. Simulate: WaveScheduler + WorldBus]
    Compile --> Sim
    Sim --> Verify[4. Verify: Universal Checks + Invariants]
    Verify --> Repro[Minimal Reproducers: curl + pytest]
    Sim --> Report[5. Report: Grouped & Full Audit PDFs]
```

### Core Capabilities

- **Automated API Discovery (`discover`):** OpenAPI fast-path paired with Tree-sitter static AST extraction and grounded LLM edge/invariant synthesis into `.crucible/api_graph.json`.
- **Load Compilation (`compile`):** Generates deterministic k6/Locust load scripts alongside stratified personas and chaos missions using Jinja templates.
- **Event-Driven Multi-Role Simulation (`simulate` / `run`):**
  - **Dynamic & Seeded Populations (`PopulationFactory`):** Registers fresh synthetic accounts on the fly or binds pre-seeded relational accounts (`seeded_accounts`) with custom metadata injected straight into agent memory (e.g., `merchant_id`, `zone_id`).
  - **Partitioned `WorldBus`:** Typed publish/consume queues with backpressure controls, broadcast channels, and `partition_by` routing so ownership-scoped actors receive only their own domain events without `HTTP 403` collisions.
  - **Fair Round-Robin Consumer Pooling (`WaveSimulationScheduler`):** Prevents semaphore head-of-line starvation on draining worker roles via a FIFO ring queue so every competing worker participates evenly.
  - **Declarative Branching Workflows (`workflows.yaml`):** Supports AST-sandboxed preconditions (including `actor['index']` modulo branching), `body_override`, signed dev-mode webhook propagation, and skip-safe failure rate accounting.
  - **Tiered Intelligence (`SimIntelligenceSidecar`):** Deterministic policy execution (T1) with optional LLM-backed decisions (T2/T3) and caching controlled via `--llm-ratio`.
- **Zero-Config Verification & Reproducers (`verify`):** Checks unhandled 5xx/network faults, auth boundary leaks, latency spikes, broken idempotency, schema drift, and approved domain invariants, exporting ready-to-run `curl` and `pytest` regression reproducers.
- **Verifiable Audit PDFs (`report` / `query`):** Builds both concise **Grouped Reports** and paginated **Full Audit Dossiers** with nested PDF bookmarks, embedded lossless JSON ledgers, SHA-256 manifest attachments, and round-trip integrity validation.

---

## Quickstart

### Installation

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone [https://github.com/Utkarshrana2903/crucible.git](https://github.com/Utkarshrana2903/crucible.git)
cd crucible
uv sync
cp .env.example .env
```

### Standard Pipeline

```bash
# 1. Discover endpoints, auth schemes, and dependency edges
uv run crucible discover --repo /path/to/target-repo

# 2. Compile deterministic load scripts & personas
uv run crucible compile --repo /path/to/target-repo

# 3. Run concurrent background load + stateful chaos swarm
uv run crucible run --repo /path/to/target-repo --target [http://127.0.0.1:8000](http://127.0.0.1:8000)

# 4. Evaluate universal checks & human-approved invariants
uv run crucible verify --repo /path/to/target-repo
```

### Multi-Role World Simulation & Audit PDFs

```bash
# Run a 3-role simulation with seeded merchants/riders and Stage 4 verification
uv run crucible simulate \
  --repo /path/to/target-repo \
  --target [http://127.0.0.1:8000](http://127.0.0.1:8000) \
  --roles customer=1000,merchant=9,rider=60 \
  --concurrency 30 \
  --rps 80 \
  --rounds 1 \
  --max-accounts 2000 \
  --llm-ratio 0.0 \
  --seed 5002 \
  --verify

# Generate both Grouped and Full Audit PDFs with embedded lossless ledgers
uv run crucible report /path/to/run_dir --mode both

# Run 12 canonical reconciliation checks + 17 PDF integrity checks per PDF
uv run crucible report validate /path/to/run_dir

# Query the embedded lossless ledger inside any generated Audit PDF
uv run crucible query /path/to/run_dir/<run_id>_grouped_report.pdf --top 12
```

### Running Exported Reproducers

```bash
# Execute all generated pytest regression tests against the target server
CRUCIBLE_TARGET_URL=[http://127.0.0.1:8000](http://127.0.0.1:8000) pytest -v reproducers/

# Run an individual curl reproducer script
CRUCIBLE_TARGET_URL=[http://127.0.0.1:8000](http://127.0.0.1:8000) bash reproducers/repro_<finding_id>_<endpoint>.sh
```

---

## Declarative Multi-Role Workflows

Crucible supports ownership-isolated cross-role handoffs and deterministic branching directly in `.crucible/workflows.yaml` (paired with `seeded_accounts` in `.crucible/roles.yaml`):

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
    note: Customer changed mind before kitchen acceptance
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

---

## Run Artifacts & Verification Gates

Every simulation writes self-contained artifacts to `<target-repo>/.crucible/runs/<run_id>/`:

| Artifact | Purpose |
| :--- | :--- |
| `report.md` | Stage 4 verification verdict, findings table, and reproducer instructions |
| `traces.jsonl` | Redacted HTTP trace events for every actor request |
| `sim_manifest.json` | Run configuration, population telemetry, and execution metrics |
| `<run_id>_grouped_report.pdf` | Compact executive/grouped audit PDF with embedded JSON ledger |
| `<run_id>_audit_dossier.pdf` | Paginated per-agent full audit dossier with embedded JSON ledger |
| `reproducers/` | Minimal `repro_*.sh` (`curl`) and `test_repro_*.py` (`pytest`) scripts |

`crucible report validate` enforces **12 canonical reconciliation checks** (actor uniqueness, DB identity uniqueness, workflow reconciliation, endpoint/actor request totals, action categories, rating sums, raw-trace latency validity, `WorldBus` semantics, LLM accounting, executive metrics, and grounding audit) plus **17 PDF checks** per file (SHA-256 ledger integrity, bookmark hierarchy, no trailing blank pages, and no unresolved placeholders).

---

## Repository Layout

```text
crucible/
|-- docs/
|   |-- BENCHMARKS.md              # Cross-application benchmark breakdown
|   \-- benchmarks/                # Machine-readable JSON run summaries
|-- src/crucible/
|   |-- ast_core/
|   |-- compiler/                  # Deterministic k6/Locust script and persona compiler
|   |-- core/                      # API graph schema, settings, and shared runtime primitives
|   |-- discovery/                 # OpenAPI fast-path, Tree-sitter AST extractor, and edge synthesis
|   |-- engine/
|   |-- reporting/                 # Canonical report model, paginated ReportLab PDFs & SHA-256 ledger gate
|   |-- sim/                       # Multi-role WorldBus, PopulationFactory, WorkflowEngine & WaveSimulationScheduler
|   |-- verifier/                  # Zero-config universal checks, invariant runner & minimal reproducers
|   |-- cli.py                     # Typer CLI entrypoint (discover, compile, run, simulate, verify, report, query)
|   \-- config.py
|-- templates/                     # Jinja templates for load scripts & reproducers
|-- tests/                         # Pytest regression suite (90 tests)
\-- pyproject.toml
```

---

## Development & Tests

```bash
uv run pytest -q
```

---

## Roadmap

- **Crucible Web Control Plane:** Local FastAPI API + dark-mode React/Vite UI (`crucible ui`) for repo selection, role/concurrency/RPS configuration, live simulation & `WorldBus` telemetry streaming, Stage 4 finding inspection, and in-browser audit PDF querying.
- **Additional Regression Coverage:** Dedicated unit tests covering `partition_by` WorldBus routing, FIFO round-robin consumer pooling, and skip-safe failure rate calculations.
