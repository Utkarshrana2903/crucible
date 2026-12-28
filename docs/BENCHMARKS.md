# Crucible Scale Benchmark Results

Verified 1,000+ actor end-to-end simulation runs across **Sieve**, **Logeon**, and **Dromikos** (3,069 total accounts, 30,660 HTTP requests, 13,094 audited actions).

## 1. Execution & Latency

| Application | Run ID | Actors (Auth/Ret/Fail) | HTTP Requests | Workflows OK | Latency (p50 / p95) |
| :--- | :--- | :--- | ---: | ---: | ---: |
| **Sieve** | `sim_20261226_121142` | 1,000 (1,000/1,000/0) | 8,000 | 1,000 / 1,000 | 39.2 / 2,090.0 ms |
| **Logeon** | `sim_20261227_121606` | 1,000 (1,000/997/3) | 8,391 | 997 / 1,000 | 754.8 / 2,845.5 ms |
| **Dromikos** | `sim_20261228_094336` | 1,069 (1,069/1,069/0) | 14,269 | 2,800 / 2,800 | 674.9 / 3,273.9 ms |

## 2. Coordination, Validation & Audit PDFs

| Application | Coordination Mode | Audited Actions | Canonical Gate | Grouped PDF | Full Audit Dossier |
| :--- | :--- | ---: | :--- | :--- | :--- |
| **Sieve** | Direct actor lifecycle (no cross-role handoff) | 1,998 | 12/12 PASSED | `21p` (3.19 MB, 17/17 PASSED) | `115p` (3.49 MB, 17/17 PASSED) |
| **Logeon** | Direct actor lifecycle (no cross-role handoff) | 1,796 | 12/12 PASSED | `20p` (3.23 MB, 17/17 PASSED) | `120p` (3.5 MB, 17/17 PASSED) |
| **Dromikos** | WorldBus (1,800 pub / 1,800 proc / 0 drop) | 9,300 | 12/12 PASSED | `11p` (11.55 MB, 17/17 PASSED) | `264p` (12.12 MB, 17/17 PASSED) |

> **Note on `WorldBus`:** `WorldBus` handles cross-role async event handoffs (`emits_event` -> `waits_for_event`). Single-role simulations (Sieve, Logeon) execute self-contained actor lifecycles and therefore report no cross-role queue traffic by design.

## 3. Per-Application Notes

### Sieve (`sim_20261226_121142`)
- **Workload:** 1,000 dynamic users onboarding, browsing catalogs, and submitting ratings/reviews.
- **Actions Recorded:** 1,998 (`rate`: 500, `watchlist_add`: 333, `event_log`: 333, `review`: 333).
- **Result:** 1,000/1,000 workflows completed across 8,000 requests; `12/12 PASSED`.

### Logeon (`sim_20261227_121606`)
- **Workload:** 1,000 dynamic users exercising seat-hold contention, HMAC-signed payment webhooks, and booking confirmation.
- **Actions Recorded:** 1,796 (`seat_hold`: 599, `checkout`: 399, `payment_webhook`: 398, `queue_join`: 200).
- **Result:** 997/1,000 workflows completed across 8,391 requests; `12/12 PASSED`.

### Dromikos (`sim_20261228_094336`)
- **Workload:** 1,069 unique accounts (`1,000` dynamic customers + `9` dedicated kitchen merchants + `60` riders across 3 zones) coordinated via partitioned `WorldBus` queues and a 90% delivered / 10% cancelled workflow branch.
- **Actions Recorded:** 9,300 (`order_transition`: 4,600, `order`: 1,000, `payment_webhook`: 1,000, `rider_status`: 900).
- **Reliability:** `1,069/1,069` authenticated & retired, `2,800/2,800` workflows completed, `0.00%` action failure rate (`0/12,200`), `0` HTTP 4xx/5xx errors, `WorldBus` `1,800` published / `1,800` processed / `0` dropped.
- **Fairness & Reconciliation:** All `9/9` kitchens served `102-121` orders (`5,530` total units across `54/54` SKUs), all `60/60` riders delivered `14-16` orders each via FIFO round-robin pooling (`900` delivered, `100` cancelled, `0` stuck), and realized GMV (`INR 1,388,120.62`) matched the Dromikos Admin Dashboard to the exact paisa.
- **Stage 4 Findings:** `PASSED` (`critical=0`, `high=0`, `medium=3` latency spikes: `POST /auth/register` p95 `3,896.2 ms`, `POST /auth/login` p95 `3,133.6 ms`, `POST /orders` p95 `1,501.6 ms`).

## 4. Machine-Readable Artifacts

- `docs/benchmarks/dromikos_sim_20261228_094336.json`
- `docs/benchmarks/logeon_sim_20261227_121606.json`
- `docs/benchmarks/sieve_sim_20261226_121142.json`
