from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic import BaseModel, Field

from crucible.core.graph_schema import CanonicalAPIGraph, EdgeType, HTTPMethod
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.verifier.schemas import FindingCategory, VerificationFinding
from crucible.verifier.universal_checks import IDEMPOTENCY_HEADERS, RESOURCE_ID_KEYS

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "templates"

AUTH_LOGIN_HINTS: tuple[str, ...] = (
    "/auth/login",
    "/login",
    "/signin",
    "/sign-in",
    "/token",
    "/sessions",
)

HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "transfer-encoding",
        "accept-encoding",
        "user-agent",
    }
)


class ReproducerStep(BaseModel):
    """A single minimized HTTP request rendered into curl and pytest reproducers."""

    step_index: int
    method: str
    path_and_query: str
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any = None
    is_auth_setup: bool = False
    uses_auth_token: bool = False
    original_status_code: int | None = None
    note: str = ""


class ReproducerCase(BaseModel):
    """Delta-stripped minimal reproduction case for a Stage 4 VerificationFinding."""

    finding_id: str
    slug: str
    title: str
    category: str
    severity: str
    endpoint_id: str | None = None
    attack_type: str | None = None
    target_base_url: str
    is_concurrent: bool = False
    has_auth_setup: bool = False
    setup_steps: list[ReproducerStep] = Field(default_factory=list)
    trigger_steps: list[ReproducerStep] = Field(default_factory=list)
    dropped_step_count: int = 0
    invariant_expression: str | None = None
    expected_assertion_note: str = "All requests must complete without unhandled 5xx crashes."


def _slugify(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", raw.lower()).strip("_")
    return cleaned[:64] or "finding"


def _is_login_event(ev: HTTPTraceEvent) -> bool:
    if ev.method != HTTPMethod.POST:
        return False
    if ev.status_code is None or not (200 <= ev.status_code < 300):
        return False
    path_low = urlsplit(ev.url).path.lower()
    return any(hint in path_low for hint in AUTH_LOGIN_HINTS)


def _extract_base_and_path(ev: HTTPTraceEvent, fallback_base_url: str | None = None) -> tuple[str, str]:
    parsed = urlsplit(ev.url)
    base = (
        f"{parsed.scheme}://{parsed.netloc}"
        if parsed.scheme and parsed.netloc
        else (fallback_base_url or "http://localhost:8000").rstrip("/")
    )
    path = parsed.path or "/"
    query = parsed.query
    if not query and ev.request_query:
        query = urlencode(ev.request_query, doseq=True)
    path_and_query = f"{path}?{query}" if query else path
    return base.rstrip("/"), path_and_query


def _sanitize_headers(
    raw_headers: dict[str, str],
    *,
    has_auth_setup: bool,
    is_auth_bypass: bool,
) -> tuple[dict[str, str], bool]:
    cleaned: dict[str, str] = {}
    uses_auth = False

    for k, v in raw_headers.items():
        k_low = k.lower()
        if k_low in HOP_BY_HOP_HEADERS:
            continue
        if has_auth_setup and not is_auth_bypass and k_low == "authorization":
            if v.lower().startswith("bearer "):
                cleaned[k] = "Bearer {{auth_token}}"
                uses_auth = True
                continue
        cleaned[k] = v

    return cleaned, uses_auth


def _extract_candidate_values(body: Any) -> set[str]:
    """Pull primitive resource IDs from a setup response to test whether trigger steps depend on it."""
    values: set[str] = set()
    if isinstance(body, dict):
        for key in RESOURCE_ID_KEYS:
            val = body.get(key)
            if val is not None and not isinstance(val, (dict, list, bool)):
                s = str(val).strip()
                if s and len(s) >= 2:
                    values.add(s)
        nested = body.get("data")
        if isinstance(nested, dict):
            values.update(_extract_candidate_values(nested))
    return values


def _event_to_step(
    ev: HTTPTraceEvent,
    *,
    fallback_base_url: str | None,
    has_auth_setup: bool,
    is_auth_bypass: bool,
    is_auth_setup: bool = False,
) -> ReproducerStep:
    _base, path_and_query = _extract_base_and_path(ev, fallback_base_url=fallback_base_url)
    headers, uses_auth = _sanitize_headers(
        ev.request_headers,
        has_auth_setup=has_auth_setup and not is_auth_setup,
        is_auth_bypass=is_auth_bypass,
    )
    return ReproducerStep(
        step_index=ev.step_index,
        method=ev.method.value,
        path_and_query=path_and_query,
        headers=headers,
        body=ev.request_body,
        is_auth_setup=is_auth_setup,
        uses_auth_token=uses_auth,
        original_status_code=ev.status_code,
        note=ev.agent_thought or "",
    )


def _find_upstream_producer_ids(
    target_endpoint_id: str | None,
    graph: CanonicalAPIGraph | None,
) -> set[str]:
    if not target_endpoint_id or graph is None:
        return set()
    producers: set[str] = set()
    for edge in graph.edges:
        if edge.target_endpoint_id == target_endpoint_id and edge.edge_type in {
            EdgeType.PRODUCES_VALUE,
            EdgeType.STATE_PRECONDITION,
        }:
            producers.add(edge.source_endpoint_id)
    return producers


def _select_concurrent_burst(
    agent_events: list[HTTPTraceEvent],
    finding: VerificationFinding,
) -> list[HTTPTraceEvent]:
    """Preserve the entire concurrent race/idempotency burst (both winning 2xx and failing 5xx)."""
    failing_set = set(finding.step_indices)
    failing_events = [e for e in agent_events if e.step_index in failing_set]
    if not failing_events:
        return []

    target_ep = finding.endpoint_id or failing_events[0].endpoint_id

    # If triggered by an idempotency key, capture every call sharing that exact key
    idem_keys: set[str] = set()
    for ev in failing_events:
        for k, v in ev.request_headers.items():
            if k.lower() in IDEMPOTENCY_HEADERS and v.strip():
                idem_keys.add(v.strip())

    if idem_keys:
        matched = [
            e
            for e in agent_events
            if e.endpoint_id == target_ep
            and any(
                k.lower() in IDEMPOTENCY_HEADERS and v.strip() in idem_keys
                for k, v in e.request_headers.items()
            )
        ]
        if len(matched) >= 2:
            return matched

    # Capture contiguous/same-burst calls on the target endpoint tagged as race/replay
    burst_markers = ("race burst", "idempotency replay")
    tagged = [
        e
        for e in agent_events
        if e.endpoint_id == target_ep
        and e.agent_thought
        and any(marker in e.agent_thought.lower() for marker in burst_markers)
    ]
    if len(tagged) >= 2:
        return tagged

    # Fallback: all events by this agent on the failing endpoint in the same burst window
    same_ep = [e for e in agent_events if e.endpoint_id == target_ep]
    return same_ep if len(same_ep) >= len(failing_events) else failing_events


def _assertion_note_for_finding(finding: VerificationFinding) -> str:
    if finding.category == FindingCategory.AUTH_BYPASS_LEAK:
        return "Protected endpoint must reject unauthenticated/forged requests with HTTP 401 or 403."
    if finding.category == FindingCategory.BROKEN_IDEMPOTENCY:
        return "Replayed idempotency key must not crash with 5xx or create duplicate resources."
    if finding.category == FindingCategory.DOMAIN_INVARIANT:
        expr = finding.evidence.get("expression", "")
        return f"Domain invariant must hold: {expr}" if expr else "Approved domain invariant must hold."
    if finding.category == FindingCategory.SCHEMA_DRIFT:
        return "Response payload must conform to discovered OpenAPI schema."
    return "Target endpoint must handle sequential and concurrent traffic without unhandled 5xx crashes."


def minimize_finding_trace(
    finding: VerificationFinding,
    events: list[HTTPTraceEvent],
    *,
    graph: CanonicalAPIGraph | None = None,
    target_base_url: str | None = None,
) -> ReproducerCase | None:
    """Delta-strip an agent's trace down to the minimal setup + trigger sequence for a finding."""
    if not finding.agent_id or not finding.step_indices:
        return None

    agent_events = sorted(
        [ev for ev in events if ev.agent_id == finding.agent_id],
        key=lambda ev: ev.step_index,
    )
    if not agent_events:
        return None

    failing_set = set(finding.step_indices)
    failing_events = [ev for ev in agent_events if ev.step_index in failing_set]
    if not failing_events:
        return None

    is_auth_bypass = finding.category == FindingCategory.AUTH_BYPASS_LEAK
    is_concurrent = (
        finding.attack_type in {"race_condition", "idempotency_replay"}
        or finding.category == FindingCategory.BROKEN_IDEMPOTENCY
    )

    if is_concurrent:
        trigger_events = _select_concurrent_burst(agent_events, finding)
        # Only treat as concurrent if we actually have >= 2 requests in the burst
        is_concurrent = len(trigger_events) >= 2
    else:
        trigger_events = failing_events

    first_trigger_step = min(ev.step_index for ev in trigger_events)
    prefix_events = [ev for ev in agent_events if ev.step_index < first_trigger_step]

    # Delta-strip prefix events: keep only login setup (unless auth_bypass) + state producers
    kept_setup_events: list[HTTPTraceEvent] = []
    login_event: HTTPTraceEvent | None = None

    if not is_auth_bypass:
        login_candidates = [ev for ev in prefix_events if _is_login_event(ev)]
        if login_candidates:
            login_event = login_candidates[-1]
            kept_setup_events.append(login_event)

    upstream_ids = _find_upstream_producer_ids(finding.endpoint_id, graph)
    trigger_blob = json.dumps(
        [
            {
                "url": ev.url,
                "query": ev.request_query,
                "body": ev.request_body,
            }
            for ev in trigger_events
        ]
    )

    for ev in prefix_events:
        if ev is login_event:
            continue
        if ev.status_code is None or not (200 <= ev.status_code < 300):
            continue
        is_graph_producer = ev.endpoint_id in upstream_ids
        produced_vals = _extract_candidate_values(ev.response_body)
        feeds_trigger = any(val in trigger_blob for val in produced_vals)
        if is_graph_producer or feeds_trigger:
            kept_setup_events.append(ev)

    kept_setup_events.sort(key=lambda ev: ev.step_index)
    has_auth_setup = login_event is not None

    base_url, _ = _extract_base_and_path(
        trigger_events[0],
        fallback_base_url=target_base_url or (graph.metadata.target_base_url if graph else None),
    )

    setup_steps = [
        _event_to_step(
            ev,
            fallback_base_url=base_url,
            has_auth_setup=has_auth_setup,
            is_auth_bypass=is_auth_bypass,
            is_auth_setup=(ev is login_event),
        )
        for ev in kept_setup_events
    ]
    trigger_steps = [
        _event_to_step(
            ev,
            fallback_base_url=base_url,
            has_auth_setup=has_auth_setup,
            is_auth_bypass=is_auth_bypass,
            is_auth_setup=False,
        )
        for ev in trigger_events
    ]

    kept_total = len(setup_steps) + len(trigger_steps)
    considered_total = len(prefix_events) + len(trigger_events)
    dropped_count = max(0, considered_total - kept_total)

    slug_parts = [finding.id]
    if finding.endpoint_id:
        slug_parts.append(finding.endpoint_id)
    slug = _slugify("_".join(slug_parts))

    return ReproducerCase(
        finding_id=finding.id,
        slug=slug,
        title=finding.title,
        category=finding.category.value,
        severity=finding.severity.value,
        endpoint_id=finding.endpoint_id,
        attack_type=finding.attack_type,
        target_base_url=base_url,
        is_concurrent=is_concurrent,
        has_auth_setup=has_auth_setup,
        setup_steps=setup_steps,
        trigger_steps=trigger_steps,
        dropped_step_count=dropped_count,
        invariant_expression=(
            str(finding.evidence.get("expression"))
            if finding.evidence.get("expression")
            else None
        ),
        expected_assertion_note=_assertion_note_for_finding(finding),
    )


def _get_jinja_env(templates_dir: Path | None = None) -> Environment:
    t_dir = templates_dir or DEFAULT_TEMPLATES_DIR
    if not t_dir.is_dir():
        raise FileNotFoundError(f"Crucible templates directory not found: {t_dir}")
    return Environment(
        loader=FileSystemLoader(str(t_dir)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )


def _format_curl_step(step: ReproducerStep) -> dict[str, Any]:
    curl_headers: list[str] = []
    for key, val in step.headers.items():
        if "{{auth_token}}" in val:
            shell_val = val.replace("{{auth_token}}", "${ACCESS_TOKEN}")
            curl_headers.append(f'"{key}: {shell_val}"')
        else:
            curl_headers.append(shlex.quote(f"{key}: {val}"))

    curl_body: str | None = None
    if isinstance(step.body, (dict, list)):
        curl_body = shlex.quote(json.dumps(step.body))
    elif isinstance(step.body, str) and step.body:
        curl_body = shlex.quote(step.body)

    return {
        **step.model_dump(),
        "curl_headers": curl_headers,
        "curl_body": curl_body,
    }


def _format_pytest_step(step: ReproducerStep) -> dict[str, Any]:
    return {
        **step.model_dump(),
        "headers_literal": repr(step.headers),
        "body_literal": repr(step.body),
    }


def render_curl_reproducer(
    case: ReproducerCase,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render a standalone executable bash/curl script for a minimized ReproducerCase."""
    env = _get_jinja_env(templates_dir)
    template = env.get_template("reproducer_curl.sh.j2")
    view = {
        **case.model_dump(),
        "setup_steps": [_format_curl_step(s) for s in case.setup_steps],
        "trigger_steps": [_format_curl_step(s) for s in case.trigger_steps],
    }
    return template.render(case=view)


def render_pytest_reproducer(
    case: ReproducerCase,
    *,
    templates_dir: Path | None = None,
) -> str:
    """Render a standalone pytest regression test for a minimized ReproducerCase."""
    env = _get_jinja_env(templates_dir)
    template = env.get_template("reproducer_pytest.py.j2")
    view = {
        **case.model_dump(),
        "setup_steps": [_format_pytest_step(s) for s in case.setup_steps],
        "trigger_steps": [_format_pytest_step(s) for s in case.trigger_steps],
    }
    return template.render(case=view)


def export_reproducers(
    findings: list[VerificationFinding],
    events: list[HTTPTraceEvent],
    output_dir: Path,
    *,
    graph: CanonicalAPIGraph | None = None,
    target_base_url: str | None = None,
    templates_dir: Path | None = None,
) -> list[Path]:
    """Minimize all trace-backed findings and export both `.sh` and `pytest` `.py` reproducers."""
    written_paths: list[Path] = []
    seen_slugs: set[str] = set()

    for finding in findings:
        case = minimize_finding_trace(
            finding,
            events,
            graph=graph,
            target_base_url=target_base_url,
        )
        if case is None:
            continue

        slug = case.slug
        suffix = 2
        while slug in seen_slugs:
            slug = f"{case.slug}_{suffix}"
            suffix += 1
        seen_slugs.add(slug)
        if slug != case.slug:
            case = case.model_copy(update={"slug": slug})

        output_dir.mkdir(parents=True, exist_ok=True)
        curl_path = output_dir / f"repro_{slug}.sh"
        pytest_path = output_dir / f"test_repro_{slug}.py"

        curl_path.write_text(
            render_curl_reproducer(case, templates_dir=templates_dir),
            encoding="utf-8",
        )
        pytest_path.write_text(
            render_pytest_reproducer(case, templates_dir=templates_dir),
            encoding="utf-8",
        )
        written_paths.extend([curl_path, pytest_path])

    return written_paths