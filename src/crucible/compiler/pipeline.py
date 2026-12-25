from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from crucible.compiler.chaos_planner import plan_chaos_missions
from crucible.compiler.journey_builder import build_user_journeys
from crucible.compiler.k6_emitter import K6LoadConfig, emit_k6_script
from crucible.compiler.persona_gen import generate_personas
from crucible.compiler.schemas import WorkloadPlan
from crucible.config import CrucibleSettings, get_settings
from crucible.core.graph_schema import CanonicalAPIGraph


@dataclass(slots=True)
class CompileRunResult:
    """Summary and artifact paths produced by Stage 2 dual workload compilation."""

    plan: WorkloadPlan
    engine: str
    load_script_path: Path
    missions_path: Path
    graph_path: Path


def run_compile_pipeline(
    repo_path: Path,
    *,
    engine: str = "k6",
    vus: int = 20,
    ramp_up: str = "10s",
    duration: str = "45s",
    ramp_down: str = "5s",
    p95_threshold_ms: int = 500,
    persona_count: int = 5,
    max_missions: int = 20,
    race_concurrency: int = 5,
    max_steps_per_journey: int = 8,
    target_override: str | None = None,
    settings: CrucibleSettings | None = None,
) -> CompileRunResult:
    """Compile `.crucible/api_graph.json` into deterministic load scripts and chaos missions."""
    chosen_engine = engine.strip().lower()
    if chosen_engine != "k6":
        raise ValueError(
            f"Unsupported load engine '{engine}'. Currently supported: 'k6'."
        )

    cfg = settings or get_settings()
    resolved_repo = repo_path.resolve()
    workspace = cfg.ensure_workspace(resolved_repo)
    graph_path = workspace / "api_graph.json"

    if not graph_path.is_file():
        raise FileNotFoundError(
            f"Missing {graph_path}. Run `crucible discover --repo {resolved_repo}` first."
        )

    graph = CanonicalAPIGraph.load_json(graph_path)
    if not graph.endpoints:
        raise ValueError(
            f"API graph at {graph_path} contains 0 endpoints; nothing to compile."
        )

    target_url = (target_override or graph.metadata.target_base_url).rstrip("/")

    # 1. Synthesize deterministic ordered journeys
    journeys = build_user_journeys(graph, max_steps_per_journey=max_steps_per_journey)

    # 2. Emit high-RPS k6 background load script
    workloads_dir = workspace / "workloads"
    load_script_path = workloads_dir / "load_test.js"
    k6_config = K6LoadConfig(
        target_base_url=target_url,
        vus=vus,
        ramp_up=ramp_up,
        duration=duration,
        ramp_down=ramp_down,
        p95_threshold_ms=p95_threshold_ms,
    )
    emit_k6_script(
        journeys,
        load_script_path,
        k6_config,
        repo_name=graph.metadata.repo_name,
    )

    # 3. Generate stratified personas & grounded adversarial chaos missions
    personas = generate_personas(graph, count=persona_count)
    chaos_missions = plan_chaos_missions(
        graph,
        personas,
        max_missions=max_missions,
        race_concurrency=race_concurrency,
    )

    plan = WorkloadPlan(
        repo_name=graph.metadata.repo_name,
        target_base_url=target_url,
        journeys=journeys,
        personas=personas,
        chaos_missions=chaos_missions,
    )
    missions_path = workloads_dir / "missions.json"
    plan.save_json(missions_path)

    return CompileRunResult(
        plan=plan,
        engine=chosen_engine,
        load_script_path=load_script_path,
        missions_path=missions_path,
        graph_path=graph_path,
    )