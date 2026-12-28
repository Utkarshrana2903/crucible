from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import crucible.web.workspaces as ws_mod
from crucible.web.app import create_app


def _make_fake_repo(base: Path) -> Path:
    repo = base / "demo_market"
    run_dir = repo / ".crucible" / "runs" / "sim_20261228_120000"
    repro_dir = run_dir / "reproducers"
    repro_dir.mkdir(parents=True)

    (repo / ".crucible" / "api_graph.json").write_text(
        json.dumps(
            {
                "endpoints": [
                    {"id": "POST:/orders", "method": "POST", "path": "/orders", "auth": {"scheme": "bearer"}, "chaos": {"is_write": True}},
                    {"id": "GET:/orders", "method": "GET", "path": "/orders", "auth": {"scheme": "bearer"}, "chaos": {"is_write": False}},
                ],
                "edges": [{"source": "POST:/orders", "target": "GET:/orders", "field": "order_id"}],
                "invariants": [],
            }
        ),
        encoding="utf-8",
    )
    (repo / ".crucible" / "roles.yaml").write_text(
        "schema_version: '1.0'\nrepo_name: demo_market\nroles:\n  customer:\n    name: customer\n  merchant:\n    name: merchant\n    seeded_accounts:\n      - email: m1@example.com\nactions: []\n",
        encoding="utf-8",
    )
    (repo / ".crucible" / "workflows.yaml").write_text(
        "schema_version: '1.0'\nrepo_name: demo_market\nworkflows:\n  - id: order_flow\n    name: Order Flow\n    roles: [customer, merchant]\n    approved: true\n    steps:\n      - step_id: s1\n        role: customer\n        action: create_order\n        emits_event: order_placed\n        partition_by: merchant_id\n",
        encoding="utf-8",
    )
    (run_dir / "sim_manifest.json").write_text(
        json.dumps(
            {
                "run_id": "sim_20261228_120000",
                "target_url": "http://127.0.0.1:8000",
                "metrics": {
                    "population_total": 10,
                    "total_requests": 40,
                    "workflows_started": 10,
                    "workflows_completed": 10,
                    "p50_ms": 12.5,
                    "p95_ms": 48.2,
                    "world_bus": {"published": 9, "processed": 9, "dropped": 0},
                },
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "traces.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"agent_id": "customer_0001", "method": "POST", "endpoint_id": "POST:/orders", "status_code": 201, "latency_ms": 14.2}),
                json.dumps({"agent_id": "merchant_0001", "method": "GET", "endpoint_id": "GET:/orders", "status_code": 200, "latency_ms": 9.8}),
            ]
        ) + "\n",
        encoding="utf-8",
    )
    (run_dir / "report.md").write_text(
        "# Report\n\nVerification: **PASSED**\n\n"
        "## Domain Invariants Summary\n\n"
        "| Metric | Count |\n| :--- | ---: |\n| Evaluated | 2 |\n| Passed | 2 |\n| Failed | 0 |\n\n"
        "## Findings\n\n"
        "| ID | Severity | Category | Endpoint | Agent | Title |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        "| `univ_lat_001` | **MEDIUM** | `latency_spike` | `POST:/orders` | `customer_0001` | High p95 latency |\n\n"
        "### `univ_lat_001` ? High p95 latency\n\n"
        "- **Agent:** `customer_0001` (trace steps: `4`)\n\n"
        "Swarm calls exceeded threshold.\n\n"
        "```json\n{\"p95_ms\": 1550.2, \"threshold_ms\": 1500.0}\n```\n",
        encoding="utf-8",
    )
    (repro_dir / "repro_univ_lat_001_post_orders.sh").write_text(
        "#!/usr/bin/env bash\ncurl -sS \"$CRUCIBLE_TARGET_URL/orders\"\n",
        encoding="utf-8",
    )
    (repro_dir / "test_repro_univ_lat_001_post_orders.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n",
        encoding="utf-8",
    )
    return repo


def test_control_plane_all_three_slices(tmp_path: Path, monkeypatch) -> None:
    reg_file = tmp_path / "ui_workspaces.json"
    monkeypatch.setattr(ws_mod, "REGISTRY_PATH", reg_file)
    repo = _make_fake_repo(tmp_path)

    app = create_app()
    client = TestClient(app)

    assert client.get("/api/health").json()["slice"] == "3"

    # Slice 1: Workspace open & guardrails
    r_open = client.post(
        "/api/workspaces/open",
        json={"repo_path": str(repo), "target_url": "http://127.0.0.1:8000", "label": "Demo Market"},
    )
    assert r_open.status_code == 200, r_open.text
    ws = r_open.json()
    assert ws["endpoint_count"] == 2
    assert ws["roles"] == ["customer", "merchant"]
    assert ws["workflows"][0]["uses_world_bus"] is True

    assert client.post(
        "/api/runs/start",
        json={"workspace_id": ws["id"], "target_url": "https://example.com", "roles": {"customer": 5}},
    ).status_code == 400

    # Slice 1 + 2: Runs, SSE, Verification, Reproducers, Tamper Verifier
    run_id = client.get(f"/api/runs?workspace_id={ws['id']}").json()[0]["run_id"]
    assert '"type": "done"' in client.get(f"/api/runs/{run_id}/stream").text
    assert client.get(f"/api/runs/{run_id}/verify").json()["findings"][0]["evidence"]["p95_ms"] == 1550.2
    assert client.post(
        f"/api/runs/{run_id}/reproducers/test_repro_univ_lat_001_post_orders.py/run",
        json={"target_url": "http://127.0.0.1:8000"},
    ).json()["passed"] is True
    assert client.post(
        "/api/reports/verify-upload",
        files={"file": ("tampered.pdf", b"%PDF-1.4\ncorrupt", "application/pdf")},
    ).json()["passed"] is False

    # Slice 3: API Graph inspection
    r_graph = client.get(f"/api/workspaces/{ws['id']}/graph")
    assert r_graph.status_code == 200
    assert len(r_graph.json()["endpoints"]) == 2
    assert len(r_graph.json()["edges"]) == 1

    # Slice 3: Roles read & round-trip save
    r_roles = client.get(f"/api/workspaces/{ws['id']}/roles")
    assert r_roles.status_code == 200
    roles_doc = r_roles.json()
    assert len(roles_doc["roles"]) == 2
    roles_doc["roles"][0]["register_endpoint_id"] = "POST:/orders"
    r_save_roles = client.put(f"/api/workspaces/{ws['id']}/roles", json=roles_doc)
    assert r_save_roles.status_code == 200, r_save_roles.text
    assert any(r.get("register_endpoint_id") == "POST:/orders" for r in r_save_roles.json()["roles"])

    # Slice 3: Workflows read & round-trip save with WorldBus partition_by
    r_wf = client.get(f"/api/workspaces/{ws['id']}/workflows")
    assert r_wf.status_code == 200
    wf_doc = r_wf.json()
    assert wf_doc["workflows"][0]["steps"][0]["partition_by"] == "merchant_id"
    wf_doc["workflows"][0]["steps"][0]["body_override"] = {"priority": "high"}
    r_save_wf = client.put(f"/api/workspaces/{ws['id']}/workflows", json=wf_doc)
    assert r_save_wf.status_code == 200, r_save_wf.text
    assert r_save_wf.json()["workflows"][0]["steps"][0]["body_override"]["priority"] == "high"

    # Slice 3: Clone URL validation rejects non-HTTPS
    assert client.post(
        "/api/workspaces/clone",
        json={"repo_url": "file:///etc/passwd", "target_url": "http://127.0.0.1:8000"},
    ).status_code == 400

    # Slice 3: Auth test blocks unconfirmed remote target
    assert client.post(
        f"/api/workspaces/{ws['id']}/auth/test",
        json={"role": "customer", "target_url": "https://example.com"},
    ).status_code == 400

    assert client.delete(f"/api/workspaces/{ws['id']}").status_code == 200
