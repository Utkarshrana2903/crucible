from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs

import httpx

from crucible.core.graph_schema import CanonicalAPIGraph, RepoMetadata
from crucible.discovery.openapi_loader import DEFAULT_OPENAPI_PATHS, parse_openapi_dict
from crucible.engine.http_tools import CrucibleHTTPToolkit
from crucible.sim.population import PopulationFactory, SimTargetGuardrail
from crucible.sim.roles import RoleCatalog, RoleDefinition


def test_default_openapi_paths_include_mounted_v1() -> None:
    assert "/api/v1/openapi.json" in DEFAULT_OPENAPI_PATHS
    assert "/v1/openapi.json" in DEFAULT_OPENAPI_PATHS


def test_parse_openapi_preserves_form_urlencoded_content_type() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "OAuth2 App", "version": "1.0.0"},
        "paths": {
            "/api/v1/login/access-token": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/x-www-form-urlencoded": {
                                "schema": {
                                    "type": "object",
                                    "required": ["username", "password"],
                                    "properties": {
                                        "username": {"type": "string"},
                                        "password": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }
    res = parse_openapi_dict(spec)
    assert len(res.endpoints) == 1
    ep = res.endpoints[0]
    assert ep.request_body_schema is not None
    assert ep.request_body_schema.get("x-content-type") == "application/x-www-form-urlencoded"
    assert "username" in ep.request_body_schema.get("properties", {})


def test_population_factory_authenticates_oauth2_form_urlencoded() -> None:
    captured: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ct = request.headers.get("content-type", "")
        body = request.content.decode("utf-8")
        captured.append((ct, body))
        if request.url.path == "/api/v1/users/signup":
            data = json.loads(body)
            return httpx.Response(201, json={"id": "u-1", "email": data["email"]})
        if request.url.path == "/api/v1/login/access-token":
            assert "application/x-www-form-urlencoded" in ct
            form = parse_qs(body)
            assert form.get("username") and form.get("password")
            return httpx.Response(200, json={"access_token": "tok_oauth2_123", "token_type": "bearer"})
        return httpx.Response(404)

    spec = {
        "openapi": "3.1.0",
        "info": {"title": "FastAPI Template", "version": "1.0.0"},
        "paths": {
            "/api/v1/users/signup": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["email", "password"],
                                    "properties": {
                                        "email": {"type": "string"},
                                        "password": {"type": "string"},
                                        "full_name": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"201": {"description": "Created"}},
                }
            },
            "/api/v1/login/access-token": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/x-www-form-urlencoded": {
                                "schema": {
                                    "type": "object",
                                    "required": ["username", "password"],
                                    "properties": {
                                        "username": {"type": "string"},
                                        "password": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    parsed = parse_openapi_dict(spec)
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="fastapi_tpl", repo_path=".", target_base_url="http://127.0.0.1:8000"),
        endpoints=parsed.endpoints,
    )
    catalog = RoleCatalog(
        repo_name="fastapi_tpl",
        roles={
            "user": RoleDefinition(
                name="user",
                register_endpoint_id="POST:/api/v1/users/signup",
                login_endpoint_id="POST:/api/v1/login/access-token",
            )
        },
    )

    async def _run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", transport=transport) as client:
            tk = CrucibleHTTPToolkit(run_id="oauth2_test", base_url="http://127.0.0.1:8000", client=client)
            fac = PopulationFactory(
                run_id="oauth2_test",
                graph=graph,
                role_catalog=catalog,
                toolkit=tk,
                guardrail=SimTargetGuardrail(max_total_accounts=5),
                seed=42,
            )
            sessions = fac.generate_actors({"user": 1})
            assert await fac.register_actor(sessions[0]) is True
            assert await fac.authenticate_actor(sessions[0]) is True
            assert sessions[0].memory.get_var("auth_token") == "tok_oauth2_123"

    asyncio.run(_run())
    assert len(captured) == 2
