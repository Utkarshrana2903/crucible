from __future__ import annotations

import json
from pathlib import Path

from crucible.reporting.model import build_canonical_report_model, validate_report_model
from crucible.reporting.pdf_renderer import (
    generate_audit_pdf,
    load_ledger_from_pdf,
    load_manifest_from_pdf,
    query_audit_pdf,
    validate_audit_pdf,
)


def test_canonical_model_pdf_generation_integrity_and_querying(tmp_path: Path) -> None:
    run_dir = tmp_path / "sim_test_pdf"
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "schema_version": "1.0.0",
        "run_id": "sim_test_pdf",
        "repo_name": "sieve",
        "target_base_url": "http://127.0.0.1:8000",
        "seed": 42,
        "role_counts": {"user": 2},
        "concurrency": 2,
        "rps_limit": 20.0,
        "llm_ratio": 1.0,
        "metrics": {
            "elapsed_seconds": 12.5,
            "population_total": 2,
            "actors_authenticated": 2,
            "actors_retired": 2,
            "actors_failed": 0,
            "peak_active_actors": 2,
            "concurrency_limit": 2,
            "rps_limit": 20.0,
            "total_requests": 4,
            "achieved_rps": 0.32,
            "p50_ms": 18.5,
            "p95_ms": 22.0,
            "workflows_started": 2,
            "workflows_completed": 2,
            "workflows_failed": 0,
            "workflows_abandoned": 0,
            "action_total": 4,
            "action_failed": 0,
            "action_failure_rate": 0.0,
            "world_bus": {"published_count": 0, "delivered_count": 0, "processed_count": 0, "dropped_count": 0, "expired_count": 0},
            "intelligence": {
                "llm_ratio": 1.0,
                "llm_budget_limit": 10,
                "llm_budget_used": 1,
                "tier1_parametric_decisions": 2,
                "tier2_cached_decisions": 0,
                "tier3_llm_decisions": 1,
                "llm_fallbacks": 0,
            },
            "process_rss_mb": 64.2,
        },
        "actors": [
            {
                "actor_id": "user_0001",
                "role": "user",
                "persona_id": "user_critic",
                "session_state": {"display_name": "Aarav Rao", "username": "u1", "user_id": 101, "total_requests": 3},
                "preferences": {"preferred_tags": ["sci-fi"]},
                "status": "retired",
            },
            {
                "actor_id": "user_0002",
                "role": "user",
                "persona_id": "user_explorer",
                "session_state": {"display_name": "Meera Sen", "username": "u2", "user_id": 102, "total_requests": 1},
                "preferences": {"preferred_tags": ["drama"]},
                "status": "retired",
            },
        ],
    }
    (run_dir / "sim_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run_dir / "run_meta.json").write_text(json.dumps({"workflows": ["wf_critic_reviewer"]}), encoding="utf-8")

    traces = [
        {
            "agent_id": "user_0001",
            "step_index": 1,
            "method": "GET",
            "endpoint_id": "GET:/api/v1/movies/{movie_id}",
            "url": "http://127.0.0.1:8000/api/v1/movies/157336",
            "status_code": 200,
            "latency_ms": 15.0,
            "response_body": {"id": 157336, "title": "Interstellar", "release_year": 2014, "director": "Christopher Nolan"},
        },
        {
            "agent_id": "user_0001",
            "step_index": 2,
            "method": "PUT",
            "endpoint_id": "PUT:/api/v1/ratings",
            "url": "http://127.0.0.1:8000/api/v1/ratings",
            "status_code": 200,
            "latency_ms": 18.0,
            "request_body": {"movie_id": 157336, "rating": 5.0},
            "response_body": {"movie_id": 157336, "rating": 5.0},
        },
        {
            "agent_id": "user_0001",
            "step_index": 3,
            "method": "PUT",
            "endpoint_id": "PUT:/api/v1/movies/{movie_id}/reviews",
            "url": "http://127.0.0.1:8000/api/v1/movies/157336/reviews",
            "status_code": 200,
            "latency_ms": 22.0,
            "request_body": {"rating": 5.0, "title": "Cosmic & Moving", "content": "Christopher Nolan's 2014 Interstellar blends science & heart."},
            "response_body": {"id": 9001},
        },
        {
            "agent_id": "user_0002",
            "step_index": 1,
            "method": "PUT",
            "endpoint_id": "PUT:/api/v1/ratings",
            "url": "http://127.0.0.1:8000/api/v1/ratings",
            "status_code": 200,
            "latency_ms": 19.0,
            "request_body": {"movie_id": 157336, "rating": 4.0},
            "response_body": {"movie_id": 157336, "rating": 4.0},
        },
    ]
    (run_dir / "traces.jsonl").write_text("\n".join(json.dumps(t) for t in traces) + "\n", encoding="utf-8")

    model = build_canonical_report_model(run_dir)
    val = validate_report_model(model)
    assert val["passed"], val

    # Verify rating semantics: 3 rating-bearing submissions across 2 distinct (actor, entity) pairs
    assert model["rating_audit"]["rating_bearing_submissions"] == 3
    assert model["rating_audit"]["distinct_actor_entity_pairs"] == 2
    assert model["entity_metadata"]["157336"]["director"] == "Christopher Nolan"

    grouped_info = generate_audit_pdf(run_dir, mode="grouped", canonical_model=model)
    full_info = generate_audit_pdf(run_dir, mode="full", canonical_model=model)

    # Identical ledger SHA-256 across both PDFs
    assert grouped_info["ledger_sha256"] == full_info["ledger_sha256"]
    assert grouped_info["bookmarks"] > 0 and full_info["bookmarks"] > grouped_info["bookmarks"]

    for p_str in (grouped_info["pdf_path"], full_info["pdf_path"]):
        pdf_val = validate_audit_pdf(Path(p_str))
        assert pdf_val["passed"], pdf_val

    m_grouped = load_manifest_from_pdf(Path(grouped_info["pdf_path"]))
    m_full = load_manifest_from_pdf(Path(full_info["pdf_path"]))
    assert m_grouped["ledger"]["sha256"] == m_full["ledger"]["sha256"]

    ent_q = query_audit_pdf(Path(grouped_info["pdf_path"]), entity="Interstellar", endpoint_contains="/ratings")
    assert ent_q["unique_agents"] == 2
    assert ent_q["avg_rating"] == 4.5


def test_grounding_audit_measures_supported_anchors_and_flags_year_contradiction() -> None:
    from crucible.reporting.grounding import audit_review_grounding

    metadata = {
        "157336": {
            "entity_id": "157336",
            "title": "Interstellar",
            "release_year": 2014,
            "director": "Christopher Nolan",
            "top_cast": "Matthew McConaughey, Anne Hathaway",
        },
        "133409": {
            "entity_id": "133409",
            "title": "Barnum",
            "release_year": 1986,
            "director": "Terry Hughes",
            "top_cast": "Michael Crawford",
        },
    }
    actions = [
        {
            "actor_id": "user_0001",
            "action_kind": "review",
            "entity_id": "157336",
            "entity_label": "Interstellar",
            "details": {
                "rating": 5.0,
                "review_title": "Nolan's 2014 Sci-Fi Landmark",
                "review_text": "Christopher Nolan and Matthew McConaughey deliver heart in Interstellar.",
            },
        },
        {
            "actor_id": "user_0002",
            "action_kind": "review",
            "entity_id": "133409",
            "entity_label": "Barnum",
            "details": {
                "rating": 3.0,
                "review_title": "Uneven Musical",
                "review_text": "Barnum from 1995 feels dated despite Michael Crawford.",
            },
        },
    ]

    ga = audit_review_grounding(actions, metadata)
    assert ga["total_reviews_audited"] == 2
    assert ga["entity_id_resolved"] == 2
    assert ga["title_referenced"] == 2
    assert ga["director_supported"] == 1
    assert ga["cast_supported"] == 2
    assert ga["year_mentioned"] == 2
    assert ga["year_supported"] == 1
    assert ga["year_contradicted"] == 1
    assert ga["contradiction_samples"][0]["expected_year"] == 1986
    assert ga["contradiction_samples"][0]["mentioned_years"] == [1995]


def test_validate_audit_pdf_detects_tampered_embedded_ledger(tmp_path: Path) -> None:
    import json
    from pypdf import PdfReader, PdfWriter
    from crucible.reporting.model import LEDGER_ATTACHMENT_NAME, MANIFEST_ATTACHMENT_NAME

    run_dir = tmp_path / "sim_tamper"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0.0",
        "run_id": "sim_tamper",
        "repo_name": "sieve",
        "target_base_url": "http://127.0.0.1:8000",
        "seed": 1,
        "role_counts": {"user": 1},
        "concurrency": 1,
        "rps_limit": 10.0,
        "metrics": {
            "elapsed_seconds": 1.0,
            "population_total": 1,
            "actors_authenticated": 1,
            "actors_retired": 1,
            "actors_failed": 0,
            "peak_active_actors": 1,
            "concurrency_limit": 1,
            "rps_limit": 10.0,
            "total_requests": 1,
            "achieved_rps": 1.0,
            "workflows_started": 1,
            "workflows_completed": 1,
            "workflows_failed": 0,
            "workflows_abandoned": 0,
            "action_total": 1,
            "action_failed": 0,
            "action_failure_rate": 0.0,
            "intelligence": {"tier1_parametric_decisions": 1, "tier3_llm_decisions": 0, "llm_fallbacks": 0},
        },
        "actors": [
            {
                "actor_id": "user_0001",
                "role": "user",
                "persona_id": "user_critic",
                "session_state": {"display_name": "A", "username": "u1", "user_id": 1, "total_requests": 1},
                "status": "retired",
            }
        ],
    }
    (run_dir / "sim_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (run_dir / "traces.jsonl").write_text(
        json.dumps({"agent_id": "user_0001", "method": "GET", "endpoint_id": "GET:/api/v1/movies", "status_code": 200, "latency_ms": 10.0, "response_body": {"items": []}}) + "\n",
        encoding="utf-8",
    )

    info = generate_audit_pdf(run_dir, mode="grouped")
    orig_pdf = Path(info["pdf_path"])
    assert validate_audit_pdf(orig_pdf)["passed"] is True

    # Tamper with embedded ledger bytes while leaving manifest SHA-256 unchanged
    reader = PdfReader(str(orig_pdf))
    tampered_pdf = tmp_path / "tampered.pdf"
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_outline_item(title="1. Executive", page_number=0)
    writer.add_attachment(LEDGER_ATTACHMENT_NAME, reader.attachments[LEDGER_ATTACHMENT_NAME][0] + b" ")
    writer.add_attachment(MANIFEST_ATTACHMENT_NAME, reader.attachments[MANIFEST_ATTACHMENT_NAME][0])
    with tampered_pdf.open("wb") as fh:
        writer.write(fh)

    res = validate_audit_pdf(tampered_pdf)
    assert res["passed"] is False
    sha_check = next(c for c in res["checks"] if c["check"] == "ledger_sha256_integrity")
    assert sha_check["passed"] is False


def test_mark_failed_flushes_total_requests_and_model_backfills_omitted_manifest_counts(tmp_path: Path) -> None:
    from crucible.engine.http_tools import AgentMemory
    from crucible.sim.population import ActorRecord, ActorSession
    from crucible.sim.roles import RoleDefinition

    rec = ActorRecord(
        actor_id="customer_0001",
        role="customer",
        persona_id="customer_buyer",
        credentials_ref="cred_customer_0001",
        rng_seed=42,
    )
    mem = AgentMemory(agent_id="customer_0001")
    mem.total_requests = 7
    mem.network_error_count = 1
    sess = ActorSession(
        record=rec,
        memory=mem,
        credentials_ref="cred_customer_0001",
        role_definition=RoleDefinition(name="customer"),
    )
    sess.mark_failed("ReadError")
    assert rec.session_state["total_requests"] == 7
    assert rec.session_state["network_error_count"] == 1

    # Also verify reporting/model.py reconciles legacy runs where a failed actor omitted total_requests
    run_dir = tmp_path / "sim_legacy_failed"
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0.0",
        "run_id": "sim_legacy_failed",
        "repo_name": "logeon",
        "target_base_url": "http://127.0.0.1:8000",
        "seed": 7,
        "role_counts": {"customer": 2},
        "concurrency": 2,
        "rps_limit": 20.0,
        "metrics": {
            "elapsed_seconds": 5.0,
            "population_total": 2,
            "actors_authenticated": 2,
            "actors_retired": 1,
            "actors_failed": 1,
            "peak_active_actors": 2,
            "concurrency_limit": 2,
            "rps_limit": 20.0,
            "total_requests": 3,
            "achieved_rps": 0.6,
            "workflows_started": 2,
            "workflows_completed": 1,
            "workflows_failed": 1,
            "workflows_abandoned": 0,
            "action_total": 3,
            "action_failed": 1,
            "action_failure_rate": 0.33,
            "intelligence": {"tier1_parametric_decisions": 1, "tier3_llm_decisions": 0, "llm_fallbacks": 0},
        },
        "actors": [
            {
                "actor_id": "customer_0001",
                "role": "customer",
                "persona_id": "customer_buyer",
                "session_state": {"display_name": "Ok User", "username": "u1", "user_id": "u-1", "total_requests": 2},
                "status": "retired",
            },
            {
                "actor_id": "customer_0002",
                "role": "customer",
                "persona_id": "customer_buyer",
                "session_state": {"display_name": "Failed User", "username": "u2", "user_id": "u-2", "last_error": "ReadError"},
                "status": "failed",
            },
        ],
    }
    (run_dir / "sim_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    traces = [
        {"agent_id": "customer_0001", "method": "GET", "endpoint_id": "GET:/api/v1/events", "status_code": 200, "latency_ms": 12.0, "response_body": []},
        {"agent_id": "customer_0001", "method": "GET", "endpoint_id": "GET:/api/v1/bookings/me", "status_code": 200, "latency_ms": 15.0, "response_body": []},
        {"agent_id": "customer_0002", "method": "GET", "endpoint_id": "GET:/api/v1/events", "status_code": None, "latency_ms": 2500.0, "error": "ReadError"},
    ]
    (run_dir / "traces.jsonl").write_text(chr(10).join(json.dumps(t) for t in traces) + chr(10), encoding="utf-8")

    model = build_canonical_report_model(run_dir)
    val = validate_report_model(model)
    assert val["passed"], val

