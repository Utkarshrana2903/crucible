from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import crucible.web.workspaces as ws_mod
from crucible.web.app import create_app


def _seed_two_runs(base: Path) -> tuple[Path, str, str]:
    repo = base / "market_repo"
    (repo / ".crucible").mkdir(parents=True)
    (repo / ".crucible" / "api_graph.json").write_text(
        json.dumps({"endpoints": [{"id": "POST:/orders"}, {"id": "PATCH:/orders/{id}"}]}),
        encoding="utf-8",
    )
    (repo / ".crucible" / "roles.yaml").write_text(
        "schema_version: '1.0'\nrepo_name: market_repo\nroles:\n"
        "  customer:\n    name: customer\n"
        "  merchant:\n    name: merchant\n    seeded_accounts:\n      - email: m1@ex.com\n        password: x\n        merchant_id: m-1\n"
        "actions:\n"
        "  - action_id: place_order\n    endpoint_id: POST:/orders\n"
        "  - action_id: accept_order\n    endpoint_id: PATCH:/orders/{id}\n",
        encoding="utf-8",
    )
    (repo / ".crucible" / "workflows.yaml").write_text(
        "schema_version: '1.0'\nrepo_name: market_repo\nworkflows:\n"
        "  - id: order_flow\n    name: Order Flow\n    roles: [customer, merchant]\n    approved: true\n"
        "    steps:\n"
        "      - step_id: c1_place\n        role: customer\n        action: place_order\n        emits_event: order_placed\n        partition_by: merchant_id\n"
        "      - step_id: m1_accept\n        role: merchant\n        action: accept_order\n        waits_for_event: order_placed\n        partition_by: merchant_id\n",
        encoding="utf-8",
    )

    for run_id, lat_mult in (("sim_20261228_100000", 1.0), ("sim_20261228_110000", 2.0)):
        rdir = repo / ".crucible" / "runs" / run_id
        rdir.mkdir(parents=True)
        (rdir / "sim_manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "repo_name": "market_repo",
                    "target_base_url": "http://127.0.0.1:8000",
                    "seed": 42,
                    "rps_limit": 40.0,
                    "actors": [
                        {"actor_id": "customer_0001", "role": "customer", "session_state": {"authenticated": True, "total_requests": 2}},
                        {"actor_id": "merchant_0001", "role": "merchant", "session_state": {"authenticated": True, "seeded_account": True, "merchant_id": "m-1", "display_name": "Kitchen One", "total_requests": 2}},
                    ],
                    "metrics": {
                        "elapsed_seconds": 5.0,
                        "population_total": 2,
                        "total_requests": 4,
                        "achieved_rps": 10.0,
                        "rps_limit": 40.0,
                        "p50_ms": 50.0 * lat_mult,
                        "p95_ms": 120.0 * lat_mult,
                        "workflows_started": 1,
                        "workflows_completed": 1,
                        "workflows_failed": 0,
                        "world_bus": {"published_count": 1, "delivered_count": 1, "processed_count": 1, "dropped_count": 0, "queue_depths": {"order_placed::m-1": 0}},
                    },
                }
            ),
            encoding="utf-8",
        )
        (rdir / "traces.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"agent_id": "customer_0001", "method": "POST", "endpoint_id": "POST:/orders", "status_code": 201, "latency_ms": 40.0 * lat_mult, "timestamp": "2026-12-28T10:00:01Z", "agent_thought": "step c1_place"}),
                    json.dumps({"agent_id": "merchant_0001", "method": "PATCH", "endpoint_id": "PATCH:/orders/{id}", "status_code": 200, "latency_ms": 120.0 * lat_mult, "timestamp": "2026-12-28T10:00:02Z", "agent_thought": "step m1_accept"}),
                ]
            ) + "\n",
            encoding="utf-8",
        )
    return repo, "sim_20261228_100000", "sim_20261228_110000"


def test_findings_analytics_compare_and_exports(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ws_mod, "REGISTRY_PATH", tmp_path / "ui_ws.json")
    repo, base_id, curr_id = _seed_two_runs(tmp_path)
    client = TestClient(create_app())

    r_open = client.post("/api/workspaces/open", json={"repo_path": str(repo), "target_url": "http://127.0.0.1:8000"})
    assert r_open.status_code == 200

    # Findings payload
    r_f = client.get(f"/api/runs/{curr_id}/findings")
    assert r_f.status_code == 200, r_f.text
    data = r_f.json()
    assert data["scorecard"]["total_requests"] == 4
    assert data["scorecard"]["highest_ep_p95_ms"] == 240.0
    assert len(data["endpoints"]) == 2
    assert len(data["roles"]) == 2
    assert data["workflow_funnels"][0]["steps"][0]["hits"] == 1
    assert data["world_bus"]["processed"] == 1
    assert data["world_bus"]["partitions"][0]["label"] == "Kitchen One"

    # Compare runs (curr is 2x slower -> regressed)
    r_cmp = client.get(f"/api/runs/{curr_id}/findings/compare?baseline_run_id={base_id}")
    assert r_cmp.status_code == 200, r_cmp.text
    cmp_data = r_cmp.json()
    assert cmp_data["regressed_count"] == 2
    assert cmp_data["kpis"]["p95_ms"]["pct"] == 100.0

    # JSON & CSV exports
    r_json = client.get(f"/api/runs/{curr_id}/findings/export?format=json")
    assert r_json.status_code == 200
    assert "attachment" in r_json.headers["content-disposition"]
    assert r_json.json()["run_id"] == curr_id

    r_csv = client.get(f"/api/runs/{curr_id}/findings/export?format=csv")
    assert r_csv.status_code == 200
    assert "ENDPOINTS" in r_csv.text
    assert "POST:/orders" in r_csv.text
