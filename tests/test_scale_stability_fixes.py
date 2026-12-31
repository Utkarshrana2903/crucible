from __future__ import annotations

import json
from pathlib import Path

import pytest

from crucible.core.graph_schema import HTTPMethod
from crucible.core.trace_schema import HTTPTraceEvent, read_trace_events
from crucible.engine.http_tools import AsyncTraceWriter
from crucible.engine.memory import AgentMemory


def test_memory_snapshot_compacts_large_catalog_and_preserves_redaction() -> None:
    mem = AgentMemory(agent_id="actor_001")
    mem.set_var("auth_token", "super-secret-jwt")
    mem.set_var("owner_id", 42)
    mem.set_var(
        "last_catalog",
        [{"id": i, "firstName": f"Owner{i}", "address": "110 W. Liberty St."} for i in range(400)],
    )
    mem.set_var("visited_item_ids", [1, 2, 3])
    mem.set_var("long_blob", "x" * 1000)

    snap = mem.snapshot()
    assert snap["variables"]["auth_token"] == "***"
    assert snap["variables"]["owner_id"] == 42
    assert snap["variables"]["visited_item_ids"] == [1, 2, 3]
    assert snap["variables"]["last_catalog"] == {"_truncated": True, "type": "list", "len": 400}
    assert "<1000 chars>" in snap["variables"]["long_blob"]
    assert len(json.dumps(snap)) < 1024
    # In-memory variables remain intact for workflow execution
    assert len(mem.get_var("last_catalog")) == 400


@pytest.mark.asyncio
async def test_async_trace_writer_writes_redacted_jsonl_off_loop(tmp_path: Path) -> None:
    trace_file = tmp_path / "run" / "traces.jsonl"
    writer = AsyncTraceWriter(trace_file, redact_credentials=True)
    ev = HTTPTraceEvent(
        run_id="sim_test",
        agent_id="actor_001",
        step_index=1,
        method=HTTPMethod.POST,
        url="http://127.0.0.1:8000/api/owners",
        request_headers={"Authorization": "Bearer secret-token"},
        request_body={"password": "hunter2", "firstName": "Ada"},
        status_code=201,
        response_body={"id": 101},
        latency_ms=12.5,
    )
    await writer.write(ev)

    events = read_trace_events(trace_file)
    assert len(events) == 1
    assert events[0].request_headers["Authorization"] == "Bearer [REDACTED]"
    assert events[0].request_body["password"] == "[REDACTED]"
    assert events[0].response_body == {"id": 101}
