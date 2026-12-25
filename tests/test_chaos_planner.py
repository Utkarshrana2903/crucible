from crucible.compiler.chaos_planner import plan_chaos_missions
from crucible.compiler.persona_gen import generate_personas
from crucible.compiler.schemas import ChaosAttackType
from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CandidateInvariant,
    CanonicalAPIGraph,
    ChaosMetadata,
    DataFlowEdge,
    DiscoveryLayer,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    InvariantScope,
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
                tags=["movies"],
                provenance=prov,
            ),
            EndpointNode(
                id="PUT:/ratings",
                method=HTTPMethod.PUT,
                path="/ratings",
                tags=["ratings"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                request_body_schema={
                    "type": "object",
                    "required": ["movie_id", "rating"],
                    "properties": {
                        "movie_id": {"type": "integer", "minimum": 1},
                        "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0},
                    },
                },
                chaos=ChaosMetadata(
                    is_write=True,
                    idempotency="key_required",
                    idempotency_header="Idempotency-Key",
                    concurrency_sensitive=True,
                ),
                provenance=prov,
            ),
            EndpointNode(
                id="DELETE:/ratings/{movie_id}",
                method=HTTPMethod.DELETE,
                path="/ratings/{movie_id}",
                tags=["ratings"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                parameters=[
                    ParameterSpec(
                        name="movie_id",
                        location=ParameterLocation.PATH,
                        required=True,
                        json_schema={"type": "integer"},
                    )
                ],
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/recommendations",
                method=HTTPMethod.GET,
                path="/recommendations",
                tags=["recommendations"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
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
            ),
            DataFlowEdge(
                source_endpoint_id="PUT:/ratings",
                target_endpoint_id="GET:/recommendations",
                edge_type=EdgeType.STATE_PRECONDITION,
                provenance=prov,
            ),
        ],
        candidate_invariants=[
            CandidateInvariant(
                id="inv_a5_gate",
                name="A5 Gate Bounds",
                description="alpha_u stays in [0, 1]",
                scope=InvariantScope.PER_RESPONSE,
                target_endpoint_ids=["GET:/recommendations"],
                expression="0.0 <= body.alpha_u <= 1.0",
                provenance=prov,
            )
        ],
    )


def test_generate_personas_stratified_and_domain_grounded() -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    assert len(personas) == 5

    pickiness_values = [p.pickiness for p in personas]
    assert max(pickiness_values) >= 0.8
    assert min(pickiness_values) <= 0.2
    assert any("ratings" in p.preferred_tags or "movies" in p.preferred_tags for p in personas)

    # Scaling above base 5 generates unique IDs with clamped traits
    scaled = generate_personas(graph, count=8)
    assert len(scaled) == 8
    assert len({p.id for p in scaled}) == 8
    assert all(0.0 <= p.pickiness <= 1.0 for p in scaled)


def test_plan_chaos_missions_covers_all_attack_categories() -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    missions = plan_chaos_missions(graph, personas, race_concurrency=6)

    attack_types = {m.attack_type for m in missions}
    assert {
        ChaosAttackType.RACE_CONDITION,
        ChaosAttackType.IDEMPOTENCY_REPLAY,
        ChaosAttackType.BOUNDARY_VALUES,
        ChaosAttackType.AUTH_BYPASS,
        ChaosAttackType.OUT_OF_ORDER,
        ChaosAttackType.STATE_EXPLORATION,
    }.issubset(attack_types)

    # Race mission on PUT:/ratings chains login prereq and generates competing rating values
    race_ratings = next(
        m for m in missions if m.attack_type == ChaosAttackType.RACE_CONDITION and m.target_endpoint_id == "PUT:/ratings"
    )
    assert race_ratings.concurrency == 6
    assert len(race_ratings.prerequisite_steps) == 1
    assert race_ratings.prerequisite_steps[0].endpoint_id == "POST:/auth/login"
    assert race_ratings.payload_mutations[0]["rating"] == 1.0
    assert race_ratings.payload_mutations[1]["rating"] == 5.0

    # Boundary fuzzing includes out-of-range rating (0.0 and 6.0)
    boundary_ratings = next(
        m for m in missions if m.attack_type == ChaosAttackType.BOUNDARY_VALUES and m.target_endpoint_id == "PUT:/ratings"
    )
    rating_vals = [mut.get("rating") for mut in boundary_ratings.payload_mutations if "rating" in mut]
    assert 0.0 in rating_vals or 6.0 in rating_vals

    # Auth bypass probes must NOT run login prerequisites
    auth_probes = [m for m in missions if m.attack_type == ChaosAttackType.AUTH_BYPASS]
    assert all(len(m.prerequisite_steps) == 0 for m in auth_probes)

    # Every mission target must exist in the API graph (strictly grounded)
    valid_ids = {ep.id for ep in graph.endpoints}
    assert all(m.target_endpoint_id in valid_ids for m in missions)