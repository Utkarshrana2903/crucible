import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    ChaosMetadata,
    DiscoveryLayer,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
    ParameterSpec,
    RepoMetadata,
    SourceProvenance,
)
from crucible.core.trace_schema import read_trace_events
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.sim.policy import BehavioralPolicyEngine
from crucible.sim.population import PopulationFactory
from crucible.sim.roles import infer_role_catalog
from crucible.sim.schemas import (
    WorkflowDefinition,
    WorkflowStepSpec,
    WorldEventStatus,
)
from crucible.sim.workflows import (
    WorkflowCatalog,
    WorkflowEngine,
    load_or_synthesize_workflows,
)
from crucible.sim.world_bus import WorldBus
from crucible.verifier.universal_checks import run_universal_checks


def _prov() -> SourceProvenance:
    return SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")


@pytest.mark.asyncio
async def test_world_bus_bounded_backpressure_and_broadcast_vs_work_queue() -> None:
    # 1. drop_newest backpressure keeps queue strictly bounded
    bus_newest = WorldBus(run_id="r_bp1", max_queue_size=2, backpressure_policy="drop_newest")
    e1 = await bus_newest.publish(event_type="order_placed", producer_id="u1", producer_role="user", correlation_id="o1", payload={"order_id": 1})
    e2 = await bus_newest.publish(event_type="order_placed", producer_id="u2", producer_role="user", correlation_id="o2", payload={"order_id": 2})
    e3 = await bus_newest.publish(event_type="order_placed", producer_id="u3", producer_role="user", correlation_id="o3", payload={"order_id": 3})
    assert e1.status == WorldEventStatus.PUBLISHED
    assert e2.status == WorldEventStatus.PUBLISHED
    assert e3.status == WorldEventStatus.DROPPED
    assert bus_newest.stats().dropped_count == 1

    got1 = await bus_newest.consume("order_placed", consumer_id="m1", timeout=0.2)
    assert got1 is not None and got1.payload["order_id"] == 1
    assert got1.status == WorldEventStatus.DELIVERED
    bus_newest.ack(got1)
    assert got1.status == WorldEventStatus.PROCESSED

    got2 = await bus_newest.consume("order_placed", consumer_id="m2", timeout=0.2)
    assert got2 is not None and got2.payload["order_id"] == 2
    bus_newest.expire(got2)
    assert got2.status == WorldEventStatus.EXPIRED
    assert bus_newest.stats().processed_count == 1
    assert bus_newest.stats().expired_count == 1

    # 2. drop_oldest evicts oldest queued event
    bus_oldest = WorldBus(run_id="r_bp2", max_queue_size=2, backpressure_policy="drop_oldest")
    await bus_oldest.publish(event_type="order_ready", producer_id="m1", producer_role="merchant", correlation_id="o1", payload={"order_id": 1})
    await bus_oldest.publish(event_type="order_ready", producer_id="m1", producer_role="merchant", correlation_id="o2", payload={"order_id": 2})
    await bus_oldest.publish(event_type="order_ready", producer_id="m1", producer_role="merchant", correlation_id="o3", payload={"order_id": 3})
    first_left = await bus_oldest.consume("order_ready", consumer_id="r1", timeout=0.2)
    assert first_left is not None and first_left.payload["order_id"] == 2
    assert bus_oldest.stats().dropped_count == 1

    # 3. block policy times out cleanly when queue stays full
    bus_block = WorldBus(run_id="r_bp3", max_queue_size=1, backpressure_policy="block", publish_timeout_seconds=0.05)
    ok_ev = await bus_block.publish(event_type="job", producer_id="a1", producer_role="user", correlation_id="j1")
    blocked_ev = await bus_block.publish(event_type="job", producer_id="a2", producer_role="user", correlation_id="j2")
    assert ok_ev.status == WorldEventStatus.PUBLISHED
    assert blocked_ev.status == WorldEventStatus.DROPPED

    # 4. Broadcast channel delivers event_available to multiple independent consumers
    bus_bc = WorldBus(run_id="r_bc", max_queue_size=8)
    await bus_bc.publish(
        event_type="event_available",
        producer_id="org_01",
        producer_role="organizer",
        correlation_id="evt_99",
        payload={"event_id": "evt_99"},
    )
    c1, c2, c3 = await asyncio.gather(
        bus_bc.consume("event_available", consumer_id="user_01", timeout=0.5),
        bus_bc.consume("event_available", consumer_id="user_02", timeout=0.5),
        bus_bc.consume("event_available", consumer_id="user_03", timeout=0.5),
    )
    assert all(ev is not None and ev.payload["event_id"] == "evt_99" for ev in (c1, c2, c3))


@pytest.mark.asyncio
async def test_workflow_engine_single_role_sieve_discovery_and_yaml_round_trip(tmp_path: Path) -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="sieve", repo_path=str(tmp_path), target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/movies",
                method=HTTPMethod.GET,
                path="/api/v1/movies",
                provenance=_prov(),
            ),
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={
                    "type": "object",
                    "required": ["movie_id", "rating"],
                    "properties": {
                        "movie_id": {"type": "integer"},
                        "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/recommendations",
                method=HTTPMethod.GET,
                path="/api/v1/recommendations",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                provenance=_prov(),
            ),
        ],
    )
    role_catalog = infer_role_catalog(graph)

    # Synthesize & round-trip .crucible/workflows.yaml
    wf_path = tmp_path / ".crucible" / "workflows.yaml"
    wf_catalog = load_or_synthesize_workflows(graph, role_catalog, wf_path)
    assert wf_path.is_file()
    reloaded = WorkflowCatalog.load_yaml(wf_path)
    assert len(reloaded.workflows) == 1
    sieve_wf = reloaded.workflows[0]
    assert sieve_wf.roles == ["user"]

    users: dict[str, dict[str, Any]] = {}
    tokens: dict[str, str] = {}
    ratings_db: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        if method == "POST" and path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            users[body["email"]] = {"id": len(users) + 1, **body}
            return httpx.Response(201, json={"user_id": users[body["email"]]["id"]})
        if method == "POST" and path == "/api/v1/auth/login":
            body = json.loads(request.content.decode())
            u = users[body["email"]]
            tok = f"tok_{u['id']}"
            tokens[tok] = body["email"]
            return httpx.Response(200, json={"access_token": tok})
        if method == "GET" and path == "/api/v1/movies":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"movie_id": 101, "title": "Interstellar", "genres": "Sci-Fi|Drama", "vote_average": 8.6},
                        {"movie_id": 202, "title": "The Proposal", "genres": "Comedy|Romance", "vote_average": 6.7},
                    ]
                },
            )
        auth = request.headers.get("authorization", "")
        email = tokens.get(auth.removeprefix("Bearer ").strip())
        if not email:
            return httpx.Response(401, json={"detail": "Unauthorized"})
        if method == "PUT" and path == "/api/v1/ratings":
            body = json.loads(request.content.decode())
            ratings_db.append({"email": email, **body})
            return httpx.Response(200, json={"saved": True, **body})
        if method == "GET" and path == "/api/v1/recommendations":
            return httpx.Response(200, json={"items": [{"movie_id": 103, "title": "Arrival"}], "alpha_u": 0.45})
        return httpx.Response(404)

    traces_path = tmp_path / "traces.jsonl"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_sieve",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(traces_path, redact_credentials=True),
        )
        factory = PopulationFactory(run_id="sim_sieve", graph=graph, role_catalog=role_catalog, toolkit=toolkit, seed=7)
        sessions = await factory.provision_population({"user": 2}, concurrency=2)

        engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=BehavioralPolicyEngine(),
            world_bus=WorldBus(run_id="sim_sieve"),
        )
        results = await asyncio.gather(*(engine.run_role_workflow(sieve_wf, s) for s in sessions))
        assert all(r.succeeded for r in results)

    # Both users rated real catalog movie_ids (101 or 202) with valid [1.0, 5.0] ratings
    assert len(ratings_db) == 2
    assert all(r["movie_id"] in {101, 202} for r in ratings_db)
    assert all(1.0 <= r["rating"] <= 5.0 for r in ratings_db)

    findings, _ = run_universal_checks(read_trace_events(traces_path), graph)
    assert findings == []


@pytest.mark.asyncio
async def test_workflow_engine_cross_role_logeon_organizer_to_multiple_users(tmp_path: Path) -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="logeon", repo_path=str(tmp_path), target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={
                    "type": "object",
                    "properties": {
                        "email": {"type": "string"},
                        "password": {"type": "string"},
                        "role": {"type": "string", "enum": ["organizer", "user"]},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/organizer/events",
                method=HTTPMethod.POST,
                path="/api/v1/organizer/events",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, required_roles=["organizer"]),
                request_body_schema={"type": "object", "properties": {"title": {"type": "string"}, "ticket_price": {"type": "number"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/events/{event_id}",
                method=HTTPMethod.GET,
                path="/api/v1/events/{event_id}",
                parameters=[ParameterSpec(name="event_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "string"})],
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/bookings",
                method=HTTPMethod.POST,
                path="/api/v1/bookings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "string"},
                        "ticket_count": {"type": "integer", "minimum": 1, "maximum": 3},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
        ],
    )
    role_catalog = infer_role_catalog(graph)

    users: dict[str, dict[str, Any]] = {}
    tokens: dict[str, dict[str, Any]] = {}
    events_db: dict[str, dict[str, Any]] = {}
    bookings_db: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        if method == "POST" and path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            users[body["email"]] = {"id": len(users) + 1, **body}
            return httpx.Response(201, json={"user_id": users[body["email"]]["id"]})
        if method == "POST" and path == "/api/v1/auth/login":
            body = json.loads(request.content.decode())
            u = users[body["email"]]
            tok = f"tok_{u['role']}_{u['id']}"
            tokens[tok] = u
            return httpx.Response(200, json={"access_token": tok})
        if method == "GET" and path.startswith("/api/v1/events/"):
            eid = path.rsplit("/", 1)[-1]
            ev = events_db.get(eid)
            return httpx.Response(200, json=ev) if ev else httpx.Response(404)

        auth = request.headers.get("authorization", "")
        actor = tokens.get(auth.removeprefix("Bearer ").strip())
        if not actor:
            return httpx.Response(401, json={"detail": "Unauthorized"})

        if method == "POST" and path == "/api/v1/organizer/events":
            if actor["role"] != "organizer":
                return httpx.Response(403, json={"detail": "Organizer only"})
            body = json.loads(request.content.decode())
            eid = f"evt_{len(events_db) + 1}"
            events_db[eid] = {"event_id": eid, "title": body.get("title", "Concert"), "ticket_price": 400}
            return httpx.Response(201, json=events_db[eid])

        if method == "POST" and path == "/api/v1/bookings":
            body = json.loads(request.content.decode())
            if body.get("event_id") not in events_db:
                return httpx.Response(404, json={"detail": "Event not found"})
            rec = {"booking_id": f"bk_{len(bookings_db) + 1}", "user": actor["email"], **body}
            bookings_db.append(rec)
            return httpx.Response(201, json=rec)

        return httpx.Response(404)

    logeon_wf = WorkflowDefinition(
        id="wf_logeon_concert",
        name="Organizer Publishes Concert -> Users Book Tickets",
        roles=["organizer", "user"],
        steps=[
            WorkflowStepSpec(
                step_id="org_create_event",
                role="organizer",
                action="POST:/api/v1/organizer/events",
                emits_event="event_available",
                expected_statuses=[201],
                verification_hook="body.event_id is not None",
            ),
            WorkflowStepSpec(
                step_id="user_view_event",
                role="user",
                action="GET:/api/v1/events/{event_id}",
                waits_for_event="event_available",
                expected_statuses=[200],
                verification_hook="body.event_id == event_payload.event_id",
            ),
            WorkflowStepSpec(
                step_id="user_book_tickets",
                role="user",
                action="POST:/api/v1/bookings",
                preconditions=["vars.get('event_id') is not None"],
                expected_statuses=[201],
                verification_hook="body.booking_id is not None",
            ),
        ],
    )

    bus = WorldBus(run_id="sim_logeon")
    traces_path = tmp_path / "traces.jsonl"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_logeon",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(traces_path, redact_credentials=True),
        )
        factory = PopulationFactory(run_id="sim_logeon", graph=graph, role_catalog=role_catalog, toolkit=toolkit, seed=11)
        sessions = await factory.provision_population({"organizer": 1, "user": 3}, concurrency=4)
        by_role = {
            "organizer": [s for s in sessions if s.role == "organizer"],
            "user": [s for s in sessions if s.role == "user"],
        }

        engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=BehavioralPolicyEngine(),
            world_bus=bus,
        )
        results = await engine.run_multi_role_workflow(logeon_wf, by_role, event_timeout=3.0)
        assert len(results) == 4
        assert all(r.succeeded for r in results)
        assert all(not r.hook_failures for r in results)

    assert len(events_db) == 1
    assert len(bookings_db) == 3
    assert all(b["event_id"] == "evt_1" for b in bookings_db)
    assert bus.stats().published_count == 1
    assert bus.stats().processed_count == 3

    findings, _ = run_universal_checks(read_trace_events(traces_path), graph)
    assert findings == []


@pytest.mark.asyncio
async def test_workflow_engine_cross_role_dromikos_merchant_user_rider_fulfillment(tmp_path: Path) -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="dromikos", repo_path=str(tmp_path), target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={
                    "type": "object",
                    "properties": {
                        "email": {"type": "string"},
                        "password": {"type": "string"},
                        "role": {"type": "string", "enum": ["merchant", "user", "rider"]},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/merchant/stores",
                method=HTTPMethod.POST,
                path="/api/v1/merchant/stores",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, required_roles=["merchant"]),
                request_body_schema={"type": "object", "properties": {"name": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/orders",
                method=HTTPMethod.POST,
                path="/api/v1/orders",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={
                    "type": "object",
                    "properties": {
                        "store_id": {"type": "string"},
                        "quantity": {"type": "integer", "minimum": 1, "maximum": 3},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/merchant/orders/{order_id}/pack",
                method=HTTPMethod.POST,
                path="/api/v1/merchant/orders/{order_id}/pack",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, required_roles=["merchant"]),
                parameters=[ParameterSpec(name="order_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "string"})],
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/riders/deliveries/{order_id}/complete",
                method=HTTPMethod.POST,
                path="/api/v1/riders/deliveries/{order_id}/complete",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, required_roles=["rider"]),
                parameters=[ParameterSpec(name="order_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "string"})],
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
        ],
    )
    role_catalog = infer_role_catalog(graph)

    users: dict[str, dict[str, Any]] = {}
    tokens: dict[str, dict[str, Any]] = {}
    stores: dict[str, dict[str, Any]] = {}
    orders: dict[str, dict[str, Any]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        if method == "POST" and path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            users[body["email"]] = {"id": len(users) + 1, **body}
            return httpx.Response(201, json={"user_id": users[body["email"]]["id"]})
        if method == "POST" and path == "/api/v1/auth/login":
            body = json.loads(request.content.decode())
            u = users[body["email"]]
            tok = f"tok_{u['role']}_{u['id']}"
            tokens[tok] = u
            return httpx.Response(200, json={"access_token": tok})

        auth = request.headers.get("authorization", "")
        actor = tokens.get(auth.removeprefix("Bearer ").strip())
        if not actor:
            return httpx.Response(401, json={"detail": "Unauthorized"})

        if method == "POST" and path == "/api/v1/merchant/stores":
            if actor["role"] != "merchant":
                return httpx.Response(403)
            sid = f"st_{len(stores) + 1}"
            stores[sid] = {"store_id": sid, "owner": actor["email"]}
            return httpx.Response(201, json=stores[sid])

        if method == "POST" and path == "/api/v1/orders":
            body = json.loads(request.content.decode())
            if body.get("store_id") not in stores:
                return httpx.Response(404, json={"detail": "Store missing"})
            oid = f"ord_{len(orders) + 1}"
            orders[oid] = {"order_id": oid, "store_id": body["store_id"], "status": "placed", "customer": actor["email"]}
            return httpx.Response(201, json=orders[oid])

        if method == "POST" and path.startswith("/api/v1/merchant/orders/") and path.endswith("/pack"):
            if actor["role"] != "merchant":
                return httpx.Response(403)
            oid = path.split("/")[-2]
            if oid not in orders or orders[oid]["status"] != "placed":
                return httpx.Response(409, json={"detail": "Invalid state"})
            orders[oid]["status"] = "packed"
            return httpx.Response(200, json=orders[oid])

        if method == "POST" and path.startswith("/api/v1/riders/deliveries/") and path.endswith("/complete"):
            if actor["role"] != "rider":
                return httpx.Response(403)
            oid = path.split("/")[-2]
            if oid not in orders or orders[oid]["status"] != "packed":
                return httpx.Response(409, json={"detail": "Not packed yet"})
            orders[oid]["status"] = "delivered"
            orders[oid]["rider"] = actor["email"]
            return httpx.Response(200, json=orders[oid])

        return httpx.Response(404)

    dromikos_wf = WorkflowDefinition(
        id="wf_dromikos_fulfillment",
        name="Merchant -> User -> Merchant Pack -> Rider Deliver",
        roles=["merchant", "user", "rider"],
        steps=[
            WorkflowStepSpec(
                step_id="m_open_store",
                role="merchant",
                action="POST:/api/v1/merchant/stores",
                emits_event="store_opened",
                expected_statuses=[201],
            ),
            WorkflowStepSpec(
                step_id="u_place_order",
                role="user",
                action="POST:/api/v1/orders",
                waits_for_event="store_opened",
                emits_event="order_placed",
                expected_statuses=[201],
                verification_hook="body.status == 'placed'",
            ),
            WorkflowStepSpec(
                step_id="m_pack_order",
                role="merchant",
                action="POST:/api/v1/merchant/orders/{order_id}/pack",
                waits_for_event="order_placed",
                emits_event="order_ready",
                expected_statuses=[200],
                verification_hook="body.status == 'packed'",
            ),
            WorkflowStepSpec(
                step_id="r_deliver_order",
                role="rider",
                action="POST:/api/v1/riders/deliveries/{order_id}/complete",
                waits_for_event="order_ready",
                expected_statuses=[200],
                verification_hook="body.status == 'delivered'",
            ),
        ],
    )

    bus = WorldBus(run_id="sim_dromikos")
    traces_path = tmp_path / "traces.jsonl"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_dromikos",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(traces_path, redact_credentials=True),
        )
        factory = PopulationFactory(run_id="sim_dromikos", graph=graph, role_catalog=role_catalog, toolkit=toolkit, seed=21)
        sessions = await factory.provision_population({"merchant": 1, "user": 1, "rider": 1}, concurrency=3)
        by_role = {
            r: [s for s in sessions if s.role == r]
            for r in ("merchant", "user", "rider")
        }

        engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=BehavioralPolicyEngine(),
            world_bus=bus,
        )
        results = await engine.run_multi_role_workflow(dromikos_wf, by_role, event_timeout=3.0)
        assert len(results) == 3
        assert all(r.succeeded for r in results)
        assert all(not r.hook_failures for r in results)

    # End-to-end state machine transitioned placed -> packed -> delivered purely through real APIs
    assert len(orders) == 1
    assert orders["ord_1"]["status"] == "delivered"
    assert bus.stats().published_count == 3
    assert bus.stats().processed_count == 3

    findings, _ = run_universal_checks(read_trace_events(traces_path), graph)
    assert findings == []


@pytest.mark.asyncio
async def test_workflow_step_retry_and_precondition_failure_handling(tmp_path: Path) -> None:
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="retry_app", repo_path=str(tmp_path), target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(id="GET:/api/v1/items", method=HTTPMethod.GET, path="/api/v1/items", provenance=_prov()),
        ],
    )
    role_catalog = infer_role_catalog(graph)
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(429, json={"detail": "Rate limited"})
        return httpx.Response(200, json={"items": [{"id": 1, "title": "Widget"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        toolkit = CrucibleHTTPToolkit(run_id="sim_retry", base_url="http://localhost:8000", client=client)
        factory = PopulationFactory(run_id="sim_retry", graph=graph, role_catalog=role_catalog, toolkit=toolkit, seed=3)
        sessions = await factory.provision_population({"user": 1}, concurrency=1)

        engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=BehavioralPolicyEngine(),
            world_bus=WorldBus(run_id="sim_retry"),
        )
        wf = WorkflowDefinition(
            id="wf_retry",
            name="Retry then Skip Precondition",
            roles=["user"],
            steps=[
                WorkflowStepSpec(
                    step_id="s_retry",
                    role="user",
                    action="GET:/api/v1/items",
                    expected_statuses=[200],
                    on_failure="retry",
                    max_retries=2,
                ),
                WorkflowStepSpec(
                    step_id="s_skip_precond",
                    role="user",
                    action="GET:/api/v1/items",
                    preconditions=["vars.get('missing_key') is not None"],
                    expected_statuses=[200],
                    on_failure="skip",
                ),
            ],
        )
        res = await engine.run_role_workflow(wf, sessions[0])
        assert res.succeeded is True
        assert res.step_results[0].attempts == 2
        assert res.step_results[0].succeeded is True
        assert res.step_results[1].skipped is True


@pytest.mark.asyncio
async def test_full_catalog_pagination_taxonomy_guard_and_review_title_grounding(tmp_path: Path) -> None:
    """Actors must span all catalog pages (not stuck on page 1), preserve selected_item across /genres, and submit titled reviews."""
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="sieve_full", repo_path=str(tmp_path), target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                request_body_schema={"type": "object", "properties": {"email": {"type": "string"}, "password": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/movies",
                method=HTTPMethod.GET,
                path="/api/v1/movies",
                parameters=[
                    ParameterSpec(name="page", location=ParameterLocation.QUERY, required=False, json_schema={"type": "integer", "minimum": 1}),
                    ParameterSpec(name="page_size", location=ParameterLocation.QUERY, required=False, json_schema={"type": "integer", "maximum": 100}),
                    ParameterSpec(name="sort", location=ParameterLocation.QUERY, required=False, json_schema={"type": "string", "pattern": "^(popular|trending|rating|year|title)$"}),
                    ParameterSpec(name="genre", location=ParameterLocation.QUERY, required=False, json_schema={"type": "string"}),
                ],
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/movies/genres",
                method=HTTPMethod.GET,
                path="/api/v1/movies/genres",
                provenance=_prov(),
            ),
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={"type": "object", "properties": {"movie_id": {"type": "integer"}, "rating": {"type": "number", "minimum": 1.0, "maximum": 5.0}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/ratings/onboarding",
                method=HTTPMethod.POST,
                path="/api/v1/ratings/onboarding",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={"type": "object", "properties": {"ratings": {"type": "array", "items": {"type": "object", "properties": {"movie_id": {"type": "integer"}, "rating": {"type": "number"}}}}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="PUT:/api/v1/movies/{movie_id}/reviews",
                method=HTTPMethod.PUT,
                path="/api/v1/movies/{movie_id}/reviews",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                parameters=[ParameterSpec(name="movie_id", location=ParameterLocation.PATH, required=True, json_schema={"type": "integer"})],
                request_body_schema={"type": "object", "properties": {"review_text": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
        ],
    )
    role_catalog = infer_role_catalog(graph)
    wf_catalog = load_or_synthesize_workflows(graph, role_catalog, tmp_path / ".crucible" / "workflows.yaml")
    wf = wf_catalog.workflows[0]
    wf_paths = [role_catalog.actions[s.action].path for s in wf.steps]
    # Auto-synthesized workflow includes BOTH ratings AND reviews (skipping duplicate onboarding bucket)
    assert "/api/v1/ratings" in wf_paths
    assert "/api/v1/movies/{movie_id}/reviews" in wf_paths

    requested_pages: list[int] = []
    rated_movie_ids: set[int] = set()
    submitted_reviews: list[tuple[int, str]] = []
    users: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            users[body["email"]] = len(users) + 1
            return httpx.Response(201, json={"user_id": users[body["email"]]})
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "tok_ok"})
        if path == "/api/v1/movies":
            page = int(request.url.params.get("page", "1"))
            requested_pages.append(page)
            base_id = (page - 1) * 20 + 1
            items = [
                {"id": base_id + i, "title": f"Catalog Film #{base_id + i}", "genres": "Sci-Fi|Drama"}
                for i in range(5)
            ]
            return httpx.Response(200, json={"items": items, "total": 98758, "page": page, "page_size": 20})
        if path == "/api/v1/movies/genres":
            return httpx.Response(200, json=[{"genre": "Sci-Fi", "count": 8000}, {"genre": "Drama", "count": 40000}])
        if path == "/api/v1/ratings":
            body = json.loads(request.content.decode())
            rated_movie_ids.add(int(body["movie_id"]))
            return httpx.Response(200, json={"saved": True})
        if path.startswith("/api/v1/movies/") and path.endswith("/reviews"):
            mid = int(path.split("/")[-2])
            body = json.loads(request.content.decode())
            submitted_reviews.append((mid, body["review_text"]))
            return httpx.Response(200, json={"movie_id": mid, **body})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        toolkit = CrucibleHTTPToolkit(run_id="sim_98k", base_url="http://localhost:8000", client=client)
        factory = PopulationFactory(run_id="sim_98k", graph=graph, role_catalog=role_catalog, toolkit=toolkit, seed=42)
        sessions = await factory.provision_population({"user": 15}, concurrency=5)
        engine = WorkflowEngine(
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            policy=BehavioralPolicyEngine(),
            world_bus=WorldBus(run_id="sim_98k"),
        )
        for s in sessions:
            res = await engine.run_role_workflow(wf, s)
            assert res.succeeded

    # Actors spanned far beyond page 1 across the 98,758-movie catalog
    assert max(requested_pages) > 500
    assert len(rated_movie_ids) >= 10
    assert len(submitted_reviews) == 15
    # Every review references a real movie title (never overwritten to "this item" by /genres)
    assert all("Catalog Film #" in txt for _, txt in submitted_reviews)
