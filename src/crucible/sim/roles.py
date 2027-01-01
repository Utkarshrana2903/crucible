from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from crucible.core.graph_schema import (
    AuthSchemeType,
    CanonicalAPIGraph,
    EdgeType,
    EndpointNode,
    HTTPMethod,
)
from crucible.sim.schemas import (
    ActionMapping,
    RoleCatalog,
    RoleDefinition,
    RoleEvidenceType,
)

# Canonicalize plural/synonym role tokens discovered in paths, tags, or AST dependencies
ROLE_ALIASES: dict[str, str] = {
    "user": "user",
    "users": "user",
    "customer": "customer",
    "customers": "customer",
    "buyer": "buyer",
    "buyers": "buyer",
    "viewer": "viewer",
    "viewers": "viewer",
    "member": "member",
    "members": "member",
    "organizer": "organizer",
    "organizers": "organizer",
    "host": "host",
    "hosts": "host",
    "merchant": "merchant",
    "merchants": "merchant",
    "vendor": "merchant",
    "vendors": "merchant",
    "seller": "seller",
    "sellers": "seller",
    "store_owner": "merchant",
    "partner": "merchant",
    "partners": "merchant",
    "rider": "rider",
    "riders": "rider",
    "driver": "rider",
    "drivers": "rider",
    "courier": "rider",
    "couriers": "rider",
    "delivery_partner": "rider",
    "admin": "admin",
    "admins": "admin",
    "staff": "staff",
    "moderator": "moderator",
    "moderators": "moderator",
}

SPECIALIZED_ROLES: frozenset[str] = frozenset(
    {
        "organizer",
        "host",
        "merchant",
        "seller",
        "rider",
        "admin",
        "staff",
        "moderator",
    }
)

CONSUMER_ROLES: frozenset[str] = frozenset(
    {"user", "customer", "buyer", "viewer", "member"}
)

ROLE_SCHEMA_FIELD_NAMES: tuple[str, ...] = ("role", "account_type", "user_type", "actor_role")

REGISTER_HINTS: tuple[str, ...] = ("/register", "/signup", "/sign-up")
LOGIN_HINTS: tuple[str, ...] = ("/login", "/signin", "/sign-in", "/token", "/authenticate")
PROFILE_HINTS: tuple[str, ...] = ("/auth/me", "/me", "/profile", "/account")
VERSION_SEGMENT_RE = re.compile(r"^(api|v\d+)$", re.IGNORECASE)
PARAM_SEGMENT_RE = re.compile(r"^\{[^}]+\}$")

METHOD_ACTION_VERBS: dict[HTTPMethod, str] = {
    HTTPMethod.GET: "get",
    HTTPMethod.POST: "create",
    HTTPMethod.PUT: "upsert",
    HTTPMethod.PATCH: "update",
    HTTPMethod.DELETE: "delete",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "user": "Authenticated end-user interacting with core application APIs.",
    "customer": "Authenticated customer browsing catalog items and placing transactions.",
    "viewer": "Authenticated viewer browsing content and submitting preferences.",
    "organizer": "Event organizer managing events, schedules, and inventory.",
    "merchant": "Merchant managing storefront catalog, stock, and order fulfillment.",
    "rider": "Delivery rider claiming, picking up, and completing deliveries.",
    "admin": "Administrative actor with elevated management endpoints.",
    "public": "Unauthenticated public visitor accessing open read endpoints.",
}


def _normalize_role_token(raw: str) -> str | None:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", raw.strip().lower()).strip("_")
    if not cleaned:
        return None
    if cleaned in ROLE_ALIASES:
        return ROLE_ALIASES[cleaned]
    return cleaned


def _path_segments(path: str) -> list[str]:
    return [seg for seg in path.strip("/").split("/") if seg]


def _extract_auth_dependency_roles(ep: EndpointNode) -> tuple[list[str], list[str]]:
    """Tier 1: Explicit auth.required_roles + AST handler/file dependency hints."""
    roles: list[str] = []
    details: list[str] = []

    for raw_role in ep.auth.required_roles:
        norm = _normalize_role_token(raw_role)
        if norm and norm not in roles:
            roles.append(norm)
            details.append(f"auth.required_roles contains '{raw_role}'")

    # Inspect AST provenance (symbol name & file path) for specialized role guards/routers
    prov_tokens: list[str] = []
    if ep.provenance.symbol_name:
        prov_tokens.extend(re.split(r"[^a-zA-Z0-9]+", ep.provenance.symbol_name.lower()))
    if ep.provenance.file_path:
        stem = Path(ep.provenance.file_path).stem.lower()
        prov_tokens.extend(re.split(r"[^a-zA-Z0-9]+", stem))

    for tok in prov_tokens:
        norm = ROLE_ALIASES.get(tok)
        if norm in SPECIALIZED_ROLES and norm not in roles:
            roles.append(norm)
            details.append(
                f"AST provenance ({ep.provenance.file_path or ep.provenance.symbol_name}) references '{tok}'"
            )

    return roles, details


def _extract_path_namespace_roles(ep: EndpointNode) -> tuple[list[str], list[str]]:
    """Tier 2: Route path namespace analysis (e.g., /api/v1/merchant/orders)."""
    roles: list[str] = []
    details: list[str] = []

    for seg in _path_segments(ep.path):
        if VERSION_SEGMENT_RE.match(seg) or PARAM_SEGMENT_RE.match(seg):
            continue
        low = seg.lower()
        norm = ROLE_ALIASES.get(low)
        if norm in SPECIALIZED_ROLES and norm not in roles:
            roles.append(norm)
            details.append(f"route path segment '/{seg}' maps to role '{norm}'")

    return roles, details


def _extract_tag_roles(ep: EndpointNode) -> tuple[list[str], list[str]]:
    """Tier 3: OpenAPI tag analysis."""
    roles: list[str] = []
    details: list[str] = []

    for tag in ep.tags:
        for tok in re.split(r"[^a-zA-Z0-9]+", tag.lower()):
            norm = ROLE_ALIASES.get(tok)
            if norm in SPECIALIZED_ROLES and norm not in roles:
                roles.append(norm)
                details.append(f"OpenAPI tag '{tag}' maps to role '{norm}'")

    return roles, details


def _extract_schema_roles(graph: CanonicalAPIGraph) -> dict[str, tuple[str, list[str]]]:
    """Detect shared register endpoints whose request_body_schema exposes a role/account_type field."""
    schema_info: dict[str, tuple[str, list[str]]] = {}

    for ep in graph.endpoints:
        if ep.method != HTTPMethod.POST:
            continue
        low_path = ep.path.lower()
        if not any(hint in low_path for hint in REGISTER_HINTS):
            continue
        if not isinstance(ep.request_body_schema, dict):
            continue
        props = ep.request_body_schema.get("properties")
        if not isinstance(props, dict):
            continue

        for field_name in ROLE_SCHEMA_FIELD_NAMES:
            prop = props.get(field_name)
            if not isinstance(prop, dict):
                continue
            enum_vals = prop.get("enum")
            if isinstance(enum_vals, list) and enum_vals:
                parsed = [
                    norm
                    for val in enum_vals
                    if isinstance(val, str) and (norm := _normalize_role_token(val)) is not None
                ]
                schema_info[ep.id] = (field_name, list(dict.fromkeys(parsed)))
            else:
                schema_info[ep.id] = (field_name, [])
            break

    return schema_info


def _derive_action_id(ep: EndpointNode, existing_ids: set[str]) -> str:
    """Create a clean, deterministic semantic action_id from method + path."""
    segs = [
        seg
        for seg in _path_segments(ep.path)
        if not VERSION_SEGMENT_RE.match(seg)
    ]
    static_segs = [
        re.sub(r"[^a-zA-Z0-9]+", "_", seg.lower()).strip("_")
        for seg in segs
        if not PARAM_SEGMENT_RE.match(seg)
    ]
    static_segs = [s for s in static_segs if s]
    ends_with_param = bool(segs and PARAM_SEGMENT_RE.match(segs[-1]))

    if ep.method == HTTPMethod.GET:
        verb = "view" if ends_with_param else "browse"
    else:
        verb = METHOD_ACTION_VERBS.get(ep.method, ep.method.value.lower())

    if static_segs and static_segs[0] in {"auth", "health"}:
        candidate = "_".join(static_segs)
    elif static_segs:
        # Avoid awkward verb duplication when the final segment is already an action verb
        if static_segs[-1] in {
            "login",
            "register",
            "logout",
            "accept",
            "reject",
            "pack",
            "pickup",
            "deliver",
            "complete",
            "cancel",
            "book",
            "lock",
            "pay",
            "onboarding",
        }:
            candidate = "_".join(static_segs)
        else:
            candidate = f"{verb}_{'_'.join(static_segs)}"
    else:
        candidate = f"{verb}_root"

    candidate = re.sub(r"_+", "_", candidate).strip("_") or "call_endpoint"
    base = candidate
    suffix = 2
    while candidate in existing_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    existing_ids.add(candidate)
    return candidate


def _is_register_endpoint(ep: EndpointNode) -> bool:
    return bool(ep.path.strip("/")) and ep.method == HTTPMethod.POST and any(h in ep.path.lower() for h in REGISTER_HINTS)


def _is_login_endpoint(ep: EndpointNode) -> bool:
    return bool(ep.path.strip("/")) and ep.method == HTTPMethod.POST and any(h in ep.path.lower() for h in LOGIN_HINTS)


def _is_profile_endpoint(ep: EndpointNode) -> bool:
    return bool(ep.path.strip("/")) and ep.method == HTTPMethod.GET and any(ep.path.lower().endswith(h) for h in PROFILE_HINTS)


def _is_delete_account_endpoint(ep: EndpointNode) -> bool:
    low = ep.path.lower()
    return bool(ep.path.strip("/")) and ep.method == HTTPMethod.DELETE and (
        any(low.endswith(h) for h in PROFILE_HINTS) or low.endswith("/users/me")
    )


def infer_role_catalog(
    graph: CanonicalAPIGraph,
    *,
    default_role: str = "user",
) -> RoleCatalog:
    """Infer an evidence-backed RoleCatalog from a Stage 1 CanonicalAPIGraph."""
    register_schema_roles = _extract_schema_roles(graph)

    # Pass 1: Collect direct role evidence per endpoint
    ep_roles: dict[str, list[str]] = {}
    ep_evidence: dict[str, list[RoleEvidenceType]] = {}
    ep_details: dict[str, list[str]] = {}
    ep_confidence: dict[str, float] = {}

    discovered_roles: set[str] = set()
    for _ep_id, (_field, enum_roles) in register_schema_roles.items():
        discovered_roles.update(enum_roles)

    for ep in graph.endpoints:
        roles: list[str] = []
        ev_types: list[RoleEvidenceType] = []
        details: list[str] = []
        conf = 0.0

        dep_roles, dep_details = _extract_auth_dependency_roles(ep)
        if dep_roles:
            for r in dep_roles:
                if r not in roles:
                    roles.append(r)
            ev_types.append(RoleEvidenceType.AUTH_DEPENDENCY)
            details.extend(dep_details)
            conf = max(conf, 0.94 if ep.auth.required_roles else 0.88)

        path_roles, path_details = _extract_path_namespace_roles(ep)
        if path_roles:
            for r in path_roles:
                if r not in roles:
                    roles.append(r)
            ev_types.append(RoleEvidenceType.AST_ROUTE_ANALYSIS)
            details.extend(path_details)
            conf = max(conf, 0.90)

        tag_roles, tag_details = _extract_tag_roles(ep)
        if tag_roles:
            for r in tag_roles:
                if r not in roles:
                    roles.append(r)
            ev_types.append(RoleEvidenceType.OPENAPI_TAG)
            details.extend(tag_details)
            conf = max(conf, 0.82)

        ep_roles[ep.id] = roles
        ep_evidence[ep.id] = ev_types
        ep_details[ep.id] = details
        ep_confidence[ep.id] = conf
        discovered_roles.update(roles)

    # Pass 2: Resource ownership propagation along DataFlowEdges (for write endpoints without explicit role)
    ep_by_id = {ep.id: ep for ep in graph.endpoints}
    for edge in graph.edges:
        if edge.edge_type not in {EdgeType.PRODUCES_VALUE, EdgeType.STATE_PRECONDITION}:
            continue
        src_roles = [r for r in ep_roles.get(edge.source_endpoint_id, []) if r in SPECIALIZED_ROLES]
        tgt_ep = ep_by_id.get(edge.target_endpoint_id)
        if not src_roles or tgt_ep is None or ep_roles.get(tgt_ep.id):
            continue
        # Only propagate exclusive ownership to write/management endpoints, not public reads
        if tgt_ep.chaos.is_write and tgt_ep.auth.scheme != AuthSchemeType.NONE:
            ep_roles[tgt_ep.id] = list(src_roles)
            ep_evidence[tgt_ep.id].extend(
                [RoleEvidenceType.RESOURCE_OWNERSHIP, RoleEvidenceType.API_GRAPH_RELATIONSHIP]
            )
            ep_details[tgt_ep.id].append(
                f"inherited owner role {src_roles} from producer {edge.source_endpoint_id}"
            )
            ep_confidence[tgt_ep.id] = max(ep_confidence[tgt_ep.id], 0.80)

    # Pass 3: Auth-minted relationship (if an endpoint is minted by a role-scoped login endpoint)
    for ep in graph.endpoints:
        if ep_roles[ep.id] or not ep.auth.minted_by_endpoint_id:
            continue
        minter_roles = ep_roles.get(ep.auth.minted_by_endpoint_id, [])
        if minter_roles:
            ep_roles[ep.id] = list(minter_roles)
            ep_evidence[ep.id].append(RoleEvidenceType.API_GRAPH_RELATIONSHIP)
            ep_details[ep.id].append(
                f"auth token minted by {ep.auth.minted_by_endpoint_id} ({minter_roles})"
            )
            ep_confidence[ep.id] = max(ep_confidence[ep.id], 0.85)

    # Determine primary consumer role name
    consumer_candidates = sorted(r for r in discovered_roles if r in CONSUMER_ROLES)
    primary_role = (
        default_role
        if default_role in consumer_candidates or not consumer_candidates
        else consumer_candidates[0]
    )

    has_any_auth_endpoints = any(
        ep.auth.scheme != AuthSchemeType.NONE or _is_login_endpoint(ep) or _is_register_endpoint(ep)
        for ep in graph.endpoints
    )
    if has_any_auth_endpoints or not discovered_roles:
        discovered_roles.add(primary_role)

    all_active_roles = sorted(r for r in discovered_roles if r != "public")

    # Pass 4: Build ActionMappings with fallback assignment and ambiguity flags
    actions: dict[str, ActionMapping] = {}
    used_action_ids: set[str] = set()

    for ep in sorted(graph.endpoints, key=lambda e: (e.path, e.method.value)):
        action_id = _derive_action_id(ep, used_action_ids)
        assigned = list(ep_roles[ep.id])
        ev_types = list(dict.fromkeys(ep_evidence[ep.id]))
        details = list(ep_details[ep.id])
        conf = ep_confidence[ep.id]
        is_public = ep.auth.scheme == AuthSchemeType.NONE

        if not assigned:
            if is_public:
                if _is_register_endpoint(ep) or _is_login_endpoint(ep):
                    assigned = list(all_active_roles)
                    ev_types.append(RoleEvidenceType.API_GRAPH_RELATIONSHIP)
                    details.append("shared authentication bootstrap endpoint")
                    conf = 0.86
                elif not ep.chaos.is_write:
                    assigned = list(all_active_roles)
                    ev_types.append(RoleEvidenceType.AST_ROUTE_ANALYSIS)
                    details.append("public read endpoint accessible across roles")
                    conf = 0.85
                else:
                    assigned = [primary_role]
                    ev_types.append(RoleEvidenceType.API_GRAPH_RELATIONSHIP)
                    details.append("unauthenticated write endpoint defaulted to primary role")
                    conf = 0.65
            else:
                assigned = [primary_role]
                ev_types.append(RoleEvidenceType.AUTH_DEPENDENCY)
                details.append(
                    f"authenticated ({ep.auth.scheme.value}) endpoint with no specialized role -> '{primary_role}'"
                )
                # Slightly lower confidence when multi-role app has an unscoped protected write
                conf = 0.72 if (len(all_active_roles) > 1 and ep.chaos.is_write) else 0.86

        actions[action_id] = ActionMapping(
            action_id=action_id,
            endpoint_id=ep.id,
            method=ep.method,
            path=ep.path,
            roles=list(dict.fromkeys(assigned)),
            is_public=is_public,
            is_write=ep.chaos.is_write,
            confidence=round(conf, 2),
            evidence=ev_types or [RoleEvidenceType.API_GRAPH_RELATIONSHIP],
            evidence_details=details,
            requires_confirmation=(conf < 0.75),
            locked_by_human=False,
        )

    # Pass 5: Assemble RoleDefinitions with register/login/profile/delete endpoints
    register_eps = [ep for ep in graph.endpoints if _is_register_endpoint(ep)]
    login_eps = [ep for ep in graph.endpoints if _is_login_endpoint(ep)]
    profile_eps = [ep for ep in graph.endpoints if _is_profile_endpoint(ep)]
    delete_eps = [ep for ep in graph.endpoints if _is_delete_account_endpoint(ep)]

    def _pick_lifecycle_endpoint(candidates: list[EndpointNode], role_name: str) -> EndpointNode | None:
        # 1. Exact role-scoped endpoint (e.g. /merchant/register)
        for ep in candidates:
            if role_name in ep_roles.get(ep.id, []):
                return ep
        # 2. Shared endpoint (no specialized role attached)
        shared = [ep for ep in candidates if not ep_roles.get(ep.id)]
        if shared:
            return shared[0]
        return candidates[0] if candidates else None

    roles_map: dict[str, RoleDefinition] = {}
    for role_name in all_active_roles:
        role_actions = [a for a in actions.values() if role_name in a.roles]
        reg_ep = _pick_lifecycle_endpoint(register_eps, role_name)
        login_ep = _pick_lifecycle_endpoint(login_eps, role_name)
        profile_ep = _pick_lifecycle_endpoint(profile_eps, role_name)
        del_ep = _pick_lifecycle_endpoint(delete_eps, role_name)

        reg_overrides: dict[str, Any] = {}
        if reg_ep is not None and reg_ep.id in register_schema_roles:
            field_name, enum_roles = register_schema_roles[reg_ep.id]
            if not enum_roles or role_name in enum_roles:
                reg_overrides[field_name] = role_name

        # Aggregate role confidence & evidence from its specialized or owned actions
        evidence_bag: list[RoleEvidenceType] = []
        confs: list[float] = []
        for act in role_actions:
            if len(act.roles) == 1 or not act.is_public:
                confs.append(act.confidence)
                for ev in act.evidence:
                    if ev not in evidence_bag:
                        evidence_bag.append(ev)

        avg_conf = round(sum(confs) / len(confs), 2) if confs else 0.80
        roles_map[role_name] = RoleDefinition(
            name=role_name,
            description=ROLE_DESCRIPTIONS.get(
                role_name, f"Simulated '{role_name}' actor role."
            ),
            register_endpoint_id=reg_ep.id if reg_ep else None,
            login_endpoint_id=login_ep.id if login_ep else None,
            profile_endpoint_id=profile_ep.id if profile_ep else None,
            delete_account_endpoint_id=del_ep.id if del_ep else None,
            registration_payload_overrides=reg_overrides,
            permissions=[a.action_id for a in role_actions],
            endpoint_ids=[a.endpoint_id for a in role_actions],
            confidence=avg_conf,
            evidence=evidence_bag or [RoleEvidenceType.API_GRAPH_RELATIONSHIP],
            locked_by_human=False,
        )

    return RoleCatalog(
        repo_name=graph.metadata.repo_name,
        roles=roles_map,
        actions=actions,
    )


def _merge_human_overrides(
    inferred: RoleCatalog,
    existing: RoleCatalog,
) -> RoleCatalog:
    """Preserve human-locked roles and action overrides when regenerating `.crucible/roles.yaml`."""
    merged_actions = dict(inferred.actions)
    endpoint_to_inferred_key = {a.endpoint_id: key for key, a in inferred.actions.items()}

    for old_key, old_action in existing.actions.items():
        if not old_action.locked_by_human:
            continue
        # Remove auto-generated duplicate if human renamed the action_id for the same endpoint
        dup_key = endpoint_to_inferred_key.get(old_action.endpoint_id)
        if dup_key and dup_key != old_key:
            merged_actions.pop(dup_key, None)

        ev_list = list(old_action.evidence)
        if RoleEvidenceType.HUMAN_OVERRIDE not in ev_list:
            ev_list.append(RoleEvidenceType.HUMAN_OVERRIDE)
        merged_actions[old_key] = old_action.model_copy(
            update={"evidence": ev_list, "requires_confirmation": False}
        )

    merged_roles = dict(inferred.roles)
    for role_name, old_role in existing.roles.items():
        if old_role.locked_by_human:
            ev_list = list(old_role.evidence)
            if RoleEvidenceType.HUMAN_OVERRIDE not in ev_list:
                ev_list.append(RoleEvidenceType.HUMAN_OVERRIDE)
            merged_roles[role_name] = old_role.model_copy(update={"evidence": ev_list})

    # Re-sync permissions & endpoint_ids on non-locked roles from merged_actions
    role_actions_map: dict[str, list[ActionMapping]] = defaultdict(list)
    for act in merged_actions.values():
        for r in act.roles:
            role_actions_map[r].append(act)
            if r not in merged_roles:
                merged_roles[r] = RoleDefinition(
                    name=r,
                    description=ROLE_DESCRIPTIONS.get(r, f"Human-defined '{r}' role."),
                    evidence=[RoleEvidenceType.HUMAN_OVERRIDE],
                    confidence=1.0,
                    locked_by_human=True,
                )

    for role_name, role_def in list(merged_roles.items()):
        if role_def.locked_by_human:
            continue
        acts = role_actions_map.get(role_name, [])
        merged_roles[role_name] = role_def.model_copy(
            update={
                "permissions": [a.action_id for a in acts],
                "endpoint_ids": [a.endpoint_id for a in acts],
            }
        )

    return RoleCatalog(
        repo_name=inferred.repo_name,
        roles=merged_roles,
        actions=merged_actions,
    )


def load_or_infer_role_catalog(
    graph: CanonicalAPIGraph,
    roles_path: Path,
    *,
    default_role: str = "user",
    force_refresh: bool = False,
) -> RoleCatalog:
    """Load `.crucible/roles.yaml` if present, or infer & merge while preserving human overrides."""
    if roles_path.is_file() and not force_refresh:
        return RoleCatalog.load_yaml(roles_path)

    inferred = infer_role_catalog(graph, default_role=default_role)
    if roles_path.is_file():
        existing = RoleCatalog.load_yaml(roles_path)
        catalog = _merge_human_overrides(inferred, existing)
    else:
        catalog = inferred

    catalog.save_yaml(roles_path)
    return catalog


def discover_seeded_credentials(
    repo_path: Path,
    graph: CanonicalAPIGraph | None = None,
) -> dict[str, Any]:
    """Scan common dev seed files (users.csv, data.sql, seed.*) and detect activation-gated /register."""
    import csv as _csv
    import json as _json

    skip_dirs = {".git", "node_modules", "target", "build", "dist", ".venv", "venv", ".crucible", "__pycache__", "bin", "obj"}
    seed_names = {"users.csv", "user.csv", "accounts.csv", "data.sql", "import.sql", "seed.sql", "seed.json", "users.json", "seed.py", "seed.ts", "seed.js"}

    suggestions: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    sources: list[str] = []

    def _add(login: str, email: str, password: str, role_hint: str, source: str) -> None:
        ident = (login or email).strip()
        if not ident or len(ident) > 80:
            return
        key = (ident.lower(), role_hint.lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        entry: dict[str, str] = {"role_hint": role_hint or "user", "source": source}
        if login:
            entry["username"] = login.strip()
        if email:
            entry["email"] = email.strip()
        entry["password"] = password if (password and not password.startswith("$2") and not password.startswith("$argon")) else (login.strip() or "password")
        suggestions.append(entry)

    if repo_path.is_dir():
        for p in repo_path.rglob("*"):
            if len(suggestions) >= 12:
                break
            if any(part in skip_dirs for part in p.parts):
                continue
            if not p.is_file() or p.name.lower() not in seed_names:
                continue
            try:
                if p.stat().st_size > 200_000:
                    continue
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = str(p.relative_to(repo_path))

            if p.suffix.lower() == ".csv":
                first_line = text.splitlines()[0] if text.splitlines() else ""
                delim = ";" if (";" in first_line and "," not in first_line) else ","
                reader = _csv.DictReader(text.splitlines(), delimiter=delim)
                for row in reader:
                    low_row = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
                    login = low_row.get("login") or low_row.get("username") or low_row.get("user_name") or ""
                    email = low_row.get("email") or ""
                    pwd = low_row.get("password") or low_row.get("password_hash") or ""
                    role_h = low_row.get("role") or ("admin" if "admin" in login.lower() or "admin" in email.lower() else "user")
                    if login or email:
                        _add(login, email, pwd, role_h, rel)
                        if rel not in sources:
                            sources.append(rel)

            elif p.suffix.lower() == ".json":
                try:
                    data = _json.loads(text)
                    rows = data if isinstance(data, list) else (data.get("users") if isinstance(data, dict) else [])
                    if isinstance(rows, list):
                        for item in rows[:10]:
                            if isinstance(item, dict):
                                login = str(item.get("username") or item.get("login") or "")
                                email = str(item.get("email") or "")
                                pwd = str(item.get("password") or "")
                                role_h = str(item.get("role") or ("admin" if "admin" in (login + email).lower() else "user"))
                                if login or email:
                                    _add(login, email, pwd, role_h, rel)
                                    if rel not in sources:
                                        sources.append(rel)
                except Exception:
                    pass

            else:
                emails = re.findall(r"[\x27\x22]([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)[\x27\x22]", text)
                for em in emails[:6]:
                    role_h = "admin" if "admin" in em.lower() else "user"
                    login = em.split("@", 1)[0]
                    _add(login, em, "", role_h, rel)
                    if rel not in sources:
                        sources.append(rel)

    activation_eps: list[str] = []
    has_register = False
    if graph is not None:
        for ep in graph.endpoints:
            low_p = ep.path.lower()
            if _is_register_endpoint(ep):
                has_register = True
            if any(tok in low_p for tok in ("/activate", "/verify-email", "/confirm-email", "/email-verification", "/account/verify")):
                activation_eps.append(ep.id)

    return {
        "activation_gated_register": bool(has_register and activation_eps),
        "activation_endpoints": activation_eps,
        "seeded_suggestions": suggestions,
        "seed_sources": sources,
    }
