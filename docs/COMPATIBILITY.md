# Framework & Protocol Compatibility Matrix

Crucible combines an OpenAPI fast-path with Tree-sitter AST extractors. Language parsing alone does not imply full framework support; the matrix below reflects **evidence-backed verification** from the 9-repository benchmark suite.

| Framework / Stack | Tested Target(s) | Route Discovery | Auth Inference | Workflow Synthesis | Multi-Role / WorldBus | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Python / FastAPI** | `sieve`, `logeon`, `dromikos`, `fastapi-template` | Verified (OpenAPI + AST) | Verified | Verified | Verified (`dromikos`) | **Verified** |
| **TypeScript / JS / Express** | `node-express-realworld` | Verified (OpenAPI + AST) | Verified | Verified | Supported | **Verified** |
| **Go / Gin** | `go-gin-realworld` | Verified (Zero-OpenAPI AST + runtime healing) | Verified | Verified | Supported | **Verified** |
| **Java / Spring Boot** | `spring-petclinic-rest`, `jhipster-sample-app` | Verified (OpenAPI + AST) | Verified (JWT & HTTP Basic) | Verified | Verified (`jhipster-sample-app`) | **Verified** |
| **C# / ASP.NET Core** | `aspnetcore-realworld` | Verified (OpenAPI + AST) | Partial *(optional global Bearer nuance)* | Verified | Supported | **Verified (with caveat)** |
| **Python / Flask / Django** | -- | Experimental (AST) | Partial | Partial | Unverified | **Experimental** |
| **GraphQL / gRPC** | -- | Unsupported | Unsupported | Unsupported | Unsupported | **Planned** |

## Authentication Modes Supported

- **Dynamic Registration** -- Actors register fresh accounts per run and mint session tokens.
- **Seeded Account Pools** -- Fixed pre-existing role accounts (e.g., merchants, riders, admins) bound in `roles.yaml`.
- **Static Bearer / API Key Headers** -- Shared or per-role static credentials.
- **HTTP Basic RBAC** -- Role-scoped Basic auth headers (verified on `spring-petclinic-rest`).
