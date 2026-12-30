from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx

from crucible.compiler.schemas import JourneyStep, ValueExtractor
from crucible.core.graph_schema import AuthSchemeType, HTTPMethod
from crucible.core.trace_schema import HTTPTraceEvent, append_trace_event
from crucible.engine.memory import AgentMemory

PLACEHOLDER_RE = re.compile(r"\{\{([^}]+)\}\}")
EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{([^}]+)\}\}$")
PATH_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

COMMON_TOKEN_KEYS: tuple[str, ...] = (
    "access_token",
    "token",
    "jwt",
    "id_token",
    "session_id",
)


def extract_jsonpath(data: Any, expr: str) -> Any:
    """Evaluate lightweight JSONPath expressions (e.g., `$.access_token`, `$.items[0].id`)."""
    if data is None or not isinstance(expr, str) or not expr.startswith("$"):
        return None

    normalized = expr[1:]
    normalized = re.sub(r"\[['\"]([^'\"]+)['\"]\]", r".\1", normalized)
    normalized = re.sub(r"\[(\d+)\]", r".\1", normalized)
    tokens = [tok for tok in normalized.split(".") if tok]

    current: Any = data
    for token in tokens:
        if current is None:
            return None
        if isinstance(current, list):
            try:
                idx = int(token)
            except ValueError:
                return None
            if idx < 0 or idx >= len(current):
                return None
            current = current[idx]
        elif isinstance(current, dict) and token in current:
            current = current[token]
        else:
            return None
    return current


def interpolate_value(
    value: Any,
    variables: dict[str, Any],
    *,
    idempotency_key: str,
    preserve_types: bool = False,
) -> Any:
    """Recursively substitute `{{var}}` and `{{idempotency_key}}` placeholders."""
    if isinstance(value, str):
        if preserve_types:
            exact = EXACT_PLACEHOLDER_RE.match(value)
            if exact:
                key = exact.group(1).strip()
                if key == "idempotency_key":
                    return idempotency_key
                if key in variables and variables[key] is not None:
                    return variables[key]

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1).strip()
            if key == "idempotency_key":
                return idempotency_key
            if key in variables and variables[key] is not None:
                return str(variables[key])
            return ""

        return PLACEHOLDER_RE.sub(_replace, value)

    if isinstance(value, list):
        return [
            interpolate_value(
                item,
                variables,
                idempotency_key=idempotency_key,
                preserve_types=preserve_types,
            )
            for item in value
        ]

    if isinstance(value, dict):
        return {
            str(k): interpolate_value(
                v,
                variables,
                idempotency_key=idempotency_key,
                preserve_types=preserve_types,
            )
            for k, v in value.items()
        }

    return value


def build_request_url(
    base_url: str,
    path_template: str,
    path_params: dict[str, Any] | None,
    variables: dict[str, Any],
    *,
    idempotency_key: str,
) -> str:
    """Resolve `{param}` path segments and join cleanly with `base_url`."""
    resolved_params = interpolate_value(
        path_params or {},
        variables,
        idempotency_key=idempotency_key,
        preserve_types=False,
    )

    def _sub_path(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in resolved_params and resolved_params[name] is not None:
            raw = resolved_params[name]
        elif name in variables and variables[name] is not None:
            raw = variables[name]
        else:
            raw = "1"
        return quote(str(raw), safe="")

    resolved_path = PATH_PARAM_RE.sub(_sub_path, path_template)
    base = base_url.rstrip("/")
    suffix = resolved_path if resolved_path.startswith("/") else f"/{resolved_path}"
    return f"{base}{suffix}"


SENSITIVE_HEADER_KEYS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api-key"}
)

SENSITIVE_BODY_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "passphrase",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "jwt",
        "api_key",
        "apikey",
        "credential",
        "credentials",
    }
)


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted: dict[str, str] = {}
    for k, v in headers.items():
        low = k.lower()
        if low in SENSITIVE_HEADER_KEYS:
            if low == "authorization" and v.lower().startswith("bearer "):
                redacted[k] = "Bearer [REDACTED]"
            elif low == "authorization" and v.lower().startswith("basic "):
                redacted[k] = "Basic [REDACTED]"
            else:
                redacted[k] = "[REDACTED]"
        else:
            redacted[k] = v
    return redacted


def _redact_payload(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            k_low = str(k).lower()
            if k_low in SENSITIVE_BODY_KEYS or any(
                frag in k_low for frag in ("password", "secret", "token", "api_key")
            ):
                out[k] = "[REDACTED]" if v is not None else None
            else:
                out[k] = _redact_payload(v, depth=depth + 1)
        return out
    if isinstance(value, list):
        return [_redact_payload(item, depth=depth + 1) for item in value]
    return value


def redact_trace_event(event: HTTPTraceEvent) -> HTTPTraceEvent:
    """Return a copy of HTTPTraceEvent with credentials, auth headers, and tokens redacted."""
    return event.model_copy(
        update={
            "request_headers": _redact_headers(event.request_headers),
            "response_headers": _redact_headers(event.response_headers),
            "request_body": _redact_payload(event.request_body),
            "response_body": _redact_payload(event.response_body),
        }
    )


class AsyncTraceWriter:
    """Coroutine-safe JSONL trace writer shared across concurrent agents."""

    def __init__(self, trace_file: Path, *, redact_credentials: bool = False) -> None:
        self.trace_file = trace_file
        self.redact_credentials = redact_credentials
        self._lock = asyncio.Lock()
        self.trace_file.parent.mkdir(parents=True, exist_ok=True)

    async def write(self, event: HTTPTraceEvent) -> None:
        out_event = redact_trace_event(event) if self.redact_credentials else event
        async with self._lock:
            append_trace_event(self.trace_file, out_event)



class CrucibleHTTPToolkit:
    """Generic traced async HTTP executor shared by deterministic and LLM chaos agents."""

    def __init__(
        self,
        *,
        run_id: str,
        base_url: str,
        client: httpx.AsyncClient,
        trace_writer: AsyncTraceWriter | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.run_id = run_id
        self.base_url = base_url.rstrip("/")
        self.client = client
        self.trace_writer = trace_writer
        self.timeout_seconds = timeout_seconds

    def make_idempotency_key(self, agent_id: str, step_index: int) -> str:
        return f"crucible-{self.run_id}-{agent_id}-{step_index}-{uuid4().hex[:8]}"

    async def execute_request(
        self,
        *,
        method: HTTPMethod,
        path: str,
        memory: AgentMemory,
        endpoint_id: str | None = None,
        auth_scheme: AuthSchemeType = AuthSchemeType.NONE,
        headers: dict[str, str] | None = None,
        path_params: dict[str, Any] | None = None,
        query_params: dict[str, Any] | None = None,
        body: Any = None,
        extractors: list[ValueExtractor] | None = None,
        is_auth_step: bool = False,
        skip_auto_auth: bool = False,
        idempotency_key_override: str | None = None,
        agent_thought: str | None = None,
    ) -> HTTPTraceEvent:
        """Send an HTTP request, extract response state into AgentMemory, and stream trace JSONL."""
        step_index = memory.next_step_index()
        idem_key = idempotency_key_override or self.make_idempotency_key(
            memory.agent_id, step_index
        )

        url = build_request_url(
            self.base_url,
            path,
            path_params,
            memory.variables,
            idempotency_key=idem_key,
        )

        resolved_headers: dict[str, str] = {
            str(k): str(v)
            for k, v in interpolate_value(
                headers or {},
                memory.variables,
                idempotency_key=idem_key,
                preserve_types=False,
            ).items()
        }

        raw_query = interpolate_value(
            query_params or {},
            memory.variables,
            idempotency_key=idem_key,
            preserve_types=True,
        )
        resolved_query = {
            k: v for k, v in raw_query.items() if v is not None and v != ""
        }

        resolved_body = (
            interpolate_value(
                body,
                memory.variables,
                idempotency_key=idem_key,
                preserve_types=True,
            )
            if body is not None
            else None
        )

        lower_headers = {k.lower() for k in resolved_headers}

        # Send per-agent cookies via explicit Cookie header to avoid shared client jar leakage
        if not skip_auto_auth and memory.cookies and "cookie" not in lower_headers:
            resolved_headers["Cookie"] = "; ".join(
                f"{k}={v}" for k, v in memory.cookies.items()
            )
            lower_headers.add("cookie")

        # Auto-inject stored auth token if the endpoint requires auth and headers didn't specify one
        if not skip_auto_auth and auth_scheme != AuthSchemeType.NONE and memory.has_var("auth_token"):
            token_val = str(memory.get_var("auth_token"))
            if auth_scheme == AuthSchemeType.BEARER_JWT and "authorization" not in lower_headers:
                resolved_headers["Authorization"] = f"Bearer {token_val}"
            elif auth_scheme == AuthSchemeType.BASIC and "authorization" not in lower_headers:
                resolved_headers["Authorization"] = f"Basic {token_val}"
            elif auth_scheme == AuthSchemeType.API_KEY_HEADER and "x-api-key" not in lower_headers:
                resolved_headers["X-API-Key"] = token_val

        request_kwargs: dict[str, Any] = {
            "method": method.value,
            "url": url,
            "headers": resolved_headers,
            "params": resolved_query or None,
            "timeout": self.timeout_seconds,
            "follow_redirects": True,
        }
        content_type_val = next(
            (str(v).lower() for k, v in resolved_headers.items() if k.lower() == "content-type"),
            "",
        )
        if isinstance(resolved_body, dict) and "application/x-www-form-urlencoded" in content_type_val:
            request_kwargs["data"] = resolved_body
        elif isinstance(resolved_body, (dict, list)):
            request_kwargs["json"] = resolved_body
        elif isinstance(resolved_body, (str, bytes)):
            request_kwargs["content"] = resolved_body

        status_code: int | None = None
        response_headers: dict[str, str] = {}
        response_body: Any = None
        error_msg: str | None = None

        start = time.perf_counter()
        try:
            resp = await self.client.request(**request_kwargs)
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            status_code = resp.status_code
            response_headers = dict(resp.headers)

            if not skip_auto_auth:
                for ck_name, ck_val in resp.cookies.items():
                    memory.cookies[str(ck_name)] = str(ck_val)

            if resp.content:
                try:
                    response_body = resp.json()
                except ValueError:
                    response_body = resp.text[:4000]

            self._apply_extractors(
                response_body=response_body,
                status_code=status_code,
                extractors=extractors or [],
                memory=memory,
                is_auth_step=is_auth_step,
            )
        except httpx.HTTPError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            error_msg = f"{type(exc).__name__}: {exc}"

        event = HTTPTraceEvent(
            run_id=self.run_id,
            agent_id=memory.agent_id,
            persona_name=memory.persona_name,
            step_index=step_index,
            endpoint_id=endpoint_id or f"{method.value}:{path}",
            method=method,
            url=url,
            request_headers=resolved_headers,
            request_query=resolved_query,
            request_body=resolved_body,
            status_code=status_code,
            response_headers=response_headers,
            response_body=response_body,
            latency_ms=latency_ms,
            error=error_msg,
            agent_thought=agent_thought,
        )

        memory.record_outcome(event)
        event.session_state_snapshot = memory.snapshot()

        if self.trace_writer is not None:
            await self.trace_writer.write(event)

        return event

    async def execute_step(
        self,
        step: JourneyStep,
        memory: AgentMemory,
        *,
        body_override: Any = None,
        use_body_override: bool = False,
        header_override: dict[str, str] | None = None,
        param_overrides: dict[str, Any] | None = None,
        skip_auto_auth: bool = False,
        idempotency_key_override: str | None = None,
        agent_thought: str | None = None,
    ) -> HTTPTraceEvent:
        """Execute a compiled Stage 2 JourneyStep with optional chaos overrides."""
        path_params = dict(step.path_params)
        query_params = dict(step.query_params)
        path_keys = set(PATH_PARAM_RE.findall(step.path))

        if param_overrides:
            for k, v in param_overrides.items():
                if k in path_params or k in path_keys:
                    path_params[k] = v
                else:
                    query_params[k] = v

        headers = dict(header_override) if header_override is not None else dict(step.headers)
        body = body_override if use_body_override else step.body

        return await self.execute_request(
            method=step.method,
            path=step.path,
            endpoint_id=step.endpoint_id,
            memory=memory,
            auth_scheme=step.auth_scheme,
            headers=headers,
            path_params=path_params,
            query_params=query_params,
            body=body,
            extractors=step.extractors,
            is_auth_step=step.is_auth_step,
            skip_auto_auth=skip_auto_auth,
            idempotency_key_override=idempotency_key_override,
            agent_thought=agent_thought,
        )

    def _apply_extractors(
        self,
        *,
        response_body: Any,
        status_code: int,
        extractors: list[ValueExtractor],
        memory: AgentMemory,
        is_auth_step: bool,
    ) -> None:
        is_success = 200 <= status_code < 300
        for ext in extractors:
            extracted = (
                extract_jsonpath(response_body, ext.jsonpath)
                if response_body is not None
                else None
            )
            if extracted is None and is_auth_step and isinstance(response_body, dict):
                for key in COMMON_TOKEN_KEYS:
                    if response_body.get(key) is not None:
                        extracted = response_body[key]
                        break

            if extracted is not None:
                memory.set_var(ext.var_name, extracted)
            elif is_success and ext.fallback is not None and not memory.has_var(ext.var_name):
                memory.set_var(ext.var_name, ext.fallback)