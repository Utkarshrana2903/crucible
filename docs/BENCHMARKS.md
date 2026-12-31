# Crucible Cross-Repository Benchmarks

Auto-generated from the central Crucible Benchmark Ledger (`updated_at: 2026-12-31T07:07:37.955319+00:00`).

## Cumulative Ledger Totals

- **Repositories Tested:** 7 (dromikos, fastapi-template, go-gin-realworld, logeon, node-express-realworld, sieve, spring-petclinic-rest)
- **Total Simulation Runs:** 39
- **Total Synthetic Actors:** 65,089
- **Total HTTP Requests:** 779,940
- **Workflows Completed:** 98,585
- **WorldBus Events Processed:** 3,738
- **Stage 4 Findings Logged:** 165

---

## Flagship Peak Runs (1 Per Repository)

| Repository | Stack | Peak Run | Actors | Requests | RPS | p50 / p95 / p99 (ms) | 2xx / 4xx / 5xx / NET | Stage 4 |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **node-express-realworld** | javascript, typescript / express | `sim_20261230_131242` | 9,000 | 165,209 | 42.14 | 456.2 / 4324.8 / 4718.6 | 165,208 / 0 / 0 / 1 | FAILED (3) |
| **go-gin-realworld** | go / gin | `sim_20261230_184402` | 9,000 | 138,627 | 47.21 | 157.9 / 2905.0 / 3920.5 | 138,608 / 19 / 0 / 0 | PASSED (1) |
| **spring-petclinic-rest** | Java / Spring Boot | `sim_20261231_115412` | 8,000 | 134,196 | 100.11 | 14.2 / 69.3 / 89.4 | 134,196 / 0 / 0 / 0 | PASSED (0) |
| **fastapi-template** | python, tsx, typescript / fastapi | `sim_20261229_113532` | 7,000 | 91,523 | 45.71 | 565.8 / 2808.4 / 4165.0 | 91,521 / 0 / 0 / 2 | FAILED (4) |
| **sieve** | python, tsx, typescript / fastapi | `sim_20261229_132657` | 9,000 | 87,540 | 10.84 | 2993.2 / 10001.7 / 15018.2 | 82,129 / 3,959 / 0 / 1,452 | FAILED (39) |
| **dromikos** | javascript, python, tsx, typescript / fastapi | `sim_20261228_094336` | 1,069 | 14,269 | 30.25 | 674.9 / 3273.9 / 3676.5 | 14,269 / 0 / 0 / 0 | PASSED (3) |
| **logeon** | javascript, python, tsx, typescript / fastapi | `sim_20261227_121606` | 1,000 | 8,391 | 4.73 | 754.8 / 2845.5 / 4322.5 | 8,388 / 0 / 0 / 3 | FAILED (18) |

---

## Complete Run Ledger (All 39 Runs)

| # | Run ID | Workspace | Stack | Actors | Requests | RPS | p50 / p95 / p99 (ms) | 2xx / 4xx / 5xx / NET | Err % | Workflows | WorldBus | Stage 4 |
| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| 1 | `sim_20261231_115412` | spring-petclinic-rest | Java / Spring Boot | 8,000 | 134,196 | 100.11 | 14.2 / 69.3 / 89.4 | 134,196 / 0 / 0 / 0 | 0.00% | 21,344/22,672 | - | PASSED (0) |
| 2 | `sim_20261231_112115` | spring-petclinic-rest | Java / Spring Boot | 2,000 | 33,474 | 97.79 | 17.6 / 76.2 / 112.1 | 33,474 / 0 / 0 / 0 | 0.00% | 5,318/5,659 | - | PASSED (0) |
| 3 | `sim_20261230_225935` | spring-petclinic-rest | Java / Spring Boot | 100 | 600 | 5.15 | 2170.9 / 11985.2 / 17445.0 | 599 / 0 / 0 / 1 | 0.17% | 100/100 | - | FAILED (7) |
| 4 | `sim_20261230_221042` | spring-petclinic-rest | Java / Spring Boot | 5,000 | 16,201 | 0.00 | 3344.0 / 19064.0 / 46046.5 | 16,017 / 0 / 0 / 184 | 1.14% | 0 | - | PASSED (0) |
| 5 | `sim_20261230_220937` | spring-petclinic-rest | Java / Spring Boot | 100 | 600 | 46.26 | 173.5 / 760.0 / 1385.6 | 600 / 0 / 0 / 0 | 0.00% | 100/100 | - | PASSED (0) |
| 6 | `sim_20261230_214030` | spring-petclinic-rest | Java / Spring Boot | 500 | 3,000 | 24.60 | 593.3 / 1964.9 / 2866.3 | 3,000 / 0 / 0 / 0 | 0.00% | 500/500 | - | PASSED (4) |
| 7 | `sim_20261230_213909` | spring-petclinic-rest | Java / Spring Boot | 30 | 180 | 16.87 | 494.7 / 2076.4 / 3519.2 | 180 / 0 / 0 / 0 | 0.00% | 30/30 | - | PASSED (4) |
| 8 | `sim_20261230_184402` | go-gin-realworld | go / gin | 9,000 | 138,627 | 47.21 | 157.9 / 2905.0 / 3920.5 | 138,608 / 19 / 0 / 0 | 0.01% | 13,955/20,907 | - | PASSED (1) |
| 9 | `sim_20261230_184134` | go-gin-realworld | go / gin | 50 | 450 | 43.24 | 112.5 / 900.9 / 1649.6 | 450 / 0 / 0 / 0 | 0.00% | 50/50 | - | PASSED (2) |
| 10 | `sim_20261230_174133` | go-gin-realworld | go / gin | 9,000 | 43,706 | 0.00 | 437.1 / 1186.7 / 1990.3 | 29,297 / 14,406 / 0 / 3 | 32.97% | 0 | - | PASSED (0) |
| 11 | `sim_20261230_173648` | go-gin-realworld | go / gin | 500 | 4,500 | 68.98 | 206.4 / 1123.5 / 2002.1 | 4,500 / 0 / 0 / 0 | 0.00% | 500/500 | - | PASSED (1) |
| 12 | `sim_20261230_173537` | go-gin-realworld | go / gin | 30 | 270 | 28.95 | 58.3 / 539.5 / 924.4 | 270 / 0 / 0 / 0 | 0.00% | 30/30 | - | PASSED (1) |
| 13 | `sim_20261230_131242` | node-express-realworld | javascript, typescript / express | 9,000 | 165,209 | 42.14 | 456.2 / 4324.8 / 4718.6 | 165,208 / 0 / 0 / 1 | 0.00% | 18,519/22,968 | - | FAILED (3) |
| 14 | `sim_20261230_130529` | node-express-realworld | javascript, typescript / express | 500 | 4,500 | 29.51 | 145.1 / 3350.7 / 3711.5 | 4,500 / 0 / 0 / 0 | 0.00% | 500/500 | - | PASSED (2) |
| 15 | `sim_20261230_130045` | node-express-realworld | javascript, typescript / express | 20 | 180 | 14.71 | 61.3 / 2140.5 / 4099.7 | 180 / 0 / 0 / 0 | 0.00% | 20/20 | - | PASSED (2) |
| 16 | `sim_20261229_132657` | sieve | python, tsx, typescript / fastapi | 9,000 | 87,540 | 10.84 | 2993.2 / 10001.7 / 15018.2 | 82,129 / 3,959 / 0 / 1,452 | 6.18% | 9,477/18,356 | - | FAILED (39) |
| 17 | `sim_20261229_113532` | fastapi-template | python, tsx, typescript / fastapi | 7,000 | 91,523 | 45.71 | 565.8 / 2808.4 / 4165.0 | 91,521 / 0 / 0 / 2 | 0.00% | 18,861/20,026 | - | FAILED (4) |
| 18 | `sim_20261229_112352` | fastapi-template | python, tsx, typescript / fastapi | 500 | 4,915 | 37.36 | 337.4 / 1922.0 / 2529.3 | 4,915 / 0 / 0 / 0 | 0.00% | 951/1,000 | - | PASSED (2) |
| 19 | `sim_20261228_224012` | dromikos | javascript, python, tsx, typescript / fastapi | 99 | 495 | 19.57 | 131.6 / 1711.8 / 2024.1 | 495 / 0 / 0 / 0 | 0.00% | 84/84 | 54 (drop 0) | PASSED (2) |
| 20 | `sim_20261228_094336` | dromikos | javascript, python, tsx, typescript / fastapi | 1,069 | 14,269 | 30.25 | 674.9 / 3273.9 / 3676.5 | 14,269 / 0 / 0 / 0 | 0.00% | 2,800/2,800 | 1,800 (drop 0) | PASSED (3) |
| 21 | `sim_20261228_092306` | dromikos | javascript, python, tsx, typescript / fastapi | 1,069 | 14,269 | 30.46 | 657.1 / 3191.8 / 3557.5 | 14,269 / 0 / 0 / 0 | 0.00% | 2,800/2,800 | 1,800 (drop 0) | PASSED (2) |
| 22 | `sim_20261228_091809` | dromikos | javascript, python, tsx, typescript / fastapi | 54 | 450 | 24.76 | 297.2 / 2669.0 / 3181.1 | 450 / 0 / 0 / 0 | 0.00% | 84/84 | 54 (drop 0) | PASSED (2) |
| 23 | `sim_20261228_085539` | dromikos | javascript, python, tsx, typescript / fastapi | 19 | 229 | 20.88 | 71.3 / 548.0 / 686.1 | 229 / 0 / 0 / 0 | 0.00% | 45/45 | 30 (drop 0) | PASSED (0) |
| 24 | `sim_20261228_085443` | dromikos | javascript, python, tsx, typescript / fastapi | 19 | 143 | 0.00 | 66.0 / 774.1 / 1200.1 | 142 / 0 / 0 / 1 | 0.70% | 0 | - | PASSED (0) |
| 25 | `sim_20261227_121606` | logeon | javascript, python, tsx, typescript / fastapi | 1,000 | 8,391 | 4.73 | 754.8 / 2845.5 / 4322.5 | 8,388 / 0 / 0 / 3 | 0.04% | 997/1,000 | - | FAILED (18) |
| 26 | `sim_20261227_120245` | logeon | javascript, python, tsx, typescript / fastapi | 30 | 252 | 3.32 | 382.4 / 3568.5 / 3978.3 | 252 / 0 / 0 / 0 | 0.00% | 30/30 | - | PASSED (14) |
| 27 | `sim_20261226_121142` | sieve | python, tsx, typescript / fastapi | 1,000 | 8,000 | 5.84 | 39.2 / 2090.0 / 2656.3 | 8,000 / 0 / 0 / 0 | 0.00% | 1,000/1,000 | - | PASSED (7) |
| 28 | `sim_20261226_120628` | sieve | python, tsx, typescript / fastapi | 30 | 240 | 4.71 | 37.5 / 2090.0 / 2719.7 | 240 / 0 / 0 / 0 | 0.00% | 30/30 | - | PASSED (8) |
| 29 | `sim_20261226_102814` | sieve | python, tsx, typescript / fastapi | 30 | 240 | 1.88 | 653.8 / 2498.8 / 4301.9 | 224 / 16 / 0 / 0 | 6.67% | 30/30 | - | PASSED (4) |
| 30 | `sim_20261226_101907` | sieve | python, tsx, typescript / fastapi | 10 | 151 | 2.11 | 27.1 / 2071.6 / 2084.2 | 151 / 0 / 0 / 0 | 0.00% | 20/20 | - | PASSED (1) |
| 31 | `sim_20261226_100617` | sieve | python, tsx, typescript / fastapi | 10 | 136 | 3.18 | 29.1 / 2066.1 / 2073.8 | 118 / 18 / 0 / 0 | 13.24% | 20/20 | - | PASSED (1) |
| 32 | `sim_20261226_100221` | sieve | python, tsx, typescript / fastapi | 10 | 10 | 0.92 | 2039.5 / 2072.5 / 2084.8 | 0 / 0 / 0 / 10 | 100.00% | 0 | - | FAILED (2) |
| 33 | `sim_20261226_095113` | sieve | python, tsx, typescript / fastapi | 10 | 148 | 3.91 | 23.1 / 2061.5 / 2079.0 | 129 / 19 / 0 / 0 | 12.84% | 20/20 | - | PASSED (1) |
| 34 | `sim_20261226_085356` | sieve | python, tsx, typescript / fastapi | 20 | 278 | 9.66 | 27.8 / 2422.4 / 3586.9 | 244 / 34 / 0 / 0 | 12.23% | 40/40 | - | PASSED (4) |
| 35 | `sim_20261226_083859` | sieve | python, tsx, typescript / fastapi | 50 | 698 | 10.39 | 41.8 / 2531.6 / 3843.4 | 698 / 0 / 0 / 0 | 0.00% | 100/100 | - | PASSED (4) |
| 36 | `sim_20261226_081540` | sieve | python, tsx, typescript / fastapi | 100 | 800 | 9.45 | 30.4 / 2624.4 / 3204.0 | 800 / 0 / 0 / 0 | 0.00% | 100/100 | - | PASSED (3) |
| 37 | `sim_20261226_071200` | sieve | python, tsx, typescript / fastapi | 100 | 800 | 2.86 | 1133.7 / 12867.9 / 15013.2 | 753 / 0 / 23 / 24 | 5.88% | 100/100 | - | FAILED (12) |
| 38 | `sim_20261226_065242` | sieve | python, tsx, typescript / fastapi | 15 | 135 | 2.83 | 145.8 / 3218.2 / 4361.3 | 135 / 0 / 0 / 0 | 0.00% | 15/15 | - | PASSED (4) |
| 39 | `sim_20261226_060743` | sieve | python, tsx, typescript / fastapi | 15 | 135 | 5.13 | 49.2 / 2069.0 / 2868.6 | 120 / 15 / 0 / 0 | 11.11% | 15/15 | - | PASSED (1) |
