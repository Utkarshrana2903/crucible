from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    ChaosMetadata,
    DiscoveryLayer,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
    ParameterSpec,
    SourceProvenance,
)

DEFAULT_OPENAPI_PATHS: tuple[str, ...] = (
    "/openapi.json",
    "/api/v1/openapi.json",
    "/api/openapi.json",
    "/v1/openapi.json",
    "/api/v2/openapi.json",
    "/swagger.json",
    "/v1/swagger.json",
    "/api/swagger.json",
    "/v3/api-docs",
    "/v3/api-docs/default",
    "/api-docs/openapi.json",
    "/swagger/v1/swagger.json",
    "/openapi/v1.json",
    "/swagger/v2/swagger.json",
    "/api/swagger/v1/swagger.json",
    "/docs-json",
)

WRITE_METHODS: frozenset[HTTPMethod] = frozenset(
    {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH, HTTPMethod.DELETE}
)

CONCURRENCY_KEYWORDS: tuple[str, ...] = (
    "book",
    "seat",
    "lock",
    "reserve",
    "order",
    "cart",
    "checkout",
    "pay",
    "charge",
    "refund",
    "transfer",
    "ledger",
    "inventory",
    "stock",
    "rating",
    "vote",
    "wallet",
    "balance",
)

IDEMPOTENCY_HEADER_NAMES: frozenset[str] = frozenset(
    {"idempotency-key", "x-idempotency-key", "x-request-id"}
)


@dataclass(slots=True)
class OpenAPIDiscoveryResult:
    """Normalized Layer 1 output ready for merging into CanonicalAPIGraph."""

    source: str
    spec_version: str
    endpoints: list[EndpointNode] = field(default_factory=list)
    models: dict[str, dict[str, Any]] = field(default_factory=dict)


def _normalize_path(path: str, base_path: str = "") -> str:
    combined = f"{base_path.rstrip('/')}/{path.lstrip('/')}" if base_path else path
    if not combined.startswith("/"):
        combined = "/" + combined
    if len(combined) > 1:
        combined = combined.rstrip("/")
    return combined


def _lookup_json_pointer(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        return None
    current: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def _resolve_refs(
    obj: Any,
    root_spec: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> Any:
    """Recursively expand local JSON Pointer `$ref`s while breaking cycles safely."""
    if isinstance(obj, list):
        return [_resolve_refs(item, root_spec, seen) for item in obj]

    if not isinstance(obj, dict):
        return obj

    ref = obj.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in seen:
            return {"$ref": ref}
        target = _lookup_json_pointer(root_spec, ref)
        if target is None:
            return dict(obj)
        resolved = _resolve_refs(target, root_spec, seen | {ref})
        if isinstance(resolved, dict):
            siblings = {
                k: _resolve_refs(v, root_spec, seen | {ref})
                for k, v in obj.items()
                if k != "$ref"
            }
            return {**resolved, **siblings}
        return resolved

    return {k: _resolve_refs(v, root_spec, seen) for k, v in obj.items()}


def _deref_shallow(obj: Any, root_spec: dict[str, Any]) -> Any:
    """Follow top-level `$ref`s on wrapper objects without expanding nested schemas."""
    seen: set[str] = set()
    current = obj
    while isinstance(current, dict) and isinstance(current.get("$ref"), str):
        ref = current["$ref"]
        if not ref.startswith("#/") or ref in seen:
            break
        seen.add(ref)
        target = _lookup_json_pointer(root_spec, ref)
        if target is None:
            break
        if isinstance(target, dict):
            siblings = {k: v for k, v in current.items() if k != "$ref"}
            current = {**target, **siblings}
        else:
            current = target
    return current


def _extract_security_schemes(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    components = spec.get("components")
    if isinstance(components, dict) and isinstance(components.get("securitySchemes"), dict):
        return components["securitySchemes"]
    if isinstance(spec.get("securityDefinitions"), dict):
        return spec["securityDefinitions"]
    return {}


_OPTIONAL_AUTH_HINTS = (
    "authentication optional",
    "auth optional",
    "optional auth",
    "no authentication",
    "unauthenticated",
    "anonymous access",
    "public endpoint",
)

_AUTH_MINT_SUFFIXES = (
    "/login",
    "/signin",
    "/sign-in",
    "/authenticate",
    "/register",
    "/signup",
    "/sign-up",
    "/token",
    "/oauth/token",
)


def _is_global_auth_exempt_operation(
    operation: dict[str, Any],
    spec: dict[str, Any],
    method: Any = None,
    path: str | None = None,
) -> bool:
    """Detect public/optional or auth-bootstrap operations under global-only OpenAPI security."""
    text = f"{operation.get('summary') or ''} {operation.get('description') or ''} {operation.get('operationId') or ''}".lower()
    if any(hint in text for hint in _OPTIONAL_AUTH_HINTS):
        return True

    norm_method = str(method.value if hasattr(method, "value") else (method or "")).upper()
    norm_path = (path or "").split("?", 1)[0].rstrip("/").lower()
    if norm_method == "POST" and norm_path:
        if any(norm_path.endswith(sfx) for sfx in _AUTH_MINT_SUFFIXES):
            return True
        if norm_path.endswith("/users"):
            paths = spec.get("paths") or {}
            has_sibling_login = any(
                str(p).rstrip("/").lower().endswith("/users/login") for p in paths
            )
            op_is_register = any(k in text for k in ("register", "signup", "sign up", "create user"))
            if has_sibling_login or op_is_register:
                return True
    return False


def _resolve_auth(
    operation: dict[str, Any],
    spec: dict[str, Any],
    security_schemes: dict[str, dict[str, Any]],
    method: Any = None,
    path: str | None = None,
) -> AuthRequirement:
    # Operation-level `security: []` explicitly disables global auth.
    has_op_security = "security" in operation
    sec_list = operation["security"] if has_op_security else spec.get("security")
    if not isinstance(sec_list, list) or not sec_list:
        return AuthRequirement(scheme=AuthSchemeType.NONE)

    # OpenAPI 3.0/3.1: `{}` inside a security requirement array marks auth as optional.
    if any(isinstance(req, dict) and len(req) == 0 for req in sec_list):
        return AuthRequirement(scheme=AuthSchemeType.NONE)

    # Inherited global-only security should not force mandatory auth on public/bootstrap routes.
    if not has_op_security and _is_global_auth_exempt_operation(operation, spec, method=method, path=path):
        return AuthRequirement(scheme=AuthSchemeType.NONE)

    for requirement in sec_list:
        if not isinstance(requirement, dict):
            continue
        for scheme_name, scopes in requirement.items():
            scheme_def = security_schemes.get(scheme_name, {})
            scheme_type = str(scheme_def.get("type", "")).lower()
            roles = list(scopes) if isinstance(scopes, list) else []

            if scheme_type == "http":
                http_scheme = str(scheme_def.get("scheme", "")).lower()
                if http_scheme == "bearer":
                    return AuthRequirement(
                        scheme=AuthSchemeType.BEARER_JWT,
                        header_or_cookie_name="Authorization",
                        required_roles=roles,
                    )
                if http_scheme == "basic":
                    return AuthRequirement(
                        scheme=AuthSchemeType.BASIC,
                        header_or_cookie_name="Authorization",
                        required_roles=roles,
                    )
            elif scheme_type == "basic":
                return AuthRequirement(
                    scheme=AuthSchemeType.BASIC,
                    header_or_cookie_name="Authorization",
                    required_roles=roles,
                )
            elif scheme_type == "apikey":
                location = str(scheme_def.get("in", "header")).lower()
                key_name = scheme_def.get("name")
                if location == "cookie":
                    return AuthRequirement(
                        scheme=AuthSchemeType.COOKIE_SESSION,
                        header_or_cookie_name=key_name,
                        required_roles=roles,
                    )
                return AuthRequirement(
                    scheme=AuthSchemeType.API_KEY_HEADER,
                    header_or_cookie_name=key_name,
                    required_roles=roles,
                )
            elif scheme_type in {"oauth2", "openidconnect"}:
                return AuthRequirement(
                    scheme=AuthSchemeType.BEARER_JWT,
                    header_or_cookie_name="Authorization",
                    required_roles=roles,
                )

    return AuthRequirement(scheme=AuthSchemeType.NONE)

def _extract_parameters(
    path_item: dict[str, Any],
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[list[ParameterSpec], dict[str, Any] | None]:
    """Merge path + operation parameters; return (params, swagger2_body_schema)."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for container in (path_item, operation):
        for raw_param in container.get("parameters", []) or []:
            resolved = _deref_shallow(raw_param, spec)
            if not isinstance(resolved, dict):
                continue
            name = resolved.get("name")
            loc = resolved.get("in")
            if name and loc:
                merged[(str(loc), str(name))] = resolved

    params: list[ParameterSpec] = []
    swagger2_body: dict[str, Any] | None = None

    for (loc_str, name), param_def in merged.items():
        if loc_str == "body":
            raw_schema = param_def.get("schema")
            if isinstance(raw_schema, dict):
                swagger2_body = _resolve_refs(raw_schema, spec)
            continue

        try:
            location = ParameterLocation(loc_str)
        except ValueError:
            continue

        schema = param_def.get("schema")
        if not isinstance(schema, dict):
            # Swagger 2.0 inline parameter types
            schema = {
                k: param_def[k]
                for k in ("type", "format", "enum", "minimum", "maximum", "pattern", "default")
                if k in param_def
            }

        params.append(
            ParameterSpec(
                name=name,
                location=location,
                required=bool(param_def.get("required", location == ParameterLocation.PATH)),
                json_schema=_resolve_refs(schema, spec),
                example=param_def.get("example"),
            )
        )

    return params, swagger2_body


def _pick_json_schema(content: Any, spec: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(content, dict):
        return None
    for media_type in ("application/json", "application/problem+json"):
        media_obj = content.get(media_type)
        if isinstance(media_obj, dict) and isinstance(media_obj.get("schema"), dict):
            return _resolve_refs(media_obj["schema"], spec)
    for media_type, media_obj in content.items():
        if "json" in str(media_type).lower() and isinstance(media_obj, dict):
            if isinstance(media_obj.get("schema"), dict):
                return _resolve_refs(media_obj["schema"], spec)
    return None


def _pick_request_schema(content: Any, spec: dict[str, Any]) -> dict[str, Any] | None:
    schema = _pick_json_schema(content, spec)
    if schema is not None:
        return schema
    if not isinstance(content, dict):
        return None
    for media_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
        media_obj = content.get(media_type)
        if isinstance(media_obj, dict) and isinstance(media_obj.get("schema"), dict):
            resolved = _resolve_refs(media_obj["schema"], spec)
            if isinstance(resolved, dict):
                resolved = dict(resolved)
                resolved["x-content-type"] = media_type
            return resolved
    return None


def _extract_request_body(
    operation: dict[str, Any],
    spec: dict[str, Any],
    swagger2_body: dict[str, Any] | None,
) -> dict[str, Any] | None:
    raw_body = operation.get("requestBody")
    if raw_body is not None:
        resolved_body = _deref_shallow(raw_body, spec)
        if isinstance(resolved_body, dict):
            schema = _pick_request_schema(resolved_body.get("content"), spec)
            if schema is not None:
                return schema
    return swagger2_body


def _extract_responses(operation: dict[str, Any], spec: dict[str, Any]) -> dict[int, dict[str, Any]]:
    responses: dict[int, dict[str, Any]] = {}
    raw_responses = operation.get("responses")
    if not isinstance(raw_responses, dict):
        return responses

    for status_key, raw_resp in raw_responses.items():
        try:
            code = int(status_key)
        except (TypeError, ValueError):
            continue

        resolved = _deref_shallow(raw_resp, spec)
        if not isinstance(resolved, dict):
            continue

        schema = _pick_json_schema(resolved.get("content"), spec)
        if schema is None and isinstance(resolved.get("schema"), dict):
            # Swagger 2.0 response schema
            schema = _resolve_refs(resolved["schema"], spec)
        if schema is not None:
            responses[code] = schema

    return responses


def _infer_chaos_metadata(
    method: HTTPMethod,
    path: str,
    summary: str,
    tags: list[str],
    parameters: list[ParameterSpec],
) -> ChaosMetadata:
    is_write = method in WRITE_METHODS

    idem_header: str | None = None
    for param in parameters:
        if param.location == ParameterLocation.HEADER and param.name.lower() in IDEMPOTENCY_HEADER_NAMES:
            idem_header = param.name
            break

    if idem_header is not None:
        idempotency = "key_required"
    elif method in {HTTPMethod.POST, HTTPMethod.PATCH}:
        idempotency = "non_idempotent"
    else:
        idempotency = "idempotent"

    haystack = " ".join([path, summary, *tags]).lower()
    concurrency_sensitive = is_write and any(kw in haystack for kw in CONCURRENCY_KEYWORDS)

    return ChaosMetadata(
        is_write=is_write,
        idempotency=idempotency,
        idempotency_header=idem_header,
        concurrency_sensitive=concurrency_sensitive,
    )


def parse_openapi_dict(
    spec: dict[str, Any],
    *,
    source_file: str | None = None,
    source_label: str = "openapi",
) -> OpenAPIDiscoveryResult:
    """Parse an OpenAPI 3.x or Swagger 2.0 dictionary into EndpointNodes and models."""
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("Invalid OpenAPI/Swagger specification: missing top-level 'paths' object.")

    spec_version = str(spec.get("openapi") or spec.get("swagger") or "unknown")
    base_path = str(spec.get("basePath", "")) if "swagger" in spec else ""
    security_schemes = _extract_security_schemes(spec)

    raw_models = (
        (spec.get("components") or {}).get("schemas")
        if isinstance(spec.get("components"), dict)
        else None
    ) or spec.get("definitions") or {}
    models: dict[str, dict[str, Any]] = {
        name: _resolve_refs(
            schema,
            spec,
            seen=frozenset({f"#/components/schemas/{name}", f"#/definitions/{name}"}),
        )
        for name, schema in raw_models.items()
        if isinstance(schema, dict)
    }

    endpoints: list[EndpointNode] = []
    for raw_path, path_item in spec["paths"].items():
        if not isinstance(path_item, dict):
            continue
        norm_path = _normalize_path(str(raw_path), base_path=base_path)

        for method_key, operation in path_item.items():
            method_upper = str(method_key).upper()
            try:
                method = HTTPMethod(method_upper)
            except ValueError:
                continue
            if not isinstance(operation, dict):
                continue

            params, swagger2_body = _extract_parameters(path_item, operation, spec)
            request_body = _extract_request_body(operation, spec, swagger2_body)
            response_schemas = _extract_responses(operation, spec)
            auth = _resolve_auth(operation, spec, security_schemes, method=method, path=norm_path)
            summary = str(operation.get("summary") or operation.get("description") or "").strip()
            tags = [str(t) for t in (operation.get("tags") or [])]
            chaos = _infer_chaos_metadata(method, norm_path, summary, tags, params)

            endpoints.append(
                EndpointNode(
                    id=f"{method.value}:{norm_path}",
                    method=method,
                    path=norm_path,
                    summary=summary,
                    tags=tags,
                    auth=auth,
                    parameters=params,
                    request_body_schema=request_body,
                    response_schemas=response_schemas,
                    chaos=chaos,
                    provenance=SourceProvenance(
                        layer=DiscoveryLayer.OPENAPI,
                        file_path=source_file,
                        symbol_name=operation.get("operationId"),
                        confidence=1.0,
                    ),
                )
            )

    return OpenAPIDiscoveryResult(
        source=source_label,
        spec_version=spec_version,
        endpoints=endpoints,
        models=models,
    )


def load_openapi_file(spec_path: Path, repo_root: Path | None = None) -> OpenAPIDiscoveryResult:
    """Load and parse a local OpenAPI/Swagger JSON or YAML file."""
    raw_text = spec_path.read_text(encoding="utf-8-sig")
    if spec_path.suffix.lower() == ".json":
        data = json.loads(raw_text)
    else:
        data = yaml.safe_load(raw_text)

    if not isinstance(data, dict):
        raise ValueError(f"OpenAPI file {spec_path} did not parse to a mapping.")

    rel_path = (
        spec_path.resolve().relative_to(repo_root.resolve()).as_posix()
        if repo_root is not None
        else spec_path.name
    )
    return parse_openapi_dict(data, source_file=rel_path, source_label=str(spec_path))


async def fetch_live_openapi(
    target_base_url: str,
    *,
    timeout_seconds: float = 10.0,
    candidate_paths: tuple[str, ...] = DEFAULT_OPENAPI_PATHS,
    client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    status_log: list[str] | None = None,
) -> OpenAPIDiscoveryResult | None:
    """Probe a running server for an OpenAPI/Swagger spec; return None if unavailable."""
    base = target_base_url.rstrip("/")
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True)
    req_kwargs: dict[str, Any] = {"headers": headers} if headers else {}

    try:
        for suffix in candidate_paths:
            url = f"{base}{suffix}"
            try:
                response = await http.get(url, **req_kwargs)
            except httpx.HTTPError as exc:
                if status_log is not None:
                    status_log.append(f"{suffix} -> {type(exc).__name__}")
                continue

            if response.status_code != 200:
                if status_log is not None:
                    status_log.append(f"{suffix} -> HTTP {response.status_code}")
                continue

            try:
                data = response.json()
            except ValueError:
                try:
                    data = yaml.safe_load(response.text)
                except yaml.YAMLError:
                    continue

            if isinstance(data, dict) and "paths" in data and ("openapi" in data or "swagger" in data):
                return parse_openapi_dict(data, source_file=None, source_label=url)
        return None
    finally:
        if owns_client:
            await http.aclose()
