from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

import crucible.web.benchmark_ledger as bl_mod
import crucible.web.workspaces as ws_mod
from crucible.web.app import create_app


def test_benchmark_ledger_sync_and_exports(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ws_mod, "REGISTRY_PATH", tmp_path / "ui_ws.json")
    monkeypatch.setattr(bl_mod, "LEDGER_DIR", tmp_path / "ledger_home")

    repo = tmp_path / "demo_repo"
    rdir = repo / ".crucible" / "runs" / "sim_20261229_100000"
    rdir.mkdir(parents=True)
    (repo / ".crucible" / "api_graph.json").write_text(
        json.dumps({"metadata": {"detected_languages": ["python"], "detected_frameworks": ["fastapi"]}, "endpoints": []}),
        encoding="utf-8",
    )
    (rdir / "sim_manifest.json").write_text(
        json.dumps({
            "run_id": "sim_20261229_100000",
            "repo_name": "demo_repo",
            "target_base_url": "http://127.0.0.1:8000",
            "seed": 42,
            "role_counts": {"user": 10},
            "concurrency": 5,
            "rps_limit": 20.0,
            "llm_ratio": 0.0,
            "started_at": "2026-12-29T10:00:00Z",
            "actors": [],
            "metrics": {
                "elapsed_seconds": 4.5,
                "population_total": 10,
                "actors_authenticated": 10,
                "actors_failed": 0,
                "total_requests": 50,
                "achieved_rps": 11.1,
                "p50_ms": 25.0,
                "p95_ms": 80.0,
                "workflows_started": 10,
                "workflows_completed": 10,
            },
        }),
        encoding="utf-8",
    )
    (rdir / "traces.jsonl").write_text(
        json.dumps({"agent_id": "user_0001", "endpoint_id": "GET:/items", "status_code": 200, "latency_ms": 25.0}) + "\n",
        encoding="utf-8",
    )

    client = TestClient(create_app())
    assert client.post("/api/workspaces/open", json={"repo_path": str(repo), "target_url": "http://127.0.0.1:8000"}).status_code == 200

    r_sync = client.post("/api/benchmark-ledger/sync")
    assert r_sync.status_code == 200, r_sync.text
    data = r_sync.json()
    assert data["totals"]["total_runs"] == 1
    assert data["totals"]["total_actors"] == 10
    assert data["totals"]["total_requests"] == 50

    assert (tmp_path / "ledger_home" / "benchmark_ledger.csv").is_file()
    assert (tmp_path / "ledger_home" / "benchmark_ledger.json").is_file()
    assert (tmp_path / "ledger_home" / "benchmark_ledger.md").is_file()

    r_csv = client.get("/api/benchmark-ledger/export?format=csv")
    assert r_csv.status_code == 200
    assert "sim_20261229_100000" in r_csv.text

    r_md = client.get("/api/benchmark-ledger/export?format=md")
    assert r_md.status_code == 200
    assert "# Crucible Benchmark Ledger" in r_md.text
