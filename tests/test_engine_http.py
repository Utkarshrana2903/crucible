import asyncio
import json
from pathlib import Path

import httpx
import pytest

from crucible.compiler.schemas import JourneyStep, PersonaProfile, ValueExtractor
from crucible.core.graph_schema import AuthSchemeType, HTTPMethod
from crucible.core.trace_schema import HTTPTraceEvent, read_trace_events
from crucible.engine.http_tools import (
    AsyncTraceWriter,
    CrucibleHTTPToolkit,
    build_request_url,
    extract_jsonpath,
    interpolate_value,
)
from crucible.engine.memory import AgentMemory


def test_extract_jsonpath_and_type_preserving_interpolation() -> None:
    payload = {
        "access_token": "jwt_secret_123",
        "items": [{"movie_id": 42, "title": "Inception"}],
        "nested": {"alpha_u": 0.72},
    }
    assert extract_jsonpath(payload, "$.access_token") == "jwt_secret_123"
    assert extract_jsonpath(payload, "$.items[0].movie_id") == 42
    assert extract_jsonpath(payload, "$['nested']['alpha_u']") == 0.72
    assert extract_jsonpath(payload, "$.items[5].movie_id") is None

    vars_map = {"auth_token": "tok_99", "movie_id": 42}
    body = interpolate_value(
        {"movie_id": "{{movie_id}}", "note": "Rated {{movie_id}}"},
        vars_map,
        idempotency_key="idem-1",
        preserve_types=True,
    )
    assert body["movie_id"] == 42
    assert body["note"] == "Rated 42"

    headers = interpolate_value(
        {"Authorization": "Bearer {{auth_token}}", "Idempotency-Key": "{{idempotency_key}}"},
        vars_map,
        idempotency_key="idem-1",
    )
    assert headers == {"Authorization": "Bearer tok_99", "Idempotency-Key": "idem-1"}

    url = build_request_url(
        "http://localhost:8000/",
        "/movies/{movie_id}/reviews",
        {"movie_id": "{{movie_id}}"},
        vars_map,
        idempotency_key="idem-1",
    )
    assert url == "http://localhost:8000/movies/42/reviews"


def test_memory_fatigue_abandonment_and_secret_redaction() -> None:
    impatient = PersonaProfile(
        id="p_fast",
        name="Impatient Binger",
        archetype="fast_churner",
        description="Abandons fast on errors.",
        pickiness=0.2,
        fatigue_rate=0.7,
        impatience=0.85,
        max_steps=10,
    )
    mem = AgentMemory(agent_id="agent_01", persona=impatient)
    mem.set_var("auth_token", "super-secret-jwt")
    mem.set_var("movie_id", 101)

    snap = mem.snapshot()
    assert snap["variables"]["auth_token"] == "***"
    assert snap["variables"]["movie_id"] == 101
    assert mem.should_abandon() is False

    for i in range(2):
        ev = HTTPTraceEvent(
            run_id="r1",
            agent_id="agent_01",
            step_index=mem.next_step_index(),
            method=HTTPMethod.PUT,
            url="http://localhost:8000/ratings",
            status_code=500,
            latency_ms=40.0,
        )
        mem.record_outcome(ev)

    assert mem.error_5xx_count == 2
    assert mem.consecutive_errors == 2
    assert mem.should_abandon() is True
    assert "super-secret-jwt" not in mem.format_context_for_llm()


@pytest.mark.asyncio
async def test_http_toolkit_executes_step_chain_and_streams_jsonl(tmp_path: Path) -> None:
    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(
                200,
                json={"access_token": "live_jwt_abc"},
                headers={"Set-Cookie": "sid=cookie_xyz; Path=/"},
            )
        if request.url.path == "/ratings":
            captured_headers.update(dict(request.headers))
            return httpx.Response(200, json={"saved": True, "alpha_u": 0.65})
        return httpx.Response(404, json={"detail": "not found"})

    trace_file = tmp_path / "runs" / "r1" / "traces.jsonl"
    writer = AsyncTraceWriter(trace_file)
    mem = AgentMemory(agent_id="agent_01")

    login_step = JourneyStep(
        step_name="post_auth_login",
        endpoint_id="POST:/auth/login",
        method=HTTPMethod.POST,
        path="/auth/login",
        body={"email": "a@example.com", "password": "pw"},
        extractors=[ValueExtractor(var_name="auth_token", jsonpath="$.access_token")],
        is_auth_step=True,
        is_write=True,
    )
    rate_step = JourneyStep(
        step_name="put_ratings",
        endpoint_id="PUT:/ratings",
        method=HTTPMethod.PUT,
        path="/ratings",
        auth_scheme=AuthSchemeType.BEARER_JWT,
        headers={
            "Authorization": "Bearer {{auth_token}}",
            "Idempotency-Key": "{{idempotency_key}}",
        },
        body={"movie_id": 7, "rating": 4.5},
        is_write=True,
    )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r1",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=writer,
        )
        ev1 = await toolkit.execute_step(login_step, mem, agent_thought="Logging in")
        ev2 = await toolkit.execute_step(rate_step, mem, agent_thought="Submitting rating")

    assert ev1.status_code == 200
    assert mem.get_var("auth_token") == "live_jwt_abc"
    assert mem.cookies.get("sid") == "cookie_xyz"

    assert ev2.status_code == 200
    assert captured_headers.get("authorization") == "Bearer live_jwt_abc"
    assert captured_headers.get("idempotency-key", "").startswith("crucible-r1-agent_01-")
    assert ev2.session_state_snapshot["variables"]["auth_token"] == "***"

    events = read_trace_events(trace_file)
    assert len(events) == 2
    assert [e.step_index for e in events] == [0, 1]


@pytest.mark.asyncio
async def test_http_toolkit_handles_network_errors_and_concurrent_writes(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/down":
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, text=json.dumps({"ok": True}))

    trace_file = tmp_path / "traces.jsonl"
    writer = AsyncTraceWriter(trace_file)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="r2",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=writer,
        )
        err_mem = AgentMemory(agent_id="agent_err")
        err_ev = await toolkit.execute_request(
            method=HTTPMethod.GET,
            path="/down",
            memory=err_mem,
        )
        assert err_ev.status_code is None
        assert err_ev.error is not None and "ConnectError" in err_ev.error
        assert err_mem.network_error_count == 1

        # Fire 10 concurrent traced requests through the same AsyncTraceWriter
        async def _worker(i: int) -> HTTPTraceEvent:
            m = AgentMemory(agent_id=f"worker_{i}")
            return await toolkit.execute_request(method=HTTPMethod.GET, path="/health", memory=m)

        results = await asyncio.gather(*[_worker(i) for i in range(10)])
        assert all(r.status_code == 200 for r in results)

    events = read_trace_events(trace_file)
    assert len(events) == 11