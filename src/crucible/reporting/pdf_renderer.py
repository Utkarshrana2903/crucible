from __future__ import annotations

import hashlib
import io
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from pypdf import PdfReader, PdfWriter

# Raise pypdf default 75 MB stream ceiling to 512 MB for 7k-10k actor lossless audit dossiers
_CRUCIBLE_PDF_STREAM_LIMIT = 512 * 1024 * 1024
try:
    from pypdf import Configuration as _PyPDFConfig
except ImportError:
    try:
        from pypdf._configuration import Configuration as _PyPDFConfig  # type: ignore
    except ImportError:
        _PyPDFConfig = None  # type: ignore

if _PyPDFConfig is not None:
    for _attr in (
        "array_based_stream_maximum_output_length",
        "flate_maximum_row_length",
        "maximum_declared_stream_length",
        "stream_decoding_work_maximum_length",
        "stream_parsing_work_maximum_count",
        "zlib_maximum_output_length",
        "zlib_maximum_recovery_input_length",
    ):
        if hasattr(_PyPDFConfig, _attr):
            setattr(_PyPDFConfig, _attr, _CRUCIBLE_PDF_STREAM_LIMIT)
from reportlab.graphics.shapes import Drawing, Rect, String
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

from crucible.reporting.model import (
    LEDGER_ATTACHMENT_NAME,
    MANIFEST_ATTACHMENT_NAME,
    REPORT_SCHEMA_VERSION,
    build_canonical_report_model,
    validate_report_model,
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_PLACEHOLDER_PATTERNS = (
    re.compile(r"p50\s*=\s*-"),
    re.compile(r"p95\s*=\s*-"),
    re.compile(r"\(\s*-\s*/\s*-"),
    re.compile(r"-\s*req/s"),
)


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


class _BookmarkedDocTemplate(SimpleDocTemplate):
    """Tracks exact 0-based page numbers for every H1/H2 heading to emit clickable PDF bookmarks."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.outline_entries: list[tuple[str, int, int]] = []

    def afterFlowable(self, flowable: Any) -> None:
        if isinstance(flowable, Paragraph):
            sname = getattr(flowable.style, "name", "")
            if sname == "CrucibleH1":
                self.outline_entries.append((flowable.getPlainText().strip(), max(0, self.page - 1), 0))
            elif sname == "CrucibleH2":
                self.outline_entries.append((flowable.getPlainText().strip(), max(0, self.page - 1), 1))


def _format_rating_breakdown(dist: dict[str, int]) -> str:
    if not dist:
        return "None"
    return ", ".join(f"{score}: {cnt}" for score, cnt in dist.items())


def _build_horizontal_bar_chart(
    items: list[tuple[str, int]],
    *,
    font_reg: str,
    font_bold: str,
    bar_color: Any,
    width: float = 180 * mm,
    row_height: float = 7.2 * mm,
    label_width: float = 38 * mm,
) -> Drawing:
    total = max(1, sum(v for _, v in items))
    max_val = max((v for _, v in items), default=1) or 1
    height = max(18 * mm, len(items) * row_height + 6 * mm)
    bar_area = width - label_width - 28 * mm

    d = Drawing(width, height)
    d.add(
        Rect(
            0,
            0,
            width,
            height,
            fillColor=colors.HexColor("#F8FAFC"),
            strokeColor=colors.HexColor("#CBD5E1"),
            strokeWidth=0.5,
            rx=3,
            ry=3,
        )
    )

    for idx, (label, val) in enumerate(items):
        y_center = height - (idx + 1) * row_height - 0.5 * mm
        bar_y = y_center + 0.8 * mm
        bar_h = row_height - 2.6 * mm
        bar_w = max(2.0, (val / max_val) * bar_area)
        pct = (val / total) * 100.0

        d.add(
            String(
                4 * mm,
                bar_y + 1.1 * mm,
                _clean_text(label, 24),
                fontName=font_bold,
                fontSize=7.5,
                fillColor=colors.HexColor("#1E293B"),
            )
        )
        d.add(
            Rect(
                label_width,
                bar_y,
                bar_area,
                bar_h,
                fillColor=colors.HexColor("#E2E8F0"),
                strokeColor=None,
                rx=1.5,
                ry=1.5,
            )
        )
        d.add(
            Rect(
                label_width,
                bar_y,
                bar_w,
                bar_h,
                fillColor=bar_color,
                strokeColor=None,
                rx=1.5,
                ry=1.5,
            )
        )
        d.add(
            String(
                label_width + bar_area + 3 * mm,
                bar_y + 1.1 * mm,
                f"{val} ({pct:.1f}%)",
                fontName=font_reg,
                fontSize=7.3,
                fillColor=colors.HexColor("#334155"),
            )
        )
    return d


def _generate_executive_narrative(model: dict[str, Any]) -> list[str]:
    ex = model["execution"]
    intel = model["intelligence"]
    ra = model["rating_audit"]
    sim_cfg = model["simulation_config"]
    bullets: list[str] = []

    fail_pct = round(float(ex["action_failure_rate"]) * 100.0, 2)
    bullets.append(
        f"<b>Population & Completion:</b> {ex['population_total']:,} registered actors "
        f"({ex['actors_authenticated']:,} authenticated, {ex['actors_retired']:,} retired, {ex['actors_failed']:,} failed) "
        f"completed {ex['workflows_completed']:,}/{ex['workflows_started']:,} workflows "
        f"({ex['workflows_failed']} failed, {ex['workflows_abandoned']} abandoned) with a <b>{fail_pct:.2f}%</b> action failure rate."
    )

    if ex["p50_ms"] is not None and ex["p95_ms"] is not None:
        bullets.append(
            f"<b>Throughput & Latency:</b> Executed {ex['total_requests']:,} live HTTP requests in {ex['duration_human']} "
            f"at <b>{ex['achieved_rps']} req/s</b> (cap {ex['rps_limit']}/s, concurrency {ex['peak_active_actors']}/{ex['concurrency_limit']}). "
            f"Overall request latency was <b>p50 = {ex['p50_ms']:.2f} ms</b> and <b>p95 = {ex['p95_ms']:.2f} ms</b> "
            f"(computed directly across {ex['latency_sample_count']:,} raw trace samples)."
        )

    bullets.append(
        f"<b>Simulation Scope:</b> Executed in <b>{sim_cfg['simulation_mode']}</b> mode across role(s) "
        f"<code>{_p_text(', '.join(sim_cfg['active_roles']))}</code>; WorldBus status: {_p_text(sim_cfg['world_bus_status'])}."
    )

    if ra["rating_bearing_submissions"] > 0:
        ops = ra["submissions_by_operation"]
        bullets.append(
            f"<b>Rating-Bearing Submissions (Event-Level):</b> Observed <b>{ra['rating_bearing_submissions']:,}</b> rating-bearing "
            f"submissions ({ops['rate']:,} standalone ratings, {ops['onboarding_rate']:,} onboarding ratings, {ops['review']:,} reviews with ratings) "
            f"covering <b>{ra['distinct_actor_entity_pairs']:,}</b> distinct (actor, entity) pairs alongside {ra['rating_deletions']:,} rating deletions. "
            f"Average submitted rating: <b>{ra['avg_submitted_rating']:.2f} / 5.0</b>."
        )

    if intel["tier3_llm_decisions"] > 0:
        bullets.append(
            f"<b>Local LLM Outputs:</b> Tier 3 local inference produced <b>{intel['tier3_llm_decisions']:,}</b> outputs "
            f"with <b>{intel['llm_fallbacks']}</b> deterministic fallbacks across {model['distinct_entities']:,} distinct entities."
        )

    ents = model.get("entity_summary") or []
    if ents:
        top3 = ", ".join(f"{e['entity_label']} ({e['unique_agents']} agents)" for e in ents[:3])
        multi_cnt = sum(1 for e in ents if e["unique_agents"] >= 2)
        bullets.append(
            f"<b>Catalog Spread:</b> Audited writes touched <b>{len(ents):,}</b> distinct entities "
            f"({multi_cnt:,} with 2+ unique agents). Highest-traffic entities: {_p_text(top3)}."
        )
    return bullets


def _format_entity_spotlight_prose(ent: dict[str, Any]) -> str:
    parts = [
        f"Interacted with by <b>{ent['unique_agents']} unique agents</b> across <b>{ent['total_actions']}</b> write actions."
    ]
    if ent["rating_count"] > 0:
        r_str = _format_rating_breakdown(ent.get("rating_distribution") or {})
        parts.append(
            f"<b>Rating-bearing submissions:</b> {ent['rating_count']} submission(s) across {ent['unique_raters']} unique actor(s) "
            f"(avg submitted <b>{ent['avg_rating']:.2f} / 5.0</b>) — scores: {_p_text(r_str)}."
        )
    if ent["review_count"] > 0:
        parts.append(f"<b>Written Reviews:</b> {ent['review_count']} review(s) by {ent['unique_reviewers']} unique reviewer(s).")

    other_kinds = [f"{k}: {v}" for k, v in sorted(ent.get("by_action_kind", {}).items())]
    if other_kinds:
        parts.append(f"<b>Action Mix:</b> {_p_text(', '.join(other_kinds))}.")

    sample_ids = ent.get("agent_ids") or []
    if sample_ids:
        shown = ", ".join(sample_ids[:8])
        more = f" (+{len(sample_ids) - 8} more)" if len(sample_ids) > 8 else ""
        parts.append(f"<b>Agents:</b> <code>{_p_text(shown)}{_p_text(more)}</code>")
    return "<br/>".join(parts)


def _select_stratified_reviews(review_actions: list[dict[str, Any]], limit: int) -> list[tuple[str, list[dict[str, Any]]]]:
    high, mid, low = [], [], []
    for a in review_actions:
        r = (a.get("details") or {}).get("rating")
        rv = float(r) if isinstance(r, (int, float)) else 3.0
        if rv >= 4.0:
            high.append(a)
        elif rv <= 2.0:
            low.append(a)
        else:
            mid.append(a)

    def _sample_even(arr: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
        if not arr or k <= 0:
            return []
        if len(arr) <= k:
            return arr
        step = len(arr) / k
        return [arr[int(i * step)] for i in range(k)]

    per_bucket = max(1, limit // 3)
    rem = max(0, limit - per_bucket * 3)
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    h_pick = _sample_even(high, per_bucket + rem)
    m_pick = _sample_even(mid, per_bucket)
    l_pick = _sample_even(low, per_bucket)
    if h_pick:
        groups.append((f"Enthusiastic / High-Rated Reviews (Submitted >= 4.0 | {len(high)} total)", h_pick))
    if m_pick:
        groups.append((f"Mixed / Nuanced Reviews (Submitted 2.5 - 3.5 | {len(mid)} total)", m_pick))
    if l_pick:
        groups.append((f"Critical / Low-Rated Reviews (Submitted <= 2.0 | {len(low)} total)", l_pick))
    return groups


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
    trailing_spacer: bool = True,
) -> None:
    if not rows:
        return
    total_chunks = (len(rows) + chunk_size - 1) // chunk_size
    for c_idx, start in enumerate(range(0, len(rows), chunk_size)):
        chunk = [headers] + rows[start : start + chunk_size]
        tbl = Table(chunk, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(TableStyle(style_cmds))
        story.append(tbl)
        is_last = c_idx == total_chunks - 1
        if not is_last or trailing_spacer:
            story.append(Spacer(1, 2.5 * mm))


def generate_audit_pdf(
    run_dir: Path,
    output_pdf: Path | None = None,
    *,
    mode: str = "grouped",
    min_agents_in_table: int = 1,
    max_entities_in_pdf: int = 180,
    spotlight_entities: int = 15,
    sample_reviews_in_pdf: int = 30,
    max_agents_in_pdf: int | None = None,
    canonical_model: dict[str, Any] | None = None,
    export_ledger_json: bool = True,
    strict_validate: bool = True,
) -> dict[str, Any]:
    """Render a grouped or full PDF from the canonical model with bookmarks and SHA-256 round-trip verification."""
    run_dir = Path(run_dir).resolve()
    mode_norm = mode.strip().lower()
    if mode_norm not in {"grouped", "full"}:
        raise ValueError(f"Unsupported PDF mode '{mode}'. Use 'grouped' or 'full'.")

    model = canonical_model if canonical_model is not None else build_canonical_report_model(run_dir)
    validation = validate_report_model(model)
    if strict_validate and not validation["passed"]:
        failed = [f"{c['check']} ({c['detail']})" for c in validation["checks"] if not c["passed"]]
        raise ValueError(f"Report quality gate failed before PDF export: {'; '.join(failed)}")

    if output_pdf is None:
        suffix = "grouped_report.pdf" if mode_norm == "grouped" else "audit_dossier.pdf"
        output_pdf = run_dir / f"{model['run_id']}_{suffix}"
    output_pdf = Path(output_pdf).resolve()
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    # Canonical ledger serialization & SHA-256 digest computed once before embedding
    ledger_bytes = json.dumps(model, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ledger_sha256 = hashlib.sha256(ledger_bytes).hexdigest()
    ledger_size = len(ledger_bytes)

    standalone_ledger_path: Path | None = None
    if export_ledger_json:
        standalone_ledger_path = run_dir / f"{model['run_id']}_{LEDGER_ATTACHMENT_NAME}"
        standalone_ledger_path.write_bytes(ledger_bytes)

    ex = model["execution"]
    sim_cfg = model["simulation_config"]
    intel = model["intelligence"]
    ra = model["rating_audit"]

    audit_manifest = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "run_id": model["run_id"],
        "repo_name": model["repo_name"],
        "pdf_mode": mode_norm,
        "generated_at": model["generated_at"],
        "ledger": {
            "filename": LEDGER_ATTACHMENT_NAME,
            "sha256": ledger_sha256,
            "size_bytes": ledger_size,
        },
        "simulation": {
            "simulation_mode": sim_cfg["simulation_mode"],
            "active_roles": sim_cfg["active_roles"],
            "population": ex["population_total"],
            "peak_active_actors": ex["peak_active_actors"],
            "max_concurrency": ex["concurrency_limit"],
            "rps_limit": ex["rps_limit"],
            "total_requests": ex["total_requests"],
            "achieved_rps": ex["achieved_rps"],
        },
        "validation": {
            "passed": validation["passed"],
            "checks_passed": validation["checks_passed"],
            "checks_total": validation["checks_total"],
        },
    }
    manifest_bytes = json.dumps(audit_manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")

    font_reg, font_bold = _register_unicode_fonts()
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "CrucibleTitle",
        parent=styles["Title"],
        fontName=font_bold,
        fontSize=19,
        leading=23,
        textColor=colors.HexColor("#0F172A"),
        alignment=0,
        spaceAfter=3,
    )
    subtitle_style = ParagraphStyle(
        "CrucibleSubtitle",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8.8,
        leading=12.0,
        textColor=colors.HexColor("#475569"),
        spaceAfter=6,
    )
    h1_style = ParagraphStyle(
        "CrucibleH1",
        parent=styles["Heading1"],
        fontName=font_bold,
        fontSize=12.5,
        leading=15.5,
        textColor=colors.HexColor("#0F172A"),
        spaceBefore=7,
        spaceAfter=4,
    )
    h2_style = ParagraphStyle(
        "CrucibleH2",
        parent=styles["Heading2"],
        fontName=font_bold,
        fontSize=10.2,
        leading=13.0,
        textColor=colors.HexColor("#1E3A8A"),
        spaceBefore=5,
        spaceAfter=3,
    )
    body_style = ParagraphStyle(
        "CrucibleBody",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=8.4,
        leading=11.6,
        textColor=colors.HexColor("#1E293B"),
        spaceAfter=3,
    )
    bullet_style = ParagraphStyle(
        "CrucibleBullet",
        parent=body_style,
        leftIndent=8,
        bulletIndent=0,
        spaceAfter=3,
    )
    cell_style = ParagraphStyle(
        "CrucibleCell",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=7.4,
        leading=9.6,
        textColor=colors.HexColor("#0F172A"),
    )
    cell_bold = ParagraphStyle("CrucibleCellBold", parent=cell_style, fontName=font_bold)
    kpi_num_style = ParagraphStyle(
        "CrucibleKpiNum",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=15,
        leading=18,
        textColor=colors.HexColor("#0F172A"),
        alignment=1,
    )
    kpi_lbl_style = ParagraphStyle(
        "CrucibleKpiLbl",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=7.4,
        leading=9.4,
        textColor=colors.HexColor("#475569"),
        alignment=1,
    )
    code_style = ParagraphStyle(
        "CrucibleCode",
        parent=styles["Normal"],
        fontName="Courier",
        fontSize=7.4,
        leading=10.0,
        textColor=colors.HexColor("#0F172A"),
        backColor=colors.HexColor("#F1F5F9"),
        leftIndent=6,
        rightIndent=6,
        spaceBefore=3,
        spaceAfter=5,
    )

    tbl_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTSIZE", (0, 0), (-1, 0), 7.8),
        ("FONTNAME", (0, 1), (-1, -1), font_reg),
        ("FONTSIZE", (0, 1), (-1, -1), 7.4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
        ("LEFTPADDING", (0, 0), (-1, -1), 4.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4.5),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
    ]

    story: list[Any] = []

    # === SECTION 1: EXECUTIVE HEADER, KPI CARDS & NARRATIVE ===
    report_title = (
        "Crucible Simulation Analytics & Audit Report"
        if mode_norm == "grouped"
        else "Crucible Full Simulation Audit Dossier"
    )
    story.append(Paragraph(report_title, title_style))
    story.append(
        Paragraph(
            f"<b>{_p_text(str(model['repo_name']).upper())}</b> &middot; RUN <code>{_p_text(model['run_id'])}</code> &nbsp;|&nbsp; "
            f"<b>Target:</b> {_p_text(model['target_base_url'])} &nbsp;|&nbsp; "
            f"<b>Seed:</b> {_p_text(model['seed'])} &nbsp;|&nbsp; "
            f"<b>Schema:</b> v{REPORT_SCHEMA_VERSION}",
            subtitle_style,
        )
    )

    fail_rate_pct = round(float(ex["action_failure_rate"]) * 100.0, 2)
    kpi_data = [
        [
            Paragraph(f"{ex['population_total']:,}", kpi_num_style),
            Paragraph(f"{ex['total_requests']:,}", kpi_num_style),
            Paragraph(f"{fail_rate_pct:.2f}%", kpi_num_style),
            Paragraph(
                f"{intel['tier1_parametric_decisions']:,}"
                if (float(intel.get("llm_ratio") or 0.0) <= 0.0 and intel["tier3_llm_decisions"] == 0)
                else f"{intel['tier3_llm_decisions']:,}",
                kpi_num_style,
            ),
        ],
        [
            Paragraph("Registered Actors<br/>(Auth & Retired)", kpi_lbl_style),
            Paragraph("Total Live HTTP<br/>Requests Recorded", kpi_lbl_style),
            Paragraph("Workflow Action<br/>Failure Rate", kpi_lbl_style),
            Paragraph(
                "Deterministic Policy<br/>(LLM Ratio 0%)"
                if (float(intel.get("llm_ratio") or 0.0) <= 0.0 and intel["tier3_llm_decisions"] == 0)
                else ("Local LLM Outputs<br/>(0 Fallbacks)" if intel["llm_fallbacks"] == 0 else f"Local LLM Outputs<br/>({intel['llm_fallbacks']} Fallbacks)"),
                kpi_lbl_style,
            ),
        ],
    ]
    kpi_tbl = Table(kpi_data, colWidths=[45.5 * mm] * 4)
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                ("BOX", (0, 0), (0, -1), 0.7, colors.HexColor("#CBD5E1")),
                ("BOX", (1, 0), (1, -1), 0.7, colors.HexColor("#CBD5E1")),
                ("BOX", (2, 0), (2, -1), 0.7, colors.HexColor("#CBD5E1")),
                ("BOX", (3, 0), (3, -1), 0.7, colors.HexColor("#CBD5E1")),
                ("LINEABOVE", (0, 0), (-1, 0), 2.5, colors.HexColor("#2563EB")),
                ("TOPPADDING", (0, 0), (-1, 0), 6),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
            ]
        )
    )
    story.append(kpi_tbl)
    story.append(Spacer(1, 4 * mm))

    story.append(Paragraph("1. Executive Findings & Key Takeaways", h1_style))
    for b_html in _generate_executive_narrative(model):
        story.append(Paragraph(f"&bull; &nbsp;{b_html}", bullet_style))

    # === SECTION 2: EXECUTION CONFIGURATION, PERFORMANCE & SIMULATION MODE ===
    story.append(Paragraph("2. Run Configuration, Performance & Simulation Scope", h1_style))
    p50_str = f"{ex['p50_ms']:.2f} ms" if ex["p50_ms"] is not None else "Not available (no raw latency samples)"
    p95_str = f"{ex['p95_ms']:.2f} ms" if ex["p95_ms"] is not None else "Not available (no raw latency samples)"
    rps_str = f"{ex['achieved_rps']} req/s (cap {ex['rps_limit']}/s)" if ex["achieved_rps"] is not None else f"Not available (cap {ex['rps_limit']}/s)"
    rss_str = f"{ex['process_rss_mb']:.2f} MB" if ex.get("process_rss_mb") is not None else "Not captured"

    config_rows = [
        ["Population (Auth / Retired / Failed)", f"{ex['population_total']:,} ({ex['actors_authenticated']:,} / {ex['actors_retired']:,} / {ex['actors_failed']:,})"],
        ["Workflows (Completed / Failed / Abandoned)", f"{ex['workflows_completed']:,} / {ex['workflows_failed']:,} / {ex['workflows_abandoned']:,} (Started: {ex['workflows_started']:,})"],
        ["Active Task Tracks", ", ".join(model.get("workflows") or []) or "None"],
        ["Concurrency (Peak Active / Limit)", f"{ex['peak_active_actors']} / {ex['concurrency_limit']}"],
        ["Throughput & Run Duration", f"{rps_str} | Duration: {ex['duration_human']} ({ex['elapsed_seconds']}s)"],
        ["Overall Latency (Raw Trace Samples)", f"p50 = {p50_str} | p95 = {p95_str} (n = {ex['latency_sample_count']:,})"],
        ["Audited Write Footprint & RSS", f"{model['total_recorded_actions']:,} mutating actions across {model['distinct_entities']:,} distinct entities | Peak RSS: {rss_str}"],
        (
            ["Intelligence Mode (Deterministic Policy)", f"deterministic_policy: T1={intel['tier1_parametric_decisions']:,} | T2_cached={intel['tier2_cached_decisions']:,} | LLM=off (llm_ratio=0%)"]
            if (float(intel.get("llm_ratio") or 0.0) <= 0.0 and intel["tier3_llm_decisions"] == 0)
            else ["Intelligence Tiers (T1 / T2 / T3 / LLM Fallback)", f"{intel['tier1_parametric_decisions']:,} / {intel['tier2_cached_decisions']:,} / {intel['tier3_llm_decisions']:,} / {intel['llm_fallbacks']:,}"]
        ),
        ["Ledger Integrity (SHA-256)", f"{LEDGER_ATTACHMENT_NAME} ({ledger_size:,} bytes) | sha256:{ledger_sha256[:24]}..."],
    ]
    _add_chunked_table(
        story,
        ["Execution Parameter", "Verified Value"],
        [[Paragraph(_p_text(k), cell_bold), Paragraph(_p_text(v), cell_style)] for k, v in config_rows],
        [62 * mm, 120 * mm],
        tbl_style,
    )

    story.append(Paragraph("2.1 Simulation Scope & WorldBus Execution State", h2_style))
    wb = sim_cfg["world_bus"]
    scope_rows = [
        ["Simulation Mode", sim_cfg["simulation_mode"]],
        ["Active Role(s)", ", ".join(f"{r} ({sim_cfg['role_counts'].get(r, 0):,})" for r in sim_cfg["active_roles"])],
        ["Cross-Role Handoffs", sim_cfg["cross_role_handoffs"]],
        ["WorldBus Status", sim_cfg["world_bus_status"]],
        ["WorldBus Event Counters", f"published={wb['published_count']}, delivered={wb['delivered_count']}, processed={wb['processed_count']}, dropped={wb['dropped_count']}, expired={wb['expired_count']}"],
    ]
    _add_chunked_table(
        story,
        ["Simulation Dimension", "Observed Configuration"],
        [[Paragraph(_p_text(k), cell_bold), Paragraph(_p_text(v), cell_style)] for k, v in scope_rows],
        [62 * mm, 120 * mm],
        tbl_style,
    )

    # === SECTION 3: BEHAVIORAL DISTRIBUTIONS, RATING SEMANTICS & COHORTS ===
    story.append(PageBreak())
    story.append(Paragraph("3. Behavioral Distributions & Cohort Analytics", h1_style))

    if ra["rating_bearing_submissions"] > 0:
        ops = ra["submissions_by_operation"]
        story.append(Paragraph(f"3.1 Rating Activity & Submitted Rating Distribution ({ra['rating_bearing_submissions']:,} Submissions)", h2_style))
        story.append(
            Paragraph(
                f"<b>Semantic Distinction:</b> This section measures API-level <i>rating-bearing submission events</i> "
                f"(<b>{ra['rating_bearing_submissions']:,}</b> total: {ops['rate']:,} standalone ratings, {ops['onboarding_rate']:,} onboarding ratings, "
                f"{ops['review']:,} reviews carrying a rating), covering <b>{ra['distinct_actor_entity_pairs']:,}</b> distinct (actor, entity) pairs "
                f"and <b>{ra['rating_deletions']:,}</b> rating deletions. {_p_text(ra['persisted_db_note'])}",
                body_style,
            )
        )
        story.append(
            _build_horizontal_bar_chart(
                [(f"{score} / 5.0", cnt) for score, cnt in ra["submitted_rating_distribution"].items()],
                font_reg=font_reg,
                font_bold=font_bold,
                bar_color=colors.HexColor("#2563EB"),
            )
        )
        story.append(Spacer(1, 3 * mm))

    ak_summary = model.get("action_kind_summary") or {}
    if ak_summary:
        story.append(Paragraph(f"3.2 Audited Write Actions by Category ({model['total_recorded_actions']:,} Actions)", h2_style))
        story.append(
            _build_horizontal_bar_chart(
                list(ak_summary.items())[:10],
                font_reg=font_reg,
                font_bold=font_bold,
                bar_color=colors.HexColor("#0D9488"),
            )
        )
        story.append(Spacer(1, 3 * mm))

    cat_dist = model.get("global_categorical_distribution") or {}
    if cat_dist:
        story.append(Paragraph("3.3 Categorical Payload Selections", h2_style))
        c_rows = [
            [
                Paragraph(_p_text(field), cell_bold),
                Paragraph(_p_text(", ".join(f"{k}: {v}" for k, v in vals.items())), cell_style),
            ]
            for field, vals in cat_dist.items()
        ]
        _add_chunked_table(story, ["Payload Field", "Observed Value Counts"], c_rows, [46 * mm, 136 * mm], tbl_style)

    psummary = model.get("persona_summary") or []
    if psummary:
        story.append(Paragraph("3.4 Role & Persona Cohort Summary", h2_style))
        p_rows = [
            [
                Paragraph(_p_text(p["group"]), cell_bold),
                str(p["actors"]),
                str(p["actions"]),
                str(p["reviews"]),
                f"{p['avg_rating']:.2f} (n={p['rating_count']})" if p["avg_rating"] is not None else "None",
            ]
            for p in psummary
        ]
        _add_chunked_table(
            story,
            ["Role / Persona Archetype", "Actors", "Write Actions", "Reviews", "Avg Submitted Rating"],
            p_rows,
            [74 * mm, 20 * mm, 26 * mm, 22 * mm, 40 * mm],
            tbl_style,
        )

    # 3.5 Local Intelligence & Grounding Quality Audit
    ga = model.get("grounding_audit") or {}
    if intel["tier3_llm_decisions"] > 0 or int(ga.get("total_reviews_audited") or 0) > 0:
        story.append(Paragraph("3.5 Local Intelligence & Grounding Quality Audit", h2_style))
        story.append(
            Paragraph(
                f"<b>Tier 3 Accounting:</b> {intel['tier3_llm_decisions']:,} local model outputs "
                f"(budget used {intel['llm_budget_used']:,}/{intel['llm_budget_limit']:,}, "
                f"{intel['llm_fallbacks']:,} deterministic fallbacks). "
                f"<b>Scope:</b> {_p_text(ga.get('methodology_note', ''))}",
                body_style,
            )
        )
        n_aud = int(ga.get("total_reviews_audited") or 0)
        if n_aud > 0:
            def _pct(num: int, den: int) -> str:
                return f"{num:,} / {den:,} ({(num / den) * 100:.1f}%)" if den > 0 else "Not verifiable (0 in traces)"

            g_rows = [
                ["Entity Grounding: Entity ID resolves in trace catalog", _pct(int(ga["entity_id_resolved"]), n_aud), "Measured"],
                ["Entity Grounding: Authoritative title referenced in review", _pct(int(ga["title_referenced"]), n_aud), "Measured"],
                ["Metadata Alignment: Any captured anchor (title/director/cast/year)", _pct(int(ga["any_metadata_anchor_supported"]), n_aud), "Measured"],
                ["Metadata Alignment: Credited director referenced (when in trace)", _pct(int(ga["director_supported"]), int(ga["director_applicable"])), "Measured"],
                ["Metadata Alignment: Credited cast referenced (when in trace)", _pct(int(ga["cast_supported"]), int(ga["cast_applicable"])), "Measured"],
                ["Factual Check: Explicit release-year claims supported", _pct(int(ga["year_supported"]), int(ga["year_mentioned"])), "Measured (mentioned years only)"],
                ["Factual Check: Explicit release-year contradictions", f"{int(ga['year_contradicted']):,} / {int(ga['year_mentioned']):,} mentioned", "Measured"],
            ]
            _add_chunked_table(
                story,
                ["Grounding Validation Category", "Measured Result", "Basis"],
                [[Paragraph(_p_text(a), cell_bold), Paragraph(_p_text(b), cell_style), Paragraph(_p_text(c), cell_style)] for a, b, c in g_rows],
                [88 * mm, 56 * mm, 38 * mm],
                tbl_style,
            )
            c_samples = ga.get("contradiction_samples") or []
            if c_samples:
                c_txt = "; ".join(
                    f"{s['actor_id']} on [{s['entity_id']}] {s['entity_label']} (expected {s['expected_year']}, cited {s['mentioned_years']})"
                    for s in c_samples[:5]
                )
                story.append(
                    Paragraph(
                        f"<b>Sample Release-Year Discrepancies Flagged:</b> {_p_text(c_txt, 500)}",
                        body_style,
                    )
                )

    # === SECTION 4: ENDPOINT LATENCY & RELIABILITY ===
    story.append(PageBreak())
    story.append(Paragraph("4. Endpoint Traffic, Reliability & Tail Latency", h1_style))
    story.append(
        Paragraph(
            f"Complete HTTP surface exercised during the run ({ex['total_requests']:,} total requests across "
            f"{len(model['endpoint_summary'])} endpoints). Endpoint p50/p95 values are computed directly from per-endpoint raw latency samples.",
            body_style,
        )
    )
    ep_rows = [
        [
            Paragraph(_p_text(e["endpoint_id"]), cell_style),
            str(e["count"]),
            str(e["errors"]),
            f"{e['p50_ms']:.1f} ms" if e["p50_ms"] is not None else "N/A",
            f"{e['p95_ms']:.1f} ms" if e["p95_ms"] is not None else "N/A",
        ]
        for e in model["endpoint_summary"]
    ]
    _add_chunked_table(
        story,
        ["Endpoint", "Hits", "Errors", "p50 Latency", "p95 Latency"],
        ep_rows,
        [94 * mm, 20 * mm, 18 * mm, 25 * mm, 25 * mm],
        tbl_style,
        chunk_size=35,
    )

    # === SECTION 5: TOP ENTITY SPOTLIGHTS ===
    all_entities = model["entity_summary"]
    if all_entities and spotlight_entities > 0:
        story.append(PageBreak())
        top_spots = all_entities[:spotlight_entities]
        story.append(Paragraph(f"5. Top {len(top_spots)} Entity Spotlights", h1_style))
        story.append(
            Paragraph(
                "Plain-English grouped summaries for the highest-traffic entities in this run, showing unique agent counts, "
                "per-score submitted rating breakdowns, written review counts, and participating actor IDs.",
                body_style,
            )
        )
        spot_rows = [
            [
                Paragraph(
                    f"<b>#{idx}</b><br/>ID: {_p_text(ent['entity_id'])}<br/><b>{_p_text(ent['entity_label'], 60)}</b>",
                    cell_style,
                ),
                Paragraph(_format_entity_spotlight_prose(ent), cell_style),
            ]
            for idx, ent in enumerate(top_spots, 1)
        ]
        _add_chunked_table(
            story,
            ["Rank & Entity", "Grouped Cross-Verification Summary"],
            spot_rows,
            [52 * mm, 130 * mm],
            tbl_style,
            chunk_size=12,
        )

    # === SECTION 6: GROUPED ENTITY CROSS-VERIFICATION INDEX ===
    story.append(PageBreak())
    filtered_entities = [e for e in all_entities if e["unique_agents"] >= min_agents_in_table]
    shown_entities = filtered_entities[:max_entities_in_pdf]
    omitted_count = len(all_entities) - len(shown_entities)

    story.append(
        Paragraph(
            f"6. Grouped Entity Cross-Verification Table ({len(shown_entities)} of {len(all_entities)} Entities)",
            h1_style,
        )
    )
    intro_note = (
        f"Showing entities with at least {min_agents_in_table} unique agent(s), sorted by agent volume. "
        "Ratings reflect submitted rating-bearing API events."
    )
    if omitted_count > 0:
        intro_note += (
            f" <b>Long-tail note:</b> {omitted_count:,} additional entities are omitted from the printed table "
            f"and remain 100% queryable inside the embedded <code>{LEDGER_ATTACHMENT_NAME}</code>."
        )
    story.append(Paragraph(intro_note, body_style))

    ent_rows = []
    for ent in shown_entities:
        rating_str = "None"
        if ent["rating_count"] > 0:
            rating_str = (
                f"<b>Avg {ent['avg_rating']:.2f}</b> (n={ent['rating_count']})<br/>"
                f"{_p_text(_format_rating_breakdown(ent['rating_distribution']))}"
            )
        other_parts = [f"{k}:{v}" for k, v in sorted(ent["by_action_kind"].items()) if k != "review"]
        if ent.get("status_distribution"):
            other_parts.append("status(" + ", ".join(f"{k}={v}" for k, v in ent["status_distribution"].items()) + ")")
        if ent.get("event_distribution"):
            other_parts.append("events(" + ", ".join(f"{k}={v}" for k, v in ent["event_distribution"].items()) + ")")

        ent_rows.append(
            [
                Paragraph(_p_text(ent["entity_id"]), cell_style),
                Paragraph(_p_text(ent["entity_label"], 65), cell_bold),
                str(ent["unique_agents"]),
                str(ent["unique_reviewers"]),
                Paragraph(rating_str, cell_style),
                Paragraph(_p_text(" | ".join(other_parts) or "None", 140), cell_style),
            ]
        )
    _add_chunked_table(
        story,
        ["ID", "Entity Name / Label", "Agents", "Reviews", "Submitted Ratings (Score: Count)", "Other Actions & States"],
        ent_rows,
        [18 * mm, 44 * mm, 13 * mm, 14 * mm, 48 * mm, 45 * mm],
        tbl_style,
        chunk_size=26,
    )

    # === SECTION 7: STRATIFIED REVIEW SHOWCASE ===
    review_actions = [
        a for a in model["actions"]
        if a.get("action_kind") == "review" and (a.get("details") or {}).get("review_text")
    ]
    if review_actions and sample_reviews_in_pdf > 0:
        story.append(PageBreak())
        stratified = _select_stratified_reviews(review_actions, sample_reviews_in_pdf)
        total_shown = sum(len(grp) for _, grp in stratified)
        story.append(
            Paragraph(
                f"7. Stratified Review Showcase ({total_shown} of {len(review_actions)} Total Reviews)",
                h1_style,
            )
        )
        story.append(
            Paragraph(
                "Representative agent-authored reviews grouped by submitted rating tier. "
                f"All {len(review_actions)} reviews are preserved inside <code>{LEDGER_ATTACHMENT_NAME}</code>.",
                body_style,
            )
        )
        for group_title, group_items in stratified:
            story.append(Paragraph(group_title, h2_style))
            rev_rows = []
            for a in group_items:
                det = a.get("details") or {}
                who = (
                    f"<b>{_p_text(a['actor_id'])}</b><br/>"
                    f"{_p_text(a.get('display_name', ''), 36)}<br/>"
                    f"<i>{_p_text(a.get('persona_id', ''), 30)}</i><br/>"
                    f"<b>Submitted: {det.get('rating', 'N/A')}</b>"
                )
                what = (
                    f"<b>[{_p_text(a.get('entity_id'))}] {_p_text(a.get('entity_label', ''), 70)}</b>"
                    f" (ref={_p_text(det.get('server_record_id', 'N/A'))})<br/>"
                    f"<i>{_p_text(det.get('review_title', ''), 110)}</i><br/>"
                    f"{_p_text(det.get('review_text', ''), 500)}"
                )
                rev_rows.append([Paragraph(who, cell_style), Paragraph(what, cell_style)])
            _add_chunked_table(
                story,
                ["Agent & Score", "Grounded Entity & Review Prose"],
                rev_rows,
                [40 * mm, 142 * mm],
                tbl_style,
                chunk_size=12,
            )

    # === SECTION 8: TAMPER-EVIDENT LEDGER & PROGRAMMATIC QUERY GUIDE ===
    story.append(PageBreak())
    story.append(Paragraph("8. Tamper-Evident Ledger & Query Guide", h1_style))
    story.append(
        Paragraph(
            f"This PDF embeds two verified machine-readable attachments: <code>{LEDGER_ATTACHMENT_NAME}</code> "
            f"({ledger_size:,} bytes) and <code>{MANIFEST_ATTACHMENT_NAME}</code>. "
            f"The ledger SHA-256 digest is verified via round-trip extraction immediately after PDF export.",
            body_style,
        )
    )
    story.append(
        Paragraph(
            f"<b>Ledger SHA-256:</b> <code>{ledger_sha256}</code><br/>"
            f"<b>Reconciliation Gate:</b> {validation['checks_passed']}/{validation['checks_total']} checks passed.",
            body_style,
        )
    )
    pdf_name = output_pdf.name
    story.append(Paragraph("Crucible CLI Validation & Queries", h2_style))
    story.append(
        Paragraph(
            f"uv run crucible report validate {escape(pdf_name)}<br/>"
            f"uv run crucible query {escape(pdf_name)} --top 20<br/>"
            f"uv run crucible query {escape(pdf_name)} --entity &quot;Star Wars&quot;<br/>"
            f"uv run crucible query {escape(pdf_name)} --agent user_0234",
            code_style,
        )
    )
    story.append(Paragraph("Standalone Python Extraction & Hash Verification (Requires Only pypdf)", h2_style))
    py_snippet = (
        "import hashlib, json<br/>"
        "from pypdf import PdfReader<br/><br/>"
        f"reader = PdfReader(&quot;{escape(pdf_name)}&quot;)<br/>"
        f"raw_ledger = reader.attachments[&quot;{LEDGER_ATTACHMENT_NAME}&quot;][0]<br/>"
        f"manifest = json.loads(reader.attachments[&quot;{MANIFEST_ATTACHMENT_NAME}&quot;][0].decode(&quot;utf-8&quot;))<br/>"
        "assert hashlib.sha256(raw_ledger).hexdigest() == manifest[&quot;ledger&quot;][&quot;sha256&quot;]<br/>"
        "ledger = json.loads(raw_ledger.decode(&quot;utf-8&quot;))<br/>"
        "print(ledger[&quot;run_id&quot;], len(ledger[&quot;agents&quot;]), len(ledger[&quot;actions&quot;]))"
    )
    story.append(Paragraph(py_snippet, code_style))

    # === SECTION 9: OPTIONAL FULL PER-AGENT APPENDIX (--mode full) ===
    if mode_norm == "full":
        story.append(PageBreak())
        agents_to_render = model["agents"] if max_agents_in_pdf is None else model["agents"][:max_agents_in_pdf]
        story.append(
            Paragraph(
                f"9. Full Per-Agent Activity Appendix ({len(agents_to_render)} of {model['total_actors']} Agents)",
                h1_style,
            )
        )
        agent_rows: list[list[Any]] = []
        max_acts_per_row = 6
        max_rendered_acts_per_agent = 60
        for ag in agents_to_render:
            id_block = (
                f"<b>{_p_text(ag['actor_id'])}</b><br/>"
                f"{_p_text(ag.get('display_name', ''), 40)}<br/>"
                f"<i>{_p_text(ag.get('persona_id', ''), 36)}</i><br/>"
                f"db_id={_p_text(ag.get('server_user_id', 'N/A'))}"
            )
            acts = ag.get("actions") or []
            if not acts:
                agent_rows.append([Paragraph(id_block, cell_style), Paragraph("<i>Read-only exploration.</i>", cell_style)])
                continue

            total_acts = len(acts)
            shown_acts = acts[:max_rendered_acts_per_agent]
            for start_i in range(0, len(shown_acts), max_acts_per_row):
                chunk = shown_acts[start_i : start_i + max_acts_per_row]
                end_i = start_i + len(chunk)
                row_id_html = (
                    id_block
                    if start_i == 0
                    else f"<b>{_p_text(ag['actor_id'])}</b><br/><i>(cont. {start_i + 1}-{end_i} of {total_acts})</i>"
                )
                act_lines = [_format_action_line(a) for a in chunk]
                if end_i == len(shown_acts) and total_acts > max_rendered_acts_per_agent:
                    omitted = total_acts - max_rendered_acts_per_agent
                    act_lines.append(
                        f"<i>... +{omitted} additional actions recorded in embedded lossless ledger.</i>"
                    )
                agent_rows.append([Paragraph(row_id_html, cell_style), Paragraph("<br/><br/>".join(act_lines), cell_style)])

        _add_chunked_table(
            story,
            ["Agent Identity", "Completed Actions & Verifiable Evidence"],
            agent_rows,
            [44 * mm, 138 * mm],
            tbl_style,
            chunk_size=25,
            trailing_spacer=False,
        )

    # Strip any trailing Spacer or PageBreak to prevent footer-only blank trailing pages
    while story and isinstance(story[-1], (Spacer, PageBreak)):
        story.pop()

    run_id_str = model["run_id"]
    repo_str = model["repo_name"]

    def _draw_footer(canvas_obj: Any, doc_obj: Any) -> None:
        canvas_obj.saveState()
        canvas_obj.setFont(font_reg, 7.5)
        canvas_obj.setFillColor(colors.HexColor("#64748B"))
        canvas_obj.drawString(14 * mm, 10 * mm, f"Crucible Report ({mode_norm}) | {repo_str} | {run_id_str}")
        canvas_obj.drawRightString(A4[0] - 14 * mm, 10 * mm, f"Page {doc_obj.page}")
        canvas_obj.restoreState()

    pdf_buf = io.BytesIO()
    doc = _BookmarkedDocTemplate(
        pdf_buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"Crucible {mode_norm.title()} Report - {run_id_str}",
        author="Crucible Simulation Engine",
    )
    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    pdf_buf.seek(0)

    # Embed lossless ledger, SHA-256 manifest, and nested PDF outline bookmarks
    writer = PdfWriter(clone_from=pdf_buf)
    writer.add_attachment(filename=LEDGER_ATTACHMENT_NAME, data=ledger_bytes)
    writer.add_attachment(filename=MANIFEST_ATTACHMENT_NAME, data=manifest_bytes)

    parent_bookmark = None
    for b_title, page_idx, level in doc.outline_entries:
        if page_idx >= len(writer.pages):
            continue
        if level == 0:
            parent_bookmark = writer.add_outline_item(title=b_title, page_number=page_idx)
        else:
            writer.add_outline_item(title=b_title, page_number=page_idx, parent=parent_bookmark)

    writer.add_metadata(
        {
            "/Title": f"Crucible {mode_norm.title()} Report - {run_id_str}",
            "/Author": "Crucible",
            "/Subject": f"Audit Report ({ex['population_total']} actors, {model['total_recorded_actions']} actions, sha256:{ledger_sha256[:16]})",
        }
    )
    with output_pdf.open("wb") as out_fh:
        writer.write(out_fh)

    # Mandatory round-trip attachment & structural verification immediately after export
    pdf_check = validate_audit_pdf(output_pdf, expected_sha256=ledger_sha256)
    if strict_validate and not pdf_check["passed"]:
        failed = [f"{c['check']} ({c['detail']})" for c in pdf_check["checks"] if not c["passed"]]
        raise RuntimeError(f"Post-export PDF integrity check failed: {'; '.join(failed)}")

    size_mb = round(output_pdf.stat().st_size / (1024 * 1024), 2)
    return {
        "pdf_path": str(output_pdf),
        "standalone_ledger_path": str(standalone_ledger_path) if standalone_ledger_path else None,
        "mode": mode_norm,
        "pages": len(writer.pages),
        "bookmarks": len(doc.outline_entries),
        "size_mb": size_mb,
        "ledger_sha256": ledger_sha256,
        "total_actors": model["total_actors"],
        "total_actions": model["total_recorded_actions"],
        "distinct_entities": model["distinct_entities"],
        "embedded_attachment": LEDGER_ATTACHMENT_NAME,
        "validation_passed": pdf_check["passed"],
    }


def load_ledger_from_pdf(pdf_path: Path) -> dict[str, Any]:
    reader = PdfReader(str(pdf_path))
    attachments = reader.attachments
    if LEDGER_ATTACHMENT_NAME not in attachments or not attachments[LEDGER_ATTACHMENT_NAME]:
        raise ValueError(f"No '{LEDGER_ATTACHMENT_NAME}' attachment found inside {pdf_path}")
    return json.loads(attachments[LEDGER_ATTACHMENT_NAME][0].decode("utf-8"))


def load_manifest_from_pdf(pdf_path: Path) -> dict[str, Any]:
    reader = PdfReader(str(pdf_path))
    attachments = reader.attachments
    if MANIFEST_ATTACHMENT_NAME not in attachments or not attachments[MANIFEST_ATTACHMENT_NAME]:
        raise ValueError(f"No '{MANIFEST_ATTACHMENT_NAME}' attachment found inside {pdf_path}")
    return json.loads(attachments[MANIFEST_ATTACHMENT_NAME][0].decode("utf-8"))


def validate_audit_pdf(pdf_path: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Verify embedded ledger hash, manifest integrity, bookmarks, non-blank final page, placeholders, and reconciliation."""
    pdf_path = Path(pdf_path).resolve()
    reader = PdfReader(str(pdf_path))
    checks: list[dict[str, Any]] = []

    def _add(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    attachments = reader.attachments
    has_ledger = LEDGER_ATTACHMENT_NAME in attachments and bool(attachments[LEDGER_ATTACHMENT_NAME])
    has_manifest = MANIFEST_ATTACHMENT_NAME in attachments and bool(attachments[MANIFEST_ATTACHMENT_NAME])
    _add("embedded_attachments_present", has_ledger and has_manifest, f"ledger={has_ledger}, manifest={has_manifest}")

    ledger_dict: dict[str, Any] | None = None
    if has_ledger and has_manifest:
        raw_ledger = attachments[LEDGER_ATTACHMENT_NAME][0]
        actual_sha = hashlib.sha256(raw_ledger).hexdigest()
        manifest = json.loads(attachments[MANIFEST_ATTACHMENT_NAME][0].decode("utf-8"))
        manifest_sha = (manifest.get("ledger") or {}).get("sha256")
        manifest_size = (manifest.get("ledger") or {}).get("size_bytes")
        sha_ok = actual_sha == manifest_sha and (expected_sha256 is None or actual_sha == expected_sha256)
        size_ok = len(raw_ledger) == manifest_size
        _add(
            "ledger_sha256_integrity",
            sha_ok and size_ok,
            f"sha256_match={sha_ok}, size_bytes={len(raw_ledger)} (manifest={manifest_size})",
        )
        ledger_dict = json.loads(raw_ledger.decode("utf-8"))
    else:
        _add("ledger_sha256_integrity", False, "Cannot compute hash without both attachments")

    # Bookmarks check
    outline = reader.outline
    _add("pdf_bookmarks_present", len(outline) > 0, f"top_level_bookmarks={len(outline)}")

    # Trailing blank page check (strip footer line and verify body content remains)
    num_pages = len(reader.pages)
    if num_pages > 0:
        last_text = reader.pages[-1].extract_text() or ""
        body_lines = [
            ln.strip()
            for ln in last_text.splitlines()
            if ln.strip()
            and not ln.strip().startswith("Crucible Report (")
            and not re.fullmatch(r"Page\s+\d+", ln.strip())
        ]
        _add(
            "no_trailing_blank_page",
            len(body_lines) > 0,
            f"pages={num_pages}, last_page_content_lines={len(body_lines)}",
        )
    else:
        _add("no_trailing_blank_page", False, "PDF has 0 pages")

    # Unresolved placeholder check across executive pages (Pages 1-2)
    exec_text = "\n".join((reader.pages[i].extract_text() or "") for i in range(min(2, num_pages)))
    bad_hits = [p.pattern for p in _PLACEHOLDER_PATTERNS if p.search(exec_text)]
    _add("no_unresolved_placeholders", len(bad_hits) == 0, f"matches={bad_hits}")

    # Run canonical model reconciliation checks on the extracted ledger
    if ledger_dict is not None:
        model_val = validate_report_model(ledger_dict)
        checks.extend(model_val["checks"])

    passed_count = sum(1 for c in checks if c["passed"])
    return {
        "pdf_path": str(pdf_path),
        "pages": num_pages,
        "passed": passed_count == len(checks),
        "checks_passed": passed_count,
        "checks_total": len(checks),
        "checks": checks,
    }


def query_audit_pdf(
    pdf_path: Path,
    *,
    entity: str | None = None,
    agent_id: str | None = None,
    action_kind: str | None = None,
    endpoint_contains: str | None = None,
    top_n: int = 15,
) -> dict[str, Any]:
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
        rating_dist: Counter[str] = Counter()
        ratings: list[float] = []
        for a in matched_actions:
            rv = (a.get("details") or {}).get("rating")
            if isinstance(rv, (int, float)) and a.get("action_kind") in {"rate", "onboarding_rate", "review"}:
                rf = float(rv)
                ratings.append(rf)
                rating_dist[f"{rf:.1f}"] += 1
        sorted_rdist = {k: v for k, v in sorted(rating_dist.items(), key=lambda kv: -float(kv[0]))}
        return {
            "mode": "entity",
            "query": entity,
            "unique_agents": len(unique_agents),
            "total_actions": len(matched_actions),
            "by_action_kind": dict(by_kind),
            "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
            "rating_distribution": sorted_rdist,
            "agent_ids": unique_agents,
            "actions": matched_actions,
        }

    return {
        "mode": "top_entities",
        "run_id": ledger.get("run_id"),
        "total_actors": ledger.get("total_actors"),
        "total_actions": ledger.get("total_recorded_actions"),
        "distinct_entities": ledger.get("distinct_entities"),
        "global_rating_distribution": ledger.get("global_rating_distribution", {}),
        "top_entities": ledger.get("entity_summary", [])[:top_n],
    }