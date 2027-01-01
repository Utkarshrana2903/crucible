from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class WorkspaceOpenRequest(BaseModel):
    repo_path: str = Field(..., min_length=1)
    target_url: str = Field(default="http://127.0.0.1:8000")
    label: str | None = None


class WorkflowSummary(BaseModel):
    id: str
    name: str
    roles: list[str] = Field(default_factory=list)
    step_count: int = 0
    approved: bool = True
    uses_world_bus: bool = False


class WorkspaceInfo(BaseModel):
    id: str
    name: str
    repo_path: str
    target_url: str
    exists: bool = True
    has_api_graph: bool = False
    has_roles: bool = False
    has_workflows: bool = False
    endpoint_count: int = 0
    roles: list[str] = Field(default_factory=list)
    role_defaults: dict[str, int] = Field(default_factory=dict)
    workflows: list[WorkflowSummary] = Field(default_factory=list)
    run_count: int = 0
    last_run_id: str | None = None
    last_run_at: str | None = None


class ProbeRequest(BaseModel):
    target_url: str | None = None


class ProbeResult(BaseModel):
    target_url: str
    is_localhost: bool
    reachable: bool
    status_code: int | None = None
    latency_ms: float | None = None
    health_ok: bool = False
    health_path: str | None = None
    openapi_ok: bool = False
    openapi_endpoint_count: int = 0
    ollama_ok: bool = False
    ollama_models: list[str] = Field(default_factory=list)
    error: str | None = None


class StartRunRequest(BaseModel):
    workspace_id: str
    target_url: str | None = None
    roles: dict[str, int] = Field(default_factory=lambda: {"user": 10})
    concurrency: int = Field(default=10, ge=1, le=200)
    rps: float = Field(default=20.0, gt=0.0, le=500.0)
    rounds: int = Field(default=1, ge=1, le=100)
    duration: str | None = None
    seed: int = 42
    llm_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    llm_budget: int = Field(default=20, ge=0, le=5000)
    workflow_id: str | None = None
    max_accounts: int = Field(default=2000, ge=1, le=10000)
    allow_non_localhost: bool = False
    confirm_non_localhost: bool = False
    verify: bool = True
    cleanup_via_api: bool = True
    event_timeout: float = Field(default=5.0, ge=0.5, le=120.0)
    contention_pool_size: int = Field(default=0, ge=0, le=100)


class FindingItem(BaseModel):
    id: str
    severity: str
    category: str
    endpoint: str
    agent: str
    title: str


class RunArtifactInfo(BaseModel):
    name: str
    kind: str
    size_bytes: int


class RunSummary(BaseModel):
    run_id: str
    workspace_id: str
    workspace_name: str
    repo_path: str
    target_url: str | None = None
    status: str  # queued | running | completed | failed | aborted
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_seconds: float = 0.0
    population_total: int = 0
    authenticated: int = 0
    retired: int = 0
    failed_actors: int = 0
    total_requests: int = 0
    achieved_rps: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    workflows_started: int = 0
    workflows_completed: int = 0
    workflows_failed: int = 0
    action_failure_rate: float = 0.0
    world_bus_published: int = 0
    world_bus_processed: int = 0
    world_bus_dropped: int = 0
    status_2xx: int = 0
    status_3xx: int = 0
    status_4xx: int = 0
    status_5xx: int = 0
    network_errors: int = 0
    stage4_status: str | None = None
    findings_critical: int = 0
    findings_high: int = 0
    findings_medium: int = 0
    has_grouped_pdf: bool = False
    has_full_pdf: bool = False
    has_reproducers: bool = False
    has_report_md: bool = False
    error: str | None = None
    source: str = "disk"  # live | disk


class RunDetail(RunSummary):
    roles: dict[str, int] = Field(default_factory=dict)
    concurrency: int | None = None
    rps_cap: float | None = None
    seed: int | None = None
    llm_ratio: float | None = None
    process_rss_mb: float | None = None
    findings: list[FindingItem] = Field(default_factory=list)
    artifacts: list[RunArtifactInfo] = Field(default_factory=list)
    endpoints: list[dict[str, Any]] = Field(default_factory=list)
    world_bus_queues: dict[str, int] = Field(default_factory=dict)
    series: list[dict[str, Any]] = Field(default_factory=list)
    recent_traces: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
