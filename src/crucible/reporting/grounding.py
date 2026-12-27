from __future__ import annotations

import re
import unicodedata
from typing import Any

_YEAR_RE = re.compile(r"\b(19\d{2}|20[0-3]\d)\b")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join(_NON_ALNUM_RE.sub(" ", ascii_only.lower()).split())


def _parse_cast_names(raw_cast: Any) -> list[str]:
    if isinstance(raw_cast, list):
        return [str(x).strip() for x in raw_cast if str(x).strip()]
    if isinstance(raw_cast, str):
        return [part.strip() for part in raw_cast.split(",") if part.strip()]
    return []


def _person_referenced(full_name: str, norm_text: str) -> bool:
    norm_name = _norm(full_name)
    if not norm_name:
        return False
    if norm_name in norm_text:
        return True
    parts = norm_name.split()
    # Match surname when >= 4 chars (e.g. "Zemeckis", "Spielberg", "Nolan")
    if len(parts) >= 2 and len(parts[-1]) >= 4:
        return re.search(rf"\b{re.escape(parts[-1])}\b", norm_text) is not None
    return False


def _title_referenced(title: str, norm_text: str) -> bool:
    nt = _norm(title)
    if not nt:
        return False
    if nt in norm_text:
        return True
    # Strip subtitle after ':' or '-' for long franchise/foreign titles
    primary = _norm(re.split(r"[:\-–—]", title, maxsplit=1)[0])
    if len(primary) >= 4 and primary in norm_text:
        return True
    return False


def audit_review_grounding(
    actions: list[dict[str, Any]],
    entity_metadata: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically evaluate entity grounding and trace-verifiable metadata alignment for reviews."""
    reviews = [
        a
        for a in actions
        if a.get("action_kind") == "review" and (a.get("details") or {}).get("review_text")
    ]
    total = len(reviews)
    if total == 0:
        return {
            "total_reviews_audited": 0,
            "entity_id_resolved": 0,
            "title_referenced": 0,
            "year_applicable": 0,
            "year_mentioned": 0,
            "year_supported": 0,
            "year_contradicted": 0,
            "director_applicable": 0,
            "director_supported": 0,
            "cast_applicable": 0,
            "cast_supported": 0,
            "any_metadata_anchor_supported": 0,
            "contradiction_samples": [],
            "methodology_note": "No written review actions were observed in this run.",
        }

    entity_id_resolved = 0
    title_referenced = 0
    year_applicable = 0
    year_mentioned = 0
    year_supported = 0
    year_contradicted = 0
    director_applicable = 0
    director_supported = 0
    cast_applicable = 0
    cast_supported = 0
    any_anchor_supported = 0
    contradiction_samples: list[dict[str, Any]] = []

    for act in reviews:
        eid = str(act.get("entity_id") or "")
        det = act.get("details") or {}
        combined = f"{det.get('review_title', '')} {det.get('review_text', '')}".strip()
        norm_text = _norm(combined)

        meta = entity_metadata.get(eid)
        if not meta:
            continue
        entity_id_resolved += 1

        anchored = False
        auth_title = str(meta.get("title") or act.get("entity_label") or "")
        if auth_title and _title_referenced(auth_title, norm_text):
            title_referenced += 1
            anchored = True

        # Release year check: distinguish supported vs explicit contradiction vs not mentioned
        raw_year = meta.get("release_year")
        auth_year: int | None = None
        if raw_year is not None:
            try:
                auth_year = int(raw_year)
            except (TypeError, ValueError):
                auth_year = None
        if auth_year is not None:
            year_applicable += 1
            mentioned_years = sorted({int(y) for y in _YEAR_RE.findall(combined)})
            if mentioned_years:
                year_mentioned += 1
                if auth_year in mentioned_years:
                    year_supported += 1
                    anchored = True
                else:
                    year_contradicted += 1
                    if len(contradiction_samples) < 10:
                        contradiction_samples.append(
                            {
                                "actor_id": act.get("actor_id"),
                                "entity_id": eid,
                                "entity_label": auth_title,
                                "expected_year": auth_year,
                                "mentioned_years": mentioned_years,
                                "review_title": det.get("review_title", ""),
                            }
                        )

        # Director alignment (only evaluated when trace metadata includes a director)
        auth_director = str(meta.get("director") or "").strip()
        if auth_director:
            director_applicable += 1
            if _person_referenced(auth_director, norm_text):
                director_supported += 1
                anchored = True

        # Cast alignment (only evaluated when trace metadata includes credited cast)
        cast_names = _parse_cast_names(meta.get("top_cast"))
        if cast_names:
            cast_applicable += 1
            if any(_person_referenced(cn, norm_text) for cn in cast_names):
                cast_supported += 1
                anchored = True

        if anchored:
            any_anchor_supported += 1

    return {
        "total_reviews_audited": total,
        "entity_id_resolved": entity_id_resolved,
        "title_referenced": title_referenced,
        "year_applicable": year_applicable,
        "year_mentioned": year_mentioned,
        "year_supported": year_supported,
        "year_contradicted": year_contradicted,
        "director_applicable": director_applicable,
        "director_supported": director_supported,
        "cast_applicable": cast_applicable,
        "cast_supported": cast_supported,
        "any_metadata_anchor_supported": any_anchor_supported,
        "contradiction_samples": contradiction_samples,
        "methodology_note": (
            "Evaluated deterministically against authoritative GET metadata captured in traces.jsonl. "
            "Entity grounding verifies ID resolution and title reference; metadata alignment verifies director, "
            "credited cast, and explicit release-year claims (flagging numeric year mismatches). Claims outside "
            "captured trace metadata are treated as unverifiable from traces rather than assumed true or false."
        ),
    }