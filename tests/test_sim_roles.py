from pathlib import Path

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
    RepoMetadata,
    SourceProvenance,
)
from crucible.sim.roles import infer_role_catalog, load_or_infer_role_catalog
from crucible.sim.schemas import (
    ActorRecord,
    ActorStatus,
    RoleCatalog,
    RoleEvidenceType,
    SimRunManifest,
    WorkflowDefinition,
    WorkflowStepSpec,
    WorldEvent,
    WorldEventStatus,
)


def _prov(file_path: str | None = None, symbol: str | None = None) -> SourceProvenance:
    return SourceProvenance(
        layer=DiscoveryLayer.OPENAPI,
        file_path=file_path,
        symbol_name=symbol,
    )


def test_infer_roles_for_single_role_sieve_shaped_graph() -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path="/tmp/sieve",
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("backend/routers/auth.py", "register"),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("backend/routers/auth.py", "login"),
            ),
            EndpointNode(
                id="GET:/api/v1/auth/me",
                method=HTTPMethod.GET,
                path="/api/v1/auth/me",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                provenance=_prov("backend/routers/auth.py", "me"),
            ),
            EndpointNode(
                id="GET:/api/v1/movies",
                method=HTTPMethod.GET,
                path="/api/v1/movies",
                provenance=_prov("backend/routers/movies.py", "list_movies"),
            ),
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=_prov("backend/routers/ratings.py", "upsert_my_rating"),
            ),
            # Telemetry events on Sieve must NOT falsely trigger an "organizer" role
            EndpointNode(
                id="POST:/api/v1/events",
                method=HTTPMethod.POST,
                path="/api/v1/events",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("backend/routers/events.py", "record_event"),
            ),
        ],
    )

    catalog = infer_role_catalog(graph)
    assert list(catalog.roles.keys()) == ["user"]

    user_role = catalog.roles["user"]
    assert user_role.register_endpoint_id == "POST:/api/v1/auth/register"
    assert user_role.login_endpoint_id == "POST:/api/v1/auth/login"
    assert user_role.profile_endpoint_id == "GET:/api/v1/auth/me"
    assert "PUT:/api/v1/ratings" in user_role.endpoint_ids
    assert "GET:/api/v1/movies" in user_role.endpoint_ids
    assert "POST:/api/v1/events" in user_role.endpoint_ids


def test_infer_roles_for_multi_role_dromikos_and_logeon_graphs() -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="dromikos",
            repo_path="/tmp/dromikos",
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            # Shared register endpoint with `role` enum in schema
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={
                    "type": "object",
                    "properties": {
                        "email": {"type": "string"},
                        "password": {"type": "string"},
                        "role": {"type": "string", "enum": ["user", "merchant", "rider"]},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("routers/auth.py", "register"),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("routers/auth.py", "login"),
            ),
            EndpointNode(
                id="POST:/api/v1/merchant/stores",
                method=HTTPMethod.POST,
                path="/api/v1/merchant/stores",
                tags=["merchant"],
                auth=AuthRequirement(
                    scheme=AuthSchemeType.BEARER_JWT,
                    required_roles=["merchant"],
                ),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("routers/merchant.py", "create_store"),
            ),
            # Unprefixed write endpoint owned via DataFlowEdge from merchant store creation
            EndpointNode(
                id="PUT:/api/v1/stores/{store_id}/inventory",
                method=HTTPMethod.PUT,
                path="/api/v1/stores/{store_id}/inventory",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("routers/stores.py", "update_inventory"),
            ),
            EndpointNode(
                id="GET:/api/v1/stores",
                method=HTTPMethod.GET,
                path="/api/v1/stores",
                provenance=_prov("routers/stores.py", "list_stores"),
            ),
            EndpointNode(
                id="POST:/api/v1/orders",
                method=HTTPMethod.POST,
                path="/api/v1/orders",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov("routers/orders.py", "place_order"),
            ),
            EndpointNode(
                id="POST:/api/v1/riders/deliveries/{order_id}/accept",
                method=HTTPMethod.POST,
                path="/api/v1/riders/deliveries/{order_id}/accept",
                tags=["riders"],
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=_prov("routers/rider.py", "accept_delivery"),
            ),
        ],
        edges=[
            DataFlowEdge(
                source_endpoint_id="POST:/api/v1/merchant/stores",
                target_endpoint_id="PUT:/api/v1/stores/{store_id}/inventory",
                edge_type=EdgeType.PRODUCES_VALUE,
                source_jsonpath="$.store_id",
                target_field="path.store_id",
                provenance=_prov(),
            ),
        ],
    )

    catalog = infer_role_catalog(graph)
    assert set(catalog.roles.keys()) == {"user", "merchant", "rider"}

    # Shared register endpoint automatically sets per-role payload override
    assert catalog.roles["merchant"].registration_payload_overrides == {"role": "merchant"}
    assert catalog.roles["rider"].registration_payload_overrides == {"role": "rider"}
    assert catalog.roles["user"].registration_payload_overrides == {"role": "user"}

    # Inventory endpoint inherited merchant ownership via DataFlowEdge
    inv_action = next(
        a for a in catalog.actions.values() if a.endpoint_id == "PUT:/api/v1/stores/{store_id}/inventory"
    )
    assert inv_action.roles == ["merchant"]
    assert RoleEvidenceType.RESOURCE_OWNERSHIP in inv_action.evidence

    # Rider endpoint inferred via path namespace + OpenAPI tag + AST provenance
    rider_action = next(
        a
        for a in catalog.actions.values()
        if a.endpoint_id == "POST:/api/v1/riders/deliveries/{order_id}/accept"
    )
    assert rider_action.roles == ["rider"]
    assert RoleEvidenceType.AST_ROUTE_ANALYSIS in rider_action.evidence
    assert rider_action.confidence >= 0.88

    # Unscoped protected write in a multi-role app flags requires_confirmation for human review
    order_action = next(a for a in catalog.actions.values() if a.endpoint_id == "POST:/api/v1/orders")
    assert order_action.roles == ["user"]
    assert order_action.requires_confirmation is True


def test_roles_yaml_round_trip_and_human_override_preservation(tmp_path: Path) -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="logeon",
            repo_path=str(tmp_path),
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/shows",
                method=HTTPMethod.POST,
                path="/api/v1/shows",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/bookings",
                method=HTTPMethod.POST,
                path="/api/v1/bookings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
        ],
    )

    roles_path = tmp_path / ".crucible" / "roles.yaml"
    initial = load_or_infer_role_catalog(graph, roles_path)
    assert roles_path.is_file()

    # Human edits roles.yaml: locks POST:/api/v1/shows to an explicit `organizer` role
    shows_key = next(k for k, a in initial.actions.items() if a.endpoint_id == "POST:/api/v1/shows")
    initial.actions[shows_key] = initial.actions[shows_key].model_copy(
        update={
            "roles": ["organizer"],
            "confidence": 1.0,
            "locked_by_human": True,
        }
    )
    initial.save_yaml(roles_path)

    # Re-running inference with force_refresh=True must preserve the human override
    refreshed = load_or_infer_role_catalog(graph, roles_path, force_refresh=True)
    reloaded = RoleCatalog.load_yaml(roles_path)
    assert "organizer" in reloaded.roles
    assert reloaded.actions[shows_key].roles == ["organizer"]
    assert reloaded.actions[shows_key].locked_by_human is True
    assert reloaded.actions[shows_key].requires_confirmation is False
    assert RoleEvidenceType.HUMAN_OVERRIDE in reloaded.actions[shows_key].evidence
    assert refreshed.roles["organizer"].name == "organizer"


def test_sim_contracts_actor_world_event_workflow_and_manifest_round_trip(tmp_path: Path) -> None:
    actor = ActorRecord(
        actor_id="user_001",
        role="user",
        persona_id="scifi_critic",
        credentials_ref="vault://run_01/user_001",
        session_state={"rated_count": 3},
        traits={"pickiness": 0.85, "impatience": 0.2},
        preferences={"favorite_genres": ["Sci-Fi", "Thriller"]},
        rng_seed=4201,
        status=ActorStatus.AUTHENTICATED,
    )
    event = WorldEvent(
        event_id="evt_001",
        run_id="run_01",
        event_type="order_placed",
        producer_id=actor.actor_id,
        producer_role=actor.role,
        correlation_id="ord_999",
        payload={"order_id": "ord_999", "store_id": "st_12"},
        status=WorldEventStatus.PUBLISHED,
    )
    workflow = WorkflowDefinition(
        id="wf_order_delivery",
        name="Order & Delivery",
        roles=["user", "merchant", "rider"],
        steps=[
            WorkflowStepSpec(step_id="s1", role="user", action="place_order", emits_event="order_placed"),
            WorkflowStepSpec(
                step_id="s2",
                role="merchant",
                action="accept_order",
                waits_for_event="order_placed",
                emits_event="order_ready",
            ),
            WorkflowStepSpec(
                step_id="s3",
                role="rider",
                action="accept_delivery",
                waits_for_event="order_ready",
            ),
        ],
    )
    assert len(workflow.steps) == 3
    assert event.status == WorldEventStatus.PUBLISHED

    manifest = SimRunManifest(
        run_id="run_01",
        repo_name="dromikos",
        target_base_url="http://localhost:8000",
        seed=42,
        role_counts={"user": 10, "merchant": 2, "rider": 3},
        concurrency=5,
        rps_limit=15.0,
        llm_ratio=0.0,
        actors=[actor],
    )
    out_path = tmp_path / "sim_manifest.json"
    manifest.save_json(out_path)
    loaded = SimRunManifest.load_json(out_path)
    assert loaded.run_id == "run_01"
    assert loaded.actors[0].credentials_ref == "vault://run_01/user_001"
    assert loaded.actors[0].status == ActorStatus.AUTHENTICATED