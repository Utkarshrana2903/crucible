import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from crucible.cli import app
from crucible.config import CrucibleSettings
from crucible.core.graph_schema import CanonicalAPIGraph, DiscoveryLayer, InvariantScope
from crucible.discovery.llm_synthesizer import (
    LLMSynthesisPayload,
    SynthesizedInvariantDraft,
)
from crucible.discovery.pipeline import run_discovery_pipeline

runner = CliRunner()


def _create_sample_repo(tmp_path: Path, *, with_openapi: bool = True) -> Path:
    (tmp_path / "main.py").write_text(
        """
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI()

class RatingIn(BaseModel):
    movie_id: int
    rating: float

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/users")
def create_user():
    return {"user_id": 1}

@app.post("/users/{user_id}/ratings")
def add_rating(user_id: int, payload: RatingIn):
    return {"saved": True}

@app.get("/internal/debug")
def internal_debug():
    return {"debug": True}
""",
        encoding="utf-8",
    )

    if with_openapi:
        spec = {
            "openapi": "3.1.0",
            "info": {"title": "Mini Sieve", "version": "0.1.0"},
            "paths": {
                "/health": {
                    "get": {
                        "operationId": "health",
                        "responses": {"200": {"description": "OK"}},
                    }
                },
                "/users": {
                    "post": {
                        "operationId": "create_user",
                        "responses": {
                            "201": {
                                "description": "Created",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"user_id": {"type": "integer"}},
                                        }
                                    }
                                },
                            }
                        },
                    }
                },
                "/users/{user_id}/ratings": {
                    "post": {
                        "operationId": "add_rating",
                        "parameters": [
                            {
                                "name": "user_id",
                                "in": "path",
                                "required": True,
                                "schema": {"type": "integer"},
                            }
                        ],
                        "responses": {"201": {"description": "Created"}},
                    }
                },
            },
        }
        (tmp_path / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")

    return tmp_path


@pytest.mark.asyncio
async def test_pipeline_merges_openapi_with_ast_provenance(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path, with_openapi=True)
    result = await run_discovery_pipeline(
        repo,
        target_base_url="http://localhost:9999",
        use_llm=False,
        probe_live=False,
        settings=CrucibleSettings(llm_api_key=""),
    )

    assert result.graph_path.is_file()
    assert result.invariants_path.is_file()
    assert result.openapi_endpoint_count == 3
    assert result.ast_endpoint_count == 4

    by_id = {ep.id: ep for ep in result.graph.endpoints}
    assert set(by_id.keys()) == {
        "GET:/health",
        "POST:/users",
        "POST:/users/{user_id}/ratings",
        "GET:/internal/debug",
    }

    # OpenAPI node enriched with AST file/line provenance
    rating_ep = by_id["POST:/users/{user_id}/ratings"]
    assert rating_ep.provenance.layer == DiscoveryLayer.OPENAPI
    assert rating_ep.provenance.file_path == "main.py"
    assert rating_ep.provenance.line_start is not None

    # Undocumented route still recovered from Layer 2 AST
    debug_ep = by_id["GET:/internal/debug"]
    assert debug_ep.provenance.layer == DiscoveryLayer.TREE_SITTER

    # Deterministic edge inferred from POST:/users -> POST:/users/{user_id}/ratings
    assert any(
        e.source_endpoint_id == "POST:/users"
        and e.target_endpoint_id == "POST:/users/{user_id}/ratings"
        for e in result.graph.edges
    )

    reloaded = CanonicalAPIGraph.load_json(result.graph_path)
    assert len(reloaded.endpoints) == 4


@pytest.mark.asyncio
async def test_pipeline_preserves_human_approved_invariants(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path, with_openapi=False)
    invariants_file = repo / ".crucible" / "invariants.yaml"
    invariants_file.parent.mkdir(parents=True, exist_ok=True)
    invariants_file.write_text(
        yaml.safe_dump(
            {
                "repo_name": repo.name,
                "invariants": [{"id": "inv_keep_approved", "approved": True}],
            }
        ),
        encoding="utf-8",
    )

    class FakeLLMClient:
        async def complete_structured(self, *, system_prompt, user_prompt, response_model, temperature=0.0):
            return LLMSynthesisPayload(
                candidate_invariants=[
                    SynthesizedInvariantDraft(
                        id="inv_keep_approved",
                        name="Keep Approved",
                        description="Already reviewed by human.",
                        scope=InvariantScope.PER_RESPONSE,
                        target_endpoint_ids=["GET:/health"],
                        expression="status == 200",
                    ),
                    SynthesizedInvariantDraft(
                        id="inv_new_draft",
                        name="New Draft",
                        description="Needs human review.",
                        scope=InvariantScope.PER_RESPONSE,
                        target_endpoint_ids=["GET:/health"],
                        expression="body.ok is True",
                    ),
                ]
            )

    result = await run_discovery_pipeline(
        repo,
        use_llm=True,
        probe_live=False,
        llm_client=FakeLLMClient(),  # type: ignore[arg-type]
    )

    inv_by_id = {inv.id: inv for inv in result.graph.candidate_invariants}
    assert inv_by_id["inv_keep_approved"].approved is True
    assert inv_by_id["inv_new_draft"].approved is False


def test_cli_discover_offline_no_llm(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path, with_openapi=False)
    res = runner.invoke(
        app,
        ["discover", "--repo", str(repo), "--no-llm", "--skip-live"],
        env={"COLUMNS": "160"},
    )
    assert res.exit_code == 0, res.output
    assert "/users/{user_id}/ratings" in res.output
    graph_file = repo / ".crucible" / "api_graph.json"
    assert graph_file.is_file()
    assert (repo / ".crucible" / "invariants.yaml").is_file()
    loaded = CanonicalAPIGraph.load_json(graph_file)
    assert loaded.get_endpoint("POST:/users/{user_id}/ratings") is not None

@pytest.mark.asyncio
async def test_pipeline_suffix_merges_mounted_router_prefix(tmp_path: Path) -> None:
    routers = tmp_path / "routers"
    routers.mkdir()
    (routers / "ratings.py").write_text(
        """
from fastapi import APIRouter

router = APIRouter(prefix="/ratings")

@router.put("")
def upsert_rating():
    return {"ok": True}
""",
        encoding="utf-8",
    )
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Mounted API", "version": "1.0.0"},
        "paths": {
            "/api/v1/ratings": {
                "put": {
                    "operationId": "upsert_rating_api_v1_ratings_put",
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }
    (tmp_path / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")

    result = await run_discovery_pipeline(
        tmp_path,
        use_llm=False,
        probe_live=False,
        settings=CrucibleSettings(llm_api_key=""),
    )

    assert len(result.graph.endpoints) == 1
    ep = result.graph.endpoints[0]
    assert ep.id == "PUT:/api/v1/ratings"
    assert ep.provenance.layer == DiscoveryLayer.OPENAPI
    assert ep.provenance.file_path == "routers/ratings.py"
    assert ep.provenance.line_start is not None