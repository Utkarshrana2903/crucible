from __future__ import annotations
import shutil
import os
import json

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


DEFAULT_TRACE_MAX_BODY_BYTES: int = int(os.getenv("CRUCIBLE_TRACE_MAX_BODY_BYTES", "2048"))
DEFAULT_MIN_FREE_DISK_MB: int = int(os.getenv("CRUCIBLE_MIN_FREE_DISK_MB", "1536"))


def _truncate_trace_value(value: Any, max_bytes: int, *, depth: int = 0) -> Any:
    """Bound oversized trace bodies while keeping small JSON objects and scalar IDs intact."""
    if value is None or max_bytes <= 0 or isinstance(value, (int, float, bool)):
        return value
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        raw = str(value)
    if len(raw.encode("utf-8", errors="ignore")) <= max_bytes:
        return value

    if isinstance(value, str):
        keep = max(128, min(max_bytes - 48, 1024))
        return value[:keep] + f"... [truncated {len(value)} chars]"

    if isinstance(value, list):
        if not value:
            return []
        sample = _truncate_trace_value(value[0], max(256, max_bytes // 2), depth=depth + 1) if depth < 2 else str(value[0])[:160]
        return [sample, {"_truncated": True, "_omitted_items": max(0, len(value) - 1)}]

    if isinstance(value, dict):
        if depth >= 2:
            return {
                "_truncated": True,
                "_keys": [str(k) for k in list(value.keys())[:12]],
            }
        compact: dict[str, Any] = {}
        budget = max(256, max_bytes // max(2, min(len(value), 8)))
        for k, v in value.items():
            if isinstance(v, (int, float, bool)) or v is None:
                compact[k] = v
            elif isinstance(v, str):
                compact[k] = v if len(v) <= 256 else v[:256] + f"... [{len(v)} chars]"
            else:
                compact[k] = _truncate_trace_value(v, budget, depth=depth + 1)
        compact["_truncated"] = True
        try:
            if len(json.dumps(compact, ensure_ascii=False, default=str).encode("utf-8", errors="ignore")) <= max_bytes:
                return compact
        except Exception:
            pass
        scalars = {
            k: v
            for k, v in value.items()
            if isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) <= 128)
        }
        scalars["_truncated"] = True
        scalars["_original_bytes"] = len(raw.encode("utf-8", errors="ignore"))
        return scalars

    return str(value)[: max(128, max_bytes // 2)] + "... [truncated]"


def _bound_trace_event(event: HTTPTraceEvent, max_body_bytes: int) -> HTTPTraceEvent:
    if max_body_bytes <= 0:
        return event
    return event.model_copy(
        update={
            "request_body": _truncate_trace_value(event.request_body, max_body_bytes),
            "response_body": _truncate_trace_value(event.response_body, max_body_bytes),
            "session_state_snapshot": _truncate_trace_value(event.session_state_snapshot, min(max_body_bytes, 1024)),
        }
    )


def _serialize_and_append_trace(
    trace_file: Path,
    event: HTTPTraceEvent,
    *,
    redact_credentials: bool = False,
    max_body_bytes: int | None = None,
    metadata_only: bool = False,
) -> None:
    out_event = redact_trace_event(event) if redact_credentials else event
    if metadata_only:
        out_event = out_event.model_copy(
            update={
                "request_body": None,
                "response_body": {"_dropped": "low_disk_guard"},
                "session_state_snapshot": {},
            }
        )
    else:
        limit = DEFAULT_TRACE_MAX_BODY_BYTES if max_body_bytes is None else max_body_bytes
        out_event = _bound_trace_event(out_event, limit)
    append_trace_event(trace_file, out_event)


class AsyncTraceWriter:
    """Coroutine-safe JSONL trace writer with payload truncation and disk-space guardrails."""

    def __init__(
        self,
        trace_file: Path,
        *,
        redact_credentials: bool = False,
        max_body_bytes: int | None = None,
        min_free_disk_mb: int | None = None,
    ) -> None:
        self.trace_file = trace_file
        self.redact_credentials = redact_credentials
        self.max_body_bytes = DEFAULT_TRACE_MAX_BODY_BYTES if max_body_bytes is None else max_body_bytes
        self.min_free_disk_mb = DEFAULT_MIN_FREE_DISK_MB if min_free_disk_mb is None else min_free_disk_mb
        self._lock = asyncio.Lock()
        self._write_count = 0
        self._low_disk_mode = False
        self.trace_file.parent.mkdir(parents=True, exist_ok=True)

    def _check_disk_headroom(self) -> None:
        if self.min_free_disk_mb <= 0:
            return
        try:
            free_mb = shutil.disk_usage(self.trace_file.parent).free / (1024 * 1024)
        except OSError:
            return
        if free_mb < 512:
            raise RuntimeError(
                f"Disk safety guard aborted trace writes: only {free_mb:.0f} MB free on target drive."
            )
        self._low_disk_mode = free_mb < self.min_free_disk_mb

    async def write(self, event: HTTPTraceEvent) -> None:
        async with self._lock:
            self._write_count += 1
            if self._write_count == 1 or self._write_count % 250 == 0:
                self._check_disk_headroom()
            await asyncio.to_thread(
                _serialize_and_append_trace,
                self.trace_file,
                event,
                redact_credentials=self.redact_credentials,
                max_body_bytes=self.max_body_bytes,
                metadata_only=self._low_disk_mode,
            )




def _infer_envelope_key_from_path(path: str) -> str | None:
    """Infer a singular JSON envelope key from a REST path (e.g. /api/users/login -> user)."""
    skip = {"api", "v1", "v2", "v3", "login", "register", "signup", "signin", "auth", "logout", "me", "feed"}
    parts = [p.strip().lower() for p in path.split("/") if p.strip() and not (p.startswith("{") and p.endswith("}"))]
    for seg in reversed(parts):
        if seg in skip:
            continue
        if seg.endswith("ies") and len(seg) > 4:
            return seg[:-3] + "y"
        if seg.endswith("s") and len(seg) > 2 and not seg.endswith("ss"):
            return seg[:-1]
        return seg
    return None


def _extract_missing_field_hints(resp_json: Any) -> list[str]:
    """Extract missing/invalid field names from common 400/422 validation error payloads."""
    fields: list[str] = []
    if not isinstance(resp_json, dict):
        return fields
    _non_field_keys = {
        "database", "db", "sql", "server", "system", "internal", "error", "errors",
        "message", "detail", "details", "base", "non_field_errors", "auth", "token",
        "permission", "permissions", "rate_limit", "timeout", "lock",
    }
    errs = resp_json.get("errors")
    if isinstance(errs, dict):
        for k in errs.keys():
            ks = str(k).strip()
            if ks and " " not in ks and ks.isidentifier() and ks.lower() not in _non_field_keys:
                fields.append(ks)
    detail = resp_json.get("detail")
    if isinstance(detail, list):
        for item in detail:
            if isinstance(item, dict):
                loc = item.get("loc")
                if isinstance(loc, list) and len(loc) >= 2:
                    cand = str(loc[-1]).strip()
                    if cand and cand.isidentifier():
                        fields.append(cand)
    return list(dict.fromkeys(fields))


def _default_value_for_field(field_name: str, step_index: int) -> Any:
    low = field_name.lower()
    if "email" in low:
        return f"crucible_{step_index}@example.com"
    if "tag" in low and ("list" in low or low.endswith("s")):
        return ["crucible", "test"]
    if "title" in low or "name" in low:
        return f"Crucible Entry {step_index}"
    if "desc" in low or "summary" in low:
        return f"Crucible automated test description {step_index}"
    if "body" in low or "content" in low or "text" in low or "comment" in low or "bio" in low:
        return f"Crucible automated verification body content {step_index}."
    if low.endswith("_id") or low == "id":
        return step_index + 1
    return f"crucible_val_{step_index}"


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

    # --- login-user-envelope-retry ---
    @staticmethod
    def _maybe_wrap_user_login_body(path: str, body: object) -> dict | None:
        if not isinstance(body, dict) or 'user' in body:
            return None
        if 'login' not in path.lower() and 'auth' not in path.lower():
            return None
        if {'email', 'password'} <= set(body.keys()):
            return {'user': dict(body)}
        return None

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

        # Auto-inject role-configured static auth header even when OpenAPI reported auth_scheme == NONE
        if not skip_auto_auth and memory.has_var("static_auth_token_value"):
            _sh_name = str(memory.get_var("static_auth_header") or "Authorization").strip() or "Authorization"
            _sh_val = str(memory.get_var("static_auth_token_value"))
            if _sh_name.lower() not in lower_headers:
                resolved_headers[_sh_name] = _sh_val
                lower_headers.add(_sh_name.lower())

        # Auto-inject stored auth token if the endpoint requires auth and headers didn't specify one
        if not skip_auto_auth and auth_scheme != AuthSchemeType.NONE and memory.has_var("auth_token"):
            token_val = str(memory.get_var("auth_token"))
            if auth_scheme == AuthSchemeType.BEARER_JWT and "authorization" not in lower_headers:
                if token_val.lower().startswith(("bearer ", "basic ", "token ")):
                    resolved_headers["Authorization"] = token_val
                else:
                    _auth_prefix = str(memory.get_var("auth_header_prefix") or getattr(self, "_learned_auth_prefix", None) or "Bearer")
                    resolved_headers["Authorization"] = f"{_auth_prefix} {token_val}"
                lower_headers.add("authorization")
            elif auth_scheme == AuthSchemeType.BASIC and "authorization" not in lower_headers:
                resolved_headers["Authorization"] = token_val if token_val.lower().startswith("basic ") else f"Basic {token_val}"
                lower_headers.add("authorization")
            elif auth_scheme == AuthSchemeType.API_KEY_HEADER and "x-api-key" not in lower_headers:
                resolved_headers["X-API-Key"] = token_val
                lower_headers.add("x-api-key")

        _ep_key = endpoint_id or f"{method.value}:{path}"
        if not skip_auto_auth and not is_auth_step and memory.has_var("auth_token"):
            if _ep_key in getattr(self, "_auth_required_endpoints", set()) and "authorization" not in lower_headers:
                _tok_c = str(memory.get_var("auth_token"))
                _pref_c = str(memory.get_var("auth_header_prefix") or getattr(self, "_learned_auth_prefix", None) or "Bearer")
                resolved_headers["Authorization"] = f"{_pref_c} {_tok_c}"
                lower_headers.add("authorization")

        if _ep_key in getattr(self, "_trailing_slash_endpoints", set()) and "?" not in url and not url.endswith("/"):
            url = url + "/"

        if isinstance(resolved_body, dict) and method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
            _cached_env = getattr(self, "_learned_envelopes", {}).get(_ep_key)
            _cached_defs = getattr(self, "_learned_defaults", {}).get(_ep_key)
            if _cached_env and _cached_env not in resolved_body:
                _inner = dict(_cached_defs or {})
                _inner.update(resolved_body)
                resolved_body = {_cached_env: _inner}
            elif _cached_defs and not _cached_env:
                _flat = dict(_cached_defs)
                _flat.update(resolved_body)
                resolved_body = _flat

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
        _healed_from_status: int | None = None
        response_headers: dict[str, str] = {}
        response_body: Any = None
        error_msg: str | None = None

        start = time.perf_counter()
        try:
            resp = await self.client.request(**request_kwargs)

            # 1) 404 trailing-slash self-healing (e.g. Gin/Django routes mounted with '/')
            if resp.status_code == 404 and "?" not in url and not url.endswith("/"):
                _slash_kwargs = dict(request_kwargs)
                _slash_kwargs["url"] = url + "/"
                _slash_resp = await self.client.request(**_slash_kwargs)
                if 200 <= _slash_resp.status_code < 400:
                    resp = _slash_resp
                    url = _slash_kwargs["url"]
                    request_kwargs = _slash_kwargs
                    if not hasattr(self, "_trailing_slash_endpoints"):
                        self._trailing_slash_endpoints = set()
                    self._trailing_slash_endpoints.add(_ep_key)

            # 2) 401 auth-header self-healing (Bearer <-> Token and missing AST auth tags)
            if resp.status_code == 401 and not skip_auto_auth and not is_auth_step and memory.has_var("auth_token"):
                _tok = str(memory.get_var("auth_token"))
                _cur_auth = str(resolved_headers.get("Authorization") or "")
                _candidates = (
                    ["Token"]
                    if _cur_auth.lower().startswith("bearer ")
                    else (["Bearer"] if _cur_auth.lower().startswith("token ") else ["Bearer", "Token"])
                )
                for _cand_prefix in _candidates:
                    _retry_headers = dict(resolved_headers)
                    _retry_headers["Authorization"] = f"{_cand_prefix} {_tok}"
                    _retry_kwargs = dict(request_kwargs)
                    _retry_kwargs["headers"] = _retry_headers
                    _retry_resp = await self.client.request(**_retry_kwargs)
                    if _retry_resp.status_code != 401:
                        resp = _retry_resp
                        resolved_headers = _retry_headers
                        request_kwargs = _retry_kwargs
                        memory.set_var("auth_header_prefix", _cand_prefix)
                        self._learned_auth_prefix = _cand_prefix
                        if not hasattr(self, "_auth_required_endpoints"):
                            self._auth_required_endpoints = set()
                        self._auth_required_endpoints.add(_ep_key)
                        break

            # 3) 400/422/500 nested JSON envelope & missing-field self-healing (only kept if retry is 2xx)
            _body_empty = not resolved_body or (
                isinstance(resolved_body, dict)
                and len(resolved_body) == 1
                and isinstance(next(iter(resolved_body.values())), dict)
                and not next(iter(resolved_body.values()))
            )
            _already_learned = (
                not _body_empty
                and (
                    _ep_key in getattr(self, "_learned_envelopes", {})
                    or _ep_key in getattr(self, "_learned_defaults", {})
                )
            )
            _orig_status = resp.status_code
            _is_login_retry = (
                resp.status_code == 422
                and ("login" in path.lower() or "auth" in path.lower())
                and isinstance(resolved_body, dict)
                and "user" not in resolved_body
                and {"email", "password"} <= set(resolved_body.keys())
            )
            if (
                (not _already_learned or _is_login_retry)
                and resp.status_code in {400, 422, 500}
                and method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}
                and "json" in request_kwargs
                and isinstance(resolved_body, dict)
            ):
                _env_key = _infer_envelope_key_from_path(path)
                _err_json: Any = None
                try:
                    _err_json = resp.json() if resp.content else None
                except ValueError:
                    _err_json = None
                _missing_fields = _extract_missing_field_hints(_err_json)

                _attempts: list[tuple[dict[str, Any], str | None, dict[str, Any]]] = []
                _login_env = self._maybe_wrap_user_login_body(path, resolved_body)
                if _login_env is not None:
                    _attempts.append((_login_env, "user", {}))
                if _env_key and _env_key not in resolved_body:
                    if resolved_body:
                        _attempts.append(({_env_key: resolved_body}, _env_key, {}))
                        if isinstance(resolved_body, dict) and "user" not in resolved_body and {"email", "password"} <= set(resolved_body.keys()) and not any(isinstance(a[0], dict) and "user" in a[0] for a in _attempts):
                            _attempts.append(({"user": dict(resolved_body)}, "user", {}))
                    _added: dict[str, Any] = {}
                    _filled = dict(resolved_body)
                    for _mf in _missing_fields:
                        if _mf not in _filled:
                            _val = _default_value_for_field(_mf, step_index)
                            _filled[_mf] = _val
                            _added[_mf] = _val
                    if not _filled:
                        _seed_keys = ("body",) if _env_key == "comment" else ("title", "description", "body")
                        for _sk in _seed_keys:
                            _val = _default_value_for_field(_sk, step_index)
                            _filled[_sk] = _val
                            _added[_sk] = _val
                    if _added:
                        _attempts.append(({_env_key: _filled}, _env_key, _added))
                        _attempts.append((_filled, None, _added))
                    elif _env_key == "comment":
                        _c_fill = {"body": f"Crucible automated verification body content {step_index}."}
                        _attempts.append(({_env_key: _c_fill}, _env_key, _c_fill))
                elif _missing_fields:
                    _added_flat: dict[str, Any] = {}
                    _filled_flat = dict(resolved_body)
                    for _mf in _missing_fields:
                        if _mf not in _filled_flat:
                            _val = _default_value_for_field(_mf, step_index)
                            _filled_flat[_mf] = _val
                            _added_flat[_mf] = _val
                    if _added_flat:
                        _attempts.append((_filled_flat, None, _added_flat))
                elif _env_key == "comment" and isinstance(resolved_body.get("comment"), dict) and not resolved_body["comment"].get("body"):
                    _c_fill = {"body": f"Crucible automated verification body content {step_index}."}
                    _attempts.append(({"comment": _c_fill}, "comment", _c_fill))

                for _cand_body, _cand_env, _cand_defs in _attempts:
                    _env_kwargs = dict(request_kwargs)
                    _env_kwargs["json"] = _cand_body
                    _env_resp = await self.client.request(**_env_kwargs)
                    if 200 <= _env_resp.status_code < 300:
                        resp = _env_resp
                        resolved_body = _cand_body
                        request_kwargs = _env_kwargs
                        if _cand_env:
                            if not hasattr(self, "_learned_envelopes"):
                                self._learned_envelopes = {}
                            self._learned_envelopes[_ep_key] = _cand_env
                        if _cand_defs:
                            if not hasattr(self, "_learned_defaults"):
                                self._learned_defaults = {}
                            self._learned_defaults.setdefault(_ep_key, {}).update(_cand_defs)
                        _healed_from_status = _orig_status if '_orig_status' in locals() else resp.status_code
                        break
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
            healed_from_status=_healed_from_status,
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
