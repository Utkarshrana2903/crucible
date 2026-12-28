# Crucible

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Package Manager: uv](https://img.shields.io/badge/uv-managed-5A4FCF)
![Tests: 90 passing](https://img.shields.io/badge/pytest-90%20passed-brightgreen)
![Multi-Role Simulation](https://img.shields.io/badge/WorldBus-partitioned%20multi--role-orange)

Repo-agnostic **Hybrid Traffic, Multi-Role World Simulation & Verification Engine**.

Point Crucible at any backend repository and a running base URL to automatically discover APIs, compile deterministic load scripts (k6/Locust), run high-scale multi-role agent swarms with event-driven cross-role handoffs, verify invariants, emit minimal `curl` / `pytest` reproducers, and generate SHA-256-verified audit PDFs.

---

## Architecture

```mermaid
flowchart LR
    Repo["Target Backend Repo<br/>& Live Base URL"] --> Discover["1. Discover<br/>OpenAPI ? Tree-sitter AST<br/>? .crucible/api_graph.json"]
    Discover --> Compile["2. Compile<br/>k6 / Locust scripts<br/>& stratified personas"]
    Discover --> Sim["3. Simulate / Run<br/>WaveSimulationScheduler<br/>+ WorldBus + Tiered Policy"]
    Compile --> Sim
    Sim --> Verify["4. Verify<br/>Universal checks +<br/>invariants.yaml"]
    Verify --> Repro["Minimal Reproducers<br/>repro_*.sh & test_repro_*.py"]
    Sim --> Report["5. Report & Validate<br/>Grouped + Full Audit PDFs<br/>Embedded SHA-256 Ledger"]
```

### Core Capabilities

- **Automated API Discovery (`discover`):** OpenAPI fast-path paired with Tree-sitter static AST extraction and grounded LLM edge/invariant synthesis into `.crucible/api_graph.json`.
- **Load Compilation (`compile`):** Generates deterministic k6/Locust load scripts alongside stratified personas and chaos missions using Jinja templates.
- **Event-Driven Multi-Role Simulation (`simulate` / `run`):**
  - **Dynamic & Seeded Populations (`PopulationFactory`):** Registers fresh synthetic accounts on the fly or binds pre-seeded relational accounts (`seeded_accounts`) with custom metadata injected straight into agent memory (e.g., `merchant_id`, `zone_id`).
  - **Partitioned `WorldBus`:** Typed publish/consume queues with backpressure controls, broadcast channels, and `partition_by` routing so ownership-scoped actors (like independent merchants) receive only their own domain events without `HTTP 403` collisions.
  - **Fair Round-Robin Consumer Pooling (`WaveSimulationScheduler`):** Prevents semaphore head-of-line starvation on draining worker roles via a FIFO ring queue so every competing worker participates evenly.
  - **Declarative Branching Workflows (`workflows.yaml`):** Supports AST-sandboxed preconditions (including `actor['index']` modulo branching), `body_override`, signed dev-mode webhook propagation, and skip-safe failure rate accounting.
  - **Tiered Intelligence (`SimIntelligenceSidecar`):** Deterministic policy execution (T1) with optional LLM-backed decisions (T2/T3) and caching controlled via `--llm-ratio`.
- **Zero-Config Verification & Reproducers (`verify`):** Checks unhandled 5xx/network faults, auth boundary leaks, latency spikes, broken idempotency, schema drift, and approved domain invariants, exporting ready-to-run `curl` and `pytest` regression reproducers.
- **Verifiable Audit PDFs (`report` / `query`):** Builds both concise **Grouped Reports** and paginated **Full Audit Dossiers** with nested PDF bookmarks, embedded lossless JSON ledgers, SHA-256 manifest attachments, and round-trip integrity validation.

---

## Verified 1,000+ Actor Benchmarks

Tested end-to-end against three distinct backend applications. See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) and `docs/benchmarks/` for full machine-readable summaries.

| Application | Topology | Run ID | Actors (Auth/Ret/Fail) | HTTP Requests | Workflows OK | WorldBus (Pub/Proc/Drop) | Verification / Details |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |
| **Sieve** | Single-role Content & Rating Platform | `sim_20261226_121142` | 1,000 | 8,000 | 1,000 / 1,000 | Single-role | See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) |
| **Logeon** | Single-role Ticketing & Signed Webhook Checkout | `sim_20261227_121606` | 1,000 | 8,391 | 997 / 1,000 | Single-role | See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) |
| **Dromikos** | 3-Role Marketplace (1,000 customers + 9 kitchens + 60 riders, 90/10 split) | `sim_20261228_094336` | 1,069 (1,069 / 1,069 / 0) | 14,269 | 2,800 / 2,800 | 1,800 / 1,800 / 0 | Stage 4 `PASSED` ? Canonical `12/12` ? PDFs `17/17` |

### Dromikos 3-Role Highlight (`sim_20261228_094336`)

- **Throughput & Reliability:** `14,269` requests at `30.25 req/s` (concurrency `30/30`, cap `80.0/s`), `p50 = 674.91 ms`, `p95 = 3,273.92 ms`, `0.00%` action failure rate (`0 / 12,200`, excluding `1,000` intentionally skipped branch steps), `0` HTTP `4xx/5xx` errors, `122.6 MB` process RSS.
- **Fairness & Fulfillment:** `1,000` orders placed ? `900 DELIVERED` / `100 CANCELLED` / `0` stuck; `9/9` kitchens served `102?121` orders each (`5,530` total units across `54/54` SKUs); `60/60` riders delivered `14?16` orders each via FIFO round-robin pooling.
- **Admin Dashboard Reconciliation:** Realized GMV of `INR 1,388,120.62` (`INR 1,323,670` merchant food revenue + `INR 64,450.62` settled rider earnings; AOV `INR 1,542.35`) reconciled directly with the Dromikos Admin Dashboard (`INR 1,528,884.72` gross placed incl. `100` cancelled orders).
- **Stage 4 Findings:** `critical=0`, `high=0`, `medium=3` latency spikes (`POST:/api/v1/auth/register` p95 `3,896.2 ms`, `POST:/api/v1/auth/login` p95 `3,133.6 ms`, `POST:/api/v1/orders` p95 `1,501.6 ms`) with `6` exported reproducers.
- **Audit PDFs:** Grouped report (`11` pages, `11.55 MB`, `13` bookmarks) and full audit dossier (`264` pages, `12.12 MB`, `14` bookmarks) both passed `17/17` structural and SHA-256 ledger integrity checks (`sha256:e87088d6cc47aa82...`).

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

`crucible report validate` enforces **12 canonical reconciliation checks** (actor uniqueness, DB identity uniqueness, workflow reconciliation, endpoint/actor request totals, action categories, rating sums, raw-trace latency validity, `WorldBus` semantics, LLM accounting, executive metrics, and grounding audit) plus **17 PDF checks** per file (including SHA-256 ledger integrity, bookmark hierarchy, no trailing blank pages, and no unresolved placeholders).

---

## Repository Layout

```text
crucible/
??? docs/
?   ??? BENCHMARKS.md              # Cross-app 1,000+ actor benchmark summary
?   ??? benchmarks/                # Machine-readable JSON run summaries
??? src/crucible/
?   ??? reporting/
?   ?   ??? model.py               # Canonical report model, entity rollup & validation
?   ?   ??? pdf_renderer.py        # Paginated ReportLab PDF builder & SHA-256 gate
?   ??? sim/
?       ??? audit_pdf.py           # Audit PDF integration
?       ??? intelligence.py        # Tiered intelligence sidecar & cache
?       ??? policy.py              # Behavioral policy engine
?       ??? population.py          # Dynamic & seeded account factory
?       ??? roles.py               # Role catalog inference
?       ??? scheduler.py           # WaveSimulationScheduler & FIFO round-robin pool
?       ??? schemas.py             # Role, workflow & action schemas
?       ??? workflows.py           # Cross-role WorkflowEngine & AST preconditions
?       ??? world_bus.py           # Typed event bus with partitioned queues
??? templates/                     # Jinja templates for scripts & reproducers
??? tests/                         # Pytest suite (90 tests)
??? pyproject.toml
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
