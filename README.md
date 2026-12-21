# Crucible

Repo-agnostic **Hybrid Traffic & Chaos Agent Swarm**. Point Crucible at any backend repository and a running base URL to automatically discover APIs, compile high-RPS deterministic load scripts (k6/Locust), run a live stateful adversarial LLM agent swarm concurrently, verify system invariants, and export minimal `curl`/`pytest` reproducers.

## Pipeline

1. **Discover (`crucible discover`)** — OpenAPI fast-path → Tree-sitter static AST extraction → grounded LLM edge & invariant synthesis into `.crucible/api_graph.json`.
2. **Compile (`crucible compile`)** — Generates deterministic k6/Locust load scripts alongside stratified personas and chaos missions.
3. **Run (`crucible run`)** — Executes background high-RPS load simultaneously with a live stateful chaos agent swarm.
4. **Verify (`crucible verify`)** — Evaluates zero-config universal checks + human-approved `invariants.yaml` and emits minimal reproducers.

## Quickstart

```bash
uv sync --extra dev
uv run crucible --help
uv run pytest -v