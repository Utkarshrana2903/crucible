from __future__ import annotations

import io
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

LEDGER_ATTACHMENT_NAME = "audit_ledger.json"

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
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
_LIST_WRAPPER_KEYS = ("items", "results", "data", "movies", "events", "orders", "products", "listings", "records")
_BATCH_ARRAY_KEYS = ("ratings", "items", "seats", "bookings", "orders", "line_items")


def _clean_text(value: Any, max_len: int | None = None) -> str:
    if value is None:
        return ""
    s = _CONTROL_CHAR_RE.sub("", str(value)).strip()
    if max_len is not None and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "..."
    return s


def _p_text(value: Any, max_len: int | None = None) -> str:
    return escape(_clean_text(value, max_len=max_len))


def _register_unicode_fonts() -> tuple[str, str]:
    """Register a Unicode-capable system TTF font when available; fall back to Helvetica."""
    candidates = [
        (Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\arialbd.ttf"), "CrucibleSans", "CrucibleSans-Bold"),
        (Path(r"C:\Windows\Fonts\segoeui.ttf"), Path(r"C:\Windows\Fonts\segoeuib.ttf"), "CrucibleSans", "CrucibleSans-Bold"),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            "CrucibleSans",
            "CrucibleSans-Bold",
        ),
    ]
    registered = set(pdfmetrics.getRegisteredFontNames())
    if "CrucibleSans" in registered and "CrucibleSans-Bold" in registered:
        return "CrucibleSans", "CrucibleSans-Bold"

    for reg_path, bold_path, reg_name, bold_name in candidates:
        if reg_path.is_file() and bold_path.is_file():
            try:
                pdfmetrics.registerFont(TTFont(reg_name, str(reg_path)))
                pdfmetrics.registerFont(TTFont(bold_name, str(bold_path)))
                return reg_name, bold_name
            except Exception:
                continue
    return "Helvetica", "Helvetica-Bold"


def _extract_entities_from_payload(payload: Any, catalog: dict[str, str]) -> None:
    """Recursively harvest (entity_id -> human label) mappings from live API responses."""
    if isinstance(payload, list):
        for elem in payload:
            if isinstance(elem, dict):
                _extract_entities_from_payload(elem, catalog)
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

    if ent_id is not None and ent_label is not None:
        # Prefer richer / primary catalog titles; ignore review titles attached to review objects
        if "content" not in payload and "review_text" not in payload:
            catalog.setdefault(ent_id, ent_label)

    for wk in _LIST_WRAPPER_KEYS:
        sub = payload.get(wk)
        if isinstance(sub, list):
            _extract_entities_from_payload(sub, catalog)


def _extract_entity_id_from_event(event: dict[str, Any], body_override: dict[str, Any] | None = None) -> str | None:
    req = body_override if body_override is not None else event.get("request_body")
    if isinstance(req, dict):
        for k in _ID_KEYS:
            v = req.get(k)
            if v is not None and not isinstance(v, (dict, list, bool)):
                return str(v)

    # Match template path parameter from endpoint_id against concrete URL path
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
    if "booking" in low or "seat" in low or "ticket" in low:
        return "booking_cancel" if m == "DELETE" else "booking"
    if "order" in low or "cart" in low or "checkout" in low:
        return "order_cancel" if m == "DELETE" else "order"
    if "event" in low:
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
        "amount",
        "price",
    ):
        if key in src and src[key] is not None:
            details[key] = src[key]

    # Review headline & body
    for hkey in ("title", "headline", "subject"):
        if isinstance(src.get(hkey), str) and src[hkey].strip():
            details["review_title"] = src[hkey].strip()
            break
    for tkey in ("content", "review_text", "review_body", "comment", "notes", "body", "text"):
        if isinstance(src.get(tkey), str) and src[tkey].strip():
            details["review_text"] = src[tkey].strip()
            break

    # Server-assigned record IDs (e.g. booking_id, order_id, id) from response
    if isinstance(resp_obj, dict):
        for rkey in ("booking_id", "order_id", "ticket_id", "reservation_id", "confirmation_code", "id"):
            rv = resp_obj.get(rkey)
            if rv is not None and not isinstance(rv, (dict, list, bool)):
                details["server_record_id"] = str(rv)
                break
    return details


def build_audit_ledger(run_dir: Path) -> dict[str, Any]:
    """Compile a lossless, repo-agnostic audit ledger from `sim_manifest.json` + `traces.jsonl`."""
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
            "total_requests": sstate.get("total_requests", 0),
            "preferred_tags": (a.get("preferences") or {}).get("preferred_tags", []),
        }

    # Pass 1: Build Entity Catalog from all GET responses & collect endpoint telemetry
    entity_catalog: dict[str, str] = {}
    endpoint_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "errors": 0, "latencies": []})
    raw_events: list[dict[str, Any]] = []

    with traces_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            ev = json.loads(line)
            raw_events.append(ev)

            ep_id = str(ev.get("endpoint_id") or "")
            sc = ev.get("status_code")
            lat = ev.get("latency_ms")
            endpoint_stats[ep_id]["count"] += 1
            if sc is None or int(sc) >= 400:
                endpoint_stats[ep_id]["errors"] += 1
            if lat is not None:
                endpoint_stats[ep_id]["latencies"].append(float(lat))

            method = str(ev.get("method") or "").upper()
            if method == "GET" and sc is not None and int(sc) < 400:
                _extract_entities_from_payload(ev.get("response_body"), entity_catalog)

    # Pass 2: Normalize every write/mutating action (expanding batch arrays like onboarding ratings or cart orders)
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
        actor = actors_by_id.get(aid, {"actor_id": aid, "display_name": aid, "username": aid, "role": "user", "persona_id": ""})
        action_kind = _infer_action_kind(method, ep_id)
        req_body = ev.get("request_body")
        resp_body = ev.get("response_body")

        sub_items: list[dict[str, Any]] = []
        if isinstance(req_body, dict):
            for bk in _BATCH_ARRAY_KEYS:
                if isinstance(req_body.get(bk), list) and req_body[bk] and isinstance(req_body[bk][0], dict):
                    sub_items = [x for x in req_body[bk] if isinstance(x, dict)]
                    break

        items_to_record = sub_items if sub_items else [req_body if isinstance(req_body, dict) else {}]
        for sub_obj in items_to_record:
            ent_id = _extract_entity_id_from_event(ev, body_override=sub_obj if sub_items else None)
            ent_label = entity_catalog.get(ent_id, "") if ent_id is not None else ""
            if not ent_label and isinstance(resp_body, dict):
                for lk in _LABEL_KEYS:
                    if isinstance(resp_body.get(lk), str) and resp_body[lk].strip() and "content" not in resp_body:
                        ent_label = resp_body[lk].strip()
                        break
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

    # Pass 3: Aggregate entity index ("236 agents rated Interstellar", "180 bookings for Event #12", etc.)
    entity_buckets: dict[str, dict[str, Any]] = {}
    for act in actions:
        eid = act.get("entity_id")
        if eid is None:
            continue
        b = entity_buckets.get(eid)
        if b is None:
            b = {
                "entity_id": eid,
                "entity_label": act.get("entity_label") or f"Entity #{eid}",
                "total_actions": 0,
                "agents": set(),
                "by_action_kind": Counter(),
                "by_endpoint": Counter(),
                "ratings": [],
                "review_count": 0,
            }
            entity_buckets[eid] = b
        elif b["entity_label"].startswith("Entity #") and act.get("entity_label") and not act["entity_label"].startswith("Entity #"):
            b["entity_label"] = act["entity_label"]

        b["total_actions"] += 1
        b["agents"].add(act["actor_id"])
        b["by_action_kind"][act["action_kind"]] += 1
        b["by_endpoint"][act["endpoint_id"]] += 1
        det = act.get("details") or {}
        if "rating" in det and isinstance(det["rating"], (int, float)):
            if act["action_kind"] in {"rate", "onboarding_rate", "review"}:
                b["ratings"].append(float(det["rating"]))
        if act["action_kind"] == "review":
            b["review_count"] += 1

    entity_summary: list[dict[str, Any]] = []
    for eid, b in entity_buckets.items():
        ratings_list = b["ratings"]
        entity_summary.append(
            {
                "entity_id": eid,
                "entity_label": b["entity_label"],
                "unique_agents": len(b["agents"]),
                "total_actions": b["total_actions"],
                "rating_count": len(ratings_list),
                "avg_rating": round(sum(ratings_list) / len(ratings_list), 2) if ratings_list else None,
                "review_count": b["review_count"],
                "by_action_kind": dict(b["by_action_kind"]),
                "by_endpoint": dict(b["by_endpoint"]),
                "agent_ids": sorted(b["agents"]),
            }
        )
    entity_summary.sort(key=lambda x: (-x["unique_agents"], -x["total_actions"], x["entity_label"]))

    # Endpoint summary table
    endpoint_summary: list[dict[str, Any]] = []
    for ep_id, st in sorted(endpoint_stats.items()):
        lats = sorted(st["latencies"])
        p50 = round(lats[len(lats) // 2], 1) if lats else 0.0
        p95 = round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 1) if lats else 0.0
        endpoint_summary.append(
            {
                "endpoint_id": ep_id,
                "count": st["count"],
                "errors": st["errors"],
                "p50_ms": p50,
                "p95_ms": p95,
            }
        )

    # Ordered per-agent list
    agents_list = []
    for aid in sorted(actors_by_id.keys()):
        info = dict(actors_by_id[aid])
        info["actions"] = agent_actions.get(aid, [])
        agents_list.append(info)

    return {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": manifest.get("run_id", run_dir.name),
        "repo_name": manifest.get("repo_name", ""),
        "target_base_url": manifest.get("target_base_url", ""),
        "seed": manifest.get("seed"),
        "role_counts": manifest.get("role_counts", {}),
        "workflows": meta.get("workflows", []),
        "metrics": manifest.get("metrics", {}),
        "total_actors": len(agents_list),
        "total_recorded_actions": len(actions),
        "distinct_entities": len(entity_summary),
        "endpoint_summary": endpoint_summary,
        "entity_summary": entity_summary,
        "agents": agents_list,
        "actions": actions,
    }


def _format_action_line(act: dict[str, Any]) -> str:
    kind = act.get("action_kind", "write")
    eid = act.get("entity_id")
    label = act.get("entity_label") or ""
    det = act.get("details") or {}
    sc = act.get("status_code")

    target = f"[{eid}] {label}" if eid is not None else label
    extras: list[str] = []
    if "rating" in det:
        extras.append(f"rating={det['rating']}")
    if "status" in det:
        extras.append(f"status={det['status']}")
    if "event_type" in det:
        extras.append(f"event={det['event_type']}")
    if "quantity" in det:
        extras.append(f"qty={det['quantity']}")
    if "seat" in det or "seat_number" in det:
        extras.append(f"seat={det.get('seat') or det.get('seat_number')}")
    if "server_record_id" in det:
        extras.append(f"ref={det['server_record_id']}")
    extra_str = f" ({', '.join(extras)})" if extras else ""

    base = f"<b>{_p_text(kind)}</b> -> {_p_text(target, 90)}{_p_text(extra_str)} [HTTP {sc}]"
    if det.get("review_title") or det.get("review_text"):
        ht = _p_text(det.get("review_title", ""), 120)
        rt = _p_text(det.get("review_text", ""), 500)
        base += f"<br/><i>Headline:</i> {ht}<br/><i>Review:</i> {rt}"
    return base


def _add_chunked_table(
    story: list[Any],
    headers: list[str],
    rows: list[list[Any]],
    col_widths: list[float],
    style_cmds: list[tuple[Any, ...]],
    *,
    chunk_size: int = 30,
) -> None:
    """Split large tables into small chunks so ReportLab renders 100+ pages in seconds."""
    if not rows:
        return
    for start in range(0, len(rows), chunk_size):
        chunk = [headers] + rows[start : start + chunk_size]
        tbl = Table(chunk, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(TableStyle(style_cmds))
        story.append(tbl)
        story.append(Spacer(1, 3 * mm))


def generate_audit_pdf(
    run_dir: Path,
    output_pdf: Path | None = None,
    *,
    max_entities_in_pdf: int = 500,
    max_agents_in_pdf: int | None = None,
) -> dict[str, Any]:
    """Generate a multi-page hybrid PDF dossier with lossless embedded `audit_ledger.json`."""
    run_dir = Path(run_dir).resolve()
    ledger = build_audit_ledger(run_dir)
    if output_pdf is None:
        output_pdf = run_dir / f"{ledger['run_id']}_audit_dossier.pdf"
    output_pdf = Path(output_pdf).resolve()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    font_reg, font_bold = _register_unicode_fonts()
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "CrucibleTitle",
        parent=styles["Title"],
        fontName=font_bold,
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=6,
    )
    h1_style = ParagraphStyle(
        "CrucibleH1",
        parent=styles["Heading1"],
        fontName=font_bold,
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#1E293B"),
        spaceBefore=8,
        spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "CrucibleBody",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8.5,
        leading=11.5,
        textColor=colors.HexColor("#1E293B"),
    )
    cell_style = ParagraphStyle(
        "CrucibleCell",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=7.5,
        leading=9.8,
        textColor=colors.HexColor("#0F172A"),
    )
    cell_bold = ParagraphStyle(
        "CrucibleCellBold",
        parent=cell_style,
        fontName=font_bold,
    )

    tbl_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("FONTNAME", (0, 1), (-1, -1), font_reg),
        ("FONTSIZE", (0, 1), (-1, -1), 7.5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]

    story: list[Any] = []
    metrics = ledger.get("metrics") or {}
    intel = metrics.get("intelligence") or {}

    # === SECTION 1: EXECUTIVE SUMMARY ===
    story.append(Paragraph(f"Crucible Simulation Audit Dossier", title_style))
    story.append(
        Paragraph(
            f"<b>Run ID:</b> {_p_text(ledger['run_id'])} &nbsp;|&nbsp; "
            f"<b>Repo:</b> {_p_text(ledger['repo_name'])} &nbsp;|&nbsp; "
            f"<b>Target:</b> {_p_text(ledger['target_base_url'])} &nbsp;|&nbsp; "
            f"<b>Seed:</b> {_p_text(ledger['seed'])}",
            body_style,
        )
    )
    story.append(
        Paragraph(
            f"<b>Embedded Machine Ledger:</b> <code>{LEDGER_ATTACHMENT_NAME}</code> is attached losslessly inside this PDF "
            f"for instant Python/CLI querying across all {ledger['total_actors']} agents and {ledger['total_recorded_actions']} write actions.",
            body_style,
        )
    )
    story.append(Spacer(1, 5 * mm))

    summary_rows = [
        ["Population (Auth / Retired / Failed)", f"{metrics.get('total_actors', ledger['total_actors'])} ({metrics.get('authenticated_actors', '-')} / {metrics.get('retired_actors', '-')} / {metrics.get('failed_actors', 0)})"],
        ["Workflows (Completed / Failed / Abandoned)", f"{metrics.get('workflows_completed', '-')} / {metrics.get('workflows_failed', '-')} / {metrics.get('workflows_abandoned', '-')}"],
        ["Active Workflows", ", ".join(ledger.get("workflows") or []) or "-"],
        ["Total HTTP Requests / Achieved RPS", f"{metrics.get('total_requests', '-')} / {metrics.get('achieved_rps', '-')} req/s"],
        ["Latency p50 / p95", f"{metrics.get('latency_p50_ms', '-')} ms / {metrics.get('latency_p95_ms', '-')} ms"],
        ["Action Failure Rate", f"{round(float(metrics.get('action_failure_rate', 0.0)) * 100, 2)}% ({metrics.get('action_failed', 0)}/{metrics.get('action_total', 0)})"],
        ["Intelligence (T1 / T2 / T3 LLM / Fallback)", f"{intel.get('tier1_parametric_decisions', 0)} / {intel.get('tier2_cached_decisions', 0)} / {intel.get('tier3_llm_decisions', 0)} / {intel.get('llm_fallbacks', 0)}"],
        ["Recorded Write Actions / Distinct Entities", f"{ledger['total_recorded_actions']} actions across {ledger['distinct_entities']} distinct entities"],
    ]
    story.append(Paragraph("1. Executive Simulation Summary", h1_style))
    _add_chunked_table(
        story,
        ["Metric", "Value"],
        [[Paragraph(_p_text(k), cell_bold), Paragraph(_p_text(v), cell_style)] for k, v in summary_rows],
        [68 * mm, 114 * mm],
        tbl_style,
    )

    # Endpoint breakdown
    story.append(Paragraph("2. Endpoint Traffic & Latency Breakdown", h1_style))
    ep_rows = [
        [
            Paragraph(_p_text(e["endpoint_id"]), cell_style),
            str(e["count"]),
            str(e["errors"]),
            f"{e['p50_ms']} ms",
            f"{e['p95_ms']} ms",
        ]
        for e in ledger["endpoint_summary"]
    ]
    _add_chunked_table(
        story,
        ["Endpoint", "Hits", "Errors", "p50", "p95"],
        ep_rows,
        [96 * mm, 20 * mm, 18 * mm, 24 * mm, 24 * mm],
        tbl_style,
        chunk_size=35,
    )

    # === SECTION 3: ENTITY CROSS-VERIFICATION INDEX ===
    story.append(PageBreak())
    shown_entities = ledger["entity_summary"][:max_entities_in_pdf]
    story.append(
        Paragraph(
            f"3. Entity Cross-Verification Index (Top {len(shown_entities)} of {ledger['distinct_entities']} Distinct Entities)",
            h1_style,
        )
    )
    story.append(
        Paragraph(
            "Aggregated write interactions per entity across all simulated actors. Use this table (or the embedded JSON ledger) "
            "to cross-verify movie ratings/reviews, booked event seats, or merchant orders against the live database.",
            body_style,
        )
    )
    story.append(Spacer(1, 3 * mm))

    ent_rows = []
    for ent in shown_entities:
        kinds_str = ", ".join(f"{k}:{v}" for k, v in sorted(ent["by_action_kind"].items()))
        avg_str = f"{ent['avg_rating']:.2f} ({ent['rating_count']})" if ent["avg_rating"] is not None else "-"
        ent_rows.append(
            [
                Paragraph(_p_text(ent["entity_id"]), cell_style),
                Paragraph(_p_text(ent["entity_label"], 70), cell_bold),
                str(ent["unique_agents"]),
                avg_str,
                str(ent["review_count"]),
                Paragraph(_p_text(kinds_str, 80), cell_style),
            ]
        )
    _add_chunked_table(
        story,
        ["Entity ID", "Entity Name / Label", "Agents", "Avg Rating (n)", "Reviews", "Actions Breakdown"],
        ent_rows,
        [20 * mm, 58 * mm, 14 * mm, 24 * mm, 15 * mm, 51 * mm],
        tbl_style,
        chunk_size=30,
    )

    # === SECTION 4: FULL PER-AGENT ACTIVITY DOSSIER ===
    story.append(PageBreak())
    agents_to_render = ledger["agents"] if max_agents_in_pdf is None else ledger["agents"][:max_agents_in_pdf]
    story.append(
        Paragraph(
            f"4. Full Per-Agent Activity Dossier ({len(agents_to_render)} of {ledger['total_actors']} Agents)",
            h1_style,
        )
    )
    story.append(
        Paragraph(
            "Complete chronological audit trail of every mutating action executed by each synthetic user account, "
            "including server user IDs, rated/interacted entities, and full LLM-authored review prose.",
            body_style,
        )
    )
    story.append(Spacer(1, 3 * mm))

    agent_rows: list[list[Any]] = []
    for ag in agents_to_render:
        id_block = (
            f"<b>{_p_text(ag['actor_id'])}</b><br/>"
            f"{_p_text(ag.get('display_name', ''), 40)}<br/>"
            f"<i>{_p_text(ag.get('persona_id', ''), 36)}</i><br/>"
            f"db_id={_p_text(ag.get('server_user_id', '-'))}"
        )
        acts = ag.get("actions") or []
        if acts:
            act_html = "<br/><br/>".join(_format_action_line(a) for a in acts)
        else:
            act_html = "<i>Read-only exploration (no mutating writes).</i>"
        agent_rows.append([Paragraph(id_block, cell_style), Paragraph(act_html, cell_style)])

    _add_chunked_table(
        story,
        ["Agent Identity", "Completed Actions & Verifiable Evidence"],
        agent_rows,
        [44 * mm, 138 * mm],
        tbl_style,
        chunk_size=25,
    )

    # Render PDF to memory buffer
    run_id_str = ledger["run_id"]
    repo_str = ledger["repo_name"]

    def _draw_footer(canvas_obj: Any, doc_obj: Any) -> None:
        canvas_obj.saveState()
        canvas_obj.setFont(font_reg, 7.5)
        canvas_obj.setFillColor(colors.HexColor("#64748B"))
        canvas_obj.drawString(14 * mm, 10 * mm, f"Crucible Audit Dossier | {repo_str} | {run_id_str}")
        canvas_obj.drawRightString(A4[0] - 14 * mm, 10 * mm, f"Page {doc_obj.page}")
        canvas_obj.restoreState()

    pdf_buf = io.BytesIO()
    doc = SimpleDocTemplate(
        pdf_buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"Crucible Audit Dossier - {run_id_str}",
        author="Crucible Simulation Engine",
    )
    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    pdf_buf.seek(0)

    # Embed lossless audit_ledger.json inside the PDF using pypdf
    ledger_bytes = json.dumps(ledger, ensure_ascii=False).encode("utf-8")
    writer = PdfWriter(clone_from=pdf_buf)
    writer.add_attachment(filename=LEDGER_ATTACHMENT_NAME, data=ledger_bytes)
    writer.add_metadata(
        {
            "/Title": f"Crucible Audit Dossier - {run_id_str}",
            "/Author": "Crucible",
            "/Subject": f"Simulation Audit Dossier ({ledger['total_actors']} actors, {ledger['total_recorded_actions']} actions)",
        }
    )
    with output_pdf.open("wb") as out_fh:
        writer.write(out_fh)

    page_count = len(writer.pages)
    size_mb = round(output_pdf.stat().st_size / (1024 * 1024), 2)
    return {
        "pdf_path": str(output_pdf),
        "pages": page_count,
        "size_mb": size_mb,
        "total_actors": ledger["total_actors"],
        "total_actions": ledger["total_recorded_actions"],
        "distinct_entities": ledger["distinct_entities"],
        "embedded_attachment": LEDGER_ATTACHMENT_NAME,
    }


def load_ledger_from_pdf(pdf_path: Path) -> dict[str, Any]:
    """Extract the lossless embedded `audit_ledger.json` directly from a Crucible PDF dossier."""
    reader = PdfReader(str(pdf_path))
    attachments = reader.attachments
    if LEDGER_ATTACHMENT_NAME not in attachments or not attachments[LEDGER_ATTACHMENT_NAME]:
        raise ValueError(f"No '{LEDGER_ATTACHMENT_NAME}' attachment found inside {pdf_path}")
    raw = attachments[LEDGER_ATTACHMENT_NAME][0]
    return json.loads(raw.decode("utf-8"))


def query_audit_pdf(
    pdf_path: Path,
    *,
    entity: str | None = None,
    agent_id: str | None = None,
    action_kind: str | None = None,
    endpoint_contains: str | None = None,
    top_n: int = 15,
) -> dict[str, Any]:
    """Query an embedded Crucible PDF dossier for exact entity counts, agent histories, or top items."""
    ledger = load_ledger_from_pdf(pdf_path)

    if agent_id:
        needle = agent_id.strip().lower()
        matched_agents = [
            a
            for a in ledger.get("agents", [])
            if needle in str(a.get("actor_id", "")).lower()
            or needle in str(a.get("username", "")).lower()
            or needle in str(a.get("display_name", "")).lower()
        ]
        return {"mode": "agent", "query": agent_id, "count": len(matched_agents), "agents": matched_agents[:25]}

    if entity:
        needle = entity.strip().lower()
        matched_actions = []
        for act in ledger.get("actions", []):
            label = str(act.get("entity_label") or "").lower()
            eid = str(act.get("entity_id") or "").lower()
            if needle not in label and needle != eid:
                continue
            if action_kind and act.get("action_kind") != action_kind:
                continue
            if endpoint_contains and endpoint_contains.lower() not in str(act.get("endpoint_id", "")).lower():
                continue
            matched_actions.append(act)

        unique_agents = sorted({a["actor_id"] for a in matched_actions})
        by_kind = Counter(a["action_kind"] for a in matched_actions)
        ratings = [
            float(a["details"]["rating"])
            for a in matched_actions
            if isinstance((a.get("details") or {}).get("rating"), (int, float))
        ]
        return {
            "mode": "entity",
            "query": entity,
            "unique_agents": len(unique_agents),
            "total_actions": len(matched_actions),
            "by_action_kind": dict(by_kind),
            "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
            "agent_ids": unique_agents,
            "actions": matched_actions,
        }

    # Default: return top interacted entities
    return {
        "mode": "top_entities",
        "run_id": ledger.get("run_id"),
        "total_actors": ledger.get("total_actors"),
        "total_actions": ledger.get("total_recorded_actions"),
        "distinct_entities": ledger.get("distinct_entities"),
        "top_entities": ledger.get("entity_summary", [])[:top_n],
    }