from __future__ import annotations
import gzip

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from crucible.core.graph_schema import HTTPMethod


class HTTPTraceEvent(BaseModel):
    event_id: str = Field(default_factory=lambda: uuid4().hex)
    run_id: str
    agent_id: str
    persona_name: str = "default"
    step_index: int = Field(ge=0)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # Request details
    endpoint_id: str | None = None
    method: HTTPMethod
    url: str
    request_headers: dict[str, str] = Field(default_factory=dict)
    request_query: dict[str, Any] = Field(default_factory=dict)
    request_body: Any = None

    # Response details
    healed_from_status: int | None = None
    status_code: int | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any = None
    latency_ms: float = Field(ge=0.0)
    error: str | None = None

    # Agent context for delta-debugging / reproducer synthesis
    agent_thought: str | None = None
    session_state_snapshot: dict[str, Any] = Field(default_factory=dict)


def append_trace_event(trace_file: Path, event: HTTPTraceEvent) -> None:
    """Append a single trace event as one line in `traces.jsonl`."""
    trace_file.parent.mkdir(parents=True, exist_ok=True)
    with trace_file.open("a", encoding="utf-8") as fh:
        fh.write(event.model_dump_json() + "\n")


def read_trace_events(trace_file: Path) -> list[HTTPTraceEvent]:
    """Read all trace events from a `traces.jsonl` or `traces.jsonl.gz` file."""
    if not trace_file.exists():
        return []
    events: list[HTTPTraceEvent] = []
    opener = gzip.open if trace_file.suffix.lower() == ".gz" else open
    with opener(trace_file, "rt", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if stripped:
                events.append(HTTPTraceEvent.model_validate_json(stripped))
    return events
