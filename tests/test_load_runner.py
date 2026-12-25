import asyncio
import json
from pathlib import Path

import httpx
import pytest

from crucible.compiler.schemas import JourneyStep, UserJourney, ValueExtractor
from crucible.core.graph_schema import AuthSchemeType, HTTPMethod
from crucible.engine.load_runner import (
    parse_duration_seconds,
    run_background_load,
    run_python_load_fallback,
)


def _sample_journeys() -> list[UserJourney]:
    return [
        UserJourney(
            id="journey_auth_flow",
            name="Auth & Rate",
            weight=100,
            requires_auth=True,
            steps=[
                JourneyStep(
                    step_name="login",
                    endpoint_id="POST:/auth/login",
                    method=HTTPMethod.POST,
                    path="/auth/login",
                    body={"email": "u@example.com", "password": "pw"},
                    extractors=[ValueExtractor(var_name="auth_token", jsonpath="$.access_token")],
                    is_auth_step=True,
                    is_write=True,
                    think_time_ms=0,
                ),
                JourneyStep(
                    step_name="rate",
                    endpoint_id="PUT:/ratings",
                    method=HTTPMethod.PUT,
                    path="/ratings",
                    auth_scheme=AuthSchemeType.BEARER_JWT,
                    headers={
                        "Authorization": "Bearer {{auth_token}}",
                        "Idempotency-Key": "{{idempotency_key}}",
                    },
                    body={"movie_id": 7, "rating": 4.0},
                    is_write=True,
                    think_time_ms=0,
                ),
                JourneyStep(
                    step_name="flaky_endpoint",
                    endpoint_id="GET:/flaky",
                    method=HTTPMethod.GET,
                    path="/flaky",
                    think_time_ms=0,
                ),
            ],
        )
    ]


def test_parse_duration_seconds() -> None:
    assert parse_duration_seconds("30s") == 30.0
    assert parse_duration_seconds("1m30s") == 90.0
    assert parse_duration_seconds("500ms") == 0.5
    assert parse_duration_seconds("1h") == 3600.0
    assert parse_duration_seconds("12.5") == 12.5

    with pytest.raises(ValueError):
        parse_duration_seconds("")
    with pytest.raises(ValueError):
        parse_duration_seconds("abc")
    with pytest.raises(ValueError):
        parse_duration_seconds("0s")


@pytest.mark.asyncio
async def test_python_load_fallback_writes_k6_compatible_summary(tmp_path: Path) -> None:
    seen_auth_headers: list[str | None] = []
    seen_idem_keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "bg_tok_123"})
        if request.url.path == "/ratings":
            seen_auth_headers.append(request.headers.get("authorization"))
            seen_idem_keys.append(request.headers.get("idempotency-key"))
            return httpx.Response(200, json={"saved": True})
        if request.url.path == "/flaky":
            return httpx.Response(500, json={"detail": "internal error"})
        return httpx.Response(404)

    summary_file = tmp_path / "k6_summary.json"
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await run_python_load_fallback(
            journeys=_sample_journeys(),
            target_base_url="http://localhost:8000",
            summary_path=summary_file,
            vus=3,
            duration="5s",
            http_client=client,
            think_time_scale=0.0,
            max_iterations_per_vu=2,
        )

    # 3 VUs * 2 iterations * 3 steps = 18 requests (6 of which are 500s on /flaky)
    assert result.engine == "python_fallback"
    assert result.total_requests == 18
    assert result.rate_5xx == pytest.approx(6 / 18, rel=1e-2)
    assert result.thresholds_breached is True
    assert all(h == "Bearer bg_tok_123" for h in seen_auth_headers)
    assert len(set(seen_idem_keys)) == 6

    assert summary_file.is_file()
    saved = json.loads(summary_file.read_text(encoding="utf-8"))
    assert saved["metrics"]["http_reqs"]["values"]["count"] == 18
    assert "p(95)" in saved["metrics"]["http_req_duration"]["values"]
    assert saved["metrics"]["crucible_5xx_rate"]["values"]["rate"] > 0


@pytest.mark.asyncio
async def test_run_background_load_uses_k6_and_handles_exit_99(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "load_test.js"
    script.write_text("// stub k6 script", encoding="utf-8")
    summary_file = tmp_path / "k6_summary.json"

    fake_k6_payload = {
        "metrics": {
            "http_reqs": {"values": {"count": 120, "rate": 24.0}},
            "http_req_duration": {
                "values": {
                    "avg": 32.5,
                    "min": 5.0,
                    "med": 28.0,
                    "max": 180.0,
                    "p(90)": 65.0,
                    "p(95)": 95.5,
                    "p(99)": 150.0,
                }
            },
            "http_req_failed": {"values": {"rate": 0.02}},
            "crucible_5xx_rate": {"values": {"rate": 0.01}},
        }
    }

    class FakeProc:
        returncode = 99

        async def communicate(self):
            summary_file.write_text(json.dumps(fake_k6_payload), encoding="utf-8")
            return b"", b""

    captured_cmd: list[str] = []

    async def fake_create_subprocess_exec(*cmd, **kwargs):
        captured_cmd.extend(str(c) for c in cmd)
        assert kwargs["env"]["TARGET_URL"] == "http://localhost:8000"
        assert kwargs["env"]["CRUCIBLE_SUMMARY_PATH"] == str(summary_file.resolve())
        return FakeProc()

    monkeypatch.setattr("crucible.engine.load_runner.shutil.which", lambda name: "/usr/bin/k6")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    result = await run_background_load(
        load_script_path=script,
        journeys=_sample_journeys(),
        target_base_url="http://localhost:8000",
        summary_path=summary_file,
        vus=15,
        duration="10s",
    )

    assert captured_cmd[:6] == ["/usr/bin/k6", "run", "--vus", "15", "--duration", "10s"]
    assert result.engine == "k6"
    assert result.exit_code == 99
    assert result.thresholds_breached is True
    assert result.total_requests == 120
    assert result.p95_ms == 95.5
    assert result.rate_5xx == 0.01


@pytest.mark.asyncio
async def test_run_background_load_falls_back_when_k6_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("crucible.engine.load_runner.shutil.which", lambda name: None)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(200, json={"ok": True})

    summary_file = tmp_path / "k6_summary.json"
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        result = await run_background_load(
            load_script_path=tmp_path / "missing.js",
            journeys=_sample_journeys(),
            target_base_url="http://localhost:8000",
            summary_path=summary_file,
            vus=2,
            duration="5s",
            http_client=client,
            think_time_scale=0.0,
            max_iterations_per_vu=1,
        )

    assert result.engine == "python_fallback"
    assert result.total_requests == 6
    assert result.rate_5xx == 0.0
    assert result.thresholds_breached is False