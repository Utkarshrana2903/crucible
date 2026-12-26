from __future__ import annotations

import json
from pathlib import Path

from crucible.sim.audit_pdf import generate_audit_pdf, load_ledger_from_pdf, query_audit_pdf


def test_hybrid_audit_pdf_generation_and_exact_querying(tmp_path: Path) -> None:
    run_dir = tmp_path / "sim_test_pdf"
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "schema_version": "1.0.0",
        "run_id": "sim_test_pdf",
        "repo_name": "sieve",
        "target_base_url": "http://127.0.0.1:8000",
        "seed": 42,
        "role_counts": {"user": 2},
        "metrics": {
            "total_actors": 2,
            "authenticated_actors": 2,
            "retired_actors": 2,
            "failed_actors": 0,
            "workflows_completed": 2,
            "workflows_failed": 0,
            "workflows_abandoned": 0,
            "total_requests": 6,
            "achieved_rps": 10.0,
            "latency_p50_ms": 20.0,
            "latency_p95_ms": 40.0,
            "action_total": 4,
            "action_failed": 0,
            "action_failure_rate": 0.0,
            "intelligence": {"tier1_parametric_decisions": 2, "tier2_cached_decisions": 0, "tier3_llm_decisions": 1, "llm_fallbacks": 0},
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
                "session_state": {"display_name": "Meera Sen", "username": "u2", "user_id": 102, "total_requests": 3},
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
            "endpoint_id": "GET:/api/v1/movies",
            "url": "http://127.0.0.1:8000/api/v1/movies",
            "status_code": 200,
            "latency_ms": 15.0,
            "response_body": {"items": [{"id": 157336, "title": "Interstellar"}]},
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
            "request_body": {"rating": 5.0, "title": "Cosmic & Moving", "content": "Nolan's Interstellar blends science & heart."},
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

    info = generate_audit_pdf(run_dir)
    pdf_path = Path(info["pdf_path"])
    assert pdf_path.is_file()
    assert info["pages"] >= 3

    ledger = load_ledger_from_pdf(pdf_path)
    assert ledger["total_actors"] == 2
    assert ledger["distinct_entities"] == 1

    ent_q = query_audit_pdf(pdf_path, entity="Interstellar", endpoint_contains="/ratings")
    assert ent_q["unique_agents"] == 2
    assert ent_q["avg_rating"] == 4.5

    ag_q = query_audit_pdf(pdf_path, agent_id="user_0001")
    assert ag_q["count"] == 1
    assert len(ag_q["agents"][0]["actions"]) == 2