import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from crucible.cli import app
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
from crucible.engine.memory import AgentMemory
from crucible.sim.population import PopulationFactory, SimGuardrailError
from crucible.sim.roles import infer_role_catalog
from crucible.sim.scheduler import (
    AsyncTokenBucket,
    parse_role_counts,
    run_simulation_pipeline,
)
from crucible.sim.schemas import (
    SimRunManifest,
    WorkflowDefinition,
    WorkflowStepSpec,
)
from crucible.sim.workflows import WorkflowCatalog
from crucible.verifier.schemas import FindingCategory
from crucible.verifier.universal_checks import run_universal_checks

runner = CliRunner()


def _prov() -> SourceProvenance:
    return SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")


def _build_sieve_graph(repo_path: Path) -> CanonicalAPIGraph:
    return CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="sieve",
            repo_path=str(repo_path),
            target_base_url="http://localhost:8000",
        ),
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
                id="GET:/api/v1/auth/me",
                method=HTTPMethod.GET,
                path="/api/v1/auth/me",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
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
                chaos=ChaosMetadata(is_write=True, concurrency_sensitive=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="GET:/api/v1/recommendations",
                method=HTTPMethod.GET,
                path="/api/v1/recommendations",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/events",
                method=HTTPMethod.POST,
                path="/api/v1/events",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={"type": "object", "properties": {"event_type": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True, idempotency="key_required"),
                provenance=_prov(),
            ),
        ],
    )


def _make_sieve_benchmark_server(
    *,
    simulate_rating_race_bug: bool = False,
    simulate_idempotency_bug: bool = False,
    delay_seconds: float = 0.0,
) -> tuple[httpx.MockTransport, dict[str, Any]]:
    """In-memory Sieve server supporting all 6 correctness benchmark scenarios."""
    state: dict[str, Any] = {
        "users": {},
        "tokens": {},
        "ratings": {},  # (user_id, movie_id) -> rating
        "rating_updates": 0,
        "in_flight_rating_keys": set(),
        "events": [],
        "idempotency_store": {},
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

        path = request.url.path
        method = request.method.upper()

        if method == "POST" and path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            email = body["email"]
            if email in state["users"]:
                return httpx.Response(409, json={"detail": "User already exists"})
            uid = len(state["users"]) + 1
            state["users"][email] = {"user_id": uid, "email": email, "password": body["password"]}
            return httpx.Response(201, json={"user_id": uid, "email": email})

        if method == "POST" and path == "/api/v1/auth/login":
            body = json.loads(request.content.decode())
            u = state["users"].get(body.get("email"))
            if not u or u["password"] != body.get("password"):
                return httpx.Response(401, json={"detail": "Invalid credentials"})
            tok = f"sieve_tok_{u['user_id']}"
            state["tokens"][tok] = u
            return httpx.Response(200, json={"access_token": tok, "user_id": u["user_id"]})

        if method == "GET" and path == "/api/v1/movies":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"movie_id": 101, "title": "Interstellar", "genres": "Sci-Fi|Drama", "vote_average": 8.6},
                    ]
                },
            )

        auth = request.headers.get("authorization", "")
        user = state["tokens"].get(auth.removeprefix("Bearer ").strip())
        if not user:
            return httpx.Response(401, json={"detail": "Unauthorized"})

        if method == "GET" and path == "/api/v1/auth/me":
            return httpx.Response(200, json={"user_id": user["user_id"], "email": user["email"]})

        if method == "PUT" and path == "/api/v1/ratings":
            body = json.loads(request.content.decode())
            key = (user["user_id"], int(body["movie_id"]))
            if simulate_rating_race_bug:
                if key in state["in_flight_rating_keys"]:
                    return httpx.Response(500, text="sqlite3.IntegrityError: UNIQUE constraint failed: ratings.user_id, ratings.movie_id")
                state["in_flight_rating_keys"].add(key)
                await asyncio.sleep(0.03)
                state["in_flight_rating_keys"].discard(key)
            if key in state["ratings"]:
                state["rating_updates"] += 1
            state["ratings"][key] = float(body["rating"])
            return httpx.Response(200, json={"movie_id": key[1], "rating": float(body["rating"]), "user_id": user["user_id"]})

        if method == "GET" and path == "/api/v1/recommendations":
            user_rated = {mid: val for (uid, mid), val in state["ratings"].items() if uid == user["user_id"]}
            alpha_u = 0.7 if user_rated else 0.0
            return httpx.Response(
                200,
                json={
                    "items": [{"movie_id": 102, "title": "Arrival"}],
                    "alpha_u": alpha_u,
                    "rated_count": len(user_rated),
                },
            )

        if method == "POST" and path == "/api/v1/events":
            idem_key = request.headers.get("idempotency-key")
            if idem_key and not simulate_idempotency_bug and idem_key in state["idempotency_store"]:
                return httpx.Response(200, json=state["idempotency_store"][idem_key])
            eid = len(state["events"]) + 1
            rec = {"event_id": eid, "user_id": user["user_id"]}
            state["events"].append(rec)
            if idem_key and not simulate_idempotency_bug:
                state["idempotency_store"][idem_key] = rec
            return httpx.Response(201, json=rec)

        return httpx.Response(404)

    return httpx.MockTransport(handler), state


@pytest.mark.asyncio
async def test_async_token_bucket_and_parse_role_counts() -> None:
    assert parse_role_counts("user=20, merchant=5, rider=3") == {"user": 20, "merchant": 5, "rider": 3}
    assert parse_role_counts(None, default_role="viewer", default_count=7) == {"viewer": 7}

    with pytest.raises(ValueError):
        parse_role_counts("user_missing_equals")
    with pytest.raises(ValueError):
        parse_role_counts("user=-5")

    # 11 concurrent acquires at 50 RPS (burst=1.0) must take >= 10 / 50 = 0.20s
    bucket = AsyncTokenBucket(rps=50.0, burst=1.0)
    t0 = time.monotonic()
    await asyncio.gather(*(bucket.acquire() for _ in range(11)))
    elapsed = time.monotonic() - t0
    assert bucket.total_acquired == 11
    assert elapsed >= 0.17


@pytest.mark.asyncio
async def test_wave_scheduler_bounds_active_concurrency_below_population(tmp_path: Path) -> None:
    graph = _build_sieve_graph(tmp_path)
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")

    transport, state = _make_sieve_benchmark_server(delay_seconds=0.01)
    async with httpx.AsyncClient(transport=transport) as client:
        res = await run_simulation_pipeline(
            tmp_path,
            role_counts={"user": 12},
            concurrency=3,
            rps=200.0,
            rounds=1,
            seed=42,
            verify=True,
            client_override=client,
        )

    # Active concurrency strictly bounded despite population=12
    assert res.metrics.population_total == 12
    assert res.metrics.peak_active_actors <= 3
    assert res.metrics.actors_retired == 12
    assert res.metrics.workflows_completed == 12
    assert res.manifest_path.is_file()
    assert res.meta_path.is_file()
    assert len(state["users"]) == 12

    # Stage 4 verification automatically consumed simulation traces with 0 false positives
    assert res.verify_result is not None
    assert res.verify_result.report.passed is True
    assert res.verify_result.report.findings == []
    assert res.verify_result.report_md_path.is_file()

    reloaded = SimRunManifest.load_json(res.manifest_path)
    assert reloaded.concurrency == 3
    assert reloaded.metrics["peak_active_actors"] <= 3


@pytest.mark.asyncio
async def test_sieve_correctness_benchmark_distinguishes_valid_multi_user_from_true_defects(tmp_path: Path) -> None:
    """Mandatory Milestone 6 6-scenario Sieve correctness & false-positive benchmark."""
    graph = _build_sieve_graph(tmp_path)
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")

    # Explicit Sieve discovery workflow with verification hook checking preference reflection
    wf_catalog = WorkflowCatalog(
        repo_name="sieve",
        workflows=[
            WorkflowDefinition(
                id="wf_user_core",
                name="Sieve Discovery & Rating",
                roles=["user"],
                steps=[
                    WorkflowStepSpec(step_id="s1_browse", role="user", action="GET:/api/v1/movies", expected_statuses=[200]),
                    WorkflowStepSpec(step_id="s2_rate", role="user", action="PUT:/api/v1/ratings", expected_statuses=[200]),
                    WorkflowStepSpec(
                        step_id="s3_recs",
                        role="user",
                        action="GET:/api/v1/recommendations",
                        expected_statuses=[200],
                        verification_hook="body.rated_count >= 1 and body.alpha_u > 0.0",
                    ),
                ],
            )
        ],
    )
    wf_catalog.save_yaml(tmp_path / ".crucible" / "workflows.yaml")

    # Scenarios 1, 3, 4, 5:
    # - 5 different users rate the same movie (101) across 2 rounds -> all 5 persist, updates apply cleanly
    # - Recommendations reflect updated preference state (alpha_u > 0, rated_count >= 1)
    # - Isolated /auth/me verified for all 5 concurrent users -> zero session leakage
    clean_transport, clean_state = _make_sieve_benchmark_server()
    async with httpx.AsyncClient(transport=clean_transport) as client:
        clean_res = await run_simulation_pipeline(
            tmp_path,
            role_counts={"user": 5},
            concurrency=5,
            rps=200.0,
            rounds=2,
            seed=7,
            verify=True,
            verify_profiles=True,
            client_override=client,
        )

    assert len(clean_state["ratings"]) == 5  # Scenario 1: all 5 users' ratings on movie 101 persisted
    assert clean_state["rating_updates"] == 5  # Scenario 3: round 2 updated existing ratings cleanly
    assert clean_res.metrics.hook_failure_count == 0  # Scenario 4: recommendations reflected preferences
    for actor in clean_res.manifest.actors:  # Scenario 5: zero session leakage
        assert actor.session_state["verified_email"] == actor.session_state["email"]
    assert clean_res.verify_result is not None
    assert clean_res.verify_result.report.passed is True
    assert clean_res.verify_result.report.findings == []  # Zero false positives

    # Scenario 2 & 6 (True Defects): Same-user concurrent rating race + idempotency key replay
    buggy_transport, _buggy_state = _make_sieve_benchmark_server(
        simulate_rating_race_bug=True,
        simulate_idempotency_bug=True,
    )
    defect_traces = tmp_path / "defect_traces.jsonl"
    role_catalog = infer_role_catalog(graph)
    async with httpx.AsyncClient(transport=buggy_transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sieve_defect_check",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(defect_traces, redact_credentials=True),
        )
        factory = PopulationFactory(
            run_id="sieve_defect_check",
            graph=graph,
            role_catalog=role_catalog,
            toolkit=toolkit,
            seed=13,
        )
        sessions = await factory.provision_population({"user": 1}, concurrency=1)
        user_mem: AgentMemory = sessions[0].memory

        # Same user submits concurrent ratings -> triggers 500 IntegrityError race
        await asyncio.gather(
            toolkit.execute_request(
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                memory=user_mem,
                endpoint_id="PUT:/api/v1/ratings",
                auth_scheme=AuthSchemeType.BEARER_JWT,
                body={"movie_id": 101, "rating": 5.0},
            ),
            toolkit.execute_request(
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                memory=user_mem,
                endpoint_id="PUT:/api/v1/ratings",
                auth_scheme=AuthSchemeType.BEARER_JWT,
                body={"movie_id": 101, "rating": 4.0},
            ),
        )

        # Same idempotency key replayed -> creates duplicate event IDs
        for _ in range(2):
            await toolkit.execute_request(
                method=HTTPMethod.POST,
                path="/api/v1/events",
                memory=user_mem,
                endpoint_id="POST:/api/v1/events",
                auth_scheme=AuthSchemeType.BEARER_JWT,
                headers={"Idempotency-Key": "bench-replay-key-1"},
                body={"event_type": "click"},
            )

    defect_findings, _ = run_universal_checks(read_trace_events(defect_traces), graph)
    found_cats = {f.category for f in defect_findings}
    assert FindingCategory.UNHANDLED_5XX in found_cats
    assert FindingCategory.BROKEN_IDEMPOTENCY in found_cats


@pytest.mark.asyncio
async def test_multi_role_wave_scheduler_deadlock_free_under_tight_concurrency(tmp_path: Path) -> None:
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
                request_body_schema={"type": "object", "properties": {"title": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
            EndpointNode(
                id="POST:/api/v1/bookings",
                method=HTTPMethod.POST,
                path="/api/v1/bookings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                request_body_schema={"type": "object", "properties": {"event_id": {"type": "string"}}},
                chaos=ChaosMetadata(is_write=True),
                provenance=_prov(),
            ),
        ],
    )
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")

    WorkflowCatalog(
        repo_name="logeon",
        workflows=[
            WorkflowDefinition(
                id="wf_logeon_wave",
                name="Organizer -> Users Wave",
                roles=["organizer", "user"],
                steps=[
                    WorkflowStepSpec(
                        step_id="org_pub",
                        role="organizer",
                        action="POST:/api/v1/organizer/events",
                        emits_event="event_available",
                        expected_statuses=[201],
                    ),
                    WorkflowStepSpec(
                        step_id="usr_book",
                        role="user",
                        action="POST:/api/v1/bookings",
                        waits_for_event="event_available",
                        expected_statuses=[201],
                    ),
                ],
            )
        ],
    ).save_yaml(tmp_path / ".crucible" / "workflows.yaml")

    users: dict[str, dict[str, Any]] = {}
    tokens: dict[str, dict[str, Any]] = {}
    events_db: dict[str, dict[str, Any]] = {}
    bookings: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/register":
            body = json.loads(request.content.decode())
            users[body["email"]] = {"id": len(users) + 1, **body}
            return httpx.Response(201, json={"user_id": users[body["email"]]["id"]})
        if path == "/api/v1/auth/login":
            body = json.loads(request.content.decode())
            u = users[body["email"]]
            tok = f"tok_{u['role']}_{u['id']}"
            tokens[tok] = u
            return httpx.Response(200, json={"access_token": tok})
        actor = tokens.get(request.headers.get("authorization", "").removeprefix("Bearer ").strip())
        if not actor:
            return httpx.Response(401)
        if path == "/api/v1/organizer/events":
            eid = f"evt_{len(events_db) + 1}"
            events_db[eid] = {"event_id": eid}
            return httpx.Response(201, json=events_db[eid])
        if path == "/api/v1/bookings":
            body = json.loads(request.content.decode())
            if body.get("event_id") not in events_db:
                return httpx.Response(404)
            rec = {"booking_id": f"bk_{len(bookings) + 1}", **body}
            bookings.append(rec)
            return httpx.Response(201, json=rec)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await run_simulation_pipeline(
            tmp_path,
            role_counts={"organizer": 2, "user": 6},
            concurrency=3,  # Tighter than total population (8)
            rps=200.0,
            seed=5,
            verify=True,
            client_override=client,
        )

    assert res.metrics.peak_active_actors <= 3
    assert res.metrics.workflows_completed == 8
    assert len(bookings) == 6
    assert res.verify_result is not None and res.verify_result.report.passed is True


def test_cli_simulate_guardrail_rejection_and_end_to_end_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _build_sieve_graph(tmp_path)
    graph.save_json(tmp_path / ".crucible" / "api_graph.json")

    # 1. Production target rejected by mandatory guardrail before making any requests
    blocked = runner.invoke(
        app,
        [
            "simulate",
            "--repo",
            str(tmp_path),
            "--target",
            "https://prod.example.com",
            "--roles",
            "user=5",
        ],
    )
    assert blocked.exit_code == 1
    assert "non-local target" in blocked.output

    # 2. Successful CLI simulate run using mocked transport
    transport, _state = _make_sieve_benchmark_server()
    real_async_client = httpx.AsyncClient

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("crucible.sim.scheduler.httpx.AsyncClient", _patched_client)

    ok_res = runner.invoke(
        app,
        [
            "simulate",
            "--repo",
            str(tmp_path),
            "--roles",
            "user=4",
            "--concurrency",
            "2",
            "--rps",
            "100",
            "--seed",
            "42",
            "--verify",
            "--strict",
        ],
        env={"COLUMNS": "160"},
    )
    assert ok_res.exit_code == 0, ok_res.output
    assert "Simulation Metrics" in ok_res.output
    assert "PASSED" in ok_res.output
    assert "sim_manifest.json" in ok_res.output