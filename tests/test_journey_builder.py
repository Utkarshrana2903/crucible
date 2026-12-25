from pathlib import Path

from crucible.compiler.journey_builder import (
    build_user_journeys,
    synthesize_value_from_schema,
    topological_order_endpoints,
)
from crucible.compiler.schemas import WorkloadPlan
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


def _prov() -> SourceProvenance:
    return SourceProvenance(layer=DiscoveryLayer.TREE_SITTER, file_path="app.py", line_start=1)


def test_synthesize_value_from_schema_respects_constraints_and_hints() -> None:
    schema = {
        "type": "object",
        "properties": {
            "email": {"type": "string", "format": "email"},
            "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0},
            "status": {"type": "string", "enum": ["active", "paused"]},
            "movie_id": {"type": "integer", "minimum": 10},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
    }
    val = synthesize_value_from_schema(schema)
    assert val["email"] == "crucible_user@example.com"
    assert 1.0 <= val["rating"] <= 5.0
    assert val["status"] == "active"
    assert isinstance(val["movie_id"], int) and val["movie_id"] >= 10
    assert isinstance(val["tags"], list) and len(val["tags"]) >= 1


def test_topological_ordering_and_variable_binding_across_edges() -> None:
    prov = _prov()
    endpoints = [
        EndpointNode(
            id="GET:/users/{user_id}/recommendations",
            method=HTTPMethod.GET,
            path="/users/{user_id}/recommendations",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            parameters=[
                ParameterSpec(name="user_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "integer"})
            ],
            provenance=prov,
        ),
        EndpointNode(
            id="POST:/users/{user_id}/ratings",
            method=HTTPMethod.POST,
            path="/users/{user_id}/ratings",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            parameters=[
                ParameterSpec(name="user_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "integer"})
            ],
            request_body_schema={
                "type": "object",
                "properties": {"movie_id": {"type": "integer"}, "rating": {"type": "number", "minimum": 1, "maximum": 5}},
            },
            chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
            provenance=prov,
        ),
        EndpointNode(
            id="POST:/users",
            method=HTTPMethod.POST,
            path="/users",
            auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
            response_schemas={201: {"type": "object", "properties": {"user_id": {"type": "integer"}}}},
            chaos=ChaosMetadata(is_write=True),
            provenance=prov,
        ),
        EndpointNode(
            id="POST:/auth/login",
            method=HTTPMethod.POST,
            path="/auth/login",
            auth=AuthRequirement(scheme=AuthSchemeType.NONE),
            response_schemas={200: {"type": "object", "properties": {"access_token": {"type": "string"}}}},
            chaos=ChaosMetadata(is_write=True),
            provenance=prov,
        ),
    ]
    edges = [
        DataFlowEdge(
            source_endpoint_id="POST:/auth/login",
            target_endpoint_id="POST:/users",
            edge_type=EdgeType.AUTH_PREREQUISITE,
            source_jsonpath="$.access_token",
            target_field="header.Authorization",
            provenance=prov,
        ),
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="POST:/users/{user_id}/ratings",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.user_id",
            target_field="path.user_id",
            provenance=prov,
        ),
        DataFlowEdge(
            source_endpoint_id="POST:/users",
            target_endpoint_id="GET:/users/{user_id}/recommendations",
            edge_type=EdgeType.PRODUCES_VALUE,
            source_jsonpath="$.user_id",
            target_field="path.user_id",
            provenance=prov,
        ),
        DataFlowEdge(
            source_endpoint_id="POST:/users/{user_id}/ratings",
            target_endpoint_id="GET:/users/{user_id}/recommendations",
            edge_type=EdgeType.STATE_PRECONDITION,
            provenance=prov,
        ),
    ]

    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="sieve-mini", repo_path="/tmp/sieve", target_base_url="http://localhost:8000"),
        endpoints=endpoints,
        edges=edges,
    )

    journeys = build_user_journeys(graph)
    assert sum(j.weight for j in journeys) == 100

    stateful = next(j for j in journeys if j.id == "journey_stateful_chain")
    step_ids = [s.endpoint_id for s in stateful.steps]
    assert step_ids == [
        "POST:/auth/login",
        "POST:/users",
        "POST:/users/{user_id}/ratings",
        "GET:/users/{user_id}/recommendations",
    ]
    assert stateful.steps[0].is_auth_step is True
    assert stateful.steps[0].extractors[0].var_name == "auth_token"
    assert stateful.steps[1].headers["Authorization"] == "Bearer {{auth_token}}"
    assert stateful.steps[1].extractors[0].var_name == "user_id"
    assert stateful.steps[2].path_params["user_id"] == "{{user_id}}"
    assert stateful.steps[3].path_params["user_id"] == "{{user_id}}"


def test_cycle_in_edges_does_not_hang_and_completes() -> None:
    prov = _prov()
    a = EndpointNode(id="GET:/a", method=HTTPMethod.GET, path="/a", provenance=prov)
    b = EndpointNode(id="GET:/b", method=HTTPMethod.GET, path="/b", provenance=prov)
    edges = [
        DataFlowEdge(source_endpoint_id="GET:/a", target_endpoint_id="GET:/b", edge_type=EdgeType.STATE_PRECONDITION, provenance=prov),
        DataFlowEdge(source_endpoint_id="GET:/b", target_endpoint_id="GET:/a", edge_type=EdgeType.STATE_PRECONDITION, provenance=prov),
    ]
    ordered = topological_order_endpoints([a, b], edges)
    assert {ep.id for ep in ordered} == {"GET:/a", "GET:/b"}


def test_sieve_shaped_graph_builds_public_and_authenticated_journeys(tmp_path: Path) -> None:
    prov = _prov()
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="sieve", repo_path="/tmp/sieve", target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(id="POST:/auth/login", method=HTTPMethod.POST, path="/auth/login", chaos=ChaosMetadata(is_write=True), provenance=prov),
            EndpointNode(id="GET:/health", method=HTTPMethod.GET, path="/health", provenance=prov),
            EndpointNode(id="GET:/movies", method=HTTPMethod.GET, path="/movies", provenance=prov),
            EndpointNode(
                id="PUT:/ratings",
                method=HTTPMethod.PUT,
                path="/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/recommendations",
                method=HTTPMethod.GET,
                path="/recommendations",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
            EndpointNode(id="POST:/v1/recommend", method=HTTPMethod.POST, path="/v1/recommend", chaos=ChaosMetadata(is_write=True), provenance=prov),
        ],
        edges=[
            DataFlowEdge(source_endpoint_id="POST:/auth/login", target_endpoint_id="PUT:/ratings", edge_type=EdgeType.AUTH_PREREQUISITE, provenance=prov),
            DataFlowEdge(source_endpoint_id="POST:/auth/login", target_endpoint_id="GET:/recommendations", edge_type=EdgeType.AUTH_PREREQUISITE, provenance=prov),
        ],
    )

    journeys = build_user_journeys(graph)
    journey_ids = {j.id for j in journeys}
    assert {"journey_public_browse", "journey_authenticated_core", "journey_public_actions"}.issubset(journey_ids)
    assert sum(j.weight for j in journeys) == 100

    auth_journey = next(j for j in journeys if j.id == "journey_authenticated_core")
    assert auth_journey.steps[0].endpoint_id == "POST:/auth/login"
    assert any(s.endpoint_id == "PUT:/ratings" and s.headers.get("Authorization") == "Bearer {{auth_token}}" for s in auth_journey.steps)

    plan = WorkloadPlan(
        repo_name="sieve",
        target_base_url="http://localhost:8000",
        journeys=journeys,
    )
    out = tmp_path / "missions.json"
    plan.save_json(out)
    reloaded = WorkloadPlan.load_json(out)
    assert len(reloaded.journeys) == len(journeys)