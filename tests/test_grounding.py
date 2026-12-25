import pytest

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CandidateInvariant,
    ChaosMetadata,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    InvariantScope,
    ParameterLocation,
    ParameterSpec,
    SourceProvenance,
)
from crucible.discovery.grounding import validate_and_ground
from crucible.discovery.llm_synthesizer import (
    LLMSynthesisPayload,
    SynthesizedEdgeDraft,
    SynthesizedInvariantDraft,
    synthesize_graph_semantics,
)


def _sieve_endpoints() -> list[EndpointNode]:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    return [
        EndpointNode(
            id="POST:/auth/login",
            method=HTTPMethod.POST,
            path="/auth/login",
            auth=AuthRequirement(scheme=AuthSchemeType.NONE),
            response_schemas={
                200: {"type": "object", "properties": {"access_token": {"type": "string"}}}
            },
            chaos=ChaosMetadata(is_write=True),
            provenance=prov,
        ),
        EndpointNode(
            id="POST:/users",
            method=HTTPMethod.POST,
            path="/users",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            response_schemas={
                201: {"type": "object", "properties": {"user_id": {"type": "integer"}}}
            },
            chaos=ChaosMetadata(is_write=True),
            provenance=prov,
        ),
        EndpointNode(
            id="POST:/users/{user_id}/ratings",
            method=HTTPMethod.POST,
            path="/users/{user_id}/ratings",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            parameters=[
                ParameterSpec(
                    name="user_id",
                    location=ParameterLocation.PATH,
                    required=True,
                    json_schema={"type": "integer"},
                )
            ],
            request_body_schema={
                "type": "object",
                "properties": {"movie_id": {"type": "integer"}, "rating": {"type": "number"}},
            },
            response_schemas={
                201: {"type": "object", "properties": {"status": {"type": "string"}}}
            },
            chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
            provenance=prov,
        ),
        EndpointNode(
            id="GET:/users/{user_id}/recommendations",
            method=HTTPMethod.GET,
            path="/users/{user_id}/recommendations",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            parameters=[
                ParameterSpec(
                    name="user_id",
                    location=ParameterLocation.PATH,
                    required=True,
                    json_schema={"type": "integer"},
                )
            ],
            response_schemas={
                200: {
                    "type": "object",
                    "properties": {"alpha_u": {"type": "number"}, "items": {"type": "array"}},
                }
            },
            provenance=prov,
        ),
    ]


def test_grounding_drops_hallucinations_and_enforces_safety() -> None:
    endpoints = _sieve_endpoints()
    llm_prov = SourceProvenance(layer=DiscoveryLayer.LLM_INFERRED, confidence=0.9)

    edges = [
        # Valid edge
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users/{user_id}/ratings",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.user_id",
            target_field="path.user_id",
            provenance=llm_prov,
        ),
        # Hallucinated target endpoint
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/ghost/endpoint",
            edge_type=EdgeType.STATE_PRECONDITION,
            provenance=llm_prov,
        ),
        # Self-loop
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users",
            edge_type=EdgeType.STATE_PRECONDITION,
            provenance=llm_prov,
        ),
        # Non-existent path parameter on target
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users/{user_id}/ratings",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.user_id",
            target_field="path.ghost_id",
            provenance=llm_prov,
        ),
        # Non-existent response field on producer 2xx schema
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users/{user_id}/ratings",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.nonexistent_field",
            target_field="path.user_id",
            provenance=llm_prov,
        ),
        # Non-existent body field on target schema
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users/{user_id}/ratings",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.user_id",
            target_field="body.not_in_schema",
            provenance=llm_prov,
        ),
    ]

    invariants = [
        # Valid invariant (LLM illegally tries approved=True -> must be reset to False)
        CandidateInvariant(
            id="inv_alpha_bounds",
            name="A5 Gate Bounds",
            description="alpha_u stays within [0, 1]",
            scope=InvariantScope.PER_RESPONSE,
            target_endpoint_ids=["GET:/users/{user_id}/recommendations"],
            expression="0.0 <= body.alpha_u <= 1.0",
            approved=True,
            provenance=llm_prov,
        ),
        # Hallucinated endpoint
        CandidateInvariant(
            id="inv_ghost",
            name="Ghost Check",
            description="Invalid target",
            scope=InvariantScope.PER_RESPONSE,
            target_endpoint_ids=["GET:/does/not/exist"],
            expression="status == 200",
            provenance=llm_prov,
        ),
        # Unsafe expression
        CandidateInvariant(
            id="inv_unsafe",
            name="Code Injection",
            description="Should be blocked",
            scope=InvariantScope.PER_RESPONSE,
            target_endpoint_ids=["GET:/users/{user_id}/recommendations"],
            expression="__import__('os').system('echo pwned')",
            provenance=llm_prov,
        ),
    ]

    report = validate_and_ground(endpoints, edges, invariants)
    assert len(report.valid_edges) == 1
    assert len(report.dropped_edges) == 5
    assert len(report.valid_invariants) == 1
    assert report.valid_invariants[0].approved is False
    assert len(report.dropped_invariants) == 2


@pytest.mark.asyncio
async def test_deterministic_inference_without_llm() -> None:
    endpoints = _sieve_endpoints()
    report = await synthesize_graph_semantics(endpoints, {}, llm_client=None, use_llm=False)

    assert report.total_dropped == 0
    edge_pairs = {(e.source_endpoint_id, e.target_endpoint_id, e.edge_type) for e in report.valid_edges}
    assert ("POST:/auth/login", "POST:/users", EdgeType.AUTH_PREREQUISITE) in edge_pairs
    assert ("POST:/users", "POST:/users/{user_id}/ratings", EdgeType.PRODUCES_VALUE) in edge_pairs
    assert ("POST:/users", "GET:/users/{user_id}/recommendations", EdgeType.PRODUCES_VALUE) in edge_pairs


@pytest.mark.asyncio
async def test_llm_synthesizer_merges_and_filters_mock_output() -> None:
    class FakeLLMClient:
        async def complete_structured(self, *, system_prompt, user_prompt, response_model, temperature=0.0):
            assert "GET:/users/{user_id}/recommendations" in user_prompt
            return LLMSynthesisPayload(
                edges=[
                    SynthesizedEdgeDraft(
                        source_endpoint_id="POST:/users/{user_id}/ratings",
                        target_endpoint_id="GET:/users/{user_id}/recommendations",
                        edge_type=EdgeType.STATE_PRECONDITION,
                        rationale="Ratings shift collaborative alpha_u weight.",
                    ),
                    SynthesizedEdgeDraft(
                        source_endpoint_id="POST:/hallucinated",
                        target_endpoint_id="GET:/users/{user_id}/recommendations",
                        edge_type=EdgeType.STATE_PRECONDITION,
                        rationale="Should be dropped by grounding.",
                    ),
                ],
                candidate_invariants=[
                    SynthesizedInvariantDraft(
                        id="inv_a5_gate",
                        name="A5 Gate Bounds",
                        description="Hybrid gate alpha_u stays in [0.0, 1.0].",
                        scope=InvariantScope.PER_RESPONSE,
                        target_endpoint_ids=["GET:/users/{user_id}/recommendations"],
                        expression="0.0 <= body.alpha_u <= 1.0",
                    )
                ],
            )

    endpoints = _sieve_endpoints()
    report = await synthesize_graph_semantics(
        endpoints,
        {},
        llm_client=FakeLLMClient(),  # type: ignore[arg-type]
        use_llm=True,
    )

    assert len(report.dropped_edges) == 1
    assert any(
        e.source_endpoint_id == "POST:/users/{user_id}/ratings"
        and e.target_endpoint_id == "GET:/users/{user_id}/recommendations"
        for e in report.valid_edges
    )
    assert len(report.valid_invariants) == 1
    assert report.valid_invariants[0].id == "inv_a5_gate"
    assert report.valid_invariants[0].approved is False