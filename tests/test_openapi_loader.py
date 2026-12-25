import json
from pathlib import Path

import httpx
import pytest
import yaml

from crucible.core.graph_schema import AuthSchemeType, DiscoveryLayer, HTTPMethod
from crucible.discovery.openapi_loader import (
    fetch_live_openapi,
    load_openapi_file,
    parse_openapi_dict,
)

SAMPLE_OPENAPI_31 = {
    "openapi": "3.1.0",
    "info": {"title": "Sieve + Payments Sample", "version": "1.0.0"},
    "components": {
        "securitySchemes": {
            "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"},
        },
        "schemas": {
            "RatingIn": {
                "type": "object",
                "properties": {
                    "movie_id": {"type": "integer"},
                    "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0},
                },
                "required": ["movie_id", "rating"],
            },
            "RecursiveNode": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "parent": {"$ref": "#/components/schemas/RecursiveNode"},
                },
            },
        },
    },
    "security": [{"BearerAuth": []}],
    "paths": {
        "/health": {
            "get": {
                "operationId": "health_check",
                "security": [],
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {
                            "application/json": {
                                "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}}
                            }
                        },
                    }
                },
            }
        },
        "/users/{user_id}/ratings": {
            "parameters": [
                {
                    "name": "user_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "integer"},
                }
            ],
            "post": {
                "operationId": "create_rating",
                "summary": "Submit a movie rating",
                "parameters": [
                    {
                        "name": "Idempotency-Key",
                        "in": "header",
                        "required": False,
                        "schema": {"type": "string"},
                    }
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/RatingIn"}
                        }
                    },
                },
                "responses": {
                    "201": {
                        "description": "Created",
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/RecursiveNode"}
                            }
                        },
                    }
                },
            },
        },
    },
}


def test_load_local_openapi_yaml_and_heuristics(tmp_path: Path) -> None:
    spec_file = tmp_path / "openapi.yaml"
    spec_file.write_text(yaml.safe_dump(SAMPLE_OPENAPI_31), encoding="utf-8")

    result = load_openapi_file(spec_file, repo_root=tmp_path)
    assert result.spec_version == "3.1.0"
    assert "RatingIn" in result.models
    assert len(result.endpoints) == 2

    by_id = {ep.id: ep for ep in result.endpoints}

    health = by_id["GET:/health"]
    assert health.auth.scheme == AuthSchemeType.NONE
    assert health.chaos.is_write is False
    assert health.provenance.layer == DiscoveryLayer.OPENAPI
    assert health.provenance.file_path == "openapi.yaml"

    rate = by_id["POST:/users/{user_id}/ratings"]
    assert rate.method == HTTPMethod.POST
    assert rate.auth.scheme == AuthSchemeType.BEARER_JWT
    assert rate.chaos.is_write is True
    assert rate.chaos.idempotency == "key_required"
    assert rate.chaos.idempotency_header == "Idempotency-Key"
    assert rate.chaos.concurrency_sensitive is True
    assert rate.request_body_schema is not None
    assert "movie_id" in rate.request_body_schema["properties"]
    # Cycle-safe ref resolution on RecursiveNode
    assert 201 in rate.response_schemas
    assert rate.response_schemas[201]["properties"]["parent"]["$ref"] == "#/components/schemas/RecursiveNode"


def test_swagger_2_parsing() -> None:
    swagger_spec = {
        "swagger": "2.0",
        "basePath": "/v1",
        "definitions": {
            "SeatLock": {"type": "object", "properties": {"seat_id": {"type": "string"}}}
        },
        "paths": {
            "/locks": {
                "post": {
                    "operationId": "lock_seat",
                    "parameters": [
                        {"name": "body", "in": "body", "schema": {"$ref": "#/definitions/SeatLock"}}
                    ],
                    "responses": {"200": {"description": "Locked", "schema": {"$ref": "#/definitions/SeatLock"}}},
                }
            }
        },
    }
    res = parse_openapi_dict(swagger_spec)
    assert len(res.endpoints) == 1
    ep = res.endpoints[0]
    assert ep.id == "POST:/v1/locks"
    assert ep.chaos.concurrency_sensitive is True
    assert ep.request_body_schema is not None
    assert "seat_id" in ep.request_body_schema["properties"]


@pytest.mark.asyncio
async def test_fetch_live_openapi_falls_back_across_paths() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/openapi.json":
            return httpx.Response(200, text=json.dumps(SAMPLE_OPENAPI_31))
        return httpx.Response(404, text="not found")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        res = await fetch_live_openapi("http://localhost:8000", client=client)

    assert res is not None
    assert res.source == "http://localhost:8000/api/openapi.json"
    assert len(res.endpoints) == 2