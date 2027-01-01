"""Regression tests for OpenAPI optional/global auth and FINDING-001..005 false positives."""
from __future__ import annotations

from datetime import UTC, datetime

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    DiscoveryLayer,
    EndpointNode,
    HTTPMethod,
    RepoMetadata,
    SourceProvenance,
)
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.discovery.openapi_loader import _resolve_auth
from crucible.verifier.schemas import FindingCategory
from crucible.verifier.universal_checks import check_auth_boundary_leaks


def _realworld_spec() -> dict:
    return {
        "openapi": "3.0.1",
        "components": {
            "securitySchemes": {
                "Bearer": {"type": "apiKey", "name": "Authorization", "in": "header"}
            }
        },
        "security": [{"Bearer": []}],
        "paths": {
            "/api/articles": {
                "get": {
                    "summary": "Get recent articles globally. Authentication optional.",
                    "responses": {"200": {"description": "OK"}},
                },
                "post": {
                    "summary": "Create an article",
                    "responses": {"201": {"description": "Created"}},
                },
            },
            "/api/articles/{slug}": {
                "get": {
                    "summary": "Get an article",
                    "security": [{"Bearer": []}, {}],
                    "responses": {"200": {"description": "OK"}},
                },
                "delete": {
                    "summary": "Delete an article",
                    "responses": {"204": {"description": "No Content"}},
                },
            },
            "/api/tags": {
                "get": {
                    "summary": "Get tags",
                    "security": [],
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/users": {
                "post": {
                    "summary": "Register a new user",
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/users/login": {
                "post": {
                    "summary": "Existing user login",
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/api/user": {
                "get": {
                    "summary": "Get current user",
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }


def test_finding_001_to_005_public_realworld_routes_resolve_to_no_mandatory_auth() -> None:
    spec = _realworld_spec()
    schemes = spec["components"]["securitySchemes"]

    public_cases = [
        (HTTPMethod.GET, "/api/articles"),         # FINDING-001 (optional auth description)
        (HTTPMethod.GET, "/api/articles/{slug}"),  # FINDING-002 (OpenAPI {} optional security)
        (HTTPMethod.GET, "/api/tags"),             # FINDING-003 (operation-level security: [])
        (HTTPMethod.POST, "/api/users"),           # FINDING-004 (registration with sibling /users/login)
        (HTTPMethod.POST, "/api/users/login"),     # FINDING-005 (credential-minting login route)
    ]
    for method, path in public_cases:
        op = spec["paths"][path][method.value.lower()]
        auth = _resolve_auth(op, spec, schemes, method=method, path=path)
        assert auth.scheme == AuthSchemeType.NONE, f"Expected NONE for {method.value}:{path}, got {auth}"


def test_protected_realworld_routes_still_require_auth() -> None:
    spec = _realworld_spec()
    schemes = spec["components"]["securitySchemes"]

    protected_cases = [
        (HTTPMethod.POST, "/api/articles"),
        (HTTPMethod.DELETE, "/api/articles/{slug}"),
        (HTTPMethod.GET, "/api/user"),
    ]
    for method, path in protected_cases:
        op = spec["paths"][path][method.value.lower()]
        auth = _resolve_auth(op, spec, schemes, method=method, path=path)
        assert auth.scheme == AuthSchemeType.API_KEY_HEADER, f"Expected auth for {method.value}:{path}"


def test_verifier_skips_auth_bootstrap_login_but_catches_real_bypass() -> None:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="aspnetcore-realworld",
            repo_path="/tmp/aspnetcore-realworld",
            target_base_url="http://127.0.0.1:8080",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/api/users/login",
                method=HTTPMethod.POST,
                path="/api/users/login",
                auth=AuthRequirement(scheme=AuthSchemeType.API_KEY_HEADER, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/api/user",
                method=HTTPMethod.GET,
                path="/api/user",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
        ],
    )
    now = datetime.now(UTC)
    events = [
        HTTPTraceEvent(
            run_id="sim_test",
            agent_id="user_0001",
            step_index=1,
            timestamp=now,
            method=HTTPMethod.POST,
            url="http://127.0.0.1:8080/api/users/login",
            endpoint_id="POST:/api/users/login",
            request_headers={},
            status_code=200,
            latency_ms=12.0,
        ),
        HTTPTraceEvent(
            run_id="sim_test",
            agent_id="user_0001",
            step_index=2,
            timestamp=now,
            method=HTTPMethod.GET,
            url="http://127.0.0.1:8080/api/user",
            endpoint_id="GET:/api/user",
            request_headers={},
            status_code=200,
            latency_ms=10.0,
        ),
    ]
    findings = check_auth_boundary_leaks(events, graph)
    assert len(findings) == 1
    assert findings[0].category == FindingCategory.AUTH_BYPASS_LEAK
    assert findings[0].endpoint_id == "GET:/api/user"
