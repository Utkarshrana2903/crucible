"""End-to-end ground-truth verification benchmark against examples/order-booking-demo."""
from __future__ import annotations

import asyncio
import importlib.util
import shutil
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import uvicorn

from crucible.core.graph_schema import HTTPMethod
from crucible.core.trace_schema import HTTPTraceEvent, append_trace_event
from crucible.discovery.pipeline import run_discovery_pipeline
from crucible.verifier.pipeline import run_verify_pipeline
from crucible.verifier.reproducer_runner import evaluate_ground_truth, execute_reproducers

DEMO_SRC = Path(__file__).resolve().parent.parent / "examples" / "order-booking-demo"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _load_demo_app():
    spec = importlib.util.spec_from_file_location("crucible_order_booking_demo", DEMO_SRC / "app.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.app


class _LiveDemoServer:
    def __init__(self) -> None:
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        app = _load_demo_app()
        cfg = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(cfg)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.base_url}/health", timeout=0.5)
                if r.status_code == 200:
                    return self.base_url
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("Demo server did not start in time")

    def __exit__(self, *args) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)


async def _record_call(
    client: httpx.AsyncClient,
    trace_file: Path,
    *,
    run_id: str,
    agent_id: str,
    step_index: int,
    method: HTTPMethod,
    base_url: str,
    path: str,
    endpoint_id: str,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
    thought: str | None = None,
) -> httpx.Response:
    hdrs = dict(headers or {})
    t0 = time.perf_counter()
    resp = await client.request(method.value, f"{base_url}{path}", headers=hdrs, json=json_body)
    lat = round((time.perf_counter() - t0) * 1000.0, 2)
    try:
        resp_body = resp.json()
    except ValueError:
        resp_body = resp.text
    append_trace_event(
        trace_file,
        HTTPTraceEvent(
            run_id=run_id,
            agent_id=agent_id,
            step_index=step_index,
            timestamp=datetime.now(UTC),
            endpoint_id=endpoint_id,
            method=method,
            url=f"{base_url}{path}",
            request_headers=hdrs,
            request_body=json_body,
            status_code=resp.status_code,
            response_headers=dict(resp.headers),
            response_body=resp_body,
            latency_ms=lat,
            agent_thought=thought,
        ),
    )
    return resp


def test_seeded_defect_benchmark_detects_reproduces_and_confirms_all_5_bugs(tmp_path: Path) -> None:
    repo_dir = tmp_path / "order-booking-demo"
    shutil.copytree(DEMO_SRC, repo_dir)

    with _LiveDemoServer() as base_url:
        # Ensure all 5 seeded defects are active
        httpx.post(f"{base_url}/admin/reset", json={"seeded_bugs": "all"}, timeout=5.0).raise_for_status()

        # 1. Stage 1 Discovery against live demo OpenAPI + source AST
        disc = asyncio.run(
            run_discovery_pipeline(repo_dir, target_base_url=base_url, use_llm=False, probe_live=True)
        )
        ep_ids = {ep.id for ep in disc.graph.endpoints}
        assert "GET:/api/orders/admin/summary" in ep_ids
        assert "POST:/api/orders" in ep_ids

        # Copy approved ground-truth domain invariants into .crucible/invariants.yaml
        shutil.copy2(repo_dir / "invariants.yaml", repo_dir / ".crucible" / "invariants.yaml")

        # 2. Execute stateful + concurrent workload capturing traces.jsonl
        run_id = "sim_seeded_all"
        trace_file = repo_dir / ".crucible" / "runs" / run_id / "traces.jsonl"

        async def _drive_workload() -> None:
            async with httpx.AsyncClient(timeout=10.0) as client:
                # BUG-001: Unauthenticated probe on protected admin summary
                await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_auth", step_index=1,
                    method=HTTPMethod.GET, base_url=base_url,
                    path="/api/orders/admin/summary", endpoint_id="GET:/api/orders/admin/summary",
                    thought="auth_bypass probe without bearer token",
                )

                # BUG-002: Login as alice & replay same Idempotency-Key twice
                login_alice = await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_idem", step_index=1,
                    method=HTTPMethod.POST, base_url=base_url,
                    path="/api/auth/login", endpoint_id="POST:/api/auth/login",
                    json_body={"email": "alice@demo.local", "password": "password123"},
                )
                tok_alice = login_alice.json()["access_token"]
                idem_hdrs = {"Authorization": f"Bearer {tok_alice}", "Idempotency-Key": "idem-pay-001"}
                for idx in (2, 3):
                    await _record_call(
                        client, trace_file,
                        run_id=run_id, agent_id="agent_idem", step_index=idx,
                        method=HTTPMethod.POST, base_url=base_url,
                        path="/api/payments", endpoint_id="POST:/api/payments",
                        headers=idem_hdrs,
                        json_body={"order_id": "order-alice-1", "amount_cents": 4999},
                        thought="idempotency replay payment",
                    )

                # BUG-003: Invalid state transition (ship an already-cancelled order -> 500)
                await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_state", step_index=1,
                    method=HTTPMethod.POST, base_url=base_url,
                    path="/api/auth/login", endpoint_id="POST:/api/auth/login",
                    json_body={"email": "alice@demo.local", "password": "password123"},
                )
                await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_state", step_index=2,
                    method=HTTPMethod.POST, base_url=base_url,
                    path="/api/orders/order-cancelled-1/ship", endpoint_id="POST:/api/orders/{order_id}/ship",
                    headers={"Authorization": f"Bearer {tok_alice}"},
                )

                # BUG-004: Cross-user IDOR (bob reads alice's order)
                login_bob = await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_idor", step_index=1,
                    method=HTTPMethod.POST, base_url=base_url,
                    path="/api/auth/login", endpoint_id="POST:/api/auth/login",
                    json_body={"email": "bob@demo.local", "password": "password123"},
                )
                tok_bob = login_bob.json()["access_token"]
                await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_idor", step_index=2,
                    method=HTTPMethod.GET, base_url=base_url,
                    path="/api/orders/order-alice-1", endpoint_id="GET:/api/orders/{order_id}",
                    headers={"Authorization": f"Bearer {tok_bob}"},
                )

                # BUG-005: Hot Pool K=1 concurrent oversell race on SKU-LAST-SEAT
                await _record_call(
                    client, trace_file,
                    run_id=run_id, agent_id="agent_race", step_index=1,
                    method=HTTPMethod.POST, base_url=base_url,
                    path="/api/auth/login", endpoint_id="POST:/api/auth/login",
                    json_body={"email": "alice@demo.local", "password": "password123"},
                )
                await asyncio.gather(
                    _record_call(
                        client, trace_file,
                        run_id=run_id, agent_id="agent_race", step_index=2,
                        method=HTTPMethod.POST, base_url=base_url,
                        path="/api/orders", endpoint_id="POST:/api/orders",
                        headers={"Authorization": f"Bearer {tok_alice}"},
                        json_body={"sku": "SKU-LAST-SEAT", "quantity": 1},
                        thought="race burst buy last seat 1",
                    ),
                    _record_call(
                        client, trace_file,
                        run_id=run_id, agent_id="agent_race", step_index=3,
                        method=HTTPMethod.POST, base_url=base_url,
                        path="/api/orders", endpoint_id="POST:/api/orders",
                        headers={"Authorization": f"Bearer {tok_alice}"},
                        json_body={"sku": "SKU-LAST-SEAT", "quantity": 1},
                        thought="race burst buy last seat 2",
                    ),
                )

        asyncio.run(_drive_workload())

        # 3. Stage 4 Verification + Reproducer Export
        v_res = run_verify_pipeline(repo_dir, run_id=run_id)
        assert v_res.report.passed is False
        assert len(list(v_res.reproducers_dir.glob("test_repro_*.py"))) >= 5

        # 4. Isolated Reproducer Execution against BUGGY server (SEEDED_BUGS=all)
        val_buggy = execute_reproducers(
            v_res.reproducers_dir,
            base_url,
            reset_url=f"{base_url}/admin/reset",
            reset_payload={"seeded_bugs": "all"},
            output_path=v_res.run_dir / "reproduction_result.json",
        )
        score = evaluate_ground_truth(v_res.report, val_buggy, repo_dir / "ground_truth.json")
        assert score["precision"] == 1.0, f"Unexpected false positives: {score}"
        assert score["recall"] == 1.0, f"Missed seeded defects: {score}"
        assert score["f1"] == 1.0
        assert val_buggy.confirmed >= 4, f"Expected >=4 confirmed reproducers: {val_buggy.model_dump()}"
        assert any(o.finding_id == "inv_inv_non_negative_stock_agent_race" for o in val_buggy.outcomes)

        # 5. Re-run exact same exported reproducers against FIXED server (SEEDED_BUGS=none)
        val_fixed = execute_reproducers(
            v_res.reproducers_dir,
            base_url,
            reset_url=f"{base_url}/admin/reset",
            reset_payload={"seeded_bugs": "none"},
        )
        assert val_fixed.confirmed == 0, f"Fixed server should confirm 0 bugs: {val_fixed.model_dump()}"
        assert val_fixed.not_reproduced == val_fixed.reproducers_executed
