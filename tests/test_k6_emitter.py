import json
import re
from pathlib import Path

import pytest

from crucible.compiler.journey_builder import build_user_journeys
from crucible.compiler.k6_emitter import K6LoadConfig, emit_k6_script, render_k6_script
from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    ChaosMetadata,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
    ParameterSpec,
    RepoMetadata,
    SourceProvenance,
)


def _sample_graph() -> CanonicalAPIGraph:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    return CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path="/tmp/sieve",
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/auth/login",
                method=HTTPMethod.POST,
                path="/auth/login",
                response_schemas={200: {"type": "object", "properties": {"access_token": {"type": "string"}}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/movies",
                method=HTTPMethod.GET,
                path="/movies",
                parameters=[
                    ParameterSpec(name="limit", location=ParameterLocation.QUERY, required=True, json_schema={"type": "integer"})
                ],
                provenance=prov,
            ),
            EndpointNode(
                id="PUT:/ratings",
                method=HTTPMethod.PUT,
                path="/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                request_body_schema={
                    "type": "object",
                    "properties": {"movie_id": {"type": "integer"}, "rating": {"type": "number", "minimum": 1, "maximum": 5}},
                },
                chaos=ChaosMetadata(
                    is_write=True,
                    idempotency="key_required",
                    idempotency_header="Idempotency-Key",
                    concurrency_sensitive=True,
                ),
                provenance=prov,
            ),
        ],
        edges=[
            DataFlowEdge(
                source_endpoint_id="POST:/auth/login",
                target_endpoint_id="PUT:/ratings",
                edge_type=EdgeType.AUTH_PREREQUISITE,
                source_jsonpath="$.access_token",
                target_field="header.Authorization",
                provenance=prov,
            )
        ],
    )


def test_render_k6_script_embeds_valid_journeys_and_thresholds() -> None:
    graph = _sample_graph()
    journeys = build_user_journeys(graph)
    cfg = K6LoadConfig(
        target_base_url="http://localhost:8000",
        vus=30,
        ramp_up="5s",
        duration="30s",
        ramp_down="5s",
        p95_threshold_ms=400,
    )

    script = render_k6_script(journeys, cfg, repo_name="sieve")

    assert "import http from 'k6/http';" in script
    assert "export const crucible5xxRate = new Rate('crucible_5xx_rate');" in script
    assert '"target": 30' in script
    assert '"p(95)<400"' in script
    assert "export function handleSummary(data)" in script
    assert "CRUCIBLE_SUMMARY_PATH" in script
    assert "makeIdempotencyKey" in script

    # Extract embedded JOURNEYS JSON and verify clean JSON round-trip
    match = re.search(r"const JOURNEYS = (\[[\s\S]*?\n\]);", script)
    assert match is not None
    embedded = json.loads(match.group(1))
    assert len(embedded) == len(journeys)

    # Confirm Bearer token + Idempotency-Key placeholders survived Jinja2 untouched
    auth_steps = [
        step
        for j in embedded
        for step in j["steps"]
        if step["endpoint_id"] == "PUT:/ratings"
    ]
    assert len(auth_steps) >= 1
    assert auth_steps[0]["headers"]["Authorization"] == "Bearer {{auth_token}}"
    assert auth_steps[0]["headers"]["Idempotency-Key"] == "{{idempotency_key}}"


def test_emit_k6_script_writes_file(tmp_path: Path) -> None:
    graph = _sample_graph()
    journeys = build_user_journeys(graph)
    out_file = tmp_path / "workloads" / "load_test.js"

    written = emit_k6_script(journeys, out_file, repo_name="sieve")
    assert written == out_file
    assert out_file.is_file()
    text = out_file.read_text(encoding="utf-8")
    assert "export default function ()" in text
    assert "/ratings" in text


def test_render_k6_script_rejects_empty_journeys() -> None:
    with pytest.raises(ValueError, match="at least one UserJourney"):
        render_k6_script([])