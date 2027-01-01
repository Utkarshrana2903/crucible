# Security Policy & Threat Model

Crucible inspects repositories, sends high-concurrency HTTP traffic, and exports executable `curl`/`pytest` reproducers. Treat it as a developer security/reliability tool with explicit local boundaries.

## Security Boundaries

| Risk Surface | Current Control / Requirement |
| :--- | :--- |
| **Control Plane Exposure** | `crucible ui` binds strictly to `127.0.0.1` (localhost-only) by default. Do not expose it to public networks without an authenticating reverse proxy. |
| **Target Authorization (SSRF / Abuse)** | Default simulations target localhost / private ranges. Never run Crucible against third-party or production hosts without explicit written authorization. |
| **Untrusted Repositories** | Discovery parses source statically via Tree-sitter, but running target containers or build commands from untrusted repos should always happen inside an isolated disposable VM/container. |
| **Generated Reproducers** | Exported `curl` and `pytest` scripts are never executed automatically when viewed; inspect them before execution. |
| **Secrets & Credentials** | Never commit `.env` files, API keys, live session tokens, or real user PII into `.crucible/` artifacts or benchmark submissions. |
| **Audit Integrity** | Grouped and Full Audit PDFs embed a SHA-256 ledger digest for tamper detection relative to the JSON ledger; cryptographic signing (Ed25519) is planned for v2.0. |

## Reporting a Vulnerability

If you discover a security vulnerability in Crucible (path traversal, command injection, secret leakage, or SSRF bypass), please open a private security advisory on GitHub or contact the maintainer directly before public disclosure. Include reproduction steps and affected commit SHA.
