# Crucible Scale Benchmark Results

Verified 1,000+ actor end-to-end simulation runs across **Sieve**, **Logeon**, and **Dromikos**.

## Cross-Application Summary

| Application | Topology | Run ID | Actors (Auth/Ret/Fail) | HTTP Requests | Workflows OK | Latency p50 / p95 | WorldBus | Canonical Gate | Audit PDFs |
| :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- | :--- | :--- |
| **Sieve** | Single-role Content & Rating Platform | `sim_20261226_121142` | 1000 (1000/1000/0) | 8,000 | 1,000/1,000 | 39.2 / 2090.0 ms | Not exercised (single-role simulation) | 12/12 | grouped: 21p (17/17 PASSED), full: 115p (17/17 PASSED) |
| **Logeon** | Single-role Ticketing & Signed Webhook Checkout | `sim_20261227_121606` | 1000 (1000/997/3) | 8,391 | 997/1,000 | 754.8 / 2845.5 ms | Not exercised (single-role simulation) | 12/12 | grouped: 20p (17/17 PASSED), full: 120p (17/17 PASSED) |
| **Dromikos** | 3-Role Marketplace with Partitioned WorldBus (90/10) | `sim_20261228_094336` | 1069 (1069/1069/0) | 14,269 | 2,800/2,800 | 674.9 / 3273.9 ms | Exercised (1800 published, 1800 processed, 0 dropped) | 12/12 | grouped: 11p (17/17 PASSED), full: 264p (17/17 PASSED) |

## Run Highlights

### 1. Sieve (`sim_20261226_121142`)
- 1,000 dynamic users onboarding, browsing catalogs, and submitting ratings/reviews.
- 1,000/1,000 workflows completed across 8,000 HTTP requests; 12/12 canonical validation checks passed.

### 2. Logeon (`sim_20261227_121606`)
- 1,000 dynamic users exercising seat-hold contention, signed payment webhooks, and booking confirmation.
- 997/1,000 workflows completed across 8,391 HTTP requests; 12/12 canonical validation checks passed.

### 3. Dromikos (`sim_20261228_094336`)
- 1,069 unique accounts (1,000 dynamic customers + 9 dedicated kitchen merchants + 60 UP-14 riders across 3 zones) coordinated via partitioned `WorldBus` queues and a 90% delivered / 10% cancelled branch.
- 1,069/1,069 authenticated & retired, 2,800/2,800 workflows completed, 0.00% action failure rate (`0/12,200`), 0 HTTP 4xx/5xx errors, `WorldBus` 1,800 published / 1,800 processed / 0 dropped.
- All 9 kitchens served `102-121` orders each (`5,530` total units across `54/54` SKUs), all 60 riders delivered `14-16` orders each via FIFO round-robin pooling (`900` delivered, `100` cancelled, `0` stuck), and realized GMV (`INR 1,388,120.62`) reconciled 1:1 with the Dromikos Admin Dashboard.
- Stage 4 verification: `PASSED` (0 critical, 0 high, 3 medium latency spikes: `POST /auth/register` p95 `3,896 ms`, `POST /auth/login` p95 `3,134 ms`, `POST /orders` p95 `1,502 ms`).

## Machine-Readable Artifacts

- `docs/benchmarks/sieve_sim_20261226_121142.json`
- `docs/benchmarks/logeon_sim_20261227_121606.json`
- `docs/benchmarks/dromikos_sim_20261228_094336.json`
