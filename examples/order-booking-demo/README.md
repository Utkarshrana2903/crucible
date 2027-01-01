# Crucible 5-Minute Order-Booking Demo (Seeded-Defect Benchmark)

A self-contained FastAPI backend with **5 toggleable production-style defects** (`SEEDED_BUGS=all` vs `SEEDED_BUGS=none`) so any developer can experience Crucible end-to-end -- from API discovery through verified defect confirmation -- in under five minutes.

## Seeded Defects (`ground_truth.json`)

| ID | Category | Endpoint | Bug Behavior (`SEEDED_BUGS=all`) | Fixed (`SEEDED_BUGS=none`) |
| :--- | :--- | :--- | :--- | :--- |
| `BUG-001` | `auth_bypass_leak` | `GET:/api/orders/admin/summary` | Returns `200 OK` without Bearer token | Returns `401 Unauthorized` |
| `BUG-002` | `broken_idempotency` | `POST:/api/payments` | Replayed `Idempotency-Key` creates duplicate `payment_id`s | Returns original `payment_id` |
| `BUG-003` | `unhandled_5xx` | `POST:/api/orders/{order_id}/ship` | Shipping a cancelled order crashes with HTTP `500` | Returns `409 Conflict` |
| `BUG-004` | `domain_invariant` | `GET:/api/orders/{order_id}` | User `bob` reads `alice`'s order (IDOR) | Returns `403 Forbidden` |
| `BUG-005` | `domain_invariant` | `POST:/api/orders` | Concurrent buyers on `SKU-LAST-SEAT` oversell (`remaining_stock < 0`) | Serialized via lock (`409` on loser) |

## Quickstart

```bash
# 1. Start the demo backend (all 5 bugs active by default)
uv run uvicorn app:app --app-dir examples/order-booking-demo --host 127.0.0.1 --port 8099

# 2. Discover routes & OpenAPI schemas
uv run crucible discover --repo examples/order-booking-demo --target http://127.0.0.1:8099 --no-llm

# 3. Or run the full automated ground-truth benchmark test (Discovery -> Verify -> Reproducer Execution -> Precision/Recall/F1)
uv run pytest -v tests/test_seeded_defect_benchmark.py
```
