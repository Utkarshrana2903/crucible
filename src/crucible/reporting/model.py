from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crucible.reporting.grounding import audit_review_grounding

REPORT_SCHEMA_VERSION = "1.3.0"
LEDGER_ATTACHMENT_NAME = "audit_ledger.json"
MANIFEST_ATTACHMENT_NAME = "audit_manifest.json"

_AUTH_PATH_TOKENS = ("/auth/login", "/auth/register", "/auth/refresh", "/health")
_ID_KEYS = (
    "movie_id",
    "event_id",
    "seat_id",
    "booking_id",
    "order_id",
    "merchant_id",
    "restaurant_id",
    "item_id",
    "product_id",
    "listing_id",
    "id",
)
_LABEL_KEYS = (
    "title",
    "name",
    "label",
    "movie_title",
    "event_name",
    "seat_label",
    "item_name",
    "merchant_name",
    "dish_name",
)
_LIST_WRAPPER_KEYS = (
    "items",
    "results",
    "data",
    "movies",
    "events",
    "orders",
    "products",
    "listings",
    "records",
)
_BATCH_ARRAY_KEYS = ("ratings", "items", "seats", "bookings", "orders", "line_items")
_RATING_SUBMISSION_KINDS = ("rate", "onboarding_rate", "review")


def format_duration_human(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "Not available"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{seconds:.2f}s"


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    """Linear-interpolated percentile over raw latency samples (never averaged across endpoints)."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    val = sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (rank - lo)
    return round(val, 2)


def _sort_rating_dist(counts: Counter[str]) -> dict[str, int]:
    return {k: v for k, v in sorted(counts.items(), key=lambda kv: -float(kv[0]))}


def _extract_entities_from_payload(
    payload: Any,
    catalog: dict[str, str],
    metadata_index: dict[str, dict[str, Any]],
) -> None:
    """Harvest (entity_id -> label) and authoritative metadata from GET responses."""
    if isinstance(payload, list):
        for elem in payload:
            if isinstance(elem, dict):
                _extract_entities_from_payload(elem, catalog, metadata_index)
        return
    if not isinstance(payload, dict):
        return

    ent_id = None
    for k in _ID_KEYS:
        v = payload.get(k)
        if v is not None and not isinstance(v, (dict, list, bool)):
            ent_id = str(v)
            break

    ent_label = None
    for k in _LABEL_KEYS:
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            ent_label = v.strip()
            break

    is_review_obj = "content" in payload or "review_text" in payload
    if ent_id is not None and not is_review_obj:
        if ent_label is not None:
            catalog.setdefault(ent_id, ent_label)
        meta_entry = metadata_index.setdefault(ent_id, {"entity_id": ent_id})
        if ent_label is not None:
            meta_entry.setdefault("title", ent_label)
        for mkey in ("release_year", "release_date", "director", "top_cast", "genres", "runtime_mins", "overview"):
            mv = payload.get(mkey)
            if mv is not None and mv != "" and mv != []:
                meta_entry[mkey] = mv

    for wk in _LIST_WRAPPER_KEYS:
        sub = payload.get(wk)
        if isinstance(sub, list):
            _extract_entities_from_payload(sub, catalog, metadata_index)


def _extract_entity_id_from_event(event: dict[str, Any], body_override: dict[str, Any] | None = None) -> str | None:
    req = body_override if body_override is not None else event.get("request_body")
    if isinstance(req, dict):
        for k in _ID_KEYS:
            v = req.get(k)
            if v is not None and not isinstance(v, (dict, list, bool)):
                return str(v)

    endpoint_id = str(event.get("endpoint_id") or "")
    url = str(event.get("url") or "")
    if "{" in endpoint_id and url:
        ep_path = endpoint_id.split(":", 1)[-1].strip("/")
        url_path = url.split("://", 1)[-1]
        url_path = url_path.split("/", 1)[1] if "/" in url_path else ""
        url_path = url_path.split("?", 1)[0].strip("/")
        ep_segs = ep_path.split("/")
        url_segs = url_path.split("/")
        if len(ep_segs) == len(url_segs):
            for es, us in zip(ep_segs, url_segs):
                if es.startswith("{") and es.endswith("}") and us:
                    return us

    resp = event.get("response_body")
    if isinstance(resp, dict):
        for k in _ID_KEYS:
            v = resp.get(k)
            if v is not None and not isinstance(v, (dict, list, bool)):
                return str(v)
    return None


def _infer_action_kind(method: str, endpoint_id: str) -> str:
    low = endpoint_id.lower()
    m = method.upper()
    if "review" in low:
        return "review_delete" if m == "DELETE" else "review"
    if "onboarding" in low and "rating" in low:
        return "onboarding_rate"
    if "rating" in low:
        return "rating_delete" if m == "DELETE" else "rate"
    if "watchlist" in low:
        return "watchlist_remove" if m == "DELETE" else "watchlist_add"
    if "queue" in low:
        return "queue_leave" if m == "DELETE" else "queue_join"
    if "webhook" in low:
        return "payment_webhook" if "payment" in low else "webhook"
    if "checkout" in low:
        return "checkout"
    if "/holds" in low or low.endswith("/hold"):
        return "hold_cancel" if m == "DELETE" else "seat_hold"
    if "booking" in low or "seat" in low or "ticket" in low:
        return "booking_cancel" if m == "DELETE" else "booking"
    if "/transition" in low:
        return "order_transition"
    if "/claim" in low:
        return "order_claim"
    if "/riders/location" in low:
        return "rider_location"
    if "/riders/status" in low:
        return "rider_status"
    if "order" in low or "cart" in low:
        return "order_cancel" if m == "DELETE" else "order"
    if low.rstrip("/").endswith("/events"):
        return "event_log"
    if m == "DELETE":
        return "delete"
    if m in {"POST", "PUT", "PATCH"}:
        return "write"
    return "read"


def _extract_action_details(req_obj: dict[str, Any] | None, resp_obj: Any) -> dict[str, Any]:
    details: dict[str, Any] = {}
    src = req_obj if isinstance(req_obj, dict) else {}
    for key in (
        "rating",
        "score",
        "status",
        "event_type",
        "quantity",
        "seat",
        "seat_number",
        "seats",
        "total",
        "total_amount_minor",
        "amount",
        "amount_minor",
        "currency",
        "price",
        "event_seat_ids",
    ):
        if key in src and src[key] is not None:
            details[key] = src[key]

    for hkey in ("title", "headline", "subject"):
        if isinstance(src.get(hkey), str) and src[hkey].strip():
            details["review_title"] = src[hkey].strip()
            break
    for tkey in ("content", "review_text", "review_body", "comment", "notes", "body", "text"):
        if isinstance(src.get(tkey), str) and src[tkey].strip():
            details["review_text"] = src[tkey].strip()
            break

    if isinstance(resp_obj, dict):
        if isinstance(resp_obj.get("held_seat_ids"), list) and resp_obj["held_seat_ids"]:
            details["seat_count"] = len(resp_obj["held_seat_ids"])
        if resp_obj.get("total_amount_minor") is not None:
            details["total_amount_minor"] = resp_obj["total_amount_minor"]
        if resp_obj.get("currency") is not None:
            details["currency"] = resp_obj["currency"]
        if isinstance(resp_obj.get("status"), str) and "status" not in details:
            details["status"] = resp_obj["status"]
        for rkey in ("booking_id", "order_id", "ticket_id", "reservation_id", "confirmation_code", "id"):
            rv = resp_obj.get(rkey)
            if rv is not None and not isinstance(rv, (dict, list, bool)):
                details["server_record_id"] = str(rv)
                break
    return details


def _first_present(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def build_canonical_report_model(run_dir: Path) -> dict[str, Any]:
    """Single source of truth for both grouped and full PDF reports and CLI validation."""
    run_dir = Path(run_dir).resolve()
    manifest_path = run_dir / "sim_manifest.json"
    traces_path = run_dir / "traces.jsonl"
    meta_path = run_dir / "run_meta.json"

    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing sim_manifest.json in {run_dir}")
    if not traces_path.is_file():
        raise FileNotFoundError(f"Missing traces.jsonl in {run_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    raw_metrics = manifest.get("metrics") or {}
    raw_intel = raw_metrics.get("intelligence") or {}
    raw_wb = raw_metrics.get("world_bus") or {}

    actors_by_id: dict[str, dict[str, Any]] = {}
    for a in manifest.get("actors", []):
        aid = str(a.get("actor_id", ""))
        sstate = a.get("session_state") or {}
        actors_by_id[aid] = {
            "actor_id": aid,
            "role": a.get("role", "user"),
            "persona_id": a.get("persona_id", ""),
            "display_name": sstate.get("display_name") or aid,
            "username": sstate.get("username") or aid,
            "email": sstate.get("email") or "",
            "server_user_id": sstate.get("user_id"),
            "status": a.get("status", ""),
            "manifest_total_requests": (
                int(sstate["total_requests"])
                if sstate.get("total_requests") is not None
                else None
            ),
            "total_requests": int(sstate.get("total_requests") or 0),
            "preferred_tags": (a.get("preferences") or {}).get("preferred_tags", []),
        }

    # Pass 1: Scan raw traces for latencies, endpoint stats, and authoritative GET metadata
    entity_catalog: dict[str, str] = {}
    entity_metadata: dict[str, dict[str, Any]] = {}
    endpoint_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "errors": 0, "latencies": []})
    raw_events: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    trace_requests_by_actor: Counter[str] = Counter()

    with traces_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            ev = json.loads(line)
            raw_events.append(ev)

            aid = str(ev.get("agent_id") or "")
            if aid:
                trace_requests_by_actor[aid] += 1

            ep_id = str(ev.get("endpoint_id") or "")
            sc = ev.get("status_code")
            lat = ev.get("latency_ms")
            endpoint_stats[ep_id]["count"] += 1
            if sc is None or int(sc) >= 400:
                endpoint_stats[ep_id]["errors"] += 1
            if lat is not None:
                lf = float(lat)
                all_latencies.append(lf)
                endpoint_stats[ep_id]["latencies"].append(lf)

            method = str(ev.get("method") or "").upper()
            if method == "GET" and sc is not None and int(sc) < 400:
                _extract_entities_from_payload(ev.get("response_body"), entity_catalog, entity_metadata)

    # Compute overall p50 & p95 strictly from raw individual latency samples
    sorted_all_lats = sorted(all_latencies)
    if sorted_all_lats:
        overall_p50_ms = _percentile(sorted_all_lats, 50.0)
        overall_p95_ms = _percentile(sorted_all_lats, 95.0)
        latency_source = "raw_trace_samples"
    else:
        overall_p50_ms = None
        overall_p95_ms = None
        latency_source = "unavailable_no_raw_samples"

    # Prefer manifest exact p50/p95 only as reference comparison; canonical uses raw samples when present
    manifest_p50 = _first_present(raw_metrics, "p50_ms", "latency_p50_ms")
    manifest_p95 = _first_present(raw_metrics, "p95_ms", "latency_p95_ms")

    # Build child-transaction -> parent-entity map (e.g. booking_id -> event_id) from captured responses
    child_to_parent: dict[str, str] = {}
    _parent_keys = ("event_id", "movie_id", "merchant_id", "restaurant_id", "product_id", "listing_id")
    _child_keys = ("booking_id", "order_id", "ticket_id", "id")
    for ev in raw_events:
        rb = ev.get("response_body")
        if not isinstance(rb, dict):
            continue
        sources = [rb]
        for env_k in ("order", "booking", "delivery", "ticket"):
            if isinstance(rb.get(env_k), dict):
                sources.append(rb[env_k])
        for src in sources:
            p_id = next((str(src[pk]) for pk in _parent_keys if src.get(pk) is not None and not isinstance(src[pk], (dict, list, bool))), None)
            if p_id is None:
                continue
            for ck in _child_keys:
                cv = src.get(ck)
                if cv is not None and not isinstance(cv, (dict, list, bool)) and str(cv) != p_id:
                    child_to_parent[str(cv)] = p_id

    # Pass 2: Normalize every mutating action
    actions: list[dict[str, Any]] = []
    agent_actions: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for ev in raw_events:
        ep_id = str(ev.get("endpoint_id") or "")
        low_ep = ep_id.lower()
        method = str(ev.get("method") or "").upper()
        if any(tok in low_ep for tok in _AUTH_PATH_TOKENS):
            continue
        if method not in {"POST", "PUT", "PATCH", "DELETE"}:
            continue

        aid = str(ev.get("agent_id") or "")
        actor = actors_by_id.get(
            aid,
            {"actor_id": aid, "display_name": aid, "username": aid, "role": "user", "persona_id": ""},
        )
        action_kind = _infer_action_kind(method, ep_id)
        req_body = ev.get("request_body")
        if isinstance(req_body, str) and req_body.startswith("{"):
            try:
                req_body = json.loads(req_body)
            except Exception:
                pass
        resp_body = ev.get("response_body")

        sub_items: list[dict[str, Any]] = []
        # Expand batch arrays only for multi-entity rating/review submissions (not single-order cart line items)
        is_single_transaction = isinstance(req_body, dict) and any(
            k in req_body for k in ("merchant_id", "store_id", "order_id", "booking_id", "idempotency_key")
        )
        if isinstance(req_body, dict) and not is_single_transaction:
            for bk in _BATCH_ARRAY_KEYS:
                if isinstance(req_body.get(bk), list) and req_body[bk] and isinstance(req_body[bk][0], dict):
                    sub_items = [x for x in req_body[bk] if isinstance(x, dict)]
                    break

        items_to_record = sub_items if sub_items else [req_body if isinstance(req_body, dict) else {}]
        for sub_obj in items_to_record:
            ent_id = None
            if isinstance(resp_body, dict):
                for src in [resp_body] + [resp_body[k] for k in ("order", "booking", "delivery", "ticket") if isinstance(resp_body.get(k), dict)]:
                    for pk in _parent_keys:
                        pv = src.get(pk)
                        if pv is not None and not isinstance(pv, (dict, list, bool)):
                            ent_id = str(pv)
                            break
                    if ent_id is not None:
                        break
            if ent_id is None:
                ent_id = _extract_entity_id_from_event(ev, body_override=sub_obj if sub_items else None)
            if ent_id is not None and ent_id in child_to_parent:
                ent_id = child_to_parent[ent_id]
            ent_label = entity_catalog.get(ent_id, "") if ent_id is not None else ""
            if not ent_label and isinstance(resp_body, dict):
                for lk in _LABEL_KEYS:
                    if isinstance(resp_body.get(lk), str) and resp_body[lk].strip() and "content" not in resp_body:
                        ent_label = resp_body[lk].strip()
                        break
            if not ent_label and isinstance(resp_body, dict) and resp_body.get("vehicle_number"):
                vnum = str(resp_body["vehicle_number"]).strip()
                zone = str(resp_body.get("zone_id") or "").strip()
                ent_label = f"Rider {vnum} ({zone})" if zone else f"Rider {vnum}"
            if not ent_label and ent_id is not None:
                ent_label = f"Entity #{ent_id}"

            details = _extract_action_details(sub_obj, resp_body)
            rec = {
                "actor_id": aid,
                "display_name": actor.get("display_name", aid),
                "username": actor.get("username", aid),
                "role": actor.get("role", "user"),
                "persona_id": actor.get("persona_id", ""),
                "server_user_id": actor.get("server_user_id"),
                "step_index": ev.get("step_index"),
                "timestamp": ev.get("timestamp", ""),
                "method": method,
                "endpoint_id": ep_id,
                "action_kind": action_kind,
                "status_code": ev.get("status_code"),
                "latency_ms": round(float(ev.get("latency_ms") or 0.0), 2),
                "entity_id": ent_id,
                "entity_label": ent_label,
                "details": details,
            }
            actions.append(rec)
            agent_actions[aid].append(rec)

    # Pass 3: Aggregate entities, exact rating semantics (submissions vs distinct pairs vs deletions), and cohorts
    entity_buckets: dict[str, dict[str, Any]] = {}
    global_action_kinds: Counter[str] = Counter()
    submitted_rating_dist: Counter[str] = Counter()
    rating_submissions_by_kind: Counter[str] = Counter()
    distinct_rating_pairs: set[tuple[str, str]] = set()
    rating_deletion_count = 0
    global_categorical_dist: dict[str, Counter[str]] = defaultdict(Counter)

    for act in actions:
        kind = act["action_kind"]
        global_action_kinds[kind] += 1
        det = act.get("details") or {}
        eid = act.get("entity_id")

        if kind == "rating_delete":
            rating_deletion_count += 1

        rating_val = det.get("rating")
        has_rating = isinstance(rating_val, (int, float)) and kind in _RATING_SUBMISSION_KINDS
        if has_rating:
            rf = float(rating_val)
            submitted_rating_dist[f"{rf:.1f}"] += 1
            rating_submissions_by_kind[kind] += 1
            if eid is not None:
                distinct_rating_pairs.add((act["actor_id"], str(eid)))

        for ckey in ("status", "event_type"):
            if ckey in det and det[ckey] is not None:
                global_categorical_dist[ckey][str(det[ckey])] += 1

        if eid is None:
            continue
        b = entity_buckets.get(eid)
        if b is None:
            b = {
                "entity_id": eid,
                "entity_label": act.get("entity_label") or f"Entity #{eid}",
                "total_actions": 0,
                "agents": set(),
                "rating_agents": set(),
                "review_agents": set(),
                "by_action_kind": Counter(),
                "by_endpoint": Counter(),
                "ratings": [],
                "rating_dist": Counter(),
                "status_dist": Counter(),
                "event_dist": Counter(),
                "review_count": 0,
            }
            entity_buckets[eid] = b
        elif b["entity_label"].startswith("Entity #") and act.get("entity_label") and not act["entity_label"].startswith("Entity #"):
            b["entity_label"] = act["entity_label"]

        b["total_actions"] += 1
        b["agents"].add(act["actor_id"])
        b["by_action_kind"][kind] += 1
        b["by_endpoint"][act["endpoint_id"]] += 1
        if has_rating:
            rf = float(rating_val)
            b["ratings"].append(rf)
            b["rating_dist"][f"{rf:.1f}"] += 1
            b["rating_agents"].add(act["actor_id"])
        if kind == "review":
            b["review_count"] += 1
            b["review_agents"].add(act["actor_id"])
        if "status" in det and det["status"] is not None:
            b["status_dist"][str(det["status"])] += 1
        if "event_type" in det and det["event_type"] is not None:
            b["event_dist"][str(det["event_type"])] += 1

    entity_summary: list[dict[str, Any]] = []
    for eid, b in entity_buckets.items():
        ratings_list = b["ratings"]
        entity_summary.append(
            {
                "entity_id": eid,
                "entity_label": b["entity_label"],
                "unique_agents": len(b["agents"]),
                "unique_raters": len(b["rating_agents"]),
                "unique_reviewers": len(b["review_agents"]),
                "total_actions": b["total_actions"],
                "rating_count": len(ratings_list),
                "avg_rating": round(sum(ratings_list) / len(ratings_list), 2) if ratings_list else None,
                "rating_distribution": _sort_rating_dist(b["rating_dist"]),
                "status_distribution": dict(b["status_dist"]),
                "event_distribution": dict(b["event_dist"]),
                "review_count": b["review_count"],
                "by_action_kind": dict(b["by_action_kind"]),
                "by_endpoint": dict(b["by_endpoint"]),
                "agent_ids": sorted(b["agents"]),
            }
        )
    entity_summary.sort(key=lambda x: (-x["unique_agents"], -x["total_actions"], x["entity_label"]))

    # Rating semantics block (strictly separating submission events, distinct pairs, and DB state)
    total_rating_submissions = sum(submitted_rating_dist.values())
    avg_submitted_rating = (
        round(sum(float(k) * v for k, v in submitted_rating_dist.items()) / total_rating_submissions, 2)
        if total_rating_submissions > 0
        else None
    )
    rating_audit = {
        "rating_bearing_submissions": total_rating_submissions,
        "submissions_by_operation": {
            "rate": int(rating_submissions_by_kind.get("rate", 0)),
            "onboarding_rate": int(rating_submissions_by_kind.get("onboarding_rate", 0)),
            "review": int(rating_submissions_by_kind.get("review", 0)),
        },
        "distinct_actor_entity_pairs": len(distinct_rating_pairs),
        "rating_deletions": rating_deletion_count,
        "avg_submitted_rating": avg_submitted_rating,
        "submitted_rating_distribution": _sort_rating_dist(submitted_rating_dist),
        "persisted_db_snapshot_available": False,
        "persisted_db_note": (
            "Persisted database rating row count is not reported because no end-of-run DB snapshot was supplied. "
            "Counts above reflect API-level submission events and distinct (actor, entity) pairs observed in traces."
        ),
    }

    # Persona / role grouped summary
    persona_buckets: dict[str, dict[str, Any]] = {}
    for aid, info in actors_by_id.items():
        pkey = f"{info.get('role', 'user')} / {info.get('persona_id') or 'default'}"
        pb = persona_buckets.setdefault(
            pkey,
            {"group": pkey, "actors": 0, "actions": 0, "reviews": 0, "ratings": []},
        )
        pb["actors"] += 1
        for act in agent_actions.get(aid, []):
            pb["actions"] += 1
            if act["action_kind"] == "review":
                pb["reviews"] += 1
            rv = (act.get("details") or {}).get("rating")
            if isinstance(rv, (int, float)) and act["action_kind"] in _RATING_SUBMISSION_KINDS:
                pb["ratings"].append(float(rv))

    persona_summary: list[dict[str, Any]] = []
    for pb in sorted(persona_buckets.values(), key=lambda x: (-x["actors"], x["group"])):
        rlist = pb["ratings"]
        persona_summary.append(
            {
                "group": pb["group"],
                "actors": pb["actors"],
                "actions": pb["actions"],
                "reviews": pb["reviews"],
                "rating_count": len(rlist),
                "avg_rating": round(sum(rlist) / len(rlist), 2) if rlist else None,
            }
        )

    # Endpoint summary table
    endpoint_summary: list[dict[str, Any]] = []
    for ep_id, st in sorted(endpoint_stats.items()):
        lats = sorted(st["latencies"])
        endpoint_summary.append(
            {
                "endpoint_id": ep_id,
                "count": st["count"],
                "errors": st["errors"],
                "p50_ms": _percentile(lats, 50.0) if lats else None,
                "p95_ms": _percentile(lats, 95.0) if lats else None,
            }
        )

    # Normalized execution & simulation configuration (zero guessing across field aliases)
    role_counts = manifest.get("role_counts") or {}
    active_roles = sorted(r for r, cnt in role_counts.items() if int(cnt) > 0) or sorted(
        {a["role"] for a in actors_by_id.values()}
    )
    is_multi_role = len(active_roles) > 1
    simulation_mode = "Multi-role" if is_multi_role else "Single-role"

    wb_published = int(raw_wb.get("published_count") or 0)
    wb_delivered = int(raw_wb.get("delivered_count") or 0)
    wb_processed = int(raw_wb.get("processed_count") or 0)
    wb_dropped = int(raw_wb.get("dropped_count") or 0)
    wb_expired = int(raw_wb.get("expired_count") or 0)
    if wb_published > 0 or wb_processed > 0:
        wb_status = f"Exercised ({wb_published} published, {wb_processed} processed, {wb_dropped} dropped)"
        cross_role_status = f"{wb_processed} completed handoffs"
    elif not is_multi_role:
        wb_status = "Not exercised (single-role simulation)"
        cross_role_status = "Not exercised (single-role)"
    elif raw_wb:
        wb_status = "Enabled, 0 events observed"
        cross_role_status = "0 handoffs observed"
    else:
        wb_status = "Metrics unavailable"
        cross_role_status = "Metrics unavailable"

    elapsed_seconds = _first_present(raw_metrics, "elapsed_seconds")
    if elapsed_seconds is None and manifest.get("started_at") and manifest.get("finished_at"):
        try:
            t0 = datetime.fromisoformat(str(manifest["started_at"]).replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(str(manifest["finished_at"]).replace("Z", "+00:00"))
            elapsed_seconds = round(max(0.0, (t1 - t0).total_seconds()), 3)
        except Exception:
            elapsed_seconds = None

    population_total = int(_first_present(raw_metrics, "population_total", "total_actors", default=len(actors_by_id)))
    actors_auth = int(_first_present(raw_metrics, "actors_authenticated", "authenticated_actors", default=population_total))
    actors_retired = int(_first_present(raw_metrics, "actors_retired", "retired_actors", default=population_total))
    actors_failed = int(_first_present(raw_metrics, "actors_failed", "failed_actors", default=0))
    peak_active = int(_first_present(raw_metrics, "peak_active_actors", default=manifest.get("concurrency") or 1))
    concurrency_limit = int(_first_present(raw_metrics, "concurrency_limit", default=manifest.get("concurrency") or peak_active))
    rps_limit = float(_first_present(raw_metrics, "rps_limit", default=manifest.get("rps_limit") or 0.0))
    total_requests = int(_first_present(raw_metrics, "total_requests", default=len(raw_events)))
    achieved_rps = _first_present(raw_metrics, "achieved_rps")
    if achieved_rps is None and elapsed_seconds and elapsed_seconds > 0:
        achieved_rps = round(total_requests / elapsed_seconds, 2)

    wf_completed = int(_first_present(raw_metrics, "workflows_completed", default=0))
    wf_failed = int(_first_present(raw_metrics, "workflows_failed", default=0))
    wf_abandoned = int(_first_present(raw_metrics, "workflows_abandoned", default=0))
    wf_started = int(_first_present(raw_metrics, "workflows_started", default=wf_completed + wf_failed + wf_abandoned))
    action_total = int(_first_present(raw_metrics, "action_total", default=len(actions)))
    action_failed = int(_first_present(raw_metrics, "action_failed", default=0))
    action_failure_rate = float(_first_present(raw_metrics, "action_failure_rate", default=0.0))

    normalized_execution = {
        "population_total": population_total,
        "actors_authenticated": actors_auth,
        "actors_retired": actors_retired,
        "actors_failed": actors_failed,
        "peak_active_actors": peak_active,
        "concurrency_limit": concurrency_limit,
        "rps_limit": rps_limit,
        "total_requests": total_requests,
        "trace_events_count": len(raw_events),
        "achieved_rps": achieved_rps,
        "elapsed_seconds": elapsed_seconds,
        "duration_human": format_duration_human(elapsed_seconds),
        "p50_ms": overall_p50_ms,
        "p95_ms": overall_p95_ms,
        "manifest_p50_ms": manifest_p50,
        "manifest_p95_ms": manifest_p95,
        "latency_source": latency_source,
        "latency_sample_count": len(sorted_all_lats),
        "workflows_started": wf_started,
        "workflows_completed": wf_completed,
        "workflows_failed": wf_failed,
        "workflows_abandoned": wf_abandoned,
        "action_total": action_total,
        "action_failed": action_failed,
        "action_failure_rate": action_failure_rate,
        "process_rss_mb": _first_present(raw_metrics, "process_rss_mb"),
    }

    simulation_config = {
        "simulation_mode": simulation_mode,
        "active_roles": active_roles,
        "role_counts": role_counts,
        "population_total": population_total,
        "peak_active_actors": peak_active,
        "concurrency_limit": concurrency_limit,
        "rps_limit": rps_limit,
        "cross_role_handoffs": cross_role_status,
        "world_bus_status": wb_status,
        "world_bus": {
            "published_count": wb_published,
            "delivered_count": wb_delivered,
            "processed_count": wb_processed,
            "dropped_count": wb_dropped,
            "expired_count": wb_expired,
        },
    }

    intelligence_summary = {
        "llm_ratio": float(raw_intel.get("llm_ratio", manifest.get("llm_ratio") or 0.0)),
        "llm_budget_limit": int(raw_intel.get("llm_budget_limit") or 0),
        "llm_budget_used": int(raw_intel.get("llm_budget_used") or raw_intel.get("tier3_llm_decisions") or 0),
        "tier1_parametric_decisions": int(raw_intel.get("tier1_parametric_decisions") or 0),
        "tier2_cached_decisions": int(raw_intel.get("tier2_cached_decisions") or 0),
        "tier3_llm_decisions": int(raw_intel.get("tier3_llm_decisions") or 0),
        "llm_fallbacks": int(raw_intel.get("llm_fallbacks") or 0),
        "mode": "deterministic_policy" if (float(raw_intel.get("llm_ratio", manifest.get("llm_ratio") or 0.0)) <= 0.0 and int(raw_intel.get("tier3_llm_decisions") or 0) == 0) else "hybrid_llm",
        "circuit_open": bool(raw_intel.get("circuit_open", False)),
        "cache_entries": int(raw_intel.get("cache_entries") or 0),
        "last_error": raw_intel.get("last_error"),
    }

    agents_list = []
    for aid in sorted(actors_by_id.keys()):
        info = dict(actors_by_id[aid])
        trace_cnt = int(trace_requests_by_actor.get(aid, 0))
        info["trace_request_count"] = trace_cnt
        if info.get("manifest_total_requests") is None:
            info["total_requests"] = trace_cnt
        info["actions"] = agent_actions.get(aid, [])
        agents_list.append(info)

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": manifest.get("run_id", run_dir.name),
        "repo_name": manifest.get("repo_name", ""),
        "target_base_url": manifest.get("target_base_url", ""),
        "seed": manifest.get("seed"),
        "role_counts": role_counts,
        "workflows": meta.get("workflows", []),
        "execution": normalized_execution,
        "simulation_config": simulation_config,
        "intelligence": intelligence_summary,
        "rating_audit": rating_audit,
        "metrics": raw_metrics,
        "total_actors": len(agents_list),
        "total_recorded_actions": len(actions),
        "distinct_entities": len(entity_summary),
        "action_kind_summary": dict(global_action_kinds.most_common()),
        "global_rating_distribution": rating_audit["submitted_rating_distribution"],
        "global_categorical_distribution": {k: dict(v.most_common()) for k, v in global_categorical_dist.items()},
        "persona_summary": persona_summary,
        "endpoint_summary": endpoint_summary,
        "entity_summary": entity_summary,
        "entity_metadata": {
            eid: {k: v for k, v in meta.items() if k != "overview"}
            for eid, meta in entity_metadata.items()
            if eid in entity_buckets
        },
        "grounding_audit": audit_review_grounding(actions, entity_metadata),
        "agents": agents_list,
        "actions": actions,
    }


def validate_report_model(model: dict[str, Any]) -> dict[str, Any]:
    """Run mathematical reconciliation and completeness checks on the canonical report model."""
    checks: list[dict[str, Any]] = []

    def _add(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    ex = model.get("execution") or {}
    sim_cfg = model.get("simulation_config") or {}
    intel = model.get("intelligence") or {}
    rating_audit = model.get("rating_audit") or {}
    agents = model.get("agents") or []
    endpoints = model.get("endpoint_summary") or []
    action_kinds = model.get("action_kind_summary") or {}

    pop = int(ex.get("population_total") or 0)
    actor_ids = [a.get("actor_id") for a in agents if a.get("actor_id")]
    _add(
        "actor_uniqueness",
        len(actor_ids) == pop and len(set(actor_ids)) == pop,
        f"unique_actor_ids={len(set(actor_ids))}, population_total={pop}",
    )

    server_uids = [a.get("server_user_id") for a in agents if a.get("server_user_id") is not None]
    if server_uids:
        _add(
            "database_identity_uniqueness",
            len(set(server_uids)) == len(server_uids),
            f"unique_server_user_ids={len(set(server_uids))}, observed={len(server_uids)}",
        )
    else:
        _add("database_identity_uniqueness", True, "No server_user_id captured in manifest (skipped)")

    wf_started = int(ex.get("workflows_started") or 0)
    wf_sum = int(ex.get("workflows_completed") or 0) + int(ex.get("workflows_failed") or 0) + int(ex.get("workflows_abandoned") or 0)
    _add(
        "workflow_reconciliation",
        wf_sum == wf_started,
        f"completed+failed+abandoned={wf_sum}, started={wf_started}",
    )

    total_req = int(ex.get("total_requests") or 0)
    ep_hits = sum(int(e.get("count") or 0) for e in endpoints)
    _add(
        "endpoint_reconciliation",
        ep_hits == total_req,
        f"sum(endpoint.hits)={ep_hits}, total_requests={total_req}",
    )

    actor_req_sum = sum(int(a.get("total_requests") or 0) for a in agents)
    trace_req_sum = sum(int(a.get("trace_request_count") or 0) for a in agents)
    manifest_mismatches = [
        a["actor_id"]
        for a in agents
        if a.get("manifest_total_requests") is not None
        and int(a["manifest_total_requests"]) != int(a.get("trace_request_count") or 0)
    ]
    omitted_manifest_cnt = sum(1 for a in agents if a.get("manifest_total_requests") is None)
    _add(
        "actor_request_reconciliation",
        actor_req_sum == total_req and trace_req_sum == total_req and len(manifest_mismatches) == 0,
        (
            f"sum(actor.total_requests)={actor_req_sum}, sum(trace_counts)={trace_req_sum}, "
            f"total_requests={total_req}, manifest_mismatches={len(manifest_mismatches)}, "
            f"manifest_omitted_backfilled={omitted_manifest_cnt}"
        ),
    )

    total_actions = int(model.get("total_recorded_actions") or 0)
    ak_sum = sum(int(v) for v in action_kinds.values())
    _add(
        "action_reconciliation",
        ak_sum == total_actions,
        f"sum(action_categories)={ak_sum}, total_recorded_actions={total_actions}",
    )

    r_sub = int(rating_audit.get("rating_bearing_submissions") or 0)
    r_ops = rating_audit.get("submissions_by_operation") or {}
    r_ops_sum = sum(int(v) for v in r_ops.values())
    r_dist_sum = sum(int(v) for v in (rating_audit.get("submitted_rating_distribution") or {}).values())
    _add(
        "rating_reconciliation",
        r_ops_sum == r_sub and r_dist_sum == r_sub,
        f"ops_sum={r_ops_sum}, dist_sum={r_dist_sum}, rating_bearing_submissions={r_sub}",
    )

    p50 = ex.get("p50_ms")
    p95 = ex.get("p95_ms")
    lat_ok = (p50 is not None and p95 is not None and 0.0 <= float(p50) <= float(p95)) or (
        ex.get("latency_source") == "unavailable_no_raw_samples"
    )
    _add(
        "latency_validity",
        lat_ok,
        f"p50_ms={p50}, p95_ms={p95}, source={ex.get('latency_source')}",
    )

    wb_status = str(sim_cfg.get("world_bus_status") or "").strip()
    _add(
        "world_bus_semantics",
        bool(wb_status) and wb_status != "-",
        f"mode={sim_cfg.get('simulation_mode')}, status={wb_status}",
    )

    t3 = int(intel.get("tier3_llm_decisions") or 0)
    fb = int(intel.get("llm_fallbacks") or 0)
    budget_used = int(intel.get("llm_budget_used") or 0)
    _add(
        "llm_accounting",
        t3 >= 0 and fb >= 0 and (budget_used == 0 or budget_used >= t3),
        f"tier3={t3}, fallbacks={fb}, budget_used={budget_used}",
    )

    required_ok = (
        bool(model.get("run_id"))
        and bool(model.get("repo_name"))
        and ex.get("actors_authenticated") is not None
        and ex.get("actors_retired") is not None
    )
    _add(
        "required_executive_metrics",
        required_ok,
        f"run_id={model.get('run_id')}, auth={ex.get('actors_authenticated')}, retired={ex.get('actors_retired')}",
    )

    ga = model.get("grounding_audit") or {}
    expected_revs = sum(
        1 for a in (model.get("actions") or [])
        if a.get("action_kind") == "review" and (a.get("details") or {}).get("review_text")
    )
    audited_revs = int(ga.get("total_reviews_audited") or 0)
    _add(
        "grounding_audit_reconciliation",
        audited_revs == expected_revs,
        f"audited_reviews={audited_revs}, ledger_reviews={expected_revs}, year_contradictions={ga.get('year_contradicted', 0)}",
    )

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "passed": passed_count == len(checks),
        "checks_passed": passed_count,
        "checks_total": len(checks),
        "checks": checks,
    }