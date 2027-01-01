from __future__ import annotations

import json

import asyncio
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import yaml
from pydantic import BaseModel, Field

from crucible.compiler.journey_builder import synthesize_value_from_schema
from crucible.core.graph_schema import (
    CanonicalAPIGraph,
    EdgeType,
    EndpointNode,
    HTTPMethod,
    ParameterLocation,
)
from crucible.core.trace_schema import HTTPTraceEvent
from crucible.engine.http_tools import CrucibleHTTPToolkit
from crucible.sim.policy import (
    BehavioralPolicyEngine,
    extract_catalog_items,
    extract_item_id,
)
from crucible.sim.population import ActorSession
from crucible.sim.schemas import (
    ActionMapping,
    RoleCatalog,
    WorkflowDefinition,
    WorkflowStepSpec,
    WorldEvent,
)
from crucible.sim.world_bus import WorldBus
from crucible.verifier.invariant_runner import UnsafeExpressionError, safe_eval_expression

ID_FIELD_HINTS: tuple[str, ...] = (
    "movie_id",
    "event_id",
    "merchant_id",
    "menu_item_id",
    "rider_id",
    "zone_id",
    "show_id",
    "store_id",
    "product_id",
    "sku_id",
    "order_id",
    "delivery_id",
    "booking_id",
    "seat_id",
    "item_id",
    "id",
)

RATING_FIELD_HINTS: frozenset[str] = frozenset({"rating", "score", "stars", "vote"})
QUANTITY_FIELD_HINTS: frozenset[str] = frozenset({"quantity", "qty", "seats", "seat_count", "ticket_count", "count"})
REVIEW_FIELD_HINTS: frozenset[str] = frozenset(
    {"review", "review_text", "review_body", "review_content", "comment", "notes", "content", "body", "text", "feedback"}
)
PAGINATION_PAGE_NAMES: frozenset[str] = frozenset({"page", "page_num", "page_number"})
PAGINATION_OFFSET_NAMES: frozenset[str] = frozenset({"offset", "skip"})
PAGINATION_SIZE_NAMES: frozenset[str] = frozenset({"limit", "page_size", "per_page"})
SORT_PARAM_NAMES: frozenset[str] = frozenset({"sort", "sort_by", "order_by"})
FILTER_TAG_PARAM_NAMES: frozenset[str] = frozenset({"genre", "category", "tag"})
TOTAL_COUNT_KEYS: tuple[str, ...] = ("total", "total_items", "total_count", "total_results")
SIMPLE_ALT_PATTERN_RE = re.compile(r"^\^?\(([a-zA-Z0-9_\-|]+)\)\$?$")
AUTH_OR_HEALTH_PREFIXES: tuple[str, ...] = ("/auth", "/login", "/register", "/health", "/ready", "/metrics", "/media/", "/proxy/", "/static/", "/assets/", "/activate", "/authenticate", "/verify", "/confirm", "/reset-password", "/reset_password", "/forgot-password", "/change-password", "/account/reset",)
CATALOG_READ_PRIORITY: tuple[str, ...] = ("/movies", "/products", "/stores", "/shows", "/catalog", "/items", "/events")
CORE_WRITE_PRIORITY: tuple[str, ...] = ("/ratings", "/reviews", "/bookings", "/orders", "/cart", "/watchlist")
VERSION_SEG_RE = re.compile(r"^(api|v\d+)$", re.IGNORECASE)
PARAM_SEG_RE = re.compile(r"^\{[^}]+\}$")


class WorkflowStepResult(BaseModel):
    """Outcome of executing one declarative workflow step for one actor."""

    step_id: str
    role: str
    action: str
    endpoint_id: str | None = None
    succeeded: bool = False
    skipped: bool = False
    status_code: int | None = None
    attempts: int = 0
    error: str | None = None
    hook_passed: bool | None = None
    consumed_event_id: str | None = None
    emitted_event_id: str | None = None


class WorkflowExecutionResult(BaseModel):
    """Summary of one actor's execution of its role steps in a workflow."""

    workflow_id: str
    actor_id: str
    role: str
    succeeded: bool = False
    abandoned: bool = False
    step_results: list[WorkflowStepResult] = Field(default_factory=list)
    hook_failures: list[str] = Field(default_factory=list)


class WorkflowCatalog(BaseModel):
    """Collection of declarative workflows serialized to `.crucible/workflows.yaml`."""

    schema_version: str = "1.0.0"
    repo_name: str
    workflows: list[WorkflowDefinition] = Field(default_factory=list)

    def get_workflow(self, workflow_id: str) -> WorkflowDefinition | None:
        for wf in self.workflows:
            if wf.id == workflow_id:
                return wf
        return None

    def save_yaml(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    @classmethod
    def load_yaml(cls, path: Path) -> WorkflowCatalog:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid workflows.yaml format at {path}")
        return cls.model_validate(raw)


def _singularize_resource(segment: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", segment.lower()).strip("_")
    if clean.endswith("ies") and len(clean) > 4:
        return clean[:-3] + "y"
    if clean.endswith("s") and len(clean) > 2 and not clean.endswith("ss"):
        return clean[:-1]
    return clean


_IE_PLURAL_STEMS: frozenset[str] = frozenset(
    {"movies", "cookies", "calories", "brownies", "smoothies", "selfies", "zombies", "series"}
)


def _resource_id_key_for_path(path: str) -> str | None:
    segments = [s.lower() for s in path.strip("/").split("/") if s and not s.startswith("{")]
    filtered = [s for s in segments if s not in {"api", "v1", "v2", "v3"}]
    if not filtered:
        return None
    seg = filtered[-1].replace("-", "_")
    if seg in _IE_PLURAL_STEMS:
        singular = seg if seg == "series" else seg[:-1]
    elif seg.endswith("ies") and len(seg) > 3:
        singular = seg[:-3] + "y"
    elif seg.endswith("s") and not seg.endswith("ss") and len(seg) > 1:
        singular = seg[:-1]
    else:
        singular = seg
    return f"{singular}_id"




def _extract_schema_choices(schema: dict[str, Any] | None) -> list[str]:
    if not isinstance(schema, dict):
        return []
    enum_vals = schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        return [str(v) for v in enum_vals if v is not None]
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        m = SIMPLE_ALT_PATTERN_RE.match(pattern.strip())
        if m:
            return [part for part in m.group(1).split("|") if part]
    return []


def _is_auth_or_health_path(path: str) -> bool:
    low = path.lower()
    return any(tok in low for tok in AUTH_OR_HEALTH_PREFIXES)


def synthesize_default_workflows(
    graph: CanonicalAPIGraph,
    role_catalog: RoleCatalog,
) -> WorkflowCatalog:
    """Auto-synthesize grounded default WorkflowDefinitions from api_graph.json + roles.yaml."""
    workflows: list[WorkflowDefinition] = []
    ep_by_id = {ep.id: ep for ep in graph.endpoints}

    def _priority_rank(act: ActionMapping, keywords: tuple[str, ...]) -> tuple[int, int, str]:
        low = act.path.lower()
        for idx_k, kw in enumerate(keywords):
            if kw in low:
                # Prefer direct single-item writes over bulk/onboarding variants within the same bucket
                secondary = 1 if ("onboarding" in low or "batch" in low or "bulk" in low) else 0
                return (idx_k, secondary, low)
        return (len(keywords), 0, low)

    for role_name, role_def in role_catalog.roles.items():
        _diag_suffixes = ("/ping", "/test", "/health", "/healthz", "/ready", "/readyz", "/metrics", "/status")
        _all_role_actions = [
            act
            for act in role_catalog.actions_for_role(role_name)
            if not _is_auth_or_health_path(act.path)
        ]
        _domain_actions = [
            act
            for act in _all_role_actions
            if act.path.strip("/")
            and not any(act.path.lower().rstrip("/").endswith(suf) for suf in _diag_suffixes)
        ]
        role_actions = _domain_actions or _all_role_actions
        if not role_actions:
            continue

        list_reads: list[ActionMapping] = []
        detail_reads: list[ActionMapping] = []
        writes: list[ActionMapping] = []
        refresh_reads: list[ActionMapping] = []

        for act in role_actions:
            ep = ep_by_id.get(act.endpoint_id)
            if ep is None:
                continue
            has_path_param = any(p.location == ParameterLocation.PATH for p in ep.parameters) or "{" in ep.path
            if ep.method == HTTPMethod.GET:
                if "recommend" in ep.path.lower() or "feed" in ep.path.lower():
                    refresh_reads.append(act)
                elif has_path_param:
                    detail_reads.append(act)
                else:
                    list_reads.append(act)
            elif ep.method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
                writes.append(act)

        list_reads.sort(key=lambda a: _priority_rank(a, CATALOG_READ_PRIORITY))
        primary_list_prefix = (list_reads[0].path.rstrip("/") + "/") if list_reads else ""
        detail_reads.sort(
            key=lambda a: (
                0 if (primary_list_prefix and a.path.startswith(primary_list_prefix)) else 1,
                0 if not any(t in a.path.lower() for t in ("/similar", "/related", "/recommend")) else 1,
                0 if a.path.rstrip("/").endswith("}") else 1,
                len(a.path.strip("/").split("/")),
                a.path.lower(),
            )
        )
        writes.sort(key=lambda a: _priority_rank(a, CORE_WRITE_PRIORITY))

        # Select up to 3 writes from distinct priority buckets (e.g. ratings + reviews + watchlist)
        selected_writes: list[ActionMapping] = []
        seen_buckets: set[int] = set()
        for act in writes:
            bucket_idx = _priority_rank(act, CORE_WRITE_PRIORITY)[0]
            if bucket_idx < len(CORE_WRITE_PRIORITY):
                if bucket_idx in seen_buckets:
                    continue
                seen_buckets.add(bucket_idx)
            selected_writes.append(act)
            if len(selected_writes) >= 3:
                break
        if len(selected_writes) < 2:
            for act in writes:
                if act not in selected_writes:
                    selected_writes.append(act)
                if len(selected_writes) >= 2:
                    break

        steps: list[WorkflowStepSpec] = []
        idx = 1

        # 1. Browse catalog/list endpoint first to ground actor memory in live items
        for act in list_reads[:2]:
            steps.append(
                WorkflowStepSpec(
                    step_id=f"s{idx}_{act.action_id}",
                    role=role_name,
                    action=act.action_id,
                    expected_statuses=[200],
                    on_failure="skip",
                )
            )
            idx += 1

        # 2a. Top-level POST creates before detail reads so empty DBs seed a live item
        create_writes = [
            act
            for act in selected_writes
            if (
                ep_by_id.get(act.endpoint_id) is not None
                and ep_by_id[act.endpoint_id].method == HTTPMethod.POST
                and "{" not in act.path
            )
        ]
        item_writes = [act for act in selected_writes if act not in create_writes]

        for act in create_writes:
            steps.append(
                WorkflowStepSpec(
                    step_id=f"s{idx}_{act.action_id}",
                    role=role_name,
                    action=act.action_id,
                    expected_statuses=[200, 201, 204],
                    on_failure="skip",
                )
            )
            idx += 1

        # 2b. Optional detail view on selected/created item
        if detail_reads:
            _prior_prefixes = [
                (role_catalog.actions[s.action].path.rstrip("/") + "/")
                for s in steps
                if s.action in role_catalog.actions
            ]
            act = (
                next((d for d in detail_reads if any(d.path.startswith(pref) for pref in _prior_prefixes)), None)
                if _prior_prefixes
                else detail_reads[0]
            )
            if act is not None:
                steps.append(
                    WorkflowStepSpec(
                        step_id=f"s{idx}_{act.action_id}",
                        role=role_name,
                        action=act.action_id,
                        expected_statuses=[200],
                        on_failure="skip",
                    )
                )
                idx += 1

        # 3. Remaining item-scoped write actions across distinct domain buckets
        for act in item_writes:
            steps.append(
                WorkflowStepSpec(
                    step_id=f"s{idx}_{act.action_id}",
                    role=role_name,
                    action=act.action_id,
                    expected_statuses=[200, 201, 204],
                    on_failure="skip",
                )
            )
            idx += 1

        # 4. Refresh personalized feed/recommendations if discovered
        for act in refresh_reads[:1]:
            steps.append(
                WorkflowStepSpec(
                    step_id=f"s{idx}_{act.action_id}",
                    role=role_name,
                    action=act.action_id,
                    expected_statuses=[200],
                    on_failure="skip",
                )
            )
            idx += 1

        if steps:
            workflows.append(
                WorkflowDefinition(
                    id=f"wf_{role_name}_core",
                    name=f"{role_name.title()} Core Journey",
                    description=f"Auto-synthesized grounded workflow for role '{role_name}'.",
                    roles=[role_name],
                    steps=steps,
                    approved=True,
                )
            )

    # Also synthesize a cross-role workflow if DataFlowEdges connect distinct specialized roles
    action_by_ep = {act.endpoint_id: act for act in role_catalog.actions.values()}
    cross_steps: list[WorkflowStepSpec] = []
    cross_roles: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    step_num = 1

    for edge in graph.edges:
        if edge.edge_type not in {EdgeType.PRODUCES_VALUE, EdgeType.STATE_PRECONDITION}:
            continue
        src_act = action_by_ep.get(edge.source_endpoint_id)
        tgt_act = action_by_ep.get(edge.target_endpoint_id)
        if src_act is None or tgt_act is None:
            continue
        if _is_auth_or_health_path(src_act.path) or _is_auth_or_health_path(tgt_act.path):
            continue
        src_role = src_act.roles[0] if src_act.roles else None
        tgt_role = tgt_act.roles[0] if tgt_act.roles else None
        if not src_role or not tgt_role or src_role == tgt_role:
            continue
        if (src_act.action_id, tgt_act.action_id) in seen_pairs:
            continue
        seen_pairs.add((src_act.action_id, tgt_act.action_id))

        event_name = f"{src_act.action_id}_completed"
        cross_steps.append(
            WorkflowStepSpec(
                step_id=f"cx{step_num}_{src_act.action_id}",
                role=src_role,
                action=src_act.action_id,
                emits_event=event_name,
                expected_statuses=[200, 201, 204],
                on_failure="abort",
            )
        )
        step_num += 1
        cross_steps.append(
            WorkflowStepSpec(
                step_id=f"cx{step_num}_{tgt_act.action_id}",
                role=tgt_role,
                action=tgt_act.action_id,
                waits_for_event=event_name,
                expected_statuses=[200, 201, 204],
                on_failure="abort",
            )
        )
        step_num += 1
        for r in (src_role, tgt_role):
            if r not in cross_roles:
                cross_roles.append(r)

    if cross_steps:
        workflows.append(
            WorkflowDefinition(
                id="wf_cross_role_handoff",
                name="Cross-Role State Handoff",
                description="Auto-synthesized cross-role workflow connected via WorldBus events.",
                roles=cross_roles,
                steps=cross_steps,
                approved=True,
            )
        )

    return WorkflowCatalog(repo_name=graph.metadata.repo_name, workflows=workflows)



def load_or_synthesize_workflows(
    graph: CanonicalAPIGraph,
    role_catalog: RoleCatalog,
    workflows_path: Path,
    *,
    force_refresh: bool = False,
) -> WorkflowCatalog:
    """Load `.crucible/workflows.yaml` if present, otherwise synthesize and save defaults."""
    if workflows_path.is_file() and not force_refresh:
        return WorkflowCatalog.load_yaml(workflows_path)
    catalog = synthesize_default_workflows(graph, role_catalog)
    catalog.save_yaml(workflows_path)
    return catalog


class WorkflowEngine:
    """Executes declarative single- and multi-role workflows through real target APIs."""

    def __init__(
        self,
        *,
        graph: CanonicalAPIGraph,
        role_catalog: RoleCatalog,
        toolkit: CrucibleHTTPToolkit,
        policy: BehavioralPolicyEngine,
        world_bus: WorldBus,
        intelligence: Any | None = None,
        reauth_callback: Any | None = None,
            contention_pool_size: int = 0,
    ) -> None:
        self.graph = graph
        self.role_catalog = role_catalog
        self.toolkit = toolkit
        self.policy = policy
        self.world_bus = world_bus
        self.intelligence = intelligence
        self.reauth_callback = reauth_callback
        self._catalog_totals: dict[tuple[str, str], int] = {}
        self._taxonomy_counts: dict[str, tuple[str, int]] = {}
        self.contention_pool_size = max(0, int(contention_pool_size))
        self._hot_entity_pool: dict[str, list[Any]] = {}

    def _resolve_action_and_endpoint(
        self,
        step: WorkflowStepSpec,
    ) -> tuple[ActionMapping | None, EndpointNode | None]:
        action = self.role_catalog.actions.get(step.action)
        if action is not None:
            return action, self.graph.get_endpoint(action.endpoint_id)

        # Fallback: allow specifying endpoint_id directly in step.action
        ep = self.graph.get_endpoint(step.action)
        if ep is not None:
            for mapped in self.role_catalog.actions.values():
                if mapped.endpoint_id == ep.id:
                    return mapped, ep
            return None, ep
        return None, None

    def _build_eval_context(
        self,
        session: ActorSession,
        *,
        consumed_event: WorldEvent | None = None,
        http_event: HTTPTraceEvent | None = None,
    ) -> dict[str, Any]:
        ctx: dict[str, Any] = {
            "vars": dict(session.memory.variables),
            "actor": {
                "actor_id": session.actor_id,
                "index": int(session.actor_id.rsplit("_", 1)[-1]) if session.actor_id.rsplit("_", 1)[-1].isdigit() else 0,
                "role": session.role,
                "persona_id": session.record.persona_id,
                "traits": dict(session.record.traits),
                "preferences": dict(session.record.preferences),
            },
            "selected_item": session.memory.get_var("selected_item"),
            "event": consumed_event.model_dump() if consumed_event is not None else {},
            "event_payload": dict(consumed_event.payload) if consumed_event is not None else {},
        }
        if http_event is not None:
            ctx["status"] = http_event.status_code
            ctx["body"] = http_event.response_body
            ctx["latency_ms"] = http_event.latency_ms
        return ctx

    def _lookup_live_value(
        self,
        field_name: str,
        session: ActorSession,
        consumed_event: WorldEvent | None,
    ) -> Any:
        snake_name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field_name)
        snake_name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", snake_name).lower()
        candidates = (field_name,) if snake_name == field_name else (field_name, snake_name)
        is_id_field = any(c.endswith("_id") or c == "id" for c in candidates)

        # 1. Consumed WorldEvent payload takes highest precedence (cross-role handoff!)
        if consumed_event is not None:
            for cand in candidates:
                if cand in consumed_event.payload:
                    return consumed_event.payload[cand]

        # 2. Actor session memory
        for cand in candidates:
            if session.memory.has_var(cand):
                return session.memory.get_var(cand)

        # 3. Selected live catalog item
        selected = session.memory.get_var("selected_item")
        if isinstance(selected, dict):
            for cand in candidates:
                if cand in selected and selected[cand] is not None:
                    return selected[cand]
            if is_id_field:
                item_id = extract_item_id(selected)
                if item_id is not None:
                    return item_id

        # 4. Generic fallback from consumed event or memory selected_item_id
        if is_id_field:
            if consumed_event is not None and consumed_event.payload.get("id") is not None:
                return consumed_event.payload["id"]
            if session.memory.has_var("selected_item_id"):
                return session.memory.get_var("selected_item_id")

        return None

    def _coerce_type(self, value: Any, prop_schema: dict[str, Any] | None) -> Any:
        if not isinstance(prop_schema, dict) or value is None:
            return value
        target_type = prop_schema.get("type")
        try:
            if target_type == "integer" and not isinstance(value, bool):
                return int(value)
            if target_type == "number" and not isinstance(value, bool):
                return float(value)
            if target_type == "string" and not isinstance(value, str):
                return str(value)
        except (TypeError, ValueError):
            return value
        return value

    async def _bind_schema_object(
        self,
        schema: dict[str, Any],
        session: ActorSession,
        consumed_event: WorldEvent | None,
    ) -> dict[str, Any]:
        base = synthesize_value_from_schema(schema)
        body: dict[str, Any] = dict(base) if isinstance(base, dict) else {}
        props = schema.get("properties")
        if not isinstance(props, dict):
            return body

        selected = session.memory.get_var("selected_item")
        selected_dict = selected if isinstance(selected, dict) else {}
        last_rating = float(session.memory.get_var("last_rating", 4.0))

        # Order fields so ratings are computed before review text fields in the same payload
        ordered_items = sorted(
            props.items(),
            key=lambda kv: 0 if kv[0].lower() in RATING_FIELD_HINTS else (2 if kv[0].lower() in REVIEW_FIELD_HINTS else 1),
        )

        for field_name, prop_schema in ordered_items:
            low = field_name.lower()
            p_schema = prop_schema if isinstance(prop_schema, dict) else {}

            if p_schema.get("type") == "object" and isinstance(p_schema.get("properties"), dict):
                body[field_name] = await self._bind_schema_object(p_schema, session, consumed_event)
                continue

            # Unique per-call idempotency keys (e.g. holds, payments, orders)
            if low in {"idempotency_key", "idempotencykey", "client_request_id"}:
                body[field_name] = f"crucible-{session.actor_id}-{uuid4().hex[:14]}"
                continue

            if low in {"latitude", "delivery_lat", "lat"}:
                rng = self.policy._get_rng(session.record)
                base_lat = selected_dict.get("latitude") or session.memory.get_var("latitude") or 28.6768
                try:
                    body[field_name] = round(float(base_lat) + rng.uniform(-0.02, 0.02), 6)
                except (TypeError, ValueError):
                    body[field_name] = 28.6768
                continue

            if low in {"longitude", "delivery_lng", "lng", "lon"}:
                rng = self.policy._get_rng(session.record)
                base_lng = selected_dict.get("longitude") or session.memory.get_var("longitude") or 77.4436
                try:
                    body[field_name] = round(float(base_lng) + rng.uniform(-0.02, 0.02), 6)
                except (TypeError, ValueError):
                    body[field_name] = 77.4436
                continue

            if low in {"delivery_address", "address"} and p_schema.get("type") in {"string", None}:
                rng = self.policy._get_rng(session.record)
                city = selected_dict.get("city") or "Ghaziabad"
                sector = rng.randint(1, 24)
                flat = rng.randint(101, 908)
                body[field_name] = f"Flat {flat}, Tower {rng.choice(['A','B','C','D'])}, Sector {sector}, {city}"
                continue

            if low == "zone_id":
                zval = (
                    (consumed_event.payload.get("zone_id") if consumed_event else None)
                    or selected_dict.get("zone_id")
                    or session.memory.get_var("zone_id")
                )
                if zval is not None:
                    body[field_name] = str(zval)
                    continue

            # Nested list of objects OR arrays of live sub-resource IDs (e.g. event_seat_ids, item_ids)
            if p_schema.get("type") == "array" and isinstance(p_schema.get("items"), dict):
                item_schema = p_schema["items"]
                if item_schema.get("type") == "object":
                    item_props = item_schema.get("properties") if isinstance(item_schema.get("properties"), dict) else {}
                    rel_id_keys = [k for k in item_props if k.lower().endswith("_id")]
                    rel_pool = (
                        session.memory.get_var("last_related_items")
                        or session.memory.get_var("menu_items")
                        or []
                    )
                    if rel_id_keys and isinstance(rel_pool, list) and rel_pool and isinstance(rel_pool[0], dict):
                        avail = [
                            it for it in rel_pool
                            if it.get("is_available", True) is not False
                            and str(it.get("status", "available")).lower() not in {"unavailable", "sold_out", "inactive", "closed"}
                        ] or list(rel_pool)
                        rng = self.policy._get_rng(session.record)
                        min_n = int(p_schema.get("minItems") or 1)
                        max_n = min(3, int(p_schema.get("maxItems") or 3), len(avail))
                        k = rng.randint(min(min_n, max_n), max(1, max_n))
                        picked_items = rng.sample(avail, k)
                        bound_list: list[dict[str, Any]] = []
                        for pit in picked_items:
                            obj = await self._bind_schema_object(item_schema, session, consumed_event)
                            pid = extract_item_id(pit)
                            if pid is not None:
                                for rk in rel_id_keys:
                                    rlow = rk.lower()
                                    if pit.get(rk) is not None:
                                        obj[rk] = self._coerce_type(pit[rk], item_props.get(rk, {}))
                                    elif rlow not in {"merchant_id", "store_id", "user_id", "customer_id"}:
                                        obj[rk] = self._coerce_type(pid, item_props.get(rk, {}))
                            bound_list.append(obj)
                        body[field_name] = bound_list
                        continue
                    body[field_name] = [await self._bind_schema_object(item_schema, session, consumed_event)]
                    continue
                if low.endswith("_ids") or low in {"ids", "seats", "seat_ids"}:
                    pool = session.memory.get_var("last_related_items") or session.memory.get_var("last_catalog") or []
                    if isinstance(pool, list) and pool and isinstance(pool[0], dict):
                        has_status = any(isinstance(it.get("status"), str) for it in pool[:10])
                        avail_pool = (
                            [it for it in pool if str(it.get("status", "")).lower() in {"available", "open", "active", "in_stock"}]
                            if has_status
                            else list(pool)
                        )
                        singular_key = low[:-1] if low.endswith("s") else low
                        tried = set(session.memory.get_var("attempted_sub_ids", []))
                        cand_ids: list[Any] = []
                        for it in avail_pool:
                            cid = it.get(singular_key) if it.get(singular_key) is not None else extract_item_id(it)
                            if cid is not None and cid not in tried:
                                cand_ids.append(self._coerce_type(cid, item_schema))
                        if not cand_ids:
                            for it in avail_pool:
                                cid = it.get(singular_key) if it.get(singular_key) is not None else extract_item_id(it)
                                if cid is not None:
                                    cand_ids.append(self._coerce_type(cid, item_schema))
                        if cand_ids:
                            rng = self.policy._get_rng(session.record)
                            min_n = int(p_schema.get("minItems") or 1)
                            max_n = min(3, int(p_schema.get("maxItems") or 3), len(cand_ids))
                            k = rng.randint(min(min_n, max_n), max(1, max_n))
                            picked = rng.sample(cand_ids, k)
                            tried.update(picked)
                            session.memory.set_var("attempted_sub_ids", list(tried))
                            body[field_name] = picked
                            continue

            # Policy-driven ratings
            if low in RATING_FIELD_HINTS and p_schema.get("type") in {"number", "integer", None}:
                min_r = float(p_schema.get("minimum", 1.0))
                max_r = float(p_schema.get("maximum", 5.0))
                step = 1.0 if p_schema.get("type") == "integer" else 0.5
                dec = self.policy.choose_rating(
                    session.record,
                    selected_dict,
                    min_rating=min_r,
                    max_rating=max_r,
                    step=step,
                )
                last_rating = float(dec.value)
                session.memory.set_var("last_rating", last_rating)
                body[field_name] = self._coerce_type(dec.value, p_schema)
                continue

            # Policy-driven quantities / ticket counts
            if low in QUANTITY_FIELD_HINTS and p_schema.get("type") in {"integer", "number", None}:
                min_q = int(p_schema.get("minimum", 1))
                max_q = int(min(p_schema.get("maximum", 4), 6))
                dec = self.policy.choose_quantity(
                    session.record,
                    selected_dict,
                    min_qty=max(1, min_q),
                    max_qty=max(1, max_q),
                )
                body[field_name] = self._coerce_type(dec.value, p_schema)
                continue

            # Policy-driven review / comment text grounded in selected item metadata & rating
            if low in REVIEW_FIELD_HINTS and p_schema.get("type") in {"string", None}:
                if self.intelligence is not None:
                    dec = await self.intelligence.generate_review_text(session.record, selected_dict, last_rating)
                else:
                    dec = self.policy.generate_review_text(session.record, selected_dict, last_rating)
                body[field_name] = dec.value
                rev_title = dec.metadata.get("review_title") if isinstance(dec.metadata, dict) else None
                if rev_title:
                    for h_field in ("title", "headline", "subject", "summary"):
                        if h_field in props and h_field != field_name:
                            body[h_field] = str(rev_title)[:120]
                continue

            # Live IDs & cross-role payload bindings
            live_val = self._lookup_live_value(field_name, session, consumed_event)
            if live_val is not None:
                body[field_name] = self._coerce_type(live_val, p_schema)
                continue

            # Seeded enum variation (e.g. watchlist planned/watched, event click/detail_view/dismiss/impression)
            enum_choices = _extract_schema_choices(p_schema)
            if enum_choices:
                body[field_name] = self.policy._get_rng(session.record).choice(enum_choices)
                continue

        # Per-actor entropy for generic sample placeholders (prevents unique-constraint races)
        for _k, _v in list(body.items()):
            _ps = props.get(_k) if isinstance(props.get(_k), dict) else {}
            if _ps.get('enum'):
                continue
            _ml = _ps.get('maxLength')
            if isinstance(_v, str) and (_v == 'sample' or _v.startswith('sample_')):
                _u = f'{_v}_{session.actor_id}_{uuid4().hex[:6]}'
                if isinstance(_ml, int) and _ml > 0 and len(_u) > _ml:
                    _u = _u[:_ml]
                body[_k] = _u
            elif isinstance(_v, list) and _v and all(isinstance(_x, str) for _x in _v):
                _is = _ps.get('items') if isinstance(_ps.get('items'), dict) else {}
                if not _is.get('enum'):
                    body[_k] = [
                        f'{_x}_{session.actor_id}_{uuid4().hex[:6]}' if (_x == 'sample' or _x.startswith('sample_')) else _x
                        for _x in _v
                    ]
        return body


    def _remember_entity_keys(
        self,
        ep: EndpointNode,
        session: ActorSession,
        obj: dict[str, Any],
        emitted_payload: dict[str, Any],
    ) -> None:
        """Persist natural path keys (login/slug/username/code) and full entity state for follow-up PUT/PATCH."""
        for nat_key in ("login", "username", "slug", "code", "handle"):
            val = obj.get(nat_key)
            if isinstance(val, str) and val.strip():
                session.memory.set_var(nat_key, val.strip())
                emitted_payload.setdefault(nat_key, val.strip())
        res_key = _resource_id_key_for_path(ep.path)
        if res_key:
            session.memory.set_var(f"last_entity::{res_key}", dict(obj))

    def _normalize_mutation_body(
        self,
        ep: EndpointNode,
        session: ActorSession,
        path_params: dict[str, Any],
        body: Any,
        consumed_event: WorldEvent | None,
    ) -> Any:
        """Keep POST creates free of server-generated IDs/fake FKs and preserve real fields on PUT/PATCH."""
        if not isinstance(body, dict):
            return body
        schema = ep.request_body_schema if isinstance(ep.request_body_schema, dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
        res_key = _resource_id_key_for_path(ep.path)
        event_payload = consumed_event.payload if consumed_event is not None else {}

        def _is_fk_stub_value(fname: str, val: Any) -> bool:
            if fname.lower() in {"items", "lines", "entries", "seats", "order_items", "line_items"}:
                return False
            if isinstance(val, dict) and "id" in val:
                return True
            if isinstance(val, list) and val and all(isinstance(it, dict) and "id" in it for it in val):
                return True
            return False

        # Collection POST create: strip server-generated PK/audit fields, fake optional nested FKs, and deduplicate identities
        if ep.method == HTTPMethod.POST and "{" not in ep.path:
            for srv_key in ("id", "createdBy", "createdDate", "lastModifiedBy", "lastModifiedDate", "created_at", "updated_at"):
                if srv_key in body and srv_key not in required and srv_key not in event_payload:
                    body.pop(srv_key, None)

            for field_name in list(body.keys()):
                if field_name in required or field_name in event_payload:
                    continue
                if _is_fk_stub_value(field_name, body.get(field_name)):
                    body.pop(field_name, None)

            actor_slug = re.sub(r"[^a-z0-9]", "", session.actor_id.lower())[:12] or "actor"
            uid = uuid4().hex[:6]
            for field_name in list(body.keys()):
                if field_name in event_payload:
                    continue
                low = field_name.lower()
                cur = body.get(field_name)
                p_schema = props.get(field_name) if isinstance(props.get(field_name), dict) else {}
                max_len = p_schema.get("maxLength")
                if low in {"login", "username", "user_name", "handle"} and isinstance(cur, str):
                    val = f"cr_{actor_slug}_{uid}"
                    if isinstance(max_len, int) and max_len > 0:
                        val = val[:max_len]
                    body[field_name] = val
                elif "email" in low and isinstance(cur, str):
                    val = f"cr_{actor_slug}_{uid}@example.com"
                    if isinstance(max_len, int) and max_len > 0 and len(val) > max_len:
                        val = f"c{uid}@ex.co"[:max_len]
                    body[field_name] = val

        # PUT / PATCH update: preserve real entity identity/RBAC/activation fields & avoid fake nested FK stubs
        elif ep.method in {HTTPMethod.PUT, HTTPMethod.PATCH}:
            cached = session.memory.get_var(f"last_entity::{res_key}") if res_key else None
            if not isinstance(cached, dict):
                sel = session.memory.get_var("selected_item")
                if isinstance(sel, dict):
                    cached = sel
            preserved_keys = {
                "id", "login", "username", "email", "slug", "code",
                "authorities", "roles", "role", "activated", "enabled", "active", "langkey", "lang_key",
            }
            if isinstance(cached, dict):
                for k, v in cached.items():
                    if k in props and v is not None and k.lower() in preserved_keys:
                        body[k] = self._coerce_type(v, props.get(k))
            for field_name in list(body.keys()):
                if field_name in required or field_name in event_payload:
                    continue
                if _is_fk_stub_value(field_name, body.get(field_name)):
                    if isinstance(cached, dict) and cached.get(field_name) is not None:
                        body[field_name] = cached[field_name]
                    else:
                        body.pop(field_name, None)
            for pname, pval in path_params.items():
                if pname in props and pval is not None:
                    body[pname] = self._coerce_type(pval, props.get(pname))

        return body

    async def _build_request_inputs(
        self,
        ep: EndpointNode,
        session: ActorSession,
        consumed_event: WorldEvent | None,
    ) -> tuple[dict[str, Any], dict[str, Any], Any]:
        path_params: dict[str, Any] = {}
        query_params: dict[str, Any] = {}

        # Extract any {param} placeholders directly from path as well as ep.parameters
        path_param_names = re.findall(r"\{([^}]+)\}", ep.path)
        param_specs = {p.name: p for p in ep.parameters}

        _ep_res_key = _resource_id_key_for_path(ep.path)
        for pname in path_param_names:
            spec = param_specs.get(pname)
            live = None
            if _ep_res_key and pname.lower() in {"id", _ep_res_key, _ep_res_key.replace("_", "")}:
                if consumed_event is not None and consumed_event.payload.get(_ep_res_key) is not None:
                    live = consumed_event.payload[_ep_res_key]
                elif self.contention_pool_size > 0 and self._hot_entity_pool.get(_ep_res_key):
                    _hpool = self._hot_entity_pool[_ep_res_key]
                    live = self.policy._get_rng(session.record).choice(_hpool)
                elif session.memory.has_var(_ep_res_key):
                    live = session.memory.get_var(_ep_res_key)
                else:
                    _cached_ent = session.memory.get_var(f"last_entity::{_ep_res_key}")
                    if isinstance(_cached_ent, dict):
                        live = extract_item_id(_cached_ent)
            if live is None:
                live = self._lookup_live_value(pname, session, consumed_event)
            if live is not None:
                path_params[pname] = self._coerce_type(live, spec.json_schema if spec else None)
            elif spec is not None and spec.example is not None:
                path_params[pname] = spec.example
            else:
                path_params[pname] = synthesize_value_from_schema(
                    spec.json_schema if spec else {"type": "integer"},
                    field_name=pname,
                )

        query_specs = [p for p in ep.parameters if p.location == ParameterLocation.QUERY]
        rng = self.policy._get_rng(session.record)
        page_size = 20
        selected_filter_key = ""
        filter_known_total: int | None = None

        # Pass 1: page_size / limit, optional sort, and optional taxonomy filter (genre/category)
        for p in query_specs:
            low = p.name.lower()
            if low in PAGINATION_SIZE_NAMES:
                max_sz = p.json_schema.get("maximum") if isinstance(p.json_schema, dict) else None
                page_size = int(min(20, max_sz)) if isinstance(max_sz, (int, float)) and max_sz >= 1 else 20
                query_params[p.name] = page_size
            elif low in SORT_PARAM_NAMES:
                choices = _extract_schema_choices(p.json_schema)
                if choices:
                    # 50% default sort, 50% seeded exploration across all allowed sort orders
                    query_params[p.name] = choices[0] if rng.random() < 0.50 else rng.choice(choices)
            elif low in FILTER_TAG_PARAM_NAMES and self._taxonomy_counts and rng.random() < 0.30:
                pref_tags = [str(t).lower() for t in session.record.preferences.get("preferred_tags", [])]
                matched = [self._taxonomy_counts[t] for t in pref_tags if t in self._taxonomy_counts]
                chosen_label, chosen_cnt = rng.choice(matched) if matched else rng.choice(list(self._taxonomy_counts.values()))
                query_params[p.name] = chosen_label
                selected_filter_key = f"{low}={chosen_label.lower()}"
                if chosen_cnt > 0:
                    filter_known_total = chosen_cnt

        # Pass 2: dynamic full-catalog pagination (page / offset) + required params
        for p in query_specs:
            low = p.name.lower()
            if p.name in query_params:
                continue
            if low in PAGINATION_PAGE_NAMES or low in PAGINATION_OFFSET_NAMES:
                known_total = (
                    filter_known_total
                    if filter_known_total is not None
                    else self._catalog_totals.get((ep.id, selected_filter_key))
                )
                if known_total is None and not selected_filter_key:
                    known_total = self._catalog_totals.get((ep.id, ""))

                if known_total is None or known_total <= page_size:
                    sampled_page = 1
                else:
                    max_page = max(1, math.ceil(known_total / max(1, page_size)))
                    exploration = float(session.record.traits.get("exploration_rate", 0.5))
                    # High-exploration actors sample uniformly across the ENTIRE catalog (all 98k+ items);
                    # others follow a head-biased power-law that still reaches deep pages.
                    if rng.random() < (0.35 + 0.55 * exploration):
                        sampled_page = rng.randint(1, max_page)
                    else:
                        sampled_page = 1 + int((max_page - 1) * (rng.random() ** 2.5))

                if low in PAGINATION_PAGE_NAMES:
                    query_params[p.name] = sampled_page
                else:
                    query_params[p.name] = (sampled_page - 1) * page_size
            elif p.required:
                live = self._lookup_live_value(p.name, session, consumed_event)
                if live is not None:
                    query_params[p.name] = live
                elif p.example is not None:
                    query_params[p.name] = p.example
                else:
                    query_params[p.name] = synthesize_value_from_schema(p.json_schema, field_name=p.name)

        body: Any = None
        if ep.method in {HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH}:
            if isinstance(ep.request_body_schema, dict):
                body = await self._bind_schema_object(ep.request_body_schema, session, consumed_event)
            elif consumed_event is not None and consumed_event.payload:
                body = dict(consumed_event.payload)
            else:
                body = {}

        body = self._normalize_mutation_body(ep, session, path_params, body, consumed_event)
        return path_params, query_params, body


    async def _extract_response_state(
        self,
        ep: EndpointNode,
        session: ActorSession,
        http_event: HTTPTraceEvent,
    ) -> dict[str, Any]:
        """Ground actor memory from live API response and build emitted WorldEvent payload."""
        emitted_payload: dict[str, Any] = {}
        resp_body = http_event.response_body

        # Record total catalog cardinality from paginated envelopes (e.g. {"items": [...], "total": 98758})
        if isinstance(resp_body, dict):
            parsed_qs = parse_qs(urlparse(http_event.url).query)
            filter_key = ""
            for fk in FILTER_TAG_PARAM_NAMES:
                vals = parsed_qs.get(fk)
                if vals and vals[0].strip():
                    filter_key = f"{fk}={vals[0].strip().lower()}"
                    break
            for total_key in TOTAL_COUNT_KEYS:
                t_val = resp_body.get(total_key)
                if isinstance(t_val, int) and not isinstance(t_val, bool) and t_val > 0:
                    self._catalog_totals[(ep.id, filter_key)] = t_val
                    break

        # 1. Catalog/list response -> select a persona-aligned item (only if items carry real IDs!)
        catalog_items = extract_catalog_items(resp_body)
        if catalog_items:
            low_path = ep.path.lower()
            has_path_param = "{" in ep.path
            is_secondary_list = has_path_param or any(
                tok in low_path
                for tok in (
                    "/similar",
                    "/related",
                    "/recommend",
                    "/feed",
                    "/reviews",
                    "/comments",
                    "/videos",
                    "/providers",
                    "/watchlist",
                    "/ratings",
                )
            )
            if is_secondary_list and session.memory.get_var("selected_item") is not None:
                session.memory.set_var("last_related_items", catalog_items)
                return emitted_payload
            has_real_ids = any(extract_item_id(it) is not None for it in catalog_items[:5])
            if not has_real_ids:
                # Taxonomy/facet list (e.g. GET /movies/genres -> [{"genre": "Drama", "count": 42000}])
                for entry in catalog_items:
                    label = next(
                        (
                            entry[k].strip()
                            for k in ("genre", "category", "tag", "name", "label")
                            if isinstance(entry.get(k), str) and entry[k].strip()
                        ),
                        None,
                    )
                    cnt = entry.get("count")
                    if label is not None:
                        self._taxonomy_counts[label.lower()] = (
                            label,
                            int(cnt) if isinstance(cnt, int) and not isinstance(cnt, bool) else 0,
                        )
                return emitted_payload

            session.memory.set_var("last_catalog", catalog_items[:100])
            visited = set(session.memory.get_var("visited_item_ids", []))
            if self.intelligence is not None:
                decision = await self.intelligence.select_item(session.record, catalog_items, exclude_ids=visited)
            else:
                decision = self.policy.select_item(session.record, catalog_items, exclude_ids=visited)
            chosen = decision.value
            if isinstance(chosen, dict):
                prev_item_id = session.memory.get_var("selected_item_id")
                session.memory.set_var("selected_item", chosen)
                self._remember_entity_keys(ep, session, chosen, emitted_payload)
                item_id = extract_item_id(chosen)
                if item_id is not None:
                    if prev_item_id is not None and prev_item_id != item_id:
                        for mem_k, mem_v in list(session.memory.variables.items()):
                            if mem_k.endswith("_id") and mem_v == prev_item_id:
                                session.memory.set_var(mem_k, item_id)
                    session.memory.set_var("selected_item_id", item_id)
                    visited.add(item_id)
                    session.memory.set_var("visited_item_ids", list(visited))
                    emitted_payload["id"] = item_id
                    res_key = _resource_id_key_for_path(ep.path)
                    if res_key:
                        session.memory.set_var(res_key, item_id)
                        emitted_payload[res_key] = item_id
                for id_key in ID_FIELD_HINTS:
                    if chosen.get(id_key) is not None:
                        session.memory.set_var(id_key, chosen[id_key])
                        emitted_payload[id_key] = chosen[id_key]
                for geo_k in ("zone_id", "latitude", "longitude"):
                    if chosen.get(geo_k) is not None:
                        session.memory.set_var(geo_k, chosen[geo_k])
                        emitted_payload.setdefault(geo_k, chosen[geo_k])
            return emitted_payload

        # 2. Single-object response -> extract IDs & domain fields
        if isinstance(resp_body, dict):
            for list_key in ("menu_items", "items", "seats", "variants", "products", "options"):
                nested_list = resp_body.get(list_key)
                if isinstance(nested_list, list) and nested_list and isinstance(nested_list[0], dict):
                    session.memory.set_var("last_related_items", nested_list)
                    session.memory.set_var(list_key, nested_list)
                    break

            nested_obj: dict[str, Any] | None = None
            for env_key, id_alias in (
                ("order", "order_id"),
                ("booking", "booking_id"),
                ("delivery", "delivery_id"),
                ("ticket", "ticket_id"),
                ("article", "article_id"),
                ("post", "post_id"),
                ("comment", "comment_id"),
                ("user", "user_id"),
            ):
                cand_obj = resp_body.get(env_key)
                if isinstance(cand_obj, dict):
                    nested_obj = cand_obj
                    slug_val = cand_obj.get("slug")
                    if isinstance(slug_val, str) and slug_val.strip():
                        session.memory.set_var("slug", slug_val.strip())
                        session.memory.set_var("selected_item_id", slug_val.strip())
                        emitted_payload["slug"] = slug_val.strip()
                    nid = extract_item_id(cand_obj) or (slug_val.strip() if isinstance(slug_val, str) and slug_val.strip() else None)
                    if nid is not None:
                        session.memory.set_var(id_alias, nid)
                        emitted_payload[id_alias] = nid
                        emitted_payload.setdefault("id", nid)
                    for id_key in ID_FIELD_HINTS:
                        if cand_obj.get(id_key) is not None:
                            session.memory.set_var(id_key, cand_obj[id_key])
                            emitted_payload[id_key] = cand_obj[id_key]
                    for geo_k in ("zone_id", "latitude", "longitude", "delivery_lat", "delivery_lng"):
                        if cand_obj.get(geo_k) is not None:
                            session.memory.set_var(geo_k, cand_obj[geo_k])
                            emitted_payload[geo_k] = cand_obj[geo_k]
                    break

            for geo_k in ("zone_id", "latitude", "longitude"):
                if resp_body.get(geo_k) is not None:
                    session.memory.set_var(geo_k, resp_body[geo_k])
                    emitted_payload.setdefault(geo_k, resp_body[geo_k])

            primary_id = extract_item_id(resp_body) or (extract_item_id(nested_obj) if nested_obj else None)
            cur_sel = session.memory.get_var("selected_item")
            if (
                ep.method == HTTPMethod.GET
                and primary_id is not None
                and isinstance(cur_sel, dict)
                and extract_item_id(cur_sel) == primary_id
            ):
                merged_sel = dict(cur_sel)
                for mk, mv in resp_body.items():
                    if mv is not None and mv != "" and mv != []:
                        merged_sel[mk] = mv
                session.memory.set_var("selected_item", merged_sel)
            res_key = _resource_id_key_for_path(ep.path)
            if primary_id is not None:
                emitted_payload["id"] = primary_id
                if res_key:
                    session.memory.set_var(res_key, primary_id)
                    if self.contention_pool_size > 0:
                        _pool = self._hot_entity_pool.setdefault(res_key, [])
                        if primary_id not in _pool and len(_pool) < self.contention_pool_size:
                            _pool.append(primary_id)
                    emitted_payload[res_key] = primary_id

            # Propagate created booking/order/ticket IDs when route uses sub-resource verb (e.g. POST /events/{id}/holds -> booking_id)
            if primary_id is not None and ep.method == HTTPMethod.POST:
                if any(tok in ep.path.lower() for tok in ("/holds", "/bookings")) or "held_seat_ids" in resp_body:
                    session.memory.set_var("booking_id", primary_id)
                    emitted_payload["booking_id"] = primary_id

            # Propagate dev-mode signed webhook payloads returned by checkout endpoints
            if isinstance(resp_body.get("dev_webhook_payload"), dict):
                session.memory.set_var("dev_webhook_payload", resp_body["dev_webhook_payload"])
            if isinstance(resp_body.get("dev_webhook_signature"), str) and resp_body["dev_webhook_signature"]:
                session.memory.set_var("dev_webhook_signature", resp_body["dev_webhook_signature"])

            for id_key in ID_FIELD_HINTS:
                if resp_body.get(id_key) is not None:
                    session.memory.set_var(id_key, resp_body[id_key])
                    emitted_payload[id_key] = resp_body[id_key]

            for k, v in resp_body.items():
                if isinstance(v, (str, int, float, bool)) and k.lower() not in {"access_token", "token", "jwt", "password"}:
                    emitted_payload.setdefault(k, v)

            # Track created resource if a matching DELETE endpoint exists for cleanup accounting
            if ep.method == HTTPMethod.POST and primary_id is not None:
                del_ep = self._find_delete_endpoint_for(ep.path)
                record_entry: dict[str, Any] = {
                    "endpoint_id": ep.id,
                    "resource_id": primary_id,
                }
                if del_ep is not None:
                    _base_p = urlparse(getattr(getattr(self, "toolkit", None), "base_url", "") or "").path.rstrip("/")
                    _req_p = urlparse(getattr(http_event, "url", "") or "").path.rstrip("/")
                    if _base_p and _req_p.startswith(_base_p + "/"):
                        _req_p = _req_p[len(_base_p):]
                    if _req_p and "{" not in _req_p:
                        del_path = f"{_req_p}/{primary_id}"
                    else:
                        del_path = re.sub(r"\{[^}]+\}$", str(primary_id), del_ep.path.rstrip("/"))
                    record_entry["delete_endpoint_id"] = del_ep.id
                    record_entry["delete_path"] = del_path
                session.record.created_resources.append(record_entry)

        if isinstance(resp_body, dict):
            self._remember_entity_keys(ep, session, resp_body, emitted_payload)
        return emitted_payload


    def _find_delete_endpoint_for(self, create_path: str) -> EndpointNode | None:
        base = create_path.rstrip("/")
        for ep in self.graph.endpoints:
            if ep.method != HTTPMethod.DELETE:
                continue
            if ep.path.startswith(base + "/{") and ep.path.endswith("}"):
                return ep
        return None

    async def run_role_workflow(
        self,
        workflow: WorkflowDefinition,
        session: ActorSession,
        *,
        event_timeout: float = 5.0,
        respect_abandonment: bool = False,
        correlation_id: str | None = None,
        idle_on_initial_timeout: bool = False,
    ) -> WorkflowExecutionResult | None:
        """Execute all declarative steps in `workflow` assigned to `session.role`."""
        result = WorkflowExecutionResult(
            workflow_id=workflow.id,
            actor_id=session.actor_id,
            role=session.role,
            succeeded=True,
        )
        role_steps = [s for s in workflow.steps if s.role == session.role]
        if not role_steps:
            return result

        self.policy.ensure_preferences(session.record)
        session.mark_active()
        active_corr_id = correlation_id or f"corr_{uuid4().hex[:10]}"
        steps_executed = 0
        created_in_workflow = False
        abandoning_cleanup_only = False

        for step in role_steps:
            _peek_action, _peek_ep = self._resolve_action_and_endpoint(step)
            _peek_method = (
                str(getattr(_peek_ep.method, "value", _peek_ep.method)).upper()
                if _peek_ep is not None
                else ""
            )
            _is_cleanup_delete = _peek_method == "DELETE" and not step.waits_for_event
            if abandoning_cleanup_only:
                if not _is_cleanup_delete:
                    continue
            elif respect_abandonment and steps_executed > 0 and not (_is_cleanup_delete and created_in_workflow):
                last_lat = float(session.memory.recent_history[-1].get("latency_ms", 0.0)) if session.memory.recent_history else 0.0
                cont = self.policy.decide_continue_session(
                    session.record,
                    steps_taken=steps_executed,
                    consecutive_errors=session.memory.consecutive_errors,
                    last_latency_ms=last_lat,
                )
                if not cont.value:
                    result.abandoned = True
                    if created_in_workflow:
                        abandoning_cleanup_only = True
                        if not _is_cleanup_delete:
                            continue
                    else:
                        break

            consumed_event: WorldEvent | None = None
            if step.waits_for_event:
                effective_wait_event = step.waits_for_event
                if step.partition_by:
                    pval = session.memory.get_var(step.partition_by)
                    if pval is not None:
                        effective_wait_event = f"{step.waits_for_event}::{pval}"
                consumed_event = await self.world_bus.consume(
                    effective_wait_event,
                    consumer_id=session.actor_id,
                    timeout=event_timeout,
                )
                if consumed_event is None:
                    if idle_on_initial_timeout and steps_executed == 0 and not result.step_results:
                        return None
                    step_res = WorkflowStepResult(
                        step_id=step.step_id,
                        role=step.role,
                        action=step.action,
                        succeeded=False,
                        skipped=(step.on_failure == "skip"),
                        error=f"Timed out waiting for WorldEvent '{step.waits_for_event}'",
                    )
                    result.step_results.append(step_res)
                    if step.on_failure == "skip":
                        continue
                    result.succeeded = False
                    break

                active_corr_id = consumed_event.correlation_id or active_corr_id
                for k, v in consumed_event.payload.items():
                    session.memory.set_var(k, v)

            # Evaluate preconditions via Stage 4 AST sandbox
            precond_failed: str | None = None
            if step.preconditions:
                pre_ctx = self._build_eval_context(session, consumed_event=consumed_event)
                for expr in step.preconditions:
                    try:
                        passed = bool(safe_eval_expression(expr, pre_ctx))
                    except (UnsafeExpressionError, Exception) as exc:
                        passed = False
                        precond_failed = f"Precondition '{expr}' error: {exc}"
                        break
                    if not passed:
                        precond_failed = f"Precondition failed: {expr}"
                        break

            if precond_failed is not None:
                if consumed_event is not None:
                    self.world_bus.expire(consumed_event)
                step_res = WorkflowStepResult(
                    step_id=step.step_id,
                    role=step.role,
                    action=step.action,
                    succeeded=False,
                    skipped=(step.on_failure == "skip"),
                    error=precond_failed,
                    consumed_event_id=consumed_event.event_id if consumed_event else None,
                )
                result.step_results.append(step_res)
                if step.on_failure == "skip":
                    continue
                result.succeeded = False
                break

            _action, ep = self._resolve_action_and_endpoint(step)
            if ep is None:
                if consumed_event is not None:
                    self.world_bus.expire(consumed_event)
                step_res = WorkflowStepResult(
                    step_id=step.step_id,
                    role=step.role,
                    action=step.action,
                    succeeded=False,
                    skipped=(step.on_failure == "skip"),
                    error=f"Action '{step.action}' did not resolve to any endpoint in api_graph.json",
                    consumed_event_id=consumed_event.event_id if consumed_event else None,
                )
                result.step_results.append(step_res)
                if step.on_failure == "skip":
                    continue
                result.succeeded = False
                break

            max_attempts = (1 + step.max_retries) if step.on_failure == "retry" else 1
            http_event: HTTPTraceEvent | None = None
            attempts = 0
            step_ok = False

            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                path_params, query_params, body = await self._build_request_inputs(ep, session, consumed_event)
                if step.body_override:
                    if isinstance(body, dict):
                        body.update(step.body_override)
                    else:
                        body = dict(step.body_override)
                headers = {"Content-Type": "application/json"} if body is not None else {}
                if "/webhook" in ep.path.lower() and session.memory.has_var("dev_webhook_payload"):
                    wh_payload = session.memory.get_var("dev_webhook_payload")
                    wh_sig = session.memory.get_var("dev_webhook_signature")
                    if isinstance(wh_payload, dict):
                        body = json.dumps(wh_payload, separators=(",", ":"))
                        headers["Content-Type"] = "application/json"
                    if isinstance(wh_sig, str) and wh_sig:
                        sig_header = next(
                            (
                                p.name
                                for p in ep.parameters
                                if p.location == ParameterLocation.HEADER and "signature" in p.name.lower()
                            ),
                            "X-Webhook-Signature",
                        )
                        headers[sig_header] = wh_sig
                headers = headers or None
                http_event = await self.toolkit.execute_request(
                    method=ep.method,
                    path=ep.path,
                    memory=session.memory,
                    endpoint_id=ep.id,
                    auth_scheme=ep.auth.scheme,
                    headers=headers,
                    path_params=path_params,
                    query_params=query_params,
                    body=body,
                    agent_thought=(
                        f"[sim:{workflow.id}:{step.step_id}] role={session.role} "
                        f"action={step.action} attempt={attempt}/{max_attempts}"
                    ),
                )
                if (
                    http_event.status_code == 401
                    and self.reauth_callback is not None
                    and await self.reauth_callback(session)
                ):
                    http_event = await self.toolkit.execute_request(
                        method=ep.method,
                        path=ep.path,
                        memory=session.memory,
                        endpoint_id=ep.id,
                        auth_scheme=ep.auth.scheme,
                        headers=headers,
                        path_params=path_params,
                        query_params=query_params,
                        body=body,
                        agent_thought=(
                            f"[sim:{workflow.id}:{step.step_id}] reauth-retry role={session.role} "
                            f"action={step.action} attempt={attempt}/{max_attempts}"
                        ),
                    )
                _ct = next(
                    (str(v).lower() for k, v in (headers or {}).items() if k.lower() == "content-type"),
                    "application/json",
                )
                _low_path = str(ep.path).lower()
                _method_str = str(getattr(ep.method, "value", ep.method)).upper()
                _wrapper = (
                    "comment"
                    if "/comments" in _low_path
                    else (
                        "article"
                        if "/articles" in _low_path
                        else ("user" if "/user" in _low_path else None)
                    )
                )
                if (
                    _wrapper
                    and _method_str in {"POST", "PUT", "PATCH"}
                    and "application/json" in _ct
                    and isinstance(body, dict)
                    and _wrapper not in body
                    and http_event.status_code in {400, 422, 500}
                ):
                    http_event = await self.toolkit.execute_request(
                        method=ep.method,
                        path=ep.path,
                        memory=session.memory,
                        endpoint_id=ep.id,
                        auth_scheme=ep.auth.scheme,
                        headers=headers,
                        path_params=path_params,
                        query_params=query_params,
                        body={_wrapper: body},
                        agent_thought=(
                            f"[sim:{workflow.id}:{step.step_id}] envelope-retry({_wrapper}) "
                            f"role={session.role} action={step.action}"
                        ),
                    )
                steps_executed += 1
                if http_event.status_code is not None and http_event.status_code in step.expected_statuses:
                    step_ok = True
                    if _method_str == "POST":
                        created_in_workflow = True
                    elif _method_str == "DELETE":
                        created_in_workflow = False
                    break
                if attempt < max_attempts:
                    await asyncio.sleep(0.02 * attempt)

            if not step_ok or http_event is None:
                if consumed_event is not None:
                    self.world_bus.expire(consumed_event)
                step_res = WorkflowStepResult(
                    step_id=step.step_id,
                    role=step.role,
                    action=step.action,
                    endpoint_id=ep.id,
                    succeeded=False,
                    skipped=(step.on_failure == "skip"),
                    status_code=http_event.status_code if http_event else None,
                    attempts=attempts,
                    error=(
                        f"Unexpected status={http_event.status_code if http_event else None} "
                        f"(expected {step.expected_statuses}), error={http_event.error if http_event else None}"
                    ),
                    consumed_event_id=consumed_event.event_id if consumed_event else None,
                )
                result.step_results.append(step_res)
                if step.on_failure == "skip":
                    continue
                result.succeeded = False
                break

            # Ground actor memory from live API response
            emitted_payload = await self._extract_response_state(ep, session, http_event)

            # Avoid duplicate DELETE calls during retire_population() when workflow already deleted the resource
            if ep.method == HTTPMethod.DELETE and session.record.created_resources:
                _base_p = urlparse(getattr(getattr(self, "toolkit", None), "base_url", "") or "").path.rstrip("/")
                _req_p = urlparse(getattr(http_event, "url", "") or "").path.rstrip("/")
                if _base_p and _req_p.startswith(_base_p + "/"):
                    _req_p = _req_p[len(_base_p):]
                session.record.created_resources = [
                    r for r in session.record.created_resources
                    if (r.get("delete_path") or "").rstrip("/") != _req_p
                ]

            # Evaluate optional verification hook via Stage 4 AST sandbox
            hook_passed: bool | None = None
            if step.verification_hook:
                hook_ctx = self._build_eval_context(
                    session,
                    consumed_event=consumed_event,
                    http_event=http_event,
                )
                try:
                    hook_passed = bool(safe_eval_expression(step.verification_hook, hook_ctx))
                except (UnsafeExpressionError, Exception) as exc:
                    hook_passed = False
                    result.hook_failures.append(
                        f"{step.step_id}: hook '{step.verification_hook}' error: {exc}"
                    )
                else:
                    if not hook_passed:
                        result.hook_failures.append(
                            f"{step.step_id}: hook failed: {step.verification_hook}"
                        )

            # Publish WorldEvent ONLY after real target API call succeeded
            emitted_event_id: str | None = None
            if step.emits_event:
                merged_payload = dict(consumed_event.payload) if consumed_event else {}
                for carry_k in ("order_id", "merchant_id", "booking_id", "event_id", "zone_id", "latitude", "longitude"):
                    if carry_k not in merged_payload and session.memory.has_var(carry_k):
                        merged_payload[carry_k] = session.memory.get_var(carry_k)
                merged_payload.update(emitted_payload)
                pub_corr = str(
                    merged_payload.get("order_id")
                    or merged_payload.get("event_id")
                    or merged_payload.get("id")
                    or active_corr_id
                )
                effective_emit_event = step.emits_event
                if step.partition_by:
                    pval = merged_payload.get(step.partition_by) or session.memory.get_var(step.partition_by)
                    if pval is not None:
                        effective_emit_event = f"{step.emits_event}::{pval}"
                published = await self.world_bus.publish(
                    event_type=effective_emit_event,
                    producer_id=session.actor_id,
                    producer_role=session.role,
                    correlation_id=pub_corr,
                    payload=merged_payload,
                )
                emitted_event_id = published.event_id

            if consumed_event is not None:
                self.world_bus.ack(consumed_event)

            step_succeeded = hook_passed is not False
            if not step_succeeded:
                result.succeeded = False

            result.step_results.append(
                WorkflowStepResult(
                    step_id=step.step_id,
                    role=step.role,
                    action=step.action,
                    endpoint_id=ep.id,
                    succeeded=step_succeeded,
                    status_code=http_event.status_code,
                    attempts=attempts,
                    hook_passed=hook_passed,
                    consumed_event_id=consumed_event.event_id if consumed_event else None,
                    emitted_event_id=emitted_event_id,
                )
            )
            if not step_succeeded and step.on_failure == "abort":
                break

        if result.succeeded:
            session.mark_completed()
        else:
            session.mark_failed(f"Workflow '{workflow.id}' failed.")
        return result

    async def run_multi_role_workflow(
        self,
        workflow: WorkflowDefinition,
        sessions_by_role: dict[str, list[ActorSession]],
        *,
        event_timeout: float = 5.0,
    ) -> list[WorkflowExecutionResult]:
        """Run all participating role actors concurrently, coordinating handoffs via WorldBus."""
        tasks: list[asyncio.Task[WorkflowExecutionResult]] = []
        participating_roles = workflow.roles or list(
            dict.fromkeys(step.role for step in workflow.steps)
        )

        for role_name in participating_roles:
            for session in sessions_by_role.get(role_name, []):
                tasks.append(
                    asyncio.create_task(
                        self.run_role_workflow(
                            workflow,
                            session,
                            event_timeout=event_timeout,
                        )
                    )
                )

        if not tasks:
            return []
        return list(await asyncio.gather(*tasks))