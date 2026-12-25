import json
from pathlib import Path

import httpx
import pytest

from crucible.compiler.chaos_planner import plan_chaos_missions
from crucible.compiler.journey_builder import build_user_journeys
from crucible.compiler.persona_gen import generate_personas
from crucible.compiler.schemas import ChaosAttackType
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
from crucible.core.trace_schema import read_trace_events
from crucible.engine.agent import AgentDecision, StatefulChaosAgent
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit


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
                source_endpoint_id="POST:/auth/login",
                target_endpoint_id="GET:/recommendations",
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
    )


@pytest.mark.asyncio
async def test_agent_executes_race_and_idempotency_missions(tmp_path: Path) -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    missions = plan_chaos_missions(graph, personas, race_concurrency=5)

    race_mission = next(
        m for m in missions if m.attack_type == ChaosAttackType.RACE_CONDITION and m.target_endpoint_id == "PUT:/ratings"
    )
    idem_mission = next(
        m for m in missions if m.attack_type == ChaosAttackType.IDEMPOTENCY_REPLAY and m.target_endpoint_id == "PUT:/ratings"
    )

    seen_ratings: list[float] = []
    seen_idem_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "tok_race"})
        if request.url.path == "/ratings":
            assert request.headers.get("authorization") == "Bearer tok_race"
            body = json.loads(request.content.decode("utf-8"))
            if "rating" in body:
                seen_ratings.append(float(body["rating"]))
            if "idempotency-key" in request.headers:
                seen_idem_keys.append(request.headers["idempotency-key"])
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    trace_file = tmp_path / "traces.jsonl"
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r_race",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(trace_file),
        )
        agent = StatefulChaosAgent(graph=graph, toolkit=toolkit)

        race_report = await agent.run_mission(race_mission, agent_id="agent_race", persona=personas[-1])
        idem_report = await agent.run_mission(idem_mission, agent_id="agent_idem", persona=personas[-1])

    # 1 login prereq + 5 concurrent race writes
    assert race_report.total_requests == 6
    assert 1.0 in seen_ratings and 5.0 in seen_ratings

    # 1 login prereq + 3 replayed writes carrying the exact same Idempotency-Key
    assert idem_report.total_requests == 4
    assert len(seen_idem_keys) == 3
    assert len(set(seen_idem_keys)) == 1

    traces = read_trace_events(trace_file)
    assert len(traces) == 10


@pytest.mark.asyncio
async def test_agent_executes_boundary_auth_bypass_and_out_of_order(tmp_path: Path) -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    missions = plan_chaos_missions(graph, personas)

    boundary = next(
        m for m in missions if m.attack_type == ChaosAttackType.BOUNDARY_VALUES and m.target_endpoint_id == "PUT:/ratings"
    )
    auth_bypass = next(
        m for m in missions if m.attack_type == ChaosAttackType.AUTH_BYPASS and m.target_endpoint_id == "PUT:/ratings"
    )
    out_of_order = next(
        m for m in missions if m.attack_type == ChaosAttackType.OUT_OF_ORDER
    )

    auth_headers_seen: list[str | None] = []
    boundary_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "tok_valid"})
        if request.url.path == "/ratings":
            auth_hdr = request.headers.get("authorization")
            if auth_hdr != "Bearer tok_valid":
                auth_headers_seen.append(auth_hdr)
                return httpx.Response(401, json={"detail": "unauthorized"})
            body = json.loads(request.content.decode("utf-8"))
            boundary_bodies.append(body)
            return httpx.Response(422, json={"detail": "validation error"})
        if request.url.path.startswith("/ratings/"):
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r_chaos",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(tmp_path / "traces.jsonl"),
        )
        agent = StatefulChaosAgent(graph=graph, toolkit=toolkit)

        b_rep = await agent.run_mission(boundary, agent_id="agent_b")
        a_rep = await agent.run_mission(auth_bypass, agent_id="agent_a")
        o_rep = await agent.run_mission(out_of_order, agent_id="agent_o")

    assert b_rep.error_4xx_count == len(boundary.payload_mutations)
    # Internal `_mutation` key must be stripped before sending HTTP JSON body
    assert all("_mutation" not in body for body in boundary_bodies)

    assert a_rep.total_requests == len(auth_bypass.payload_mutations)
    assert all(ev.status_code == 401 for ev in a_rep.events)
    assert None in auth_headers_seen  # missing_auth probe sent no Authorization header

    assert o_rep.total_requests >= 1
    assert any(ev.status_code == 404 or ev.status_code == 200 for ev in o_rep.events)


@pytest.mark.asyncio
async def test_agent_state_exploration_with_mock_llm_and_grounding(tmp_path: Path) -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    missions = plan_chaos_missions(graph, personas)
    state_mission = next(m for m in missions if m.attack_type == ChaosAttackType.STATE_EXPLORATION)

    decisions = iter(
        [
            AgentDecision(
                action="request",
                endpoint_id="POST:/hallucinated/endpoint",
                thought="Should be dropped by strict grounding.",
            ),
            AgentDecision(
                action="request",
                endpoint_id="PUT:/ratings",
                body={"movie_id": 12, "rating": 5.0},
                thought="Log a 5-star rating to shift user profile.",
            ),
            AgentDecision(
                action="request",
                endpoint_id="GET:/recommendations",
                thought="Verify recommendations updated after rating.",
            ),
            AgentDecision(
                action="stop",
                thought="Observed smooth transition; ending session.",
            ),
        ]
    )

    class FakeLLMClient:
        async def complete_structured(self, *, system_prompt, user_prompt, response_model, temperature=0.2):
            return next(decisions)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "tok_llm"})
        if request.url.path == "/ratings":
            return httpx.Response(200, json={"saved": True})
        if request.url.path == "/recommendations":
            return httpx.Response(200, json={"alpha_u": 0.62, "items": [{"movie_id": 99}]})
        return httpx.Response(404)

    trace_file = tmp_path / "llm_traces.jsonl"
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r_llm",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(trace_file),
        )
        agent = StatefulChaosAgent(
            graph=graph,
            toolkit=toolkit,
            llm_client=FakeLLMClient(),  # type: ignore[arg-type]
            use_llm=True,
            max_exploration_rounds=5,
        )
        report = await agent.run_mission(state_mission, agent_id="agent_llm", persona=personas[2])

    assert report.llm_steps_used == 4
    assert any("Dropped hallucinated LLM endpoint" in note for note in report.notes)
    # 2 prereqs (login + PUT:/ratings) + 2 valid LLM requests (PUT:/ratings + GET:/recommendations)
    called_ids = [ev.endpoint_id for ev in report.events]
    assert "POST:/hallucinated/endpoint" not in called_ids
    assert "GET:/recommendations" in called_ids
    assert len(read_trace_events(trace_file)) == len(report.events)


@pytest.mark.asyncio
async def test_agent_executes_user_journey_and_abandons_on_5xx(tmp_path: Path) -> None:
    graph = _sample_graph()
    personas = generate_personas(graph, count=5)
    impatient = next(p for p in personas if p.archetype == "fast_churner")
    journeys = build_user_journeys(graph)
    auth_journey = next(j for j in journeys if j.requires_auth)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "boom"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r_journey",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(tmp_path / "j_traces.jsonl"),
        )
        agent = StatefulChaosAgent(graph=graph, toolkit=toolkit)
        report = await agent.run_journey(auth_journey, agent_id="agent_j", persona=impatient)

    assert report.abandoned_early is True
    assert report.error_5xx_count == 2
    assert report.total_requests == 2