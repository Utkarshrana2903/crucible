# Crucible Benchmark Ledger

## Executive Summary

- **Repositories Tested:** 9 (aspnetcore-realworld, dromikos, fastapi-template, go-gin-realworld, jhipster-sample-app, logeon, node-express-realworld, sieve, spring-petclinic-rest)
- **Total Simulation Runs:** 52 (47 completed cleanly, 5 aborted/degraded excluded from flagship headline)
- **Cumulative Synthetic Actor Instances:** 68,481
- **Total HTTP Requests:** 1,002,104
- **Workflows Completed / Abandoned:** 145,933 / 23,475
- **WorldBus Events Processed:** 58,029
- **Stage 4 Findings:** 103 unique (221 total occurrences: 0 confirmed, 98 reproducer exported, 5 adjudicated false positive)

## Per-Repository Flagship Scorecard (Best Clean Run per Target)

| Workspace | Run ID | Config (R/C/RPS/LLM) | Actors | Requests | Achieved RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 | Target SHA |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- |
| **aspnetcore-realworld** | `sim_20270101_223259` | 20r / c20 / 200rps / 0% | 500 | 64,450 | 54.94 | 57.82 / 385.66 / 1118.57 | 0.6% | N/A | FAILED - 5 crit / 1 high / 1 warn | `94e18d8c` |
| **dromikos** | `sim_20261228_094336` | 1r / c30 / 80rps / 0% | 1,069 | 14,269 | 30.25 | 674.91 / 3273.92 / 3676.48 | 0.0% | 1800/1800 (drop 0) | PASSED - 0 crit / 0 high / 3 warn | `47211640` |
| **fastapi-template** | `sim_20261229_113532` | 3r / c40 / 120rps / 0% | 7,000 | 91,523 | 45.71 | 565.78 / 2808.45 / 4165.03 | 0.0% | N/A | FAILED - 0 crit / 2 high / 2 warn | `7578e890` |
| **go-gin-realworld** | `sim_20261230_184402` | 2r / c25 / 150rps / 0% | 9,000 | 138,627 | 47.21 | 157.92 / 2905.04 / 3920.52 | 0.01% | N/A | PASSED - 0 crit / 0 high / 1 warn | `de2be2ab` |
| **jhipster-sample-app** | `sim_20261231_231738` | 35r / c10 / 250rps / 0% | 1,000 | 105,994 | 37.98 | 18.8 / 52.79 / 1453.57 | 0.0% | 52493/52499 (drop 0) | FAILED - 0 crit / 2 high / 1 warn | `cd6f935f` |
| **logeon** | `sim_20261227_121606` | 1r / c8 / 25rps / 0% | 1,000 | 8,391 | 4.73 | 754.81 / 2845.53 / 4322.46 | 0.04% | N/A | FAILED - 0 crit / 3 high / 15 warn | `b554ffbe` |
| **node-express-realworld** | `sim_20261230_131242` | 2r / c40 / 150rps / 5% | 9,000 | 165,209 | 42.14 | 456.22 / 4324.78 / 4718.61 | 0.0% | N/A | FAILED - 0 crit / 1 high / 2 warn | `30b68e1e` |
| **sieve** | `sim_20261229_132657` | 1r / c40 / 120rps / 0% | 9,000 | 87,540 | 10.84 | 2993.18 / 10001.67 / 15018.24 | 6.18% | N/A | FAILED - 0 crit / 18 high / 21 warn | `92a61740` |
| **spring-petclinic-rest** | `sim_20261231_115412` | 3r / c40 / 180rps / 0% | 8,000 | 134,196 | 100.11 | 14.17 / 69.34 / 89.37 | 0.0% | N/A | PASSED - 0 crit / 0 high / 0 warn | `04e7c085` |

## Findings Triage Breakdown

| Category | Unique Findings | Total Occurrences | Confirmed | Reproducer Exported | False Positive |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `auth_bypass_leak` | 5 | 31 | 0 | 0 | 5 |
| `latency_spike` | 65 | 152 | 0 | 65 | 0 |
| `network_error` | 30 | 35 | 0 | 30 | 0 |
| `unhandled_5xx` | 3 | 3 | 0 | 3 | 0 |

## Deduplicated Finding Register

| Finding ID | Workspace | Severity | Category | Endpoint | Occurrences | Runs | Status | Triage Note |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |
| `FINDING-001` | aspnetcore-realworld | CRITICAL | `auth_bypass_leak` | `GET:/api/articles` | 7 | 7 | false_positive | Public RealWorld endpoint; OpenAPI schema marks optional global Authorization header. |
| `FINDING-002` | aspnetcore-realworld | CRITICAL | `auth_bypass_leak` | `GET:/api/articles/{slug}` | 7 | 7 | false_positive | Public RealWorld endpoint; OpenAPI schema marks optional global Authorization header. |
| `FINDING-003` | aspnetcore-realworld | CRITICAL | `auth_bypass_leak` | `GET:/api/tags` | 7 | 7 | false_positive | Public RealWorld endpoint; OpenAPI schema marks optional global Authorization header. |
| `FINDING-004` | aspnetcore-realworld | CRITICAL | `auth_bypass_leak` | `POST:/api/users` | 7 | 7 | false_positive | Public RealWorld endpoint; OpenAPI schema marks optional global Authorization header. |
| `FINDING-005` | aspnetcore-realworld | CRITICAL | `auth_bypass_leak` | `POST:/api/users/login` | 3 | 3 | false_positive | Public RealWorld endpoint; OpenAPI schema marks optional global Authorization header. |
| `FINDING-006` | sieve | CRITICAL | `unhandled_5xx` | `GET:/api/v1/movies/{movie_id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-007` | sieve | CRITICAL | `unhandled_5xx` | `POST:/api/v1/ratings/onboarding` | 1 | 1 | reproducer_exported | - |
| `FINDING-008` | sieve | CRITICAL | `unhandled_5xx` | `PUT:/api/v1/ratings` | 1 | 1 | reproducer_exported | - |
| `FINDING-009` | aspnetcore-realworld | HIGH | `network_error` | `POST:/api/users` | 3 | 3 | reproducer_exported | - |
| `FINDING-010` | sieve | HIGH | `network_error` | `POST:/api/v1/auth/register` | 2 | 2 | reproducer_exported | - |
| `FINDING-011` | sieve | HIGH | `network_error` | `POST:/api/v1/ratings/onboarding` | 2 | 2 | reproducer_exported | - |
| `FINDING-012` | sieve | HIGH | `network_error` | `PUT:/api/v1/ratings` | 2 | 2 | reproducer_exported | - |
| `FINDING-013` | aspnetcore-realworld | HIGH | `network_error` | `POST:/api/users/login` | 1 | 1 | reproducer_exported | - |
| `FINDING-014` | fastapi-template | HIGH | `network_error` | `GET:/api/v1/items` | 1 | 1 | reproducer_exported | - |
| `FINDING-015` | fastapi-template | HIGH | `network_error` | `POST:/api/v1/items` | 1 | 1 | reproducer_exported | - |
| `FINDING-016` | jhipster-sample-app | HIGH | `network_error` | `GET:/api/operations/{id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-017` | jhipster-sample-app | HIGH | `network_error` | `POST:/api/operations` | 1 | 1 | reproducer_exported | - |
| `FINDING-018` | logeon | HIGH | `network_error` | `GET:/api/v1/events/{event_id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-019` | logeon | HIGH | `network_error` | `POST:/api/v1/bookings/{booking_id}/checkout` | 1 | 1 | reproducer_exported | - |
| `FINDING-020` | logeon | HIGH | `network_error` | `POST:/api/v1/webhooks/payments` | 1 | 1 | reproducer_exported | - |
| `FINDING-021` | node-express-realworld | HIGH | `network_error` | `GET:/` | 1 | 1 | reproducer_exported | - |
| `FINDING-022` | sieve | HIGH | `network_error` | `GET:/api/v1/auth/me` | 1 | 1 | reproducer_exported | - |
| `FINDING-023` | sieve | HIGH | `network_error` | `GET:/api/v1/movies` | 1 | 1 | reproducer_exported | - |
| `FINDING-024` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/genres` | 1 | 1 | reproducer_exported | - |
| `FINDING-025` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/onboarding-seeds` | 1 | 1 | reproducer_exported | - |
| `FINDING-026` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/{movie_id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-027` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/{movie_id}/reviews` | 1 | 1 | reproducer_exported | - |
| `FINDING-028` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/{movie_id}/similar` | 1 | 1 | reproducer_exported | - |
| `FINDING-029` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/{movie_id}/videos` | 1 | 1 | reproducer_exported | - |
| `FINDING-030` | sieve | HIGH | `network_error` | `GET:/api/v1/movies/{movie_id}/watch-providers` | 1 | 1 | reproducer_exported | - |
| `FINDING-031` | sieve | HIGH | `network_error` | `GET:/api/v1/profile/taste` | 1 | 1 | reproducer_exported | - |
| `FINDING-032` | sieve | HIGH | `network_error` | `GET:/api/v1/ratings` | 1 | 1 | reproducer_exported | - |
| `FINDING-033` | sieve | HIGH | `network_error` | `GET:/api/v1/recommendations` | 1 | 1 | reproducer_exported | - |
| `FINDING-034` | sieve | HIGH | `network_error` | `GET:/api/v1/watchlist` | 1 | 1 | reproducer_exported | - |
| `FINDING-035` | sieve | HIGH | `network_error` | `POST:/api/v1/auth/login` | 1 | 1 | reproducer_exported | - |
| `FINDING-036` | sieve | HIGH | `network_error` | `POST:/api/v1/events` | 1 | 1 | reproducer_exported | - |
| `FINDING-037` | sieve | HIGH | `network_error` | `PUT:/api/v1/movies/{movie_id}/reviews` | 1 | 1 | reproducer_exported | - |
| `FINDING-038` | spring-petclinic-rest | HIGH | `network_error` | `GET:/api/vets` | 1 | 1 | reproducer_exported | - |
| `FINDING-039` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/recommendations` | 13 | 13 | reproducer_exported | - |
| `FINDING-040` | sieve | MEDIUM | `latency_spike` | `POST:/api/v1/auth/register` | 9 | 9 | reproducer_exported | - |
| `FINDING-041` | aspnetcore-realworld | MEDIUM | `latency_spike` | `POST:/api/users` | 7 | 7 | reproducer_exported | - |
| `FINDING-042` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/genres` | 6 | 6 | reproducer_exported | - |
| `FINDING-043` | jhipster-sample-app | MEDIUM | `latency_spike` | `POST:/api/authenticate` | 5 | 5 | reproducer_exported | - |
| `FINDING-044` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies` | 5 | 5 | reproducer_exported | - |
| `FINDING-045` | dromikos | MEDIUM | `latency_spike` | `POST:/api/v1/auth/login` | 4 | 4 | reproducer_exported | - |
| `FINDING-046` | dromikos | MEDIUM | `latency_spike` | `POST:/api/v1/auth/register` | 4 | 4 | reproducer_exported | - |
| `FINDING-047` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/{movie_id}/reviews` | 4 | 4 | reproducer_exported | - |
| `FINDING-048` | go-gin-realworld | MEDIUM | `latency_spike` | `POST:/api/articles` | 3 | 3 | reproducer_exported | - |
| `FINDING-049` | node-express-realworld | MEDIUM | `latency_spike` | `POST:/api/users` | 3 | 3 | reproducer_exported | - |
| `FINDING-050` | node-express-realworld | MEDIUM | `latency_spike` | `POST:/api/users/login` | 3 | 3 | reproducer_exported | - |
| `FINDING-051` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/{movie_id}` | 3 | 3 | reproducer_exported | - |
| `FINDING-052` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/{movie_id}/similar` | 3 | 3 | reproducer_exported | - |
| `FINDING-053` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/{movie_id}/videos` | 3 | 3 | reproducer_exported | - |
| `FINDING-054` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/{movie_id}/watch-providers` | 3 | 3 | reproducer_exported | - |
| `FINDING-055` | sieve | MEDIUM | `latency_spike` | `PUT:/api/v1/ratings` | 3 | 3 | reproducer_exported | - |
| `FINDING-056` | fastapi-template | MEDIUM | `latency_spike` | `POST:/api/v1/login/access-token` | 2 | 2 | reproducer_exported | - |
| `FINDING-057` | fastapi-template | MEDIUM | `latency_spike` | `POST:/api/v1/users/signup` | 2 | 2 | reproducer_exported | - |
| `FINDING-058` | go-gin-realworld | MEDIUM | `latency_spike` | `POST:/api/users` | 2 | 2 | reproducer_exported | - |
| `FINDING-059` | logeon | MEDIUM | `latency_spike` | `DELETE:/api/v1/holds/{booking_id}` | 2 | 2 | reproducer_exported | - |
| `FINDING-060` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/bookings/me` | 2 | 2 | reproducer_exported | - |
| `FINDING-061` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/bookings/{booking_id}` | 2 | 2 | reproducer_exported | - |
| `FINDING-062` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/bookings/{booking_id}/tickets` | 2 | 2 | reproducer_exported | - |
| `FINDING-063` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/events` | 2 | 2 | reproducer_exported | - |
| `FINDING-064` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/events/catalog` | 2 | 2 | reproducer_exported | - |
| `FINDING-065` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/events/{event_id}` | 2 | 2 | reproducer_exported | - |
| `FINDING-066` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/events/{event_id}/queue/status` | 2 | 2 | reproducer_exported | - |
| `FINDING-067` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/events/{event_id}/seats` | 2 | 2 | reproducer_exported | - |
| `FINDING-068` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/titles/{event_id}` | 2 | 2 | reproducer_exported | - |
| `FINDING-069` | logeon | MEDIUM | `latency_spike` | `POST:/api/v1/bookings/{booking_id}/checkout` | 2 | 2 | reproducer_exported | - |
| `FINDING-070` | logeon | MEDIUM | `latency_spike` | `POST:/api/v1/events/{event_id}/holds` | 2 | 2 | reproducer_exported | - |
| `FINDING-071` | logeon | MEDIUM | `latency_spike` | `POST:/api/v1/events/{event_id}/queue/join` | 2 | 2 | reproducer_exported | - |
| `FINDING-072` | logeon | MEDIUM | `latency_spike` | `POST:/api/v1/webhooks/payments` | 2 | 2 | reproducer_exported | - |
| `FINDING-073` | sieve | MEDIUM | `latency_spike` | `POST:/api/v1/ratings/onboarding` | 2 | 2 | reproducer_exported | - |
| `FINDING-074` | sieve | MEDIUM | `latency_spike` | `PUT:/api/v1/watchlist` | 2 | 2 | reproducer_exported | - |
| `FINDING-075` | spring-petclinic-rest | MEDIUM | `latency_spike` | `GET:/` | 2 | 2 | reproducer_exported | - |
| `FINDING-076` | spring-petclinic-rest | MEDIUM | `latency_spike` | `GET:/api/owners` | 2 | 2 | reproducer_exported | - |
| `FINDING-077` | spring-petclinic-rest | MEDIUM | `latency_spike` | `PATCH:/` | 2 | 2 | reproducer_exported | - |
| `FINDING-078` | spring-petclinic-rest | MEDIUM | `latency_spike` | `POST:/` | 2 | 2 | reproducer_exported | - |
| `FINDING-079` | aspnetcore-realworld | MEDIUM | `latency_spike` | `POST:/api/users/login` | 1 | 1 | reproducer_exported | - |
| `FINDING-080` | dromikos | MEDIUM | `latency_spike` | `POST:/api/v1/orders` | 1 | 1 | reproducer_exported | - |
| `FINDING-081` | jhipster-sample-app | MEDIUM | `latency_spike` | `GET:/api/bank-accounts/{id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-082` | jhipster-sample-app | MEDIUM | `latency_spike` | `GET:/api/labels/{id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-083` | jhipster-sample-app | MEDIUM | `latency_spike` | `GET:/api/operations/{id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-084` | jhipster-sample-app | MEDIUM | `latency_spike` | `POST:/api/bank-accounts` | 1 | 1 | reproducer_exported | - |
| `FINDING-085` | jhipster-sample-app | MEDIUM | `latency_spike` | `POST:/api/labels` | 1 | 1 | reproducer_exported | - |
| `FINDING-086` | jhipster-sample-app | MEDIUM | `latency_spike` | `POST:/api/operations` | 1 | 1 | reproducer_exported | - |
| `FINDING-087` | logeon | MEDIUM | `latency_spike` | `GET:/api/v1/auth/me` | 1 | 1 | reproducer_exported | - |
| `FINDING-088` | sieve | MEDIUM | `latency_spike` | `DELETE:/api/v1/ratings/{movie_id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-089` | sieve | MEDIUM | `latency_spike` | `DELETE:/api/v1/watchlist/{movie_id}` | 1 | 1 | reproducer_exported | - |
| `FINDING-090` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/auth/me` | 1 | 1 | reproducer_exported | - |
| `FINDING-091` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/movies/onboarding-seeds` | 1 | 1 | reproducer_exported | - |
| `FINDING-092` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/profile/taste` | 1 | 1 | reproducer_exported | - |
| `FINDING-093` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/ratings` | 1 | 1 | reproducer_exported | - |
| `FINDING-094` | sieve | MEDIUM | `latency_spike` | `GET:/api/v1/watchlist` | 1 | 1 | reproducer_exported | - |
| `FINDING-095` | sieve | MEDIUM | `latency_spike` | `POST:/api/v1/auth/login` | 1 | 1 | reproducer_exported | - |
| `FINDING-096` | sieve | MEDIUM | `latency_spike` | `POST:/api/v1/events` | 1 | 1 | reproducer_exported | - |
| `FINDING-097` | sieve | MEDIUM | `latency_spike` | `PUT:/api/v1/movies/{movie_id}/reviews` | 1 | 1 | reproducer_exported | - |
| `FINDING-098` | spring-petclinic-rest | MEDIUM | `latency_spike` | `DELETE:/api/owners/{ownerId}` | 1 | 1 | reproducer_exported | - |
| `FINDING-099` | spring-petclinic-rest | MEDIUM | `latency_spike` | `GET:/api/owners/{ownerId}` | 1 | 1 | reproducer_exported | - |
| `FINDING-100` | spring-petclinic-rest | MEDIUM | `latency_spike` | `GET:/api/vets` | 1 | 1 | reproducer_exported | - |
| `FINDING-101` | spring-petclinic-rest | MEDIUM | `latency_spike` | `POST:/api/owners` | 1 | 1 | reproducer_exported | - |
| `FINDING-102` | spring-petclinic-rest | MEDIUM | `latency_spike` | `PUT:/` | 1 | 1 | reproducer_exported | - |
| `FINDING-103` | spring-petclinic-rest | MEDIUM | `latency_spike` | `PUT:/api/owners/{ownerId}` | 1 | 1 | reproducer_exported | - |

## Complete Simulation Audit Ledger (All Runs)

| Run ID | Workspace | Class | Config (R/C/RPS/LLM) | Actors | Requests | RPS | p50 / p95 / p99 (ms) | Err % | WorldBus | Stage 4 | Target SHA |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- | :--- | :--- |
| `sim_20270101_225445` | aspnetcore-realworld | scale | 20r / c10 / 200rps / 0% | 100 | 14,357 | 47.28 | 65.52 / 233.5 / 508.17 | 0.0% | N/A | FAILED - 4 crit / 0 high / 1 warn | `94e18d8c` |
| `sim_20270101_223259` | aspnetcore-realworld | scale | 20r / c20 / 200rps / 0% | 500 | 64,450 | 54.94 | 57.82 / 385.66 / 1118.57 | 0.6% | N/A | FAILED - 5 crit / 1 high / 1 warn | `94e18d8c` |
| `sim_20270101_222200` | aspnetcore-realworld | validation | 1r / c10 / 20rps / 0% | 20 | 160 | 8.82 | 59.81 / 3902.46 / 5950.67 | 0.0% | N/A | FAILED - 4 crit / 0 high / 1 warn | `94e18d8c` |
| `sim_20270101_160804` | aspnetcore-realworld | validation | 1r / c5 / 50rps / 0% | 10 | 90 | 12.36 | 58.65 / 837.21 / 2546.58 | 0.0% | N/A | FAILED - 4 crit / 0 high / 1 warn | `94e18d8c` |
| `sim_20270101_193708` | jhipster-sample-app | aborted/degraded | 1r / c10 / 20rps / 0% | 1,000 | 3,570 | 0.0 | 31.4 / 13104.11 / 19296.1 | 0.0% | 0/0 (drop 0) | PASSED - 0 crit / 0 high / 0 warn | `cd6f935f` |
| `sim_20261231_231738` | jhipster-sample-app | scale | 35r / c10 / 250rps / 0% | 1,000 | 105,994 | 37.98 | 18.8 / 52.79 / 1453.57 | 0.0% | 52493/52499 (drop 0) | FAILED - 0 crit / 2 high / 1 warn | `cd6f935f` |
| `sim_20261231_230728` | jhipster-sample-app | validation | 5r / c10 / 150rps / 0% | 200 | 3,200 | 12.72 | 21.34 / 1497.17 / 4545.7 | 0.0% | 1500/1500 (drop 0) | PASSED - 0 crit / 0 high / 1 warn | `cd6f935f` |
| `sim_20261231_225605` | jhipster-sample-app | validation | 1r / c20 / 40rps / 0% | 200 | 792 | 4.16 | 171.9 / 5982.1 / 8819.9 | 0.0% | 292/300 (drop 0) | PASSED - 0 crit / 0 high / 7 warn | `cd6f935f` |
| `sim_20261231_225358` | jhipster-sample-app | validation | 1r / c20 / 80rps / 0% | 101 | 107 | 8.03 | 1291.53 / 1655.21 / 4776.92 | 0.0% | 3/3 (drop 0) | PASSED - 0 crit / 0 high / 1 warn | `cd6f935f` |
| `sim_20261231_225328` | jhipster-sample-app | validation | 1r / c10 / 80rps / 0% | 31 | 37 | 4.85 | 610.02 / 4088.97 / 4626.47 | 0.0% | 3/3 (drop 0) | PASSED - 0 crit / 0 high / 1 warn | `cd6f935f` |
| `sim_20261231_134817` | aspnetcore-realworld | validation | 1r / c20 / 150rps / 0% | 100 | 758 | 22.53 | 56.12 / 3844.83 / 12217.39 | 0.79% | N/A | FAILED - 4 crit / 1 high / 1 warn | `94e18d8c` |
| `sim_20261231_131210` | aspnetcore-realworld | validation | 1r / c30 / 80rps / 0% | 100 | 963 | 18.99 | 79.69 / 8233.13 / 15028.56 | 21.6% | N/A | FAILED - 5 crit / 2 high / 2 warn | `94e18d8c` |
| `sim_20261231_131129` | aspnetcore-realworld | validation | 1r / c10 / 50rps / 0% | 30 | 270 | 11.67 | 58.24 / 965.66 / 10987.43 | 0.0% | N/A | FAILED - 5 crit / 0 high / 1 warn | `94e18d8c` |
| `sim_20261231_115412` | spring-petclinic-rest | scale | 3r / c40 / 180rps / 0% | 8,000 | 134,196 | 100.11 | 14.17 / 69.34 / 89.37 | 0.0% | N/A | PASSED - 0 crit / 0 high / 0 warn | `04e7c085` |
| `sim_20261231_112115` | spring-petclinic-rest | scale | 3r / c40 / 150rps / 0% | 2,000 | 33,474 | 97.79 | 17.63 / 76.17 / 112.14 | 0.0% | N/A | PASSED - 0 crit / 0 high / 0 warn | `04e7c085` |
| `sim_20261230_225935` | spring-petclinic-rest | validation | 1r / c20 / 80rps / 0% | 100 | 600 | 5.15 | 2170.9 / 11985.23 / 17444.98 | 0.17% | N/A | FAILED - 0 crit / 1 high / 6 warn | `04e7c085` |
| `sim_20261230_221042` | spring-petclinic-rest | aborted/degraded | 1r / c40 / 20rps / 0% | 5,000 | 16,201 | 0.0 | 3343.96 / 19064.03 / 46046.52 | 1.14% | N/A | PASSED - 0 crit / 0 high / 0 warn | `04e7c085` |
| `sim_20261230_220937` | spring-petclinic-rest | validation | 1r / c20 / 80rps / 0% | 100 | 600 | 46.26 | 173.47 / 760.0 / 1385.59 | 0.0% | N/A | PASSED - 0 crit / 0 high / 0 warn | `04e7c085` |
| `sim_20261230_214030` | spring-petclinic-rest | validation | 1r / c20 / 100rps / 0% | 500 | 3,000 | 24.6 | 593.26 / 1964.94 / 2866.33 | 0.0% | N/A | PASSED - 0 crit / 0 high / 4 warn | `04e7c085` |
| `sim_20261230_213909` | spring-petclinic-rest | validation | 1r / c20 / 80rps / 0% | 30 | 180 | 16.87 | 494.66 / 2076.4 / 3519.16 | 0.0% | N/A | PASSED - 0 crit / 0 high / 4 warn | `04e7c085` |
| `sim_20261230_184402` | go-gin-realworld | scale | 2r / c25 / 150rps / 0% | 9,000 | 138,627 | 47.21 | 157.92 / 2905.04 / 3920.52 | 0.01% | N/A | PASSED - 0 crit / 0 high / 1 warn | `de2be2ab` |
| `sim_20261230_184134` | go-gin-realworld | validation | 1r / c20 / 80rps / 0% | 50 | 450 | 43.24 | 112.48 / 900.93 / 1649.6 | 0.0% | N/A | PASSED - 0 crit / 0 high / 2 warn | `de2be2ab` |
| `sim_20261230_174133` | go-gin-realworld | aborted/degraded | 1r / c40 / 20rps / 0% | 9,000 | 71,122 | 0.0 | 503.68 / 1093.44 / 1680.08 | 43.59% | N/A | PASSED - 0 crit / 0 high / 0 warn | `de2be2ab` |
| `sim_20261230_173648` | go-gin-realworld | validation | 1r / c30 / 100rps / 0% | 500 | 4,500 | 68.98 | 206.44 / 1123.49 / 2002.11 | 0.0% | N/A | PASSED - 0 crit / 0 high / 1 warn | `de2be2ab` |
| `sim_20261230_173537` | go-gin-realworld | validation | 1r / c20 / 40rps / 0% | 30 | 270 | 28.95 | 58.33 / 539.54 / 924.38 | 0.0% | N/A | PASSED - 0 crit / 0 high / 1 warn | `de2be2ab` |
| `sim_20261230_131242` | node-express-realworld | scale | 2r / c40 / 150rps / 5% | 9,000 | 165,209 | 42.14 | 456.22 / 4324.78 / 4718.61 | 0.0% | N/A | FAILED - 0 crit / 1 high / 2 warn | `30b68e1e` |
| `sim_20261230_130529` | node-express-realworld | validation | 1r / c30 / 80rps / 0% | 500 | 4,500 | 29.51 | 145.12 / 3350.73 / 3711.48 | 0.0% | N/A | PASSED - 0 crit / 0 high / 2 warn | `30b68e1e` |
| `sim_20261230_130045` | node-express-realworld | validation | 1r / c20 / 30rps / 0% | 20 | 180 | 14.71 | 61.27 / 2140.48 / 4099.69 | 0.0% | N/A | PASSED - 0 crit / 0 high / 2 warn | `30b68e1e` |
| `sim_20261229_132657` | sieve | scale | 1r / c40 / 120rps / 0% | 9,000 | 87,540 | 10.84 | 2993.18 / 10001.67 / 15018.24 | 6.18% | N/A | FAILED - 0 crit / 18 high / 21 warn | `92a61740` |
| `sim_20261229_113532` | fastapi-template | scale | 3r / c40 / 120rps / 0% | 7,000 | 91,523 | 45.71 | 565.78 / 2808.45 / 4165.03 | 0.0% | N/A | FAILED - 0 crit / 2 high / 2 warn | `7578e890` |
| `sim_20261229_112352` | fastapi-template | validation | 2r / c25 / 80rps / 0% | 500 | 4,915 | 37.36 | 337.43 / 1922.0 / 2529.31 | 0.0% | N/A | PASSED - 0 crit / 0 high / 2 warn | `7578e890` |
| `sim_20261228_224012` | dromikos | validation | 1r / c15 / 40rps / 0% | 99 | 495 | 19.57 | 131.61 / 1711.76 / 2024.11 | 0.0% | 54/54 (drop 0) | PASSED - 0 crit / 0 high / 2 warn | `47211640` |
| `sim_20261228_094336` | dromikos | scale | 1r / c30 / 80rps / 0% | 1,069 | 14,269 | 30.25 | 674.91 / 3273.92 / 3676.48 | 0.0% | 1800/1800 (drop 0) | PASSED - 0 crit / 0 high / 3 warn | `47211640` |
| `sim_20261228_092306` | dromikos | scale | 1r / c30 / 80rps / 0% | 1,069 | 14,269 | 30.46 | 657.12 / 3191.82 / 3557.46 | 0.0% | 1800/1800 (drop 0) | PASSED - 0 crit / 0 high / 2 warn | `47211640` |
| `sim_20261228_091809` | dromikos | validation | 1r / c24 / 60rps / 0% | 54 | 450 | 24.76 | 297.25 / 2669.03 / 3181.05 | 0.0% | 54/54 (drop 0) | PASSED - 0 crit / 0 high / 2 warn | `47211640` |
| `sim_20261228_085539` | dromikos | validation | 1r / c8 / 25rps / 0% | 19 | 229 | 20.88 | 71.31 / 548.01 / 686.1 | 0.0% | 30/30 (drop 0) | PASSED - 0 crit / 0 high / 0 warn | `47211640` |
| `sim_20261228_085443` | dromikos | aborted/degraded | 1r / c8 / 20rps / 0% | 19 | 143 | 0.0 | 66.03 / 774.08 / 1200.11 | 0.7% | 0/0 (drop 0) | PASSED - 0 crit / 0 high / 0 warn | `47211640` |
| `sim_20261227_121606` | logeon | scale | 1r / c8 / 25rps / 0% | 1,000 | 8,391 | 4.73 | 754.81 / 2845.53 / 4322.46 | 0.04% | N/A | FAILED - 0 crit / 3 high / 15 warn | `b554ffbe` |
| `sim_20261227_120245` | logeon | validation | 1r / c6 / 20rps / 0% | 30 | 252 | 3.32 | 382.4 / 3568.54 / 3978.35 | 0.0% | N/A | PASSED - 0 crit / 0 high / 14 warn | `b554ffbe` |
| `sim_20261226_121142` | sieve | scale | 1r / c8 / 25rps / 100% | 1,000 | 8,000 | 5.84 | 39.23 / 2089.96 / 2656.28 | 0.0% | N/A | PASSED - 0 crit / 0 high / 7 warn | `92a61740` |
| `sim_20261226_120628` | sieve | validation | 1r / c6 / 20rps / 100% | 30 | 240 | 4.71 | 37.53 / 2089.97 / 2719.69 | 0.0% | N/A | PASSED - 0 crit / 0 high / 8 warn | `92a61740` |
| `sim_20261226_102814` | sieve | validation | 1r / c6 / 20rps / 100% | 30 | 240 | 1.88 | 653.84 / 2498.76 / 4301.87 | 6.67% | N/A | PASSED - 0 crit / 0 high / 4 warn | `92a61740` |
| `sim_20261226_101907` | sieve | validation | 2r / c2 / 10rps / 100% | 10 | 151 | 2.11 | 27.11 / 2071.57 / 2084.24 | 0.0% | N/A | PASSED - 0 crit / 0 high / 1 warn | `92a61740` |
| `sim_20261226_100617` | sieve | validation | 2r / c2 / 10rps / 100% | 10 | 136 | 3.18 | 29.07 / 2066.14 / 2073.78 | 13.24% | N/A | PASSED - 0 crit / 0 high / 1 warn | `92a61740` |
| `sim_20261226_100221` | sieve | aborted/degraded | 1r / c2 / 10rps / 100% | 10 | 10 | 0.92 | 2039.54 / 2072.5 / 2084.83 | 100.0% | N/A | FAILED - 0 crit / 1 high / 1 warn | `92a61740` |
| `sim_20261226_095113` | sieve | validation | 2r / c2 / 10rps / 100% | 10 | 148 | 3.91 | 23.08 / 2061.47 / 2079.01 | 12.84% | N/A | PASSED - 0 crit / 0 high / 1 warn | `92a61740` |
| `sim_20261226_085356` | sieve | validation | 2r / c8 / 25rps / 0% | 20 | 278 | 9.66 | 27.82 / 2422.39 / 3586.91 | 12.23% | N/A | PASSED - 0 crit / 0 high / 4 warn | `92a61740` |
| `sim_20261226_083859` | sieve | validation | 2r / c8 / 25rps / 0% | 50 | 698 | 10.39 | 41.83 / 2531.59 / 3843.4 | 0.0% | N/A | PASSED - 0 crit / 0 high / 4 warn | `92a61740` |
| `sim_20261226_081540` | sieve | validation | 1r / c8 / 25rps / 0% | 100 | 800 | 9.45 | 30.41 / 2624.45 / 3204.0 | 0.0% | N/A | PASSED - 0 crit / 0 high / 3 warn | `92a61740` |
| `sim_20261226_071200` | sieve | validation | 1r / c8 / 25rps / 0% | 100 | 800 | 2.86 | 1133.72 / 12867.9 / 15013.16 | 5.88% | N/A | FAILED - 3 crit / 3 high / 6 warn | `92a61740` |
| `sim_20261226_065242` | sieve | validation | 1r / c3 / 8rps / 0% | 15 | 135 | 2.83 | 145.76 / 3218.16 / 4361.31 | 0.0% | N/A | PASSED - 0 crit / 0 high / 4 warn | `92a61740` |
| `sim_20261226_060743` | sieve | validation | 1r / c3 / 8rps / 0% | 15 | 135 | 5.13 | 49.19 / 2069.0 / 2868.64 | 11.11% | N/A | PASSED - 0 crit / 0 high / 1 warn | `92a61740` |

## Methodology & Environment Notes

- **Execution Environment:** Single-host local Docker containers (`127.0.0.1`); tail latencies reflect single-machine resource sharing and database engine ceilings (e.g., SQLite write locking under concurrent writes on `aspnetcore-realworld` and `go-gin-realworld`).
- **False-Positive Adjudication:** `aspnetcore-realworld` `auth_bypass_leak` alerts on `GET:/api/articles`, `GET:/api/articles/{slug}`, `GET:/api/tags`, `POST:/api/users`, and `POST:/api/users/login` are adjudicated as `false_positive` because the RealWorld spec intentionally allows anonymous access while the ASP.NET Core OpenAPI schema declares optional global Bearer auth.
- **Aborted / Degraded Runs:** Runs with `0.0` achieved RPS or `>= 25%` error rate are retained in the Complete Audit Ledger for transparency (accounting for historical abandoned workflows) and excluded from the Per-Repository Flagship Scorecard.
- **Contention Roadmap:** Baseline Group A/B runs use isolated per-actor entities (`Hot Pool K=0`); controlled shared-entity write contention (`Hot Pool K>0`) is tracked separately.
