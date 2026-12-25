from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from crucible.compiler.schemas import ChaosMission, PersonaProfile, UserJourney, WorkloadPlan
from crucible.config import CrucibleSettings, get_settings
from crucible.core.graph_schema import CanonicalAPIGraph
from crucible.core.llm_client import CrucibleLLMClient
from crucible.engine.agent import AgentRunReport, StatefulChaosAgent
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.engine.load_runner import LoadRunResult, run_background_load


@dataclass(slots=True)
class HybridRunResult:
    """Full summary and artifact paths from a Stage 3 hybrid load + chaos swarm run."""

    run_id: str
    repo_name: str
    target_base_url: str
    run_dir: Path
    traces_path: Path
    summary_path: Path | None
    meta_path: Path
    duration_seconds: float
    load_result: LoadRunResult | None = None
    agent_reports: list[AgentRunReport] = field(default_factory=list)
    llm_used: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def total_agent_requests(self) -> int:
        return sum(r.total_requests for r in self.agent_reports)

    @property
    def total_agent_5xx(self) -> int:
        return sum(r.error_5xx_count for r in self.agent_reports)

    @property
    def total_agent_4xx(self) -> int:
        return sum(r.error_4xx_count for r in self.agent_reports)

    @property
    def total_agent_network_errors(self) -> int:
        return sum(r.network_error_count for r in self.agent_reports)


def _resolve_persona(
    mission: ChaosMission,
    personas: list[PersonaProfile],
    index: int,
) -> PersonaProfile | None:
    if not personas:
        return None
    if mission.persona_id:
        for p in personas:
            if p.id == mission.persona_id:
                return p
    return personas[index % len(personas)]


async def run_hybrid_engine(
    repo_path: Path,
    *,
    target_override: str | None = None,
    agents: int = 10,
    vus: int = 10,
    duration: str = "30s",
    use_llm: bool = True,
    skip_load: bool = False,
    prefer_python_load: bool = False,
    run_id: str | None = None,
    max_missions: int | None = None,
    max_exploration_rounds: int = 4,
    step_delay_scale: float = 0.0,
    think_time_scale: float = 1.0,
    max_load_iterations: int | None = None,
    stop_load_with_swarm: bool = False,
    settings: CrucibleSettings | None = None,
    llm_client: CrucibleLLMClient | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> HybridRunResult:
    """Execute background load + concurrent stateful chaos agent swarm against target URL."""
    cfg = settings or get_settings()
    resolved_repo = repo_path.resolve()
    workspace = cfg.ensure_workspace(resolved_repo)

    graph_path = workspace / "api_graph.json"
    if not graph_path.is_file():
        raise FileNotFoundError(
            f"Missing {graph_path}. Run `crucible discover --repo {resolved_repo}` first."
        )

    workloads_dir = workspace / "workloads"
    missions_path = workloads_dir / "missions.json"
    if not missions_path.is_file():
        raise FileNotFoundError(
            f"Missing {missions_path}. Run `crucible compile --repo {resolved_repo}` first."
        )

    load_script_path = workloads_dir / "load_test.js"
    graph = CanonicalAPIGraph.load_json(graph_path)
    plan = WorkloadPlan.load_json(missions_path)

    target_url = (
        target_override or plan.target_base_url or graph.metadata.target_base_url
    ).rstrip("/")

    effective_run_id = run_id or datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    run_dir = workspace / "runs" / effective_run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    traces_path = run_dir / "traces.jsonl"
    traces_path.touch(exist_ok=True)
    summary_path = run_dir / "k6_summary.json"
    meta_path = run_dir / "run_meta.json"

    notes: list[str] = []
    active_llm_client: CrucibleLLMClient | None = None
    llm_enabled = False
    if use_llm:
        if llm_client is not None:
            active_llm_client = llm_client
            llm_enabled = True
        elif cfg.llm_api_key.strip():
            active_llm_client = CrucibleLLMClient(cfg)
            llm_enabled = True
        else:
            notes.append(
                "CRUCIBLE_LLM_API_KEY not set — ran deterministic chaos swarm without adaptive LLM steps."
            )

    selected_missions: list[ChaosMission] = list(plan.chaos_missions)
    if max_missions is not None and max_missions >= 0:
        selected_missions = selected_missions[:max_missions]

    fallback_journeys: list[UserJourney] = (
        list(plan.journeys) if not selected_missions else []
    )

    owns_client = http_client is None
    agent_http_client = http_client or httpx.AsyncClient(
        limits=httpx.Limits(
            max_connections=max(agents * 4, vus * 2, 40),
            max_keepalive_connections=max(agents * 2, 20),
        ),
        timeout=cfg.http_timeout_seconds,
    )

    started_at = datetime.now(UTC)
    started_perf = time.perf_counter()
    stop_event = asyncio.Event()

    trace_writer = AsyncTraceWriter(traces_path)
    toolkit = CrucibleHTTPToolkit(
        run_id=effective_run_id,
        base_url=target_url,
        client=agent_http_client,
        trace_writer=trace_writer,
        timeout_seconds=cfg.http_timeout_seconds,
    )
    chaos_agent = StatefulChaosAgent(
        graph=graph,
        toolkit=toolkit,
        llm_client=active_llm_client,
        use_llm=llm_enabled,
        max_exploration_rounds=max_exploration_rounds,
        step_delay_scale=step_delay_scale,
    )

    semaphore = asyncio.Semaphore(max(1, agents))

    async def _run_one_mission(idx: int, mission: ChaosMission) -> AgentRunReport:
        persona = _resolve_persona(mission, plan.personas, idx)
        agent_id = f"agent_{idx + 1:02d}"
        async with semaphore:
            return await chaos_agent.run_mission(
                mission,
                agent_id=agent_id,
                persona=persona,
            )

    async def _run_one_journey(idx: int, journey: UserJourney) -> AgentRunReport:
        persona = plan.personas[idx % len(plan.personas)] if plan.personas else None
        agent_id = f"agent_{idx + 1:02d}"
        async with semaphore:
            return await chaos_agent.run_journey(
                journey,
                agent_id=agent_id,
                persona=persona,
            )

    async def _run_swarm() -> list[AgentRunReport]:
        try:
            if selected_missions:
                tasks = [
                    _run_one_mission(idx, mission)
                    for idx, mission in enumerate(selected_missions)
                ]
            elif fallback_journeys:
                tasks = [
                    _run_one_journey(idx, journey)
                    for idx, journey in enumerate(fallback_journeys)
                ]
            else:
                notes.append("No chaos missions or journeys found in workload plan.")
                return []
            return list(await asyncio.gather(*tasks))
        finally:
            if stop_load_with_swarm:
                stop_event.set()

    async def _run_load() -> LoadRunResult | None:
        if skip_load:
            notes.append("Background load skipped (--skip-load).")
            return None
        if not plan.journeys:
            notes.append("Background load skipped: no compiled journeys in missions.json.")
            return None

        # Only pass injected http_client (e.g., MockTransport in tests); otherwise let load_runner pick k6 or its own pool
        return await run_background_load(
            load_script_path=load_script_path if load_script_path.is_file() else None,
            journeys=plan.journeys,
            target_base_url=target_url,
            summary_path=summary_path,
            vus=vus,
            duration=duration,
            prefer_python_fallback=prefer_python_load,
            http_client=http_client,
            timeout_seconds=cfg.http_timeout_seconds,
            think_time_scale=think_time_scale,
            max_iterations_per_vu=max_load_iterations,
            stop_event=stop_event,
        )

    try:
        agent_reports, load_result = await asyncio.gather(_run_swarm(), _run_load())
    finally:
        if owns_client:
            await agent_http_client.aclose()

    if load_result is not None and load_result.notes:
        notes.extend(load_result.notes)

    finished_at = datetime.now(UTC)
    elapsed_seconds = round(max(0.001, time.perf_counter() - started_perf), 2)

    result = HybridRunResult(
        run_id=effective_run_id,
        repo_name=plan.repo_name,
        target_base_url=target_url,
        run_dir=run_dir,
        traces_path=traces_path,
        summary_path=summary_path if (load_result is not None and summary_path.is_file()) else None,
        meta_path=meta_path,
        duration_seconds=elapsed_seconds,
        load_result=load_result,
        agent_reports=agent_reports,
        llm_used=llm_enabled,
        notes=notes,
    )

    meta_payload: dict[str, Any] = {
        "run_id": result.run_id,
        "repo_name": result.repo_name,
        "target_base_url": result.target_base_url,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_seconds": result.duration_seconds,
        "agents_concurrency": agents,
        "vus": vus if not skip_load else 0,
        "requested_duration": duration,
        "llm_used": result.llm_used,
        "swarm": {
            "missions_executed": len(agent_reports),
            "total_requests": result.total_agent_requests,
            "error_4xx": result.total_agent_4xx,
            "error_5xx": result.total_agent_5xx,
            "network_errors": result.total_agent_network_errors,
            "reports": [
                {
                    "agent_id": r.agent_id,
                    "mission_id": r.mission_id,
                    "attack_type": r.attack_type,
                    "persona_name": r.persona_name,
                    "total_requests": r.total_requests,
                    "error_4xx": r.error_4xx_count,
                    "error_5xx": r.error_5xx_count,
                    "network_errors": r.network_error_count,
                    "status_counts": r.status_counts,
                    "abandoned_early": r.abandoned_early,
                    "llm_steps_used": r.llm_steps_used,
                }
                for r in agent_reports
            ],
        },
        "background_load": (
            {
                "engine": load_result.engine,
                "total_requests": load_result.total_requests,
                "requests_per_second": load_result.requests_per_second,
                "avg_ms": load_result.avg_ms,
                "p50_ms": load_result.p50_ms,
                "p90_ms": load_result.p90_ms,
                "p95_ms": load_result.p95_ms,
                "p99_ms": load_result.p99_ms,
                "error_rate": load_result.error_rate,
                "rate_5xx": load_result.rate_5xx,
                "thresholds_breached": load_result.thresholds_breached,
                "exit_code": load_result.exit_code,
            }
            if load_result is not None
            else None
        ),
        "notes": result.notes,
    }
    meta_path.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")

    return result