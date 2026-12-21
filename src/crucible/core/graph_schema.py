from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class DiscoveryLayer(StrEnum):
    OPENAPI = "openapi"
    TREE_SITTER = "tree_sitter"
    LLM_INFERRED = "llm_inferred"


class SourceProvenance(BaseModel):
    layer: DiscoveryLayer
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    symbol_name: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class AuthSchemeType(StrEnum):
    NONE = "none"
    BEARER_JWT = "bearer_jwt"
    COOKIE_SESSION = "cookie_session"
    API_KEY_HEADER = "api_key_header"
    BASIC = "basic"


class AuthRequirement(BaseModel):
    scheme: AuthSchemeType = AuthSchemeType.NONE
    header_or_cookie_name: str | None = None
    required_roles: list[str] = Field(default_factory=list)
    minted_by_endpoint_id: str | None = None


class HTTPMethod(StrEnum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"


class ParameterLocation(StrEnum):
    PATH = "path"
    QUERY = "query"
    HEADER = "header"
    COOKIE = "cookie"


class ParameterSpec(BaseModel):
    name: str
    location: ParameterLocation
    required: bool = False
    json_schema: dict[str, Any] = Field(default_factory=dict)
    example: Any = None


class ChaosMetadata(BaseModel):
    is_write: bool = False
    idempotency: Literal["idempotent", "non_idempotent", "key_required"] = "idempotent"
    idempotency_header: str | None = None
    concurrency_sensitive: bool = False
    rate_limit_hint: str | None = None


class EndpointNode(BaseModel):
    id: str
    method: HTTPMethod
    path: str
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    auth: AuthRequirement = Field(default_factory=AuthRequirement)
    parameters: list[ParameterSpec] = Field(default_factory=list)
    request_body_schema: dict[str, Any] | None = None
    response_schemas: dict[int, dict[str, Any]] = Field(default_factory=dict)
    chaos: ChaosMetadata = Field(default_factory=ChaosMetadata)
    provenance: SourceProvenance


class EdgeType(StrEnum):
    PRODUCES_VALUE = "produces_value"
    AUTH_PREREQUISITE = "auth_prerequisite"
    STATE_PRECONDITION = "state_precondition"


class DataFlowEdge(BaseModel):
    source_endpoint_id: str
    target_endpoint_id: str
    edge_type: EdgeType
    source_jsonpath: str | None = None
    target_field: str | None = None
    rationale: str = ""
    provenance: SourceProvenance


class InvariantScope(StrEnum):
    PER_RESPONSE = "per_response"
    STATEFUL_SEQUENCE = "stateful_sequence"
    POST_RUN_AGGREGATE = "post_run_aggregate"


class CandidateInvariant(BaseModel):
    id: str
    name: str
    description: str
    scope: InvariantScope
    target_endpoint_ids: list[str]
    verification_endpoint_id: str | None = None
    expression: str
    approved: bool = False
    provenance: SourceProvenance


class RepoMetadata(BaseModel):
    repo_name: str
    repo_path: str
    target_base_url: str
    detected_languages: list[str] = Field(default_factory=list)
    detected_frameworks: list[str] = Field(default_factory=list)
    discovered_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CanonicalAPIGraph(BaseModel):
    schema_version: str = "1.0.0"
    metadata: RepoMetadata
    models: dict[str, dict[str, Any]] = Field(default_factory=dict)
    endpoints: list[EndpointNode] = Field(default_factory=list)
    edges: list[DataFlowEdge] = Field(default_factory=list)
    candidate_invariants: list[CandidateInvariant] = Field(default_factory=list)

    def get_endpoint(self, endpoint_id: str) -> EndpointNode | None:
        return next((ep for ep in self.endpoints if ep.id == endpoint_id), None)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> CanonicalAPIGraph:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def export_invariants_yaml(self, path: Path) -> None:
        """Write draft invariants.yaml for human review (flip `approved: true` to enforce)."""
        payload = {
            "repo_name": self.metadata.repo_name,
            "schema_version": self.schema_version,
            "invariants": [
                inv.model_dump(mode="json") for inv in self.candidate_invariants
            ],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(payload, sort_keys=False, default_flow_style=False),
            encoding="utf-8",
        )