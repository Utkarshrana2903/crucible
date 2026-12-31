from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tree_sitter import Node

from crucible.ast_core.indexer import RepoIndex, index_repository
from crucible.ast_core.parser import ASTParser, ParsedFile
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
from crucible.discovery.openapi_loader import CONCURRENCY_KEYWORDS, WRITE_METHODS

QUERIES_DIR = Path(__file__).resolve().parent.parent / "ast_core" / "queries"

AUTH_KEYWORDS: tuple[str, ...] = (
    "auth",
    "jwt",
    "token",
    "bearer",
    "current_user",
    "login_required",
    "require_auth",
    "verify_token",
    "protect",
    "passport",
    "security",
    "oauth",
)

NON_EXPRESS_RECEIVERS: frozenset[str] = frozenset(
    {
        "searchparams",
        "urlsearchparams",
        "params",
        "headers",
        "cookies",
        "localstorage",
        "sessionstorage",
        "cache",
        "map",
        "axios",
        "api",
        "client",
        "http",
        "instance",
        "ky",
        "got",
        "fetch",
        "supertest",
        "request",
    }
)

IGNORED_PY_PARAM_NAMES: frozenset[str] = frozenset(
    {"self", "cls", "request", "response", "req", "res", "db", "session", "background_tasks"}
)

PY_TYPE_MAP: dict[str, dict[str, Any]] = {
    "int": {"type": "integer"},
    "float": {"type": "number"},
    "str": {"type": "string"},
    "bool": {"type": "boolean"},
    "list": {"type": "array"},
    "dict": {"type": "object"},
}

TS_TYPE_MAP: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "any": {},
    "unknown": {},
    "object": {"type": "object"},
}

GO_TYPE_MAP: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "bool": {"type": "boolean"},
    "int": {"type": "integer"},
    "int32": {"type": "integer"},
    "int64": {"type": "integer"},
    "uint": {"type": "integer"},
    "uint64": {"type": "integer"},
    "float32": {"type": "number"},
    "float64": {"type": "number"},
}

FLASK_PARAM_RE = re.compile(r"<(?:[^:>]+:)?([^>]+)>")
COLON_PARAM_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
BRACE_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
JSON_TAG_RE = re.compile(r'json:"([^"]+)"')
PY_FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([^=\n]+?)(?:\s*=\s*(.+))?$")


@dataclass(slots=True)
class ASTDiscoveryResult:
    """Normalized Layer 2 static AST discovery output."""

    endpoints: list[EndpointNode] = field(default_factory=list)
    models: dict[str, dict[str, Any]] = field(default_factory=dict)
    detected_languages: list[str] = field(default_factory=list)
    detected_frameworks: list[str] = field(default_factory=list)


def _first(match: dict[str, list[Node]], key: str) -> Node | None:
    nodes = match.get(key)
    return nodes[0] if nodes else None


def _strip_quotes(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"', "`"}:
        return text[1:-1]
    return text


def _normalize_route_path(prefix: str, route: str) -> str:
    parts = [p.strip("/") for p in (prefix, route) if p and p.strip("/")]
    combined = "/" + "/".join(parts) if parts else "/"
    combined = FLASK_PARAM_RE.sub(r"{\1}", combined)
    combined = COLON_PARAM_RE.sub(r"{\1}", combined)
    return combined


def _infer_ast_chaos(method: HTTPMethod, path: str, symbol: str) -> ChaosMetadata:
    is_write = method in WRITE_METHODS
    idempotency = "non_idempotent" if method in {HTTPMethod.POST, HTTPMethod.PATCH} else "idempotent"
    haystack = f"{path} {symbol}".lower()
    concurrency_sensitive = is_write and any(kw in haystack for kw in CONCURRENCY_KEYWORDS)
    return ChaosMetadata(
        is_write=is_write,
        idempotency=idempotency,
        concurrency_sensitive=concurrency_sensitive,
    )


def _path_param_specs(path: str, type_hints: dict[str, dict[str, Any]] | None = None) -> list[ParameterSpec]:
    hints = type_hints or {}
    return [
        ParameterSpec(
            name=name,
            location=ParameterLocation.PATH,
            required=True,
            json_schema=hints.get(name, {"type": "string"}),
        )
        for name in BRACE_PARAM_RE.findall(path)
    ]


def _load_query(filename: str) -> str:
    return (QUERIES_DIR / filename).read_text(encoding="utf-8")


# --- Python (FastAPI / Flask) ---


def _py_type_to_schema(type_text: str) -> dict[str, Any]:
    cleaned = type_text.strip()
    if "|" in cleaned:
        cleaned = cleaned.split("|")[0].strip()
    if cleaned.startswith("Optional[") and cleaned.endswith("]"):
        cleaned = cleaned[len("Optional[") : -1].strip()
    if cleaned.startswith("list[") or cleaned.startswith("List["):
        inner = cleaned[cleaned.find("[") + 1 : -1].strip()
        return {"type": "array", "items": _py_type_to_schema(inner)}
    return PY_TYPE_MAP.get(cleaned.lower(), {"type": "string"})


def _extract_py_keyword_arg(parsed: ParsedFile, args_node: Node, keyword: str) -> Node | None:
    for child in args_node.named_children:
        if child.type == "keyword_argument":
            name_node = child.child_by_field_name("name")
            if name_node is not None and parsed.node_text(name_node) == keyword:
                return child.child_by_field_name("value")
    return None


def _extract_py_first_string_arg(parsed: ParsedFile, args_node: Node) -> str | None:
    for child in args_node.named_children:
        if child.type == "string":
            return _strip_quotes(parsed.node_text(child))
        if child.type == "keyword_argument":
            name_node = child.child_by_field_name("name")
            if name_node is not None and parsed.node_text(name_node) in {"path", "rule"}:
                val = child.child_by_field_name("value")
                if val is not None and val.type == "string":
                    return _strip_quotes(parsed.node_text(val))
    return None


def _detect_python_auth(
    parsed: ParsedFile,
    route_node: Node,
    params_node: Node | None,
) -> bool:
    """Detect auth guards strictly from parameters (Depends/Security) and decorators—never the body."""
    if params_node is not None:
        for p_child in params_node.named_children:
            p_low = parsed.node_text(p_child).lower()
            if ("depends(" in p_low or "security(" in p_low) and any(
                kw in p_low for kw in AUTH_KEYWORDS
            ):
                return True

    for child in route_node.named_children:
        if child.type != "decorator":
            continue
        dec_text = parsed.node_text(child)
        dec_low = dec_text.lower()
        is_route_dec = any(
            token in dec_low
            for token in (".get(", ".post(", ".put(", ".patch(", ".delete(", ".route(", ".api_route(")
        )
        if is_route_dec:
            call_node = next((c for c in child.named_children if c.type == "call"), None)
            args_node = call_node.child_by_field_name("arguments") if call_node else None
            if args_node is not None:
                deps_arg = _extract_py_keyword_arg(parsed, args_node, "dependencies")
                if deps_arg is not None and any(
                    kw in parsed.node_text(deps_arg).lower() for kw in AUTH_KEYWORDS
                ):
                    return True
        elif any(kw in dec_low for kw in AUTH_KEYWORDS):
            return True

    return False


def _extract_py_models(parsed: ParsedFile, matches: list[dict[str, list[Node]]]) -> dict[str, dict[str, Any]]:
    models: dict[str, dict[str, Any]] = {}
    for match in matches:
        name_node = _first(match, "model.name")
        bases_node = _first(match, "model.bases")
        body_node = _first(match, "model.body")
        if name_node is None or bases_node is None or body_node is None:
            continue

        bases_text = parsed.node_text(bases_node)
        if "BaseModel" not in bases_text and "Schema" not in bases_text:
            continue

        properties: dict[str, Any] = {}
        required: list[str] = []
        for stmt in body_node.named_children:
            expr = (
                stmt.named_children[0]
                if stmt.type == "expression_statement" and stmt.named_children
                else stmt
            )
            if expr.type in {
                "function_definition",
                "decorated_definition",
                "class_definition",
                "pass_statement",
                "comment",
                "string",
            }:
                continue

            field_name: str | None = None
            type_text: str | None = None
            has_default = False

            left = expr.child_by_field_name("left") or expr.child_by_field_name("target")
            type_node = expr.child_by_field_name("type") or expr.child_by_field_name("annotation")
            right = expr.child_by_field_name("right") or expr.child_by_field_name("value")

            if left is not None and type_node is not None:
                field_name = parsed.node_text(left).strip()
                type_text = parsed.node_text(type_node).strip()
                has_default = right is not None
            else:
                m = PY_FIELD_RE.match(parsed.node_text(expr).strip())
                if m:
                    field_name = m.group(1).strip()
                    type_text = m.group(2).strip()
                    has_default = m.group(3) is not None

            if not field_name or not type_text or field_name.startswith("_"):
                continue

            properties[field_name] = _py_type_to_schema(type_text)
            if not has_default and "Optional" not in type_text and "| None" not in type_text:
                required.append(field_name)

        schema: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            schema["required"] = required
        models[parsed.node_text(name_node)] = schema
    return models


def _extract_python_file(
    parsed: ParsedFile,
    rel_path: str,
    parser: ASTParser,
    query_text: str,
    global_models: dict[str, dict[str, Any]],
) -> tuple[list[EndpointNode], dict[str, dict[str, Any]]]:
    matches = parser.query_matches(parsed, query_text)
    file_models = _extract_py_models(parsed, matches)
    all_models = {**global_models, **file_models}

    # Collect router/blueprint prefixes defined in this file
    router_prefixes: dict[str, str] = {}
    for match in matches:
        var_node = _first(match, "router.var")
        ctor_node = _first(match, "router.ctor")
        args_node = _first(match, "router.args")
        if var_node is None or ctor_node is None or args_node is None:
            continue
        ctor_name = parsed.node_text(ctor_node)
        if ctor_name not in {"APIRouter", "Blueprint"}:
            continue
        pref_node = _extract_py_keyword_arg(parsed, args_node, "prefix") or _extract_py_keyword_arg(
            parsed, args_node, "url_prefix"
        )
        if pref_node is not None and pref_node.type == "string":
            router_prefixes[parsed.node_text(var_node)] = _strip_quotes(parsed.node_text(pref_node))

    # Also capture app.include_router(router, prefix="/api") within same file
    for match in matches:
        method_node = _first(match, "mount.method")
        args_node = _first(match, "mount.args")
        if method_node is None or args_node is None:
            continue
        if parsed.node_text(method_node) not in {"include_router", "register_blueprint"}:
            continue
        pref_node = _extract_py_keyword_arg(parsed, args_node, "prefix") or _extract_py_keyword_arg(
            parsed, args_node, "url_prefix"
        )
        if pref_node is None or pref_node.type != "string":
            continue
        mount_prefix = _strip_quotes(parsed.node_text(pref_node))
        if args_node.named_children:
            first_arg = args_node.named_children[0]
            if first_arg.type == "identifier":
                r_name = parsed.node_text(first_arg)
                existing = router_prefixes.get(r_name, "")
                router_prefixes[r_name] = _normalize_route_path(mount_prefix, existing)

    endpoints: list[EndpointNode] = []
    for match in matches:
        route_node = _first(match, "route.node")
        receiver_node = _first(match, "route.receiver")
        method_node = _first(match, "route.method")
        args_node = _first(match, "route.args")
        handler_node = _first(match, "route.handler")
        params_node = _first(match, "route.params")
        if (
            route_node is None
            or receiver_node is None
            or method_node is None
            or args_node is None
            or handler_node is None
        ):
            continue

        method_raw = parsed.node_text(method_node).lower()
        methods: list[HTTPMethod] = []
        if method_raw in {"get", "post", "put", "patch", "delete"}:
            methods = [HTTPMethod(method_raw.upper())]
        elif method_raw in {"route", "api_route"}:
            methods_arg = _extract_py_keyword_arg(parsed, args_node, "methods")
            if methods_arg is not None:
                found = re.findall(r"['\"](GET|POST|PUT|PATCH|DELETE)['\"]", parsed.node_text(methods_arg), re.I)
                methods = [HTTPMethod(m.upper()) for m in found]
            if not methods:
                methods = [HTTPMethod.GET]
        else:
            continue

        route_path = _extract_py_first_string_arg(parsed, args_node)
        if route_path is None:
            continue

        receiver = parsed.node_text(receiver_node)
        norm_path = _normalize_route_path(router_prefixes.get(receiver, ""), route_path)
        handler_name = parsed.node_text(handler_node)
        start_line, end_line = parsed.line_range(route_node)

        has_auth = _detect_python_auth(parsed, route_node, params_node)
        auth = (
            AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization")
            if has_auth
            else AuthRequirement(scheme=AuthSchemeType.NONE)
        )

        path_param_names = set(BRACE_PARAM_RE.findall(norm_path))
        path_type_hints: dict[str, dict[str, Any]] = {}
        query_params: list[ParameterSpec] = []
        request_body: dict[str, Any] | None = None

        if params_node is not None:
            for p_child in params_node.named_children:
                p_text = parsed.node_text(p_child)
                if "Depends(" in p_text or "Security(" in p_text:
                    continue
                p_name: str | None = None
                p_type: str | None = None
                has_default = False
                if p_child.type == "identifier":
                    p_name = p_text
                elif p_child.type == "typed_parameter":
                    id_node = next((c for c in p_child.children if c.type == "identifier"), None)
                    t_node = p_child.child_by_field_name("type")
                    p_name = parsed.node_text(id_node) if id_node else None
                    p_type = parsed.node_text(t_node) if t_node else None
                elif p_child.type == "typed_default_parameter":
                    n_node = p_child.child_by_field_name("name")
                    t_node = p_child.child_by_field_name("type")
                    p_name = parsed.node_text(n_node) if n_node else None
                    p_type = parsed.node_text(t_node) if t_node else None
                    has_default = True
                elif p_child.type == "default_parameter":
                    n_node = p_child.child_by_field_name("name")
                    p_name = parsed.node_text(n_node) if n_node else None
                    has_default = True

                if not p_name or p_name in IGNORED_PY_PARAM_NAMES:
                    continue

                if p_name in path_param_names:
                    path_type_hints[p_name] = _py_type_to_schema(p_type) if p_type else {"type": "string"}
                elif p_type and p_type.strip() in all_models:
                    request_body = all_models[p_type.strip()]
                else:
                    query_params.append(
                        ParameterSpec(
                            name=p_name,
                            location=ParameterLocation.QUERY,
                            required=not has_default,
                            json_schema=_py_type_to_schema(p_type) if p_type else {"type": "string"},
                        )
                    )

        params = _path_param_specs(norm_path, path_type_hints) + query_params
        for method in methods:
            endpoints.append(
                EndpointNode(
                    id=f"{method.value}:{norm_path}",
                    method=method,
                    path=norm_path,
                    auth=auth,
                    parameters=params,
                    request_body_schema=request_body,
                    chaos=_infer_ast_chaos(method, norm_path, handler_name),
                    provenance=SourceProvenance(
                        layer=DiscoveryLayer.TREE_SITTER,
                        file_path=rel_path,
                        line_start=start_line,
                        line_end=end_line,
                        symbol_name=handler_name,
                        confidence=0.9,
                    ),
                )
            )

    return endpoints, file_models


# --- TypeScript / JavaScript (Express) ---


def _ts_type_to_schema(type_text: str) -> dict[str, Any]:
    cleaned = type_text.strip().rstrip(";").strip()
    if cleaned.endswith("[]"):
        return {"type": "array", "items": _ts_type_to_schema(cleaned[:-2])}
    return TS_TYPE_MAP.get(cleaned.lower(), {"type": "string"})


def _extract_ts_interfaces(parsed: ParsedFile) -> dict[str, dict[str, Any]]:
    if parsed.language not in {"typescript", "tsx"}:
        return {}
    models: dict[str, dict[str, Any]] = {}

    def _walk(node: Node) -> None:
        if node.type == "interface_declaration":
            name_node = node.child_by_field_name("name")
            body_node = node.child_by_field_name("body")
            if name_node is not None and body_node is not None:
                props: dict[str, Any] = {}
                required: list[str] = []
                for child in body_node.named_children:
                    if child.type != "property_signature":
                        continue
                    prop_name_node = child.child_by_field_name("name")
                    prop_type_node = child.child_by_field_name("type")
                    if prop_name_node is None:
                        continue
                    prop_name = parsed.node_text(prop_name_node).strip()
                    raw_sig = parsed.node_text(child)
                    is_optional = f"{prop_name}?" in raw_sig
                    if prop_type_node is not None:
                        t_text = parsed.node_text(prop_type_node).lstrip(":").strip()
                        props[prop_name] = _ts_type_to_schema(t_text)
                    else:
                        props[prop_name] = {"type": "string"}
                    if not is_optional:
                        required.append(prop_name)
                schema: dict[str, Any] = {"type": "object", "properties": props}
                if required:
                    schema["required"] = required
                models[parsed.node_text(name_node)] = schema
        for child in node.children:
            _walk(child)

    _walk(parsed.root_node)
    return models



def _infer_express_request_body_schema(
    method: HTTPMethod,
    norm_path: str,
    route_text: str,
    source_lines: list[str],
    start_line: int,
) -> dict[str, Any] | None:
    if method not in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
        return None

    low_path = norm_path.lower()
    # Collect @bodyparam hints from JSDoc block immediately above route
    jsdoc_fields: list[str] = []
    for ln in source_lines[max(0, start_line - 26) : max(0, start_line - 1)]:
        m = re.search(r"@bodyparam\s+([A-Za-z_][\w]*)", ln)
        if m and m.group(1) not in jsdoc_fields:
            jsdoc_fields.append(m.group(1))

    body_keys: list[str] = []
    for k in re.findall(r"\breq\.body\.([A-Za-z_$][\w$]*)", route_text):
        if k not in body_keys:
            body_keys.append(k)

    # Also detect `const { a, b } = req.body`
    for m in re.finditer(r"\{\s*([^}]+)\s*\}\s*=\s*req\.body\b", route_text):
        for raw_part in m.group(1).split(","):
            name = raw_part.split(":")[0].split("=")[0].strip()
            if re.match(r"^[A-Za-z_$][\w$]*$", name) and name not in body_keys:
                body_keys.append(name)

    if not body_keys:
        return None

    envelope_names = {"user", "article", "comment", "post", "item", "product", "order", "profile", "account"}
    if len(body_keys) == 1 and body_keys[0].lower() in envelope_names:
        wrapper = body_keys[0]
        wlow = wrapper.lower()
        inner_props: dict[str, Any] = {}
        for f in jsdoc_fields:
            if f.lower() == wlow:
                continue
            if "list" in f.lower() or "tags" in f.lower():
                inner_props[f] = {"type": "array", "items": {"type": "string"}}
            else:
                inner_props[f] = {"type": "string"}

        if not inner_props:
            if wlow == "user":
                if "login" in low_path:
                    inner_props = {
                        "email": {"type": "string", "format": "email"},
                        "password": {"type": "string"},
                    }
                elif method == HTTPMethod.POST:
                    inner_props = {
                        "email": {"type": "string", "format": "email"},
                        "username": {"type": "string"},
                        "password": {"type": "string"},
                    }
                else:
                    inner_props = {
                        "bio": {"type": "string"},
                        "image": {"type": "string"},
                    }
            elif wlow == "article":
                inner_props = {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "body": {"type": "string"},
                    "tagList": {"type": "array", "items": {"type": "string"}},
                }
            elif wlow == "comment":
                inner_props = {"body": {"type": "string"}}
            else:
                inner_props = {"name": {"type": "string"}, "body": {"type": "string"}}

        return {
            "type": "object",
            "properties": {
                wrapper: {
                    "type": "object",
                    "properties": inner_props,
                    "required": list(inner_props.keys()),
                }
            },
            "required": [wrapper],
        }

    flat_props: dict[str, Any] = {}
    for k in body_keys:
        if "email" in k.lower():
            flat_props[k] = {"type": "string", "format": "email"}
        else:
            flat_props[k] = {"type": "string"}
    return {"type": "object", "properties": flat_props}


def _extract_express_file(
    parsed: ParsedFile,
    rel_path: str,
    parser: ASTParser,
    query_text: str,
) -> tuple[list[EndpointNode], dict[str, dict[str, Any]]]:
    models = _extract_ts_interfaces(parsed)
    matches = parser.query_matches(parsed, query_text)

    # First pass: capture router mount prefixes via app.use('/api/v1', router)
    mount_prefixes: dict[str, str] = {}
    for match in matches:
        method_node = _first(match, "route.method")
        args_node = _first(match, "route.args")
        if method_node is None or args_node is None:
            continue
        if parsed.node_text(method_node) != "use":
            continue
        named = args_node.named_children
        if len(named) >= 2 and named[0].type in {"string", "template_string"} and named[-1].type == "identifier":
            mount_prefixes[parsed.node_text(named[-1])] = _strip_quotes(parsed.node_text(named[0]))

    endpoints: list[EndpointNode] = []
    for match in matches:
        route_node = _first(match, "route.node")
        receiver_node = _first(match, "route.receiver")
        method_node = _first(match, "route.method")
        args_node = _first(match, "route.args")
        if route_node is None or receiver_node is None or method_node is None or args_node is None:
            continue

        method_raw = parsed.node_text(method_node).lower()
        if method_raw not in {"get", "post", "put", "patch", "delete"}:
            continue

        receiver = parsed.node_text(receiver_node)
        if receiver.lower() in NON_EXPRESS_RECEIVERS:
            continue

        named_args = args_node.named_children
        # Express routes always take (path, ...handlers) with path starting with "/"
        if len(named_args) < 2 or named_args[0].type not in {"string", "template_string"}:
            continue

        raw_path = _strip_quotes(parsed.node_text(named_args[0]))
        if not (raw_path.startswith("/") or raw_path == "*"):
            continue

        norm_path = _normalize_route_path(mount_prefixes.get(receiver, ""), raw_path)
        method = HTTPMethod(method_raw.upper())

        middleware_and_handlers = [parsed.node_text(n) for n in named_args[1:]]
        handler_symbol = middleware_and_handlers[-1] if middleware_and_handlers else f"{receiver}.{method_raw}"
        if len(handler_symbol) > 48:
            handler_symbol = f"{receiver}.{method_raw}"

        has_auth = any(
            any(kw in arg.lower() for kw in AUTH_KEYWORDS) for arg in middleware_and_handlers
        )
        auth = (
            AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization")
            if has_auth
            else AuthRequirement(scheme=AuthSchemeType.NONE)
        )
        start_line, end_line = parsed.line_range(route_node)
        if "_src_lines" not in locals():
            _src_lines = parsed.source_bytes.decode("utf-8", errors="ignore").splitlines()
        req_body_schema = _infer_express_request_body_schema(
            method, norm_path, parsed.node_text(route_node), _src_lines, start_line
        )

        endpoints.append(
            EndpointNode(
                id=f"{method.value}:{norm_path}",
                method=method,
                path=norm_path,
                auth=auth,
                parameters=_path_param_specs(norm_path),
                request_body_schema=req_body_schema,
                chaos=_infer_ast_chaos(method, norm_path, handler_symbol),
                provenance=SourceProvenance(
                    layer=DiscoveryLayer.TREE_SITTER,
                    file_path=rel_path,
                    line_start=start_line,
                    line_end=end_line,
                    symbol_name=handler_symbol,
                    confidence=0.9,
                ),
            )
        )

    return endpoints, models


# --- Go (Gin) ---


def _go_type_to_schema(type_text: str) -> dict[str, Any]:
    cleaned = type_text.strip().lstrip("*")
    if cleaned.startswith("[]"):
        return {"type": "array", "items": _go_type_to_schema(cleaned[2:])}
    return GO_TYPE_MAP.get(cleaned, {"type": "string"})


def _extract_go_structs(parsed: ParsedFile, matches: list[dict[str, list[Node]]]) -> dict[str, dict[str, Any]]:
    models: dict[str, dict[str, Any]] = {}
    for match in matches:
        name_node = _first(match, "model.name")
        body_node = _first(match, "model.body")
        if name_node is None or body_node is None:
            continue

        props: dict[str, Any] = {}
        required: list[str] = []
        field_list = next((c for c in body_node.named_children if c.type == "field_declaration_list"), None)
        if field_list is None:
            continue

        for field_decl in field_list.named_children:
            if field_decl.type != "field_declaration":
                continue
            f_name_node = field_decl.child_by_field_name("name")
            f_type_node = field_decl.child_by_field_name("type")
            f_tag_node = field_decl.child_by_field_name("tag")
            if f_name_node is None or f_type_node is None:
                continue

            json_name = parsed.node_text(f_name_node)
            is_omitempty = False
            if f_tag_node is not None:
                tag_match = JSON_TAG_RE.search(parsed.node_text(f_tag_node))
                if tag_match:
                    tag_parts = tag_match.group(1).split(",")
                    if tag_parts[0] == "-":
                        continue
                    if tag_parts[0]:
                        json_name = tag_parts[0]
                    is_omitempty = "omitempty" in tag_parts[1:]

            type_text = parsed.node_text(f_type_node)
            props[json_name] = _go_type_to_schema(type_text)
            if not is_omitempty and not type_text.strip().startswith("*"):
                required.append(json_name)

        schema: dict[str, Any] = {"type": "object", "properties": props}
        if required:
            schema["required"] = required
        models[parsed.node_text(name_node)] = schema
    return models


def _extract_go_file(
    parsed: ParsedFile,
    rel_path: str,
    parser: ASTParser,
    query_text: str,
) -> tuple[list[EndpointNode], dict[str, dict[str, Any]]]:
    matches = parser.query_matches(parsed, query_text)
    models = _extract_go_structs(parsed, matches)

    # Resolve r.Group("/api/v1") chains (including nested groups)
    group_prefixes: dict[str, str] = {}
    for match in matches:
        var_node = _first(match, "group.var")
        parent_node = _first(match, "group.parent")
        method_node = _first(match, "group.method")
        args_node = _first(match, "group.args")
        if var_node is None or parent_node is None or method_node is None or args_node is None:
            continue
        if parsed.node_text(method_node) != "Group":
            continue
        if not args_node.named_children:
            continue
        raw_pref = _strip_quotes(parsed.node_text(args_node.named_children[0]))
        parent_pref = group_prefixes.get(parsed.node_text(parent_node), "")
        group_prefixes[parsed.node_text(var_node)] = _normalize_route_path(parent_pref, raw_pref)

    endpoints: list[EndpointNode] = []
    for match in matches:
        route_node = _first(match, "route.node")
        receiver_node = _first(match, "route.receiver")
        method_node = _first(match, "route.method")
        args_node = _first(match, "route.args")
        if route_node is None or receiver_node is None or method_node is None or args_node is None:
            continue

        method_raw = parsed.node_text(method_node).upper()
        if method_raw not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            continue
        named_args = args_node.named_children
        if not named_args:
            continue
        first_arg_text = parsed.node_text(named_args[0])
        if not (first_arg_text.startswith('"') or first_arg_text.startswith("`")):
            continue

        raw_path = _strip_quotes(first_arg_text)
        receiver = parsed.node_text(receiver_node)
        norm_path = _normalize_route_path(group_prefixes.get(receiver, ""), raw_path)
        method = HTTPMethod(method_raw)

        handler_args = [parsed.node_text(n) for n in named_args[1:]]
        handler_symbol = handler_args[-1] if handler_args else f"{receiver}.{method_raw}"
        has_auth = any(any(kw in arg.lower() for kw in AUTH_KEYWORDS) for arg in handler_args)
        auth = (
            AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization")
            if has_auth
            else AuthRequirement(scheme=AuthSchemeType.NONE)
        )
        start_line, end_line = parsed.line_range(route_node)

        endpoints.append(
            EndpointNode(
                id=f"{method.value}:{norm_path}",
                method=method,
                path=norm_path,
                auth=auth,
                parameters=_path_param_specs(norm_path),
                chaos=_infer_ast_chaos(method, norm_path, handler_symbol),
                provenance=SourceProvenance(
                    layer=DiscoveryLayer.TREE_SITTER,
                    file_path=rel_path,
                    line_start=start_line,
                    line_end=end_line,
                    symbol_name=handler_symbol,
                    confidence=0.9,
                ),
            )
        )

    return endpoints, models






def _resolve_go_gin_func_prefixes(repo_path: Path) -> dict[str, list[tuple[int, int, str]]]:
    """Map rel_go_file -> list of (start_line, end_line, prefix) for funcs receiving a *gin.RouterGroup."""
    go_files: dict[str, str] = {}
    repo_path = Path(repo_path)
    for fp in repo_path.rglob("*.go"):
        rel_obj = fp.relative_to(repo_path)
        if fp.name.endswith("_test.go") or any(part.startswith(".") or part in {"vendor", "node_modules", "testdata"} for part in rel_obj.parts):
            continue
        rel = rel_obj.as_posix()
        try:
            go_files[rel] = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

    func_re = re.compile(
        r'func\s+([A-Za-z_][\w]*)\s*\(\s*[A-Za-z_][\w]*\s+\*?gin\.RouterGroup\s*\)'
    )
    pkg_re = re.compile(r'^\s*package\s+([A-Za-z_][\w]*)', re.MULTILINE)

    func_defs: dict[tuple[str, str], list[tuple[str, int, int]]] = {}
    func_defs_by_name: dict[str, list[tuple[str, int, int]]] = {}

    for rel, txt in go_files.items():
        pm = pkg_re.search(txt)
        pkg = pm.group(1) if pm else ""
        for m in func_re.finditer(txt):
            fn_name = m.group(1)
            brace_open = txt.find("{", m.end())
            if brace_open == -1:
                continue
            depth = 0
            end_pos = len(txt)
            for idx in range(brace_open, len(txt)):
                ch = txt[idx]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end_pos = idx
                        break
            s_line = txt.count("\n", 0, m.start()) + 1
            e_line = txt.count("\n", 0, end_pos) + 1
            func_defs.setdefault((pkg, fn_name), []).append((rel, s_line, e_line))
            func_defs_by_name.setdefault(fn_name, []).append((rel, s_line, e_line))

    group_assign_re = re.compile(
        r'([A-Za-z_][\w]*)\s*:=\s*([A-Za-z_][\w]*)\.Group\(\s*[`"]([^`"]+)[`"]\s*\)'
    )
    call_group_re = re.compile(
        r'(?:([A-Za-z_][\w]*)\.)?([A-Za-z_][\w]*)\(\s*([A-Za-z_][\w]*)\.Group\(\s*[`"]([^`"]+)[`"]\s*\)\s*\)'
    )
    call_var_re = re.compile(
        r'(?:([A-Za-z_][\w]*)\.)?([A-Za-z_][\w]*)\(\s*([A-Za-z_][\w]*)\s*\)'
    )

    file_ranges: dict[str, list[tuple[int, int, str]]] = {}

    def _add(pkg_call: str | None, fn_name: str, pref: str) -> None:
        targets = func_defs.get((pkg_call or "", fn_name)) or func_defs_by_name.get(fn_name) or []
        for target_rel, s_line, e_line in targets:
            entry = (s_line, e_line, pref)
            lst = file_ranges.setdefault(target_rel, [])
            if entry not in lst:
                lst.append(entry)

    for _rel, txt in go_files.items():
        var_prefixes: dict[str, str] = {"r": "", "router": ""}
        for m in group_assign_re.finditer(txt):
            child_var, parent_var, seg = m.group(1), m.group(2), m.group(3)
            var_prefixes[child_var] = _normalize_route_path(var_prefixes.get(parent_var, ""), seg)

        for m in call_group_re.finditer(txt):
            pkg_call, fn_name, parent_var, seg = m.group(1), m.group(2), m.group(3), m.group(4)
            full_pref = _normalize_route_path(var_prefixes.get(parent_var, ""), seg)
            _add(pkg_call, fn_name, full_pref)

        for m in call_var_re.finditer(txt):
            pkg_call, fn_name, arg_var = m.group(1), m.group(2), m.group(3)
            if arg_var in var_prefixes and var_prefixes[arg_var]:
                _add(pkg_call, fn_name, var_prefixes[arg_var])

    return file_ranges


def _endpoint_line_number(ep: EndpointNode) -> int | None:
    prov = getattr(ep, "provenance", None)
    prov_items = prov if isinstance(prov, (list, tuple)) else ([prov] if prov is not None else [])
    for item in prov_items:
        if isinstance(item, dict):
            for attr in ("line_start", "start_line", "line", "line_number"):
                val = item.get(attr)
                if isinstance(val, int) and val > 0:
                    return val
        else:
            for attr in ("line_start", "start_line", "line", "line_number"):
                val = getattr(item, attr, None)
                if isinstance(val, int) and val > 0:
                    return val
    for attr in ("line_start", "start_line", "line_number", "source_line", "line"):
        val = getattr(ep, attr, None)
        if isinstance(val, int) and val > 0:
            return val
    return None

def _resolve_express_file_prefixes(repo_path: Path) -> dict[str, str]:
    """Propagate Express cross-file Router().use('/api', subRouter) mount prefixes."""
    js_exts = (".ts", ".js", ".mts", ".mjs", ".cjs")
    files: dict[str, str] = {}
    for p in repo_path.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in js_exts:
            continue
        rel_obj = p.relative_to(repo_path)
        if set(rel_obj.parts) & {"node_modules", "dist", "build", ".git", ".crucible", "e2e", "coverage"}:
            continue
        rel = rel_obj.as_posix()
        try:
            files[rel] = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

    def _resolve_import(from_rel: str, spec: str) -> str | None:
        if not spec.startswith("."):
            return None
        base = (repo_path / from_rel).parent
        cand = (base / spec).resolve()
        for trial in [cand] + [Path(str(cand) + ext) for ext in js_exts] + [cand / f"index{ext}" for ext in js_exts]:
            try:
                rel = trial.relative_to(repo_path.resolve()).as_posix()
            except Exception:
                continue
            if rel in files:
                return rel
        return None

    # Build directed graph: node -> list[(prefix, target_node)]
    # Node is either a file rel path (default export) or "rel::var"
    edges: dict[str, list[tuple[str, str]]] = {}
    roots: list[tuple[str, str]] = []

    import_re = re.compile(r"""import\s+([A-Za-z_$][\w$]*)\s+from\s+['"]([^'"]+)['"]""")
    req_re = re.compile(r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\(\s*['"]([^'"]+)['"]\s*\)""")
    use_pref_re = re.compile(r"""\.use\(\s*['"]([^'"]+)['"]\s*,\s*([A-Za-z_$][\w$]*)\s*\)""")
    use_bare_re = re.compile(r"""\.use\(\s*([A-Za-z_$][\w$]*)\s*\)""")

    for rel, txt in files.items():
        imports: dict[str, str] = {}
        for m in import_re.finditer(txt):
            target = _resolve_import(rel, m.group(2))
            if target:
                imports[m.group(1)] = target
        for m in req_re.finditer(txt):
            target = _resolve_import(rel, m.group(2))
            if target:
                imports[m.group(1)] = target

        def _node_for(ident: str) -> str:
            return imports.get(ident, f"{rel}::{ident}")

        # Track chained variable declarations: const api = Router().use(a).use(b);
        for m in re.finditer(r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([^;]+);""", txt, re.S):
            var_name, rhs = m.group(1), m.group(2)
            if ".use(" not in rhs:
                continue
            src_node = f"{rel}::{var_name}"
            for um in use_pref_re.finditer(rhs):
                edges.setdefault(src_node, []).append((um.group(1), _node_for(um.group(2))))
            for um in use_bare_re.finditer(rhs):
                edges.setdefault(src_node, []).append(("", _node_for(um.group(1))))

        # Track export default Router().use('/api', api) or module.exports = ...
        for m in re.finditer(r"""(?:export\s+default|module\.exports\s*=)\s*([^;]+);""", txt, re.S):
            rhs = m.group(1)
            if ".use(" in rhs:
                for um in use_pref_re.finditer(rhs):
                    edges.setdefault(rel, []).append((um.group(1), _node_for(um.group(2))))
                    roots.append((um.group(1), _node_for(um.group(2))))
                for um in use_bare_re.finditer(rhs):
                    edges.setdefault(rel, []).append(("", _node_for(um.group(1))))
            else:
                ident = rhs.strip()
                if re.match(r"^[A-Za-z_$][\w$]*$", ident):
                    edges.setdefault(rel, []).append(("", _node_for(ident)))

        # Track direct statements: app.use('/api', routes) or router.use(ctrl)
        for m in re.finditer(r"""([A-Za-z_$][\w$]*)\s*\.use\(\s*['"]([^'"]+)['"]\s*,\s*([A-Za-z_$][\w$]*)\s*\)""", txt):
            owner, pref, child = m.group(1), m.group(2), m.group(3)
            edges.setdefault(f"{rel}::{owner}", []).append((pref, _node_for(child)))
            roots.append((pref, _node_for(child)))
        for m in re.finditer(r"""([A-Za-z_$][\w$]*)\s*\.use\(\s*([A-Za-z_$][\w$]*)\s*\)""", txt):
            owner, child = m.group(1), m.group(2)
            if child in imports:
                edges.setdefault(f"{rel}::{owner}", []).append(("", imports[child]))

    # BFS from all prefixed mount roots to propagate prefixes to controller files
    file_prefixes: dict[str, str] = {}
    queue: list[tuple[str, str]] = list(roots)
    visited: set[tuple[str, str]] = set()
    while queue:
        pref, node = queue.pop(0)
        key = (pref, node)
        if key in visited:
            continue
        visited.add(key)
        if "::" not in node and pref:
            file_prefixes[node] = _normalize_route_path(pref, "")
        for child_pref, nxt in edges.get(node, []):
            combined = _normalize_route_path(pref, child_pref)
            queue.append((combined, nxt))
    return file_prefixes


def extract_api_from_ast(
    repo_path: Path,
    *,
    repo_index: RepoIndex | None = None,
    parser: ASTParser | None = None,
) -> ASTDiscoveryResult:
    """Run Layer 2 static AST extraction across a repository without booting the app."""
    ast_parser = parser or ASTParser()
    idx = repo_index or index_repository(repo_path, parser=ast_parser)
    root = idx.repo_root

    py_query = _load_query("python_fastapi.scm")
    ts_query = _load_query("ts_express.scm")
    go_query = _load_query("go_gin.scm")

    parsed_files: list[tuple[ParsedFile, str]] = []
    for file_path in idx.source_files:
        parsed = ast_parser.parse_file(file_path)
        if parsed is not None:
            parsed_files.append((parsed, file_path.relative_to(root).as_posix()))

    # Pre-pass: collect Python Pydantic models across files so cross-file route imports resolve
    models: dict[str, dict[str, Any]] = {}
    for parsed, _rel in parsed_files:
        if parsed.language == "python":
            py_matches = ast_parser.query_matches(parsed, py_query)
            models.update(_extract_py_models(parsed, py_matches))

    endpoints_by_id: dict[str, EndpointNode] = {}
    for parsed, rel_path in parsed_files:
        if parsed.language == "python":
            eps, file_models = _extract_python_file(parsed, rel_path, ast_parser, py_query, models)
        elif parsed.language in {"javascript", "typescript"} and parsed.path.suffix.lower() != ".jsx":
            if "_express_file_prefixes" not in locals():
                _express_file_prefixes = _resolve_express_file_prefixes(repo_path)
            eps, file_models = _extract_express_file(parsed, rel_path, ast_parser, ts_query)
            _mount_pref = _express_file_prefixes.get(rel_path.replace("\\", "/"), "")
            if _mount_pref:
                for _ep in eps:
                    if not _ep.path.startswith(_mount_pref):
                        _ep.path = _normalize_route_path(_mount_pref, _ep.path)
                        _m_val = _ep.method.value if hasattr(_ep.method, "value") else str(_ep.method)
                        _ep.id = f"{_m_val}:{_ep.path}"
        elif parsed.language == "go":
            if Path(rel_path).name.endswith("_test.go"):
                continue
            if "_go_gin_func_prefixes" not in locals():
                _go_gin_func_prefixes = _resolve_go_gin_func_prefixes(repo_path)
            eps, file_models = _extract_go_file(parsed, rel_path, ast_parser, go_query)
            _ranges = _go_gin_func_prefixes.get(Path(rel_path).as_posix(), [])
            if _ranges:
                expanded_eps: list[EndpointNode] = []
                for _ep in eps:
                    _ln = _endpoint_line_number(_ep)
                    _matched = [pref for s_l, e_l, pref in _ranges if _ln is not None and s_l <= _ln <= e_l]
                    if not _matched:
                        _matched = list(dict.fromkeys(pref for _, _, pref in _ranges))
                    for _gp in _matched:
                        cloned = _ep.model_copy(deep=True)
                        cloned.path = _normalize_route_path(_gp, _ep.path)
                        _m_val = cloned.method.value if hasattr(cloned.method, "value") else str(cloned.method)
                        cloned.id = f"{_m_val}:{cloned.path}"
                        expanded_eps.append(cloned)
                eps = expanded_eps
        else:
            continue

        models.update(file_models)
        for ep in eps:
            endpoints_by_id.setdefault(ep.id, ep)

    return ASTDiscoveryResult(
        endpoints=list(endpoints_by_id.values()),
        models=models,
        detected_languages=idx.detected_languages,
        detected_frameworks=idx.detected_frameworks,
    )