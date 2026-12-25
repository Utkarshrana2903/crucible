from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from crucible.core.graph_schema import AuthSchemeType, HTTPMethod


class ValueExtractor(BaseModel):
    """Captures a value from an HTTP JSON response into session variables."""

    var_name: str
    jsonpath: str
    fallback: Any = None


class JourneyStep(BaseModel):
    """A single ordered HTTP call inside a deterministic UserJourney."""

    step_name: str
    endpoint_id: str
    method: HTTPMethod
    path: str
    auth_scheme: AuthSchemeType = AuthSchemeType.NONE
    headers: dict[str, str] = Field(default_factory=dict)
    path_params: dict[str, Any] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    body: Any = None
    extractors: list[ValueExtractor] = Field(default_factory=list)
    expected_statuses: list[int] = Field(default_factory=lambda: [200, 201, 204])
    is_auth_step: bool = False
    is_write: bool = False
    concurrency_sensitive: bool = False
    think_time_ms: int = Field(default=300, ge=0)


class UserJourney(BaseModel):
    """A realistic multi-step API flow compiled into k6/Locust VUs."""

    id: str
    name: str
    description: str = ""
    weight: int = Field(default=100, ge=1, le=100)
    requires_auth: bool = False
    steps: list[JourneyStep] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class PersonaProfile(BaseModel):
    """Behavioral traits driving live Stage 3 LLM agents."""

    id: str
    name: str
    archetype: str
    description: str
    pickiness: float = Field(default=0.5, ge=0.0, le=1.0)
    fatigue_rate: float = Field(default=0.3, ge=0.0, le=1.0)
    impatience: float = Field(default=0.4, ge=0.0, le=1.0)
    max_steps: int = Field(default=12, ge=1, le=100)
    think_time_ms: int = Field(default=400, ge=0)
    preferred_tags: list[str] = Field(default_factory=list)


class ChaosAttackType(StrEnum):
    BOUNDARY_VALUES = "boundary_values"
    RACE_CONDITION = "race_condition"
    OUT_OF_ORDER = "out_of_order"
    IDEMPOTENCY_REPLAY = "idempotency_replay"
    AUTH_BYPASS = "auth_bypass"
    STATE_EXPLORATION = "state_exploration"


class ChaosMission(BaseModel):
    """Targeted adversarial mission executed by live swarm agents."""

    id: str
    name: str
    attack_type: ChaosAttackType
    target_endpoint_id: str
    prerequisite_steps: list[JourneyStep] = Field(default_factory=list)
    objective: str
    concurrency: int = Field(default=1, ge=1, le=50)
    payload_mutations: list[dict[str, Any]] = Field(default_factory=list)
    persona_id: str | None = None


class WorkloadPlan(BaseModel):
    """Stage 2 dual-workload artifact saved to `.crucible/workloads/missions.json`."""

    schema_version: str = "1.0.0"
    repo_name: str
    target_base_url: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    journeys: list[UserJourney] = Field(default_factory=list)
    personas: list[PersonaProfile] = Field(default_factory=list)
    chaos_missions: list[ChaosMission] = Field(default_factory=list)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> WorkloadPlan:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))