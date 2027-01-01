# Contributing to Crucible

Contributions are welcome, especially in clearly bounded areas that strengthen verification accuracy and framework coverage.

## High-Impact Contribution Areas

1. **Framework Discovery Adapters** -- Improve AST route/auth extraction for Flask, Django, NestJS, Spring, Go, or ASP.NET Core with unit tests against fixture apps.
2. **Seeded-Defect Benchmark Apps** -- Minimal apps with known injected bugs (ownership/IDOR leak, double booking, lost update, broken idempotency) to measure detection Precision, Recall, and F1.
3. **Stage 4 Detectors & Triage Rules** -- New deterministic invariants or false-positive regression tests.
4. **Workflow & Contention Templates** -- Reusable `roles.yaml` / `workflows.yaml` scenarios, including `Hot Pool K > 0` contention setups.

## Local Development Checks

Before opening a pull request, ensure both checks pass:

```bash
uv sync --extra dev
uv run pytest -q
python scripts/sync_benchmark_docs.py --check
```

Do not edit benchmark totals manually in `README.md` or `docs/BENCHMARKS.md` -- update `benchmarks/ledger.json` and run `python scripts/sync_benchmark_docs.py`.
