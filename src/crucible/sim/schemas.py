from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from crucible.core.graph_schema import HTTPMethod


class ActorStatus(StrEnum):
    """Lifecycle states for a simulated synthetic actor."""

    GENERATED = "generated"
    REGISTERED = "registered"
    AUTHENTICATED = "authenticated"
    ACTIVE = "active"
    COMPLETED = "completed"
    RETIRED = "retired"
    FAILED = "failed"


class RoleEvidenceType(StrEnum):
    """Evidence sources backing an inferred role or action mapping."""

    AST_ROUTE_ANALYSIS = "ast_route_analysis"
    AUTH_DEPENDENCY = "auth_dependency"
    RESOURCE_OWNERSHIP = "resource_ownership"
    API_GRAPH_RELATIONSHIP = "api_graph_relationship"
    OPENAPI_TAG = "openapi_tag"
    LLM_SUGGESTION = "llm_suggestion"
    HUMAN_OVERRIDE = "human_override"


class ActionMapping(BaseModel):
    """Maps a semantic domain action to a grounded endpoint with role inference evidence."""

    action_id: str
    endpoint_id: str
    method: HTTPMethod
    path: str
    roles: list[str] = Field(default_factory=list)
    is_public: bool = False
    is_write: bool = False
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    evidence: list[RoleEvidenceType] = Field(default_factory=list)
    evidence_details: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False
    locked_by_human: bool = False


class RoleDefinition(BaseModel):
    """Defines what an application permits an actor role to do (distinct from behavioral Persona)."""

    name: str
    description: str = ""
    register_endpoint_id: str | None = None
    login_endpoint_id: str | None = None
    profile_endpoint_id: str | None = None
    delete_account_endpoint_id: str | None = None
    registration_payload_overrides: dict[str, Any] = Field(default_factory=dict)
    seeded_accounts: list[dict[str, str]] = Field(default_factory=list)
    static_token: str | None = None
    static_header: str = "Authorization"
    permissions: list[str] = Field(default_factory=list)
    endpoint_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    evidence: list[RoleEvidenceType] = Field(default_factory=list)
    locked_by_human: bool = False


class RoleCatalog(BaseModel):
    """Evidence-backed role & action catalog serialized to `.crucible/roles.yaml`."""

    schema_version: str = "1.0.0"
    repo_name: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    roles: dict[str, RoleDefinition] = Field(default_factory=dict)
    actions: dict[str, ActionMapping] = Field(default_factory=dict)

    def get_role(self, role_name: str) -> RoleDefinition | None:
        return self.roles.get(role_name)

    def actions_for_role(self, role_name: str) -> list[ActionMapping]:
        return [
            action
            for action in self.actions.values()
            if role_name in action.roles
        ]

    def endpoints_for_role(self, role_name: str) -> list[str]:
        role = self.roles.get(role_name)
        if role is None:
            return []
        return list(role.endpoint_ids)

    def save_yaml(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.model_dump(mode="json")
        path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    @classmethod
    def load_yaml(cls, path: Path) -> RoleCatalog:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid roles.yaml format at {path}")
        return cls.model_validate(raw)


class ActorRecord(BaseModel):
    """Runtime record for one synthetic actor. Never stores raw passwords or auth tokens."""

    actor_id: str
    role: str
    persona_id: str
    credentials_ref: str
    session_state: dict[str, Any] = Field(default_factory=dict)
    traits: dict[str, float] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    rng_seed: int
    status: ActorStatus = ActorStatus.GENERATED
    created_resources: list[dict[str, Any]] = Field(default_factory=list)


class WorldEventStatus(StrEnum):
    """Lifecycle states for events routed across the shared WorldBus."""

    PUBLISHED = "published"
    DELIVERED = "delivered"
    PROCESSED = "processed"
    EXPIRED = "expired"
    DROPPED = "dropped"


class WorldEvent(BaseModel):
    """Typed cross-role coordination event published only after real API mutations succeed."""

    event_id: str
    run_id: str
    event_type: str
    producer_id: str
    producer_role: str
    correlation_id: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: WorldEventStatus = WorldEventStatus.PUBLISHED
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class WorkflowStepSpec(BaseModel):
    """A single declarative step inside a single- or multi-role workflow."""

    step_id: str
    role: str
    action: str
    preconditions: list[str] = Field(default_factory=list)
    waits_for_event: str | None = None
    emits_event: str | None = None
    expected_statuses: list[int] = Field(default_factory=lambda: [200, 201, 204])
    on_failure: Literal["abort", "skip", "retry"] = "abort"
    max_retries: int = Field(default=1, ge=0, le=5)
    verification_hook: str | None = None
    body_override: dict[str, Any] = Field(default_factory=dict)
    partition_by: str | None = None


class WorkflowDefinition(BaseModel):
    """Reusable declarative workflow executed by the Milestone 6 workflow engine."""

    id: str
    name: str
    description: str = ""
    roles: list[str] = Field(default_factory=list)
    steps: list[WorkflowStepSpec] = Field(default_factory=list)
    approved: bool = True


class SimTargetGuardrail(BaseModel):
    """Safety guardrail preventing accidental synthetic population against production targets."""

    allow_non_localhost: bool = False
    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "::1"]
    )
    max_total_accounts: int = Field(default=500, ge=1, le=50_000)


class SimRunManifest(BaseModel):
    """Sanitized simulation run manifest saved alongside traces.jsonl for resume & cleanup."""

    schema_version: str = "1.0.0"
    run_id: str
    repo_name: str
    target_base_url: str
    seed: int = 42
    role_counts: dict[str, int] = Field(default_factory=dict)
    concurrency: int = Field(default=10, ge=1)
    rps_limit: float = Field(default=20.0, gt=0.0)
    llm_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    actors: list[ActorRecord] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    cleanup_summary: dict[str, Any] = Field(default_factory=dict)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> SimRunManifest:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))