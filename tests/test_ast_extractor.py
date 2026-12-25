from pathlib import Path

from crucible.core.graph_schema import AuthSchemeType, DiscoveryLayer, EdgeType, HTTPMethod
from crucible.discovery.ast_extractor import extract_api_from_ast
from crucible.discovery.llm_synthesizer import infer_deterministic_edges


def test_extract_fastapi_routes_models_and_auth(tmp_path: Path) -> None:
    (tmp_path / "schemas.py").write_text(
        """
from pydantic import BaseModel

class RatingIn(BaseModel):
    movie_id: int
    rating: float
    note: str | None = None
""",
        encoding="utf-8",
    )
    (tmp_path / "main.py").write_text(
        """
from fastapi import APIRouter, Depends, FastAPI
from schemas import RatingIn

app = FastAPI()
router = APIRouter(prefix="/users")

def get_current_user():
    return {"id": 1}

@app.get("/health")
def health():
    return {"ok": True}

@router.post("/{user_id}/ratings")
async def create_rating(user_id: int, payload: RatingIn, user=Depends(get_current_user)):
    return {"user_id": user_id, "movie_id": payload.movie_id}

app.include_router(router, prefix="/api/v1")
""",
        encoding="utf-8",
    )

    result = extract_api_from_ast(tmp_path)
    assert "python" in result.detected_languages
    assert "fastapi" in result.detected_frameworks
    assert "RatingIn" in result.models
    assert result.models["RatingIn"]["required"] == ["movie_id", "rating"]

    by_id = {ep.id: ep for ep in result.endpoints}
    assert "GET:/health" in by_id
    assert "POST:/api/v1/users/{user_id}/ratings" in by_id

    rate_ep = by_id["POST:/api/v1/users/{user_id}/ratings"]
    assert rate_ep.method == HTTPMethod.POST
    assert rate_ep.auth.scheme == AuthSchemeType.BEARER_JWT
    assert rate_ep.chaos.is_write is True
    assert rate_ep.chaos.concurrency_sensitive is True
    assert rate_ep.request_body_schema is not None
    assert "movie_id" in rate_ep.request_body_schema["properties"]
    assert rate_ep.provenance.layer == DiscoveryLayer.TREE_SITTER
    assert rate_ep.provenance.file_path == "main.py"
    assert rate_ep.provenance.line_start is not None


def test_fastapi_login_body_does_not_false_positive_auth(tmp_path: Path) -> None:
    (tmp_path / "auth.py").write_text(
        """
from fastapi import APIRouter, Depends

router = APIRouter(prefix="/auth")

def get_db():
    return None

def get_current_user():
    return {"id": 1}

@router.post("/login")
def login(db=Depends(get_db)):
    token = create_access_token(subject="user")
    return {"access_token": token}

@router.get("/me")
def me(user=Depends(get_current_user)):
    return user
""",
        encoding="utf-8",
    )

    result = extract_api_from_ast(tmp_path)
    by_id = {ep.id: ep for ep in result.endpoints}
    assert by_id["POST:/auth/login"].auth.scheme == AuthSchemeType.NONE
    assert by_id["GET:/auth/me"].auth.scheme == AuthSchemeType.BEARER_JWT

    edges = infer_deterministic_edges(result.endpoints)
    assert any(
        e.source_endpoint_id == "POST:/auth/login"
        and e.target_endpoint_id == "GET:/auth/me"
        and e.edge_type == EdgeType.AUTH_PREREQUISITE
        for e in edges
    )


def test_tsx_search_params_not_extracted_as_express_routes(tmp_path: Path) -> None:
    pages = tmp_path / "frontend" / "src" / "pages"
    pages.mkdir(parents=True)
    (pages / "ExplorePage.tsx").write_text(
        """
export function ExplorePage({ searchParams }: { searchParams: URLSearchParams }) {
  const q = searchParams.get("q");
  const genre = searchParams.get("genre");
  return <div>{q} {genre}</div>;
}
""",
        encoding="utf-8",
    )

    result = extract_api_from_ast(tmp_path)
    assert result.endpoints == []


def test_extract_express_typescript_routes_and_interfaces(tmp_path: Path) -> None:
    (tmp_path / "server.ts").write_text(
        """
import express from "express";

export interface SeatLockRequest {
  seatId: string;
  showId: number;
  promoCode?: string;
}

const app = express();
const router = express.Router();

router.post("/seats/:seatId/lock", requireAuth, lockSeatHandler);
router.get("/shows/:showId", listSeatsHandler);

app.use("/api/v1", router);
""",
        encoding="utf-8",
    )

    result = extract_api_from_ast(tmp_path)
    assert "typescript" in result.detected_languages
    assert "express" in result.detected_frameworks
    assert "SeatLockRequest" in result.models
    assert set(result.models["SeatLockRequest"]["required"]) == {"seatId", "showId"}

    by_id = {ep.id: ep for ep in result.endpoints}
    lock_ep = by_id["POST:/api/v1/seats/{seatId}/lock"]
    assert lock_ep.auth.scheme == AuthSchemeType.BEARER_JWT
    assert lock_ep.chaos.concurrency_sensitive is True
    assert [p.name for p in lock_ep.parameters] == ["seatId"]

    show_ep = by_id["GET:/api/v1/shows/{showId}"]
    assert show_ep.auth.scheme == AuthSchemeType.NONE
    assert show_ep.chaos.is_write is False


def test_extract_go_gin_groups_routes_and_structs(tmp_path: Path) -> None:
    (tmp_path / "main.go").write_text(
        """
package main

import "github.com/gin-gonic/gin"

type ChargeRequest struct {
    AmountCents int64  `json:"amount_cents"`
    Currency    string `json:"currency"`
    Note        string `json:"note,omitempty"`
}

func main() {
    r := gin.Default()
    v1 := r.Group("/api/v1")
    v1.POST("/charges/:id", AuthMiddleware(), createCharge)
    v1.GET("/charges/:id", getCharge)
}
""",
        encoding="utf-8",
    )

    result = extract_api_from_ast(tmp_path)
    assert "go" in result.detected_languages
    assert "gin" in result.detected_frameworks
    assert "ChargeRequest" in result.models
    assert "amount_cents" in result.models["ChargeRequest"]["properties"]
    assert result.models["ChargeRequest"]["required"] == ["amount_cents", "currency"]

    by_id = {ep.id: ep for ep in result.endpoints}
    charge_post = by_id["POST:/api/v1/charges/{id}"]
    assert charge_post.auth.scheme == AuthSchemeType.BEARER_JWT
    assert charge_post.chaos.concurrency_sensitive is True
    assert charge_post.provenance.file_path == "main.go"

    charge_get = by_id["GET:/api/v1/charges/{id}"]
    assert charge_get.auth.scheme == AuthSchemeType.NONE