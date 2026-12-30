# Crucible

**Automated API discovery, stateful multi-role simulation, and verifiable audit reporting for backend systems.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![uv](https://img.shields.io/badge/uv-managed-5A4FCF) ![Tests](https://img.shields.io/badge/tests-pytest-brightgreen) ![Benchmarks](https://img.shields.io/badge/verified-28,169%20actors%20%7C%20426,619%20reqs-orange)

[How It Works](#how-it-works) | [Proven at Scale](#proven-at-scale) | [Web Control Plane](#web-control-plane) | [Quickstart](#quickstart) | [Multi-Role Workflows](#multi-role-workflows) | [Artifacts](#artifacts--verification)

---

## Why Crucible?

Traditional load testers replay static HTTP scripts against isolated endpoints. Real production bugs hide in **cross-role state transitions**, **ownership boundaries**, **race conditions**, and **broken invariants**.

Point Crucible at any backend repository and live URL to:

- **Map your API automatically** from OpenAPI specs and Tree-sitter AST analysis across Python, TypeScript/JS, Go, and Java.
- **Simulate realistic single- and multi-role worlds** where actors chain created resource IDs and hand off live domain events over a partitioned `WorldBus`.
- **Catch bugs and prove every number** with minimal `curl`/`pytest` reproducers and SHA-256-verified audit PDFs.

---

## How It Works

```mermaid
flowchart LR
    A[1. Discover] --> B[2. Roles & Workflows]
    B --> C[3. Simulate]
    C --> D[4. Verify & Reproducers]
    C --> E[5. Audit PDFs & Ledger]
```

1. **Discover (`crucible discover`)** -- Extracts routes, auth schemes, schemas, and resource dependencies into `.crucible/api_graph.json`.
2. **Roles & Workflows (`crucible ui` / `crucible compile`)** -- Infers roles and CRUD/multi-role journeys into `.crucible/roles.yaml` and `.crucible/workflows.yaml`, with a 5-agent dry run before scaling.
3. **Simulate (`crucible simulate`)** -- Runs high-scale actor swarms (up to 9,000+ concurrent identities) via `WaveSimulationScheduler` and `WorldBus`.
4. **Verify (`crucible verify`)** -- Flags 5xx errors, auth leaks, latency spikes, schema drift, and invariant breaks, exporting minimal `curl` and `pytest` reproducers.
5. **Audit (`crucible report`)** -- Produces Grouped Reports and paginated Full Audit Dossiers backed by an embedded, SHA-256-checked JSON ledger.

---

## Proven at Scale

Verified across **7 backend repositories** spanning Python, TypeScript, Go, and Java (**28,169 actors** and **426,619 HTTP requests** across the flagship runs below; **35 runs / 49,989 actors / 595,469 requests** recorded in the benchmark ledger).

### Third-Party Open-Source Benchmark Suite (Protocol v1.0)

External repositories benchmarked co-located on a single 12-core Windows host (`llm_ratio = 0.0`, deterministic seed `42`). Assisted runs disclose manual workflow or auth adjustments alongside Zero-Touch discovery findings.

| Target Repository | Stack & Group | Tier | Scale (Run ID) | HTTP 2xx | Throughput · p50 / p95 | Stage 4 |
| :--- | :--- | :--- | :--- | ---: | :--- | :--- |
| **node-express-realworld** `@30b68e1e` | TypeScript / Express / Postgres · Group A | Assisted | 9,000 actors / 165,209 reqs (`sim_20261230_131242`) | 165,208 (99.99%) | 42.14 req/s · 456 / 4,325 ms | 3 findings (0 crit, 1 high) |
| **go-gin-realworld** `@de2be2ab` | Go / Gin / SQLite · Group A | Assisted | 9,000 actors / 138,627 reqs (`sim_20261230_184402`) | 138,608 (99.99%) | 47.21 req/s · 158 / 2,905 ms | PASSED (1 med) |
| **fastapi-template** | Python / FastAPI / Postgres · Pre-v1.0 | Assisted | 7,000 actors / 91,523 reqs (`sim_20261229_113532`) | 91,521 (99.99%) | 45.71 req/s · 566 / 2,808 ms | 4 findings (0 crit, 2 high) |
| **spring-petclinic-rest** `@04e7c085` | Java 21 / Spring Boot / H2 · Group B | Assisted (`No-Auth`) | 100 actors / 600 reqs (`sim_20261230_220937`)* | 600 (100%) | 46.26 req/s · 173 / 760 ms | PASSED (0 findings) |

*\*Assisted `/api/owners` CRUD + `DELETE` baseline in `No-Auth / Public` H2 mode; 5,000-actor × 3-round scale run (`sim_20261230_221042`) in progress.*

### Internal Multi-Role & Stateful Applications

Every run passed **12/12 canonical reconciliation checks** and **17/17 PDF integrity checks**.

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

See [**`docs/BENCHMARKS.md`**](docs/BENCHMARKS.md) for latency breakdowns, action tallies, and machine-readable JSON summaries.

---

## Web Control Plane

Run the full discovery-to-audit loop in the browser without memorizing CLI flags:

```bash
uv run crucible ui
```

- **Workspaces & Runtime Intake:** Open a local repo or clone a GitHub URL, probe live endpoints, and boot Docker Compose / Dockerfile / native targets.
- **Discovery & Auth Studio:** Inspect discovered routes, auth schemes, and schemas; configure role overrides or `No-Auth / Public` mode and run a 1-agent auth check.
- **Workflow & WorldBus Builder:** Edit single- or multi-role steps, wire partitioned events, and validate with a **5-Agent Dry Run** before scaling.
- **Mission Control & Benchmark Ledger:** Stream live RPS, p50/p95 latency, status counts, Stage 4 findings, PDF audit validation, and cross-repo CSV/JSON ledger exports.

---

## Quickstart

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone [https://github.com/Utkarshrana2903/crucible.git](https://github.com/Utkarshrana2903/crucible.git)
cd crucible
uv sync
cp .env.example .env
```

### Standard CLI Pipeline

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
uv run pytest -q
```

<details>
<summary><strong>View repository structure</strong></summary>

```text
crucible/
|-- crucible-benchmark-suite/  # Protocol v1.0 manifests, registry & ground truth
|-- docs/                      # Cross-app benchmarks & JSON summaries
|-- src/crucible/
|   |-- ast_core/              # Tree-sitter parsers & gitignore-aware walker
|   |-- compiler/              # Deterministic k6/Locust script & persona compiler
|   |-- core/                  # API graph schema, settings & shared runtime types
|   |-- discovery/             # OpenAPI fast-path, Tree-sitter AST parser, edge synthesis
|   |-- engine/                # HTTP toolkit, redirect/auth handling & trace writer
|   |-- reporting/             # Canonical report model, paginated PDFs, SHA-256 gate
|   |-- sim/                   # WorldBus, PopulationFactory, WorkflowEngine, WaveScheduler
|   |-- verifier/              # Universal checks, invariant runner, minimal reproducers
|   |-- web/                   # FastAPI backend + React Web Control Plane (`crucible ui`)
|   |-- benchmark.py           # Protocol v1.0 benchmark CLI
|   |-- cli.py                 # Typer CLI entrypoint
|   \-- config.py
|-- templates/                 # Jinja templates for load scripts & reproducers
|-- tests/                     # Pytest suite
\-- pyproject.toml
```

</details>

## Roadmap

- **Protocol v1.0 10-Repository Suite (Remaining 7 Targets):** ASP.NET Core RealWorld (completing Group A), OWASP Juice Shop, JHipster Sample App, OWASP crAPI, Spring PetClinic Microservices, Mattermost, and Saleor.
- **GraphQL Discovery & Execution Adapter (Group C):** Native GraphQL introspection and query/mutation workflow support for Saleor and other GraphQL-first backends.