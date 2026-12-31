# Crucible

**Automated API discovery, stateful multi-role simulation, and verifiable audit reporting for backend systems.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue) ![uv](https://img.shields.io/badge/uv-managed-5A4FCF) ![Tests](https://img.shields.io/badge/tests-112%20passed-brightgreen) ![Benchmarks](https://img.shields.io/badge/ledger-39%20runs%20%7C%2065,089%20actors%20%7C%20779,940%20reqs-orange)

[How It Works](#how-it-works) | [Proven at Scale](#proven-at-scale) | [Web Control Plane](#web-control-plane) | [Quickstart](#quickstart) | [Multi-Role Workflows](#multi-role-workflows) | [Artifacts & Verification](#artifacts--verification)

---

## Why Crucible?

Traditional load testers replay static HTTP scripts against isolated endpoints. Real production bugs hide in **cross-role state transitions**, **ownership boundaries**, **race conditions**, and **broken invariants**.

Point Crucible at any backend repository and live URL to:

- **Map your API automatically** from OpenAPI specs and Tree-sitter AST analysis across Python, TypeScript/JS, Go, Java, and .NET.
- **Simulate realistic single- and multi-role worlds** where actors chain created resource IDs and hand off live domain events over a partitioned `WorldBus`.
- **Support every auth model out of the box** ? Dynamic Registration, Seeded Account Pools, Static Tokens (Bearer JWT, HTTP Basic, API Keys), and No-Auth public APIs.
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

1. **Discover (`crucible discover`)** ? Extracts routes, auth schemes, schemas, and data-flow dependencies into `.crucible/api_graph.json`.
2. **Roles & Workflows (`crucible ui` / `crucible compile`)** ? Infers roles and CRUD/multi-role journeys into `.crucible/roles.yaml` and `.crucible/workflows.yaml`, validated by a 1-agent auth check and 5-agent dry run.
3. **Simulate (`crucible simulate`)** ? Runs high-scale actor swarms (up to 9,000+ concurrent identities) via `WaveSimulationScheduler` and `WorldBus` with off-loop trace writing and cleanup-safe abandonment.
4. **Verify (`crucible verify`)** ? Flags 5xx errors, auth leaks, latency spikes, schema drift, and invariant breaks, exporting minimal `curl` and `pytest` reproducers.
5. **Audit (`crucible report`)** ? Produces Grouped Reports and paginated Full Audit Dossiers backed by an embedded, SHA-256-verified JSON ledger.

---

## Proven at Scale

Verified across **7 backend repositories** spanning Python, TypeScript, Go, and Java ? **39 runs**, **65,089 synthetic actors**, **779,940 HTTP requests**, **98,585 completed workflows**, and **165 Stage 4 findings** recorded in the central benchmark ledger (peak flagship runs total **44,069 actors** and **639,755 requests**).

| Repository | Stack | Peak Run | Actors | Requests | RPS | p50 / p95 / p99 (ms) | 2xx / 4xx / 5xx / NET | Stage 4 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **node-express-realworld** | javascript, typescript / express | `sim_20261230_131242` | 9,000 | 165,209 | 42.14 | 456.2 / 4324.8 / 4718.6 | 165,208 / 0 / 0 / 1 | FAILED (3) |
| **go-gin-realworld** | go / gin | `sim_20261230_184402` | 9,000 | 138,627 | 47.21 | 157.9 / 2905.0 / 3920.5 | 138,608 / 19 / 0 / 0 | PASSED (1) |
| **spring-petclinic-rest** | Java / Spring Boot | `sim_20261231_115412` | 8,000 | 134,196 | 100.11 | 14.2 / 69.3 / 89.4 | 134,196 / 0 / 0 / 0 | PASSED (0) |
| **fastapi-template** | python, tsx, typescript / fastapi | `sim_20261229_113532` | 7,000 | 91,523 | 45.71 | 565.8 / 2808.4 / 4165.0 | 91,521 / 0 / 0 / 2 | FAILED (4) |
| **sieve** | python, tsx, typescript / fastapi | `sim_20261229_132657` | 9,000 | 87,540 | 10.84 | 2993.2 / 10001.7 / 15018.2 | 82,129 / 3,959 / 0 / 1,452 | FAILED (39) |
| **dromikos** | javascript, python, tsx, typescript / fastapi | `sim_20261228_094336` | 1,069 | 14,269 | 30.25 | 674.9 / 3273.9 / 3676.5 | 14,269 / 0 / 0 / 0 | PASSED (3) |
| **logeon** | javascript, python, tsx, typescript / fastapi | `sim_20261227_121606` | 1,000 | 8,391 | 4.73 | 754.8 / 2845.5 / 4322.5 | 8,388 / 0 / 0 / 3 | FAILED (18) |

> Full ledger covering **all 39 runs** (smoke, mid-scale, no-auth vs. auth, and stress waves) is documented in [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).

---

## Web Control Plane

Launch the local FastAPI + React/TypeScript control plane with `uv run crucible ui`:

| Screen | Capabilities |
| :--- | :--- |
| **01 Workspaces** | Open local repos or clone public GitHub URLs into isolated sandboxes; auto-detect Compose, Dockerfile/Auto-Docker, or Native drivers (Python, Node, Go, Rust, Java/Maven/Gradle, .NET) with centralized diagnostics and 1-click fixes. |
| **02 Discovery & Auth** | Run OpenAPI + Tree-sitter discovery, inspect data-flow edges, configure per-role auth (`Dynamic Register`, `Seeded Pool`, `Static Token` incl. HTTP Basic/API Key, `No-Auth`), and run a 1-Agent Auth Sanity Check. |
| **03 Workflow Builder** | Edit auto-synthesized single- or multi-role workflows, wire `WorldBus` handoffs (`emits_event` -> `waits_for_event`, `partition_by`), and validate with a 5-Agent Dry Run. |
| **04 Mission Control** | Configure actor counts, concurrency, RPS caps, rounds, seed, and LLM ratio with live 250 ms SSE charts, status splits, WorldBus queue depths, and 1-click Abort. |
| **05 Test Findings** | Inspect endpoint tail-latency anatomy, workflow funnels, correlated journey replays, Stage 4 reproducers, run-over-run regression diffs, and JSON/CSV/PDF exports. |
| **06 Reports & Ledger** | Generate Grouped & Full Audit PDFs, verify SHA-256 tamper-evidence via drag-and-drop upload, query embedded ledgers, and sync/export the cross-workspace Benchmark Ledger. |

---

## Quickstart

```bash
# Install dependencies
uv sync

# Launch the Web Control Plane (recommended)
uv run crucible ui

# Or run the CLI pipeline directly
uv run crucible discover --repo /path/to/backend --target [http://127.0.0.1:8000](http://127.0.0.1:8000)
uv run crucible simulate --repo /path/to/backend --target [http://127.0.0.1:8000](http://127.0.0.1:8000) --role user=100 --rounds 3 --verify
uv run crucible report --repo /path/to/backend --run-id <run_id>
```

---

## Multi-Role Workflows

Crucible models asynchronous producer/consumer systems (e.g., customer -> merchant -> rider) with partitioned `WorldBus` queues:

```yaml
- step_id: place_order
  role: customer
  action: POST:/api/orders
  emits_event: order_created
  partition_by: merchant_id
- step_id: accept_order
  role: merchant
  action: POST:/api/orders/{order_id}/accept
  waits_for_event: order_created
  partition_by: merchant_id
```

---

## Artifacts & Verification

Every run writes self-contained, credential-redacted artifacts under `<workspace>/.crucible/runs/<run_id>/`:

- `sim_manifest.json` ? Actor lifecycle states, configuration, throughput/latency summary, and cleanup metrics.
- `traces.jsonl` ? Off-loop streamed, redacted HTTP traces with compact variable snapshots.
- `resource_metrics.csv` ? Periodic host CPU, RSS memory, and asyncio `event_loop_lag_ms` telemetry.
- `report.md` & `reproducers/` ? Stage 4 findings plus standalone `curl` and `pytest` reproducers.
- `*_grouped_report.pdf` & `*_full_dossier.pdf` ? Audit PDFs with an embedded lossless JSON ledger and SHA-256 verification gate.

---

## Development & Tests

```bash
uv run pytest -q
```
