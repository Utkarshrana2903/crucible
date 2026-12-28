# Crucible Scale Benchmarks

Verified 1,000+ actor end-to-end simulations across **Sieve**, **Logeon**, and **Dromikos** (3,069 accounts, 30,660 HTTP requests, 13,094 audited actions).

## Overview

| Application | Run ID | Actors | Requests | Workflows | Latency (p50 / p95) | Gate |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| **Sieve** | `sim_20261226_121142` | 1,000 | 8,000 | 1,000/1,000 | 39.2 / 2,090.0 ms | 12/12 PASSED |
| **Logeon** | `sim_20261227_121606` | 1,000 | 8,391 | 997/1,000 | 754.8 / 2,845.5 ms | 12/12 PASSED |
| **Dromikos** | `sim_20261228_094336` | 1,069 | 14,269 | 2,800/2,800 | 674.9 / 3,273.9 ms | 12/12 PASSED |

> **Why `WorldBus` only runs on Dromikos:** `WorldBus` handles cross-role async handoffs (`emits_event` -> `waits_for_event`). Sieve and Logeon run self-contained single-role lifecycles where no downstream worker role consumes from a queue.

---

## 1. Sieve (`sim_20261226_121142`)

Single-role content discovery, watchlist, and review/rating platform.

| Metric | Value |
| :--- | :--- |
| **Population** | 1,000 dynamic users (1,000 auth / 1,000 retired / 0 failed) |
| **Throughput & Latency** | 8,000 requests -- p50 39.2 ms, p95 2,090.0 ms |
| **Workflows** | 1,000 / 1,000 completed (100%) |
| **Audited Actions** | 1,998 total (500 `rate`, 333 `watchlist_add`, 333 `event_log`, 333 `review`) |
| **Audit PDFs** | Grouped: 21 pages, 3.19 MB (17/17 PASSED) -- Full: 115 pages, 3.49 MB (17/17 PASSED) |

---

## 2. Logeon (`sim_20261227_121606`)

Single-role event ticketing platform with seat-hold contention and HMAC-signed payment webhooks.

| Metric | Value |
| :--- | :--- |
| **Population** | 1,000 dynamic users (1,000 auth / 997 retired / 3 failed) |
| **Throughput & Latency** | 8,391 requests -- p50 754.8 ms, p95 2,845.5 ms |
| **Workflows** | 997 / 1,000 completed (99.7%) |
| **Audited Actions** | 1,796 total (599 `seat_hold`, 399 `checkout`, 398 `payment_webhook`, 200 `queue_join`) |
| **Audit PDFs** | Grouped: 20 pages, 3.23 MB (17/17 PASSED) -- Full: 120 pages, 3.5 MB (17/17 PASSED) |

---

## 3. Dromikos (`sim_20261228_094336`)

Three-role hyperlocal food delivery marketplace with partitioned `WorldBus` queues and a 90% delivered / 10% cancelled workflow split.

| Metric | Value |
| :--- | :--- |
| **Population** | 1,069 unique accounts -- 1,000 dynamic customers, 9 kitchen merchants, 60 riders (0 failed) |
| **Throughput & Latency** | 14,269 requests at 30.25 req/s -- p50 674.9 ms, p95 3,273.9 ms (122.6 MB RSS) |
| **Workflows & Errors** | 2,800 / 2,800 completed, 0.00% action failures (0/12,200), 0 HTTP 4xx/5xx errors |
| **WorldBus Coordination** | 1,800 published / 1,800 processed / 0 dropped (partitioned by `merchant_id`) |
| **Fulfillment & Fairness** | 900 delivered, 100 cancelled, 0 stuck; 9/9 kitchens (102-121 orders, 5,530 units, 54/54 SKUs); 60/60 riders (14-16 deliveries each) |
| **Dashboard Reconciliation** | Realized GMV INR 1,388,120.62 (INR 1,323,670 merchant + INR 64,450.62 rider; AOV INR 1,542.35) matched Admin Dashboard 1:1 |
| **Audited Actions** | 9,300 total (4,600 `order_transition`, 1,000 `order`, 1,000 `payment_webhook`, 900 `rider_status`) |
| **Stage 4 Findings** | PASSED -- 0 critical, 0 high, 3 medium latency spikes (`POST /auth/register` 3,896 ms, `POST /auth/login` 3,134 ms, `POST /orders` 1,502 ms) |
| **Audit PDFs** | Grouped: 11 pages, 11.55 MB (17/17 PASSED) -- Full: 264 pages, 12.12 MB (17/17 PASSED) |

---

## Machine-Readable JSON Summaries

- [`docs/benchmarks/dromikos_sim_20261228_094336.json`](benchmarks/dromikos_sim_20261228_094336.json)
- [`docs/benchmarks/logeon_sim_20261227_121606.json`](benchmarks/logeon_sim_20261227_121606.json)
- [`docs/benchmarks/sieve_sim_20261226_121142.json`](benchmarks/sieve_sim_20261226_121142.json)
