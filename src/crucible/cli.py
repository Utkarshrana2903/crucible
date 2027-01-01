from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from crucible import __version__
from crucible.compiler.pipeline import run_compile_pipeline
from crucible.config import get_settings
from crucible.discovery.pipeline import run_discovery_pipeline
from crucible.engine.orchestrator import run_hybrid_engine
from crucible.sim.population import SimGuardrailError
from crucible.sim.scheduler import parse_role_counts, run_simulation_pipeline
from crucible.sim.schemas import SimTargetGuardrail
from crucible.verifier.pipeline import run_verify_pipeline
from crucible.verifier.schemas import CheckSeverity
from crucible.verifier.universal_checks import UniversalCheckConfig

from crucible.benchmark import benchmark_app

app = typer.Typer(
    name="crucible",
    help="Repo-agnostic Hybrid Traffic, Chaos & Multi-Role Simulation Engine.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def version() -> None:
    """Print the installed Crucible version."""
    console.print(f"[bold]crucible[/bold] v{__version__}")


@app.command()
def discover(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    target: str = typer.Option("http://localhost:8000", help="Running base URL (for OpenAPI fast-path)."),
    no_llm: bool = typer.Option(False, help="Skip Layer 3 LLM edge/invariant synthesis."),
    skip_live: bool = typer.Option(False, help="Skip probing live target URL for /openapi.json."),
) -> None:
    """Stage 1: Discover endpoints, data-flow edges, and candidate invariants."""
    settings = get_settings()
    console.print(
        Panel.fit(
            f"[bold]Stage 1 — Discovery[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Target: {target if not skip_live else 'offline (live probe skipped)'}\n"
            f"LLM Synthesis: {'disabled' if no_llm else settings.llm_model}",
            title="Crucible",
        )
    )

    result = asyncio.run(
        run_discovery_pipeline(
            repo,
            target_base_url=target,
            use_llm=not no_llm,
            probe_live=not skip_live,
            settings=settings,
        )
    )

    table = Table(title=f"Discovered Endpoints ({len(result.graph.endpoints)})")
    table.add_column("Method", style="cyan", no_wrap=True)
    table.add_column("Path", style="white", overflow="fold")
    table.add_column("Auth", style="magenta")
    table.add_column("Chaos", style="yellow")
    table.add_column("Source", style="green")

    for ep in result.graph.endpoints:
        chaos_flags: list[str] = []
        if ep.chaos.is_write:
            chaos_flags.append("write")
        if ep.chaos.concurrency_sensitive:
            chaos_flags.append("race")
        if ep.chaos.idempotency == "key_required":
            chaos_flags.append("idem-key")
        source_loc = ep.provenance.layer.value
        if ep.provenance.file_path:
            line = f":{ep.provenance.line_start}" if ep.provenance.line_start else ""
            source_loc = f"{source_loc} ({ep.provenance.file_path}{line})"
        table.add_row(
            ep.method.value,
            ep.path,
            ep.auth.scheme.value,
            ", ".join(chaos_flags) or "read",
            source_loc,
        )

    console.print(table)
    console.print(
        f"[bold]Summary:[/bold] "
        f"languages={result.graph.metadata.detected_languages or ['none']} | "
        f"frameworks={result.graph.metadata.detected_frameworks or ['none']} | "
        f"openapi={result.openapi_endpoint_count} | "
        f"ast={result.ast_endpoint_count} | "
        f"edges={len(result.graph.edges)} | "
        f"invariants={len(result.graph.candidate_invariants)} | "
        f"dropped={result.grounding_report.total_dropped}"
    )

    for note in result.notes:
        console.print(f"[yellow]Note:[/yellow] {note}")

    console.print(f"[green]Saved API graph:[/green] {result.graph_path}")
    console.print(f"[green]Saved draft invariants:[/green] {result.invariants_path}")


@app.command()
def compile(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    engine: str = typer.Option("k6", help="Load generator target (currently: k6)."),
    vus: int = typer.Option(20, min=1, help="Peak virtual users for background load."),
    duration: str = typer.Option("45s", help="Sustained load duration (e.g., 30s, 2m)."),
    personas: int = typer.Option(5, min=1, help="Number of stratified agent personas."),
    race_concurrency: int = typer.Option(5, min=1, help="Concurrent workers for race missions."),
    target: str | None = typer.Option(None, help="Override target base URL from api_graph.json."),
) -> None:
    """Stage 2: Compile api_graph.json into load scripts and chaos missions."""
    settings = get_settings()
    console.print(
        Panel.fit(
            f"[bold]Stage 2 — Dual Workload Compiler[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Engine: {engine} (vus={vus}, duration={duration})\n"
            f"Personas: {personas} | Race Concurrency: {race_concurrency}",
            title="Crucible",
        )
    )

    try:
        result = run_compile_pipeline(
            repo,
            engine=engine,
            vus=vus,
            duration=duration,
            persona_count=personas,
            race_concurrency=race_concurrency,
            target_override=target,
            settings=settings,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    j_table = Table(title=f"Compiled User Journeys ({len(result.plan.journeys)})")
    j_table.add_column("ID", style="cyan", overflow="fold")
    j_table.add_column("Name", style="white", overflow="fold")
    j_table.add_column("Weight", style="yellow", justify="right")
    j_table.add_column("Auth", style="magenta")
    j_table.add_column("Steps", style="green", justify="right")

    for j in result.plan.journeys:
        j_table.add_row(
            j.id,
            j.name,
            f"{j.weight}%",
            "yes" if j.requires_auth else "no",
            str(len(j.steps)),
        )
    console.print(j_table)

    m_table = Table(title=f"Planned Chaos Missions ({len(result.plan.chaos_missions)})")
    m_table.add_column("ID", style="cyan", no_wrap=True)
    m_table.add_column("Attack", style="yellow", no_wrap=True)
    m_table.add_column("Target Endpoint", style="white", overflow="fold")
    m_table.add_column("Concurrency", style="magenta", justify="right")
    m_table.add_column("Prereqs", style="green", justify="right")

    for m in result.plan.chaos_missions:
        m_table.add_row(
            m.id,
            m.attack_type.value,
            m.target_endpoint_id,
            str(m.concurrency),
            str(len(m.prerequisite_steps)),
        )
    console.print(m_table)

    console.print(
        f"[bold]Summary:[/bold] "
        f"journeys={len(result.plan.journeys)} | "
        f"personas={len(result.plan.personas)} | "
        f"chaos_missions={len(result.plan.chaos_missions)} | "
        f"target={result.plan.target_base_url}"
    )
    console.print(f"[green]Saved load script:[/green] {result.load_script_path}")
    console.print(f"[green]Saved workload plan:[/green] {result.missions_path}")


@app.command()
def run(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    target: str | None = typer.Option(None, help="Running target base URL (defaults to missions.json)."),
    agents: int = typer.Option(10, min=1, help="Max concurrent live chaos agents."),
    vus: int = typer.Option(10, min=1, help="Virtual users for background load."),
    duration: str = typer.Option("30s", help="Background load duration (e.g., 15s, 1m)."),
    no_llm: bool = typer.Option(False, help="Run deterministic chaos missions without adaptive LLM steps."),
    skip_load: bool = typer.Option(False, help="Skip background load and run live chaos swarm only."),
    python_load: bool = typer.Option(False, help="Force built-in async Python background load instead of k6."),
    run_id: str | None = typer.Option(None, help="Optional custom run ID (defaults to UTC timestamp)."),
) -> None:
    """Stage 3: Run background deterministic load + live stateful chaos swarm."""
    settings = get_settings()
    load_desc = "skipped" if skip_load else f"{'python' if python_load else 'k6/auto'} (vus={vus}, duration={duration})"
    console.print(
        Panel.fit(
            f"[bold]Stage 3 — Hybrid Execution Engine[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Target: {target or 'from missions.json'}\n"
            f"Swarm Concurrency: {agents} | Background Load: {load_desc}\n"
            f"Adaptive LLM: {'disabled' if no_llm else settings.llm_model}",
            title="Crucible",
        )
    )

    try:
        result = asyncio.run(
            run_hybrid_engine(
                repo,
                target_override=target,
                agents=agents,
                vus=vus,
                duration=duration,
                use_llm=not no_llm,
                skip_load=skip_load,
                prefer_python_load=python_load,
                run_id=run_id,
                settings=settings,
            )
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    s_table = Table(title=f"Chaos Agent Swarm Results ({len(result.agent_reports)} missions)")
    s_table.add_column("Agent", style="cyan", no_wrap=True)
    s_table.add_column("Mission", style="white", overflow="fold")
    s_table.add_column("Attack", style="yellow", no_wrap=True)
    s_table.add_column("Reqs", justify="right")
    s_table.add_column("4xx", style="magenta", justify="right")
    s_table.add_column("5xx", style="red", justify="right")
    s_table.add_column("Net Err", style="red", justify="right")
    s_table.add_column("Statuses", style="green", overflow="fold")

    for rep in result.agent_reports:
        statuses_str = ", ".join(f"{k}:{v}" for k, v in sorted(rep.status_counts.items())) or "-"
        s_table.add_row(
            rep.agent_id,
            rep.mission_id,
            rep.attack_type,
            str(rep.total_requests),
            str(rep.error_4xx_count),
            str(rep.error_5xx_count),
            str(rep.network_error_count),
            statuses_str,
        )
    console.print(s_table)

    if result.load_result is not None:
        lr = result.load_result
        l_table = Table(title=f"Background Load Summary ({lr.engine})")
        l_table.add_column("Metric", style="cyan")
        l_table.add_column("Value", style="white", justify="right")
        l_table.add_row("Total Requests", str(lr.total_requests))
        l_table.add_row("Throughput (RPS)", f"{lr.requests_per_second:.2f}")
        l_table.add_row("Latency Avg / p50", f"{lr.avg_ms:.2f} ms / {lr.p50_ms:.2f} ms")
        l_table.add_row("Latency p95 / p99", f"{lr.p95_ms:.2f} ms / {lr.p99_ms:.2f} ms")
        l_table.add_row("Error Rate (4xx+5xx)", f"{lr.error_rate * 100:.2f}%")
        l_table.add_row("5xx Rate", f"{lr.rate_5xx * 100:.2f}%")
        l_table.add_row("Thresholds Breached", "YES" if lr.thresholds_breached else "no")
        console.print(l_table)

    console.print(
        f"[bold]Run Summary:[/bold] "
        f"run_id={result.run_id} | "
        f"elapsed={result.duration_seconds:.2f}s | "
        f"agent_reqs={result.total_agent_requests} | "
        f"agent_5xx={result.total_agent_5xx} | "
        f"agent_net_err={result.total_agent_network_errors}"
    )

    for note in result.notes:
        console.print(f"[yellow]Note:[/yellow] {note}")

    console.print(f"[green]Saved agent traces:[/green] {result.traces_path}")
    if result.summary_path is not None:
        console.print(f"[green]Saved load summary:[/green] {result.summary_path}")
    console.print(f"[green]Saved run metadata:[/green] {result.meta_path}")


@app.command()
def verify(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    run_id: str | None = typer.Option(None, help="Specific run timestamp; defaults to latest run."),
    include_unapproved: bool = typer.Option(
        False, help="Also evaluate draft invariants with approved: false."
    ),
    skip_reproducers: bool = typer.Option(
        False, help="Skip exporting minimal curl/pytest reproducers."
    ),
    bg_p95_ms: float = typer.Option(500.0, min=1.0, help="Background load p95 latency SLA in ms."),
    trace_p95_ms: float = typer.Option(1500.0, min=1.0, help="Per-endpoint agent p95 latency SLA in ms."),
    strict: bool = typer.Option(
        False, help="Exit with code 1 if any CRITICAL or HIGH findings are detected (for CI)."
    ),
) -> None:
    """Stage 4: Evaluate universal + domain invariants and export minimal reproducers."""
    settings = get_settings()
    console.print(
        Panel.fit(
            f"[bold]Stage 4 — Verifier & Auto-Reproducer[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Run ID: {run_id or 'latest'}\n"
            f"Reproducers: {'disabled' if skip_reproducers else 'curl + pytest'}",
            title="Crucible",
        )
    )

    check_cfg = UniversalCheckConfig(
        bg_p95_threshold_ms=bg_p95_ms,
        trace_p95_threshold_ms=trace_p95_ms,
    )

    try:
        result = run_verify_pipeline(
            repo,
            run_id=run_id,
            include_unapproved=include_unapproved,
            skip_reproducers=skip_reproducers,
            check_config=check_cfg,
            settings=settings,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    report = result.report
    sorted_findings = report.sorted_findings()

    sev_styles: dict[CheckSeverity, str] = {
        CheckSeverity.CRITICAL: "bold red",
        CheckSeverity.HIGH: "red",
        CheckSeverity.MEDIUM: "yellow",
        CheckSeverity.LOW: "cyan",
        CheckSeverity.INFO: "white",
    }

    if sorted_findings:
        f_table = Table(title=f"Verification Findings ({len(sorted_findings)})")
        f_table.add_column("ID", style="cyan", no_wrap=True)
        f_table.add_column("Severity", no_wrap=True)
        f_table.add_column("Category", style="magenta", no_wrap=True)
        f_table.add_column("Endpoint", style="white", overflow="fold")
        f_table.add_column("Agent", style="green", no_wrap=True)
        f_table.add_column("Title", style="white", overflow="fold")

        for finding in sorted_findings:
            style = sev_styles.get(finding.severity, "white")
            f_table.add_row(
                finding.id,
                f"[{style}]{finding.severity.value.upper()}[/{style}]",
                finding.category.value,
                finding.endpoint_id or "-",
                finding.agent_id or "-",
                finding.title,
            )
        console.print(f_table)
    else:
        console.print("[green]Zero verification findings detected.[/green]")

    counts = report.counts_by_severity
    verdict_badge = "[bold green]PASSED[/bold green]" if report.passed else "[bold red]FAILED[/bold red]"
    console.print(
        f"[bold]Verdict:[/bold] {verdict_badge} | "
        f"run_id={report.run_id} | "
        f"events={report.total_trace_events} | "
        f"critical={counts['critical']} | "
        f"high={counts['high']} | "
        f"medium={counts['medium']} | "
        f"invariants={report.invariants_passed}/{report.invariants_evaluated} passed | "
        f"reproducers={len(result.reproducer_paths)}"
    )

    for note in result.notes:
        console.print(f"[yellow]Note:[/yellow] {note}")

    console.print(f"[green]Saved Markdown report:[/green] {result.report_md_path}")
    console.print(f"[green]Saved verification JSON:[/green] {result.verification_json_path}")
    if result.reproducer_paths:
        console.print(f"[green]Exported {len(result.reproducer_paths)} reproducer file(s) to:[/green] {result.reproducers_dir}")

    if strict and not report.passed:
        raise typer.Exit(code=1)


@app.command()
def simulate(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    target: str | None = typer.Option(None, help="Running target base URL (defaults to api_graph.json)."),
    roles: str | None = typer.Option(
        None, help="Population counts per role, e.g. 'user=50' or 'organizer=2,user=20'."
    ),
    concurrency: int = typer.Option(10, min=1, help="Max simultaneously active synthetic actors."),
    rps: float = typer.Option(20.0, min=0.01, help="Global outgoing request-rate cap (requests/sec)."),
    duration: str | None = typer.Option(None, help="Optional max simulation duration (e.g., 30s, 5m)."),
    rounds: int = typer.Option(1, min=1, help="Workflow rounds per actor."),
    seed: int = typer.Option(42, help="Deterministic RNG seed for reproducible behavior."),
    llm_ratio: float = typer.Option(
        0.0, min=0.0, max=1.0, help="Fraction of eligible high-level behavioral decisions using local LLM (default 0.0)."
    ),
    llm_budget: int = typer.Option(
        20, min=0, help="Max total Tier 3 local LLM calls allowed in this simulation run."
    ),
    workflow: str | None = typer.Option(None, help="Optional specific workflow ID from workflows.yaml."),
    max_accounts: int = typer.Option(500, min=1, help="Explicit synthetic account budget guardrail."),
    allow_non_localhost: bool = typer.Option(
        False, help="Explicit opt-in required to simulate against non-localhost targets."
    ),
    run_id: str | None = typer.Option(None, help="Optional run ID (reusing an existing ID resumes accounts idempotently)."),
    cleanup: bool = typer.Option(True, "--cleanup/--no-cleanup", help="Invoke supported API DELETE endpoints on retirement."),
    verify_run: bool = typer.Option(True, "--verify/--no-verify", help="Run Stage 4 crucible verify automatically on traces."),
    verify_profiles: bool = typer.Option(False, help="Call each role's profile endpoint (/auth/me) to confirm session isolation."),
    strict: bool = typer.Option(False, help="Exit with code 1 if verification reports CRITICAL/HIGH findings."),
) -> None:
    """Milestone 6: Spawn isolated multi-role populations and verify real API workflows."""
    settings = get_settings()
    try:
        role_counts = parse_role_counts(roles) if roles is not None else None
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    guardrail = SimTargetGuardrail(
        allow_non_localhost=allow_non_localhost,
        max_total_accounts=max_accounts,
    )

    console.print(
        Panel.fit(
            f"[bold]Milestone 6 — Multi-Role World Simulation[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Target: {target or 'from api_graph.json'}\n"
            f"Roles: {roles or 'default (10 primary actors)'}\n"
            f"Controls: concurrency={concurrency} | rps={rps}/s | rounds={rounds} | duration={duration or 'unbounded'}\n"
            f"Seed: {seed} | LLM Ratio: {llm_ratio:.2f} | Stage 4 Verify: {'on' if verify_run else 'off'}",
            title="Crucible",
        )
    )

    try:
        result = asyncio.run(
            run_simulation_pipeline(
                repo,
                role_counts=role_counts,
                target_override=target,
                concurrency=concurrency,
                rps=rps,
                duration=duration,
                rounds=rounds,
                seed=seed,
                llm_ratio=llm_ratio,
                llm_budget=llm_budget,
                workflow_id=workflow,
                guardrail=guardrail,
                run_id=run_id,
                cleanup_via_api=cleanup,
                verify=verify_run,
                verify_profiles=verify_profiles,
                settings=settings,
            )
        )
    except (FileNotFoundError, SimGuardrailError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    m = result.metrics
    m_table = Table(title=f"Simulation Metrics ({result.run_id})")
    m_table.add_column("Metric", style="cyan")
    m_table.add_column("Value", style="white", justify="right")
    m_table.add_row("Population (Auth / Retired / Failed)", f"{m.population_total} ({m.actors_authenticated} / {m.actors_retired} / {m.actors_failed})")
    m_table.add_row("Peak Active Actors / Limit", f"{m.peak_active_actors} / {m.concurrency_limit}")
    m_table.add_row("Requests / Achieved RPS (Cap)", f"{m.total_requests} / {m.achieved_rps:.2f} req/s (cap {m.rps_limit:.1f})")
    m_table.add_row("Latency p50 / p95", f"{m.p50_ms:.2f} ms / {m.p95_ms:.2f} ms")
    m_table.add_row("Workflows (Completed / Failed / Abandoned)", f"{m.workflows_completed} / {m.workflows_failed} / {m.workflows_abandoned}")
    m_table.add_row("Action Failure Rate", f"{m.action_failure_rate * 100:.2f}% ({m.action_failed}/{m.action_total})")
    m_table.add_row("WorldBus (Pub / Proc / Drop)", f"{m.world_bus.published_count} / {m.world_bus.processed_count} / {m.world_bus.dropped_count}")
    m_table.add_row("Intelligence (T1 / T2 / T3 / Fallback)", f"{m.intelligence.tier1_parametric_decisions} / {m.intelligence.tier2_cached_decisions} / {m.intelligence.tier3_llm_decisions} / {m.intelligence.llm_fallbacks}")
    if m.process_rss_mb is not None:
        m_table.add_row("Process RSS", f"{m.process_rss_mb:.1f} MB")
    console.print(m_table)

    if result.verify_result is not None:
        rep = result.verify_result.report
        counts = rep.counts_by_severity
        verdict_badge = "[bold green]PASSED[/bold green]" if rep.passed else "[bold red]FAILED[/bold red]"
        console.print(
            f"[bold]Stage 4 Verification:[/bold] {verdict_badge} | "
            f"critical={counts['critical']} | high={counts['high']} | medium={counts['medium']} | "
            f"reproducers={len(result.verify_result.reproducer_paths)}"
        )
        console.print(f"[green]Saved Markdown report:[/green] {result.verify_result.report_md_path}")

    for note in result.notes:
        console.print(f"[yellow]Note:[/yellow] {note}")

    console.print(f"[green]Saved redacted traces:[/green] {result.traces_path}")
    console.print(f"[green]Saved sim manifest:[/green] {result.manifest_path}")

    if strict and result.verify_result is not None and not result.verify_result.report.passed:
        raise typer.Exit(code=1)




@app.command("report")
def report(
    target: str = typer.Argument(..., help="Simulation run directory path, OR 'validate' followed by a run directory or PDF path."),
    validate_path: Path | None = typer.Argument(None, help="Run directory or PDF file to validate when using `crucible report validate <path>`."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Output PDF file path (only used when --mode is grouped or full)."),
    mode: str = typer.Option("grouped", "--mode", "-m", help="PDF layout mode: 'grouped' (default), 'full', or 'both' (generates both from the same canonical model)."),
    min_agents: int = typer.Option(1, "--min-agents", help="Only print entities with at least N unique agents in the grouped table."),
    max_entities: int = typer.Option(180, "--max-entities", help="Max entities rendered in the PDF grouped table."),
    spotlights: int = typer.Option(15, "--spotlights", help="Number of top entities given narrative spotlight cards."),
    sample_reviews: int = typer.Option(30, "--sample-reviews", help="Number of stratified reviews rendered in Section 7."),
    max_agents: int | None = typer.Option(None, "--max-agents", help="Optional cap on agents printed in --mode full."),
) -> None:
    """Generate reconciled, tamper-evident PDF reports or run `crucible report validate <run_dir|pdf>`."""
    from crucible.reporting.model import build_canonical_report_model, validate_report_model
    from crucible.reporting.pdf_renderer import generate_audit_pdf, validate_audit_pdf

    if target.strip().lower() == "validate":
        if validate_path is None or not validate_path.exists():
            console.print("[bold red]Error:[/bold red] Provide an existing run directory or PDF file: `crucible report validate <path>`")
            raise typer.Exit(code=1)

        if validate_path.is_file() and validate_path.suffix.lower() == ".pdf":
            res = validate_audit_pdf(validate_path)
            status_tag = "[bold green]PASSED[/bold green]" if res["passed"] else "[bold red]FAILED[/bold red]"
            console.print(f"PDF Audit Validation ({validate_path.name}): {status_tag} ({res['checks_passed']}/{res['checks_total']} checks)")
            for c in res["checks"]:
                mark = "[green]PASS[/green]" if c["passed"] else "[red]FAIL[/red]"
                console.print(f"  [{mark}] {c['check']:30} -> {c['detail']}")
            if not res["passed"]:
                raise typer.Exit(code=1)
            return

        # Validate a run directory's canonical model + any generated PDFs inside it
        model = build_canonical_report_model(validate_path)
        mres = validate_report_model(model)
        status_tag = "[bold green]PASSED[/bold green]" if mres["passed"] else "[bold red]FAILED[/bold red]"
        console.print(f"Canonical Report Validation ({model['run_id']}): {status_tag} ({mres['checks_passed']}/{mres['checks_total']} checks)")
        for c in mres["checks"]:
            mark = "[green]PASS[/green]" if c["passed"] else "[red]FAIL[/red]"
            console.print(f"  [{mark}] {c['check']:30} -> {c['detail']}")
        all_ok = mres["passed"]

        for pdf_file in sorted(validate_path.glob("*.pdf")):
            pres = validate_audit_pdf(pdf_file)
            ptag = "[bold green]PASSED[/bold green]" if pres["passed"] else "[bold red]FAILED[/bold red]"
            console.print(f"\nPDF Check ({pdf_file.name}, {pres['pages']} pages): {ptag} ({pres['checks_passed']}/{pres['checks_total']})")
            for c in pres["checks"]:
                if not c["passed"] or c["check"] in {"ledger_sha256_integrity", "pdf_bookmarks_present", "no_trailing_blank_page", "no_unresolved_placeholders"}:
                    mark = "[green]PASS[/green]" if c["passed"] else "[red]FAIL[/red]"
                    console.print(f"  [{mark}] {c['check']:30} -> {c['detail']}")
            all_ok = all_ok and pres["passed"]
        if not all_ok:
            raise typer.Exit(code=1)
        return

    run_dir = Path(target)
    if not run_dir.is_dir():
        console.print(f"[bold red]Error:[/bold red] Run directory not found: {run_dir}")
        raise typer.Exit(code=1)

    canonical_model = build_canonical_report_model(run_dir)
    modes = ["grouped", "full"] if mode.strip().lower() == "both" else [mode.strip().lower()]
    for m in modes:
        info = generate_audit_pdf(
            run_dir,
            output_pdf=output if len(modes) == 1 else None,
            mode=m,
            min_agents_in_table=min_agents,
            max_entities_in_pdf=max_entities,
            spotlight_entities=spotlights,
            sample_reviews_in_pdf=sample_reviews,
            max_agents_in_pdf=max_agents,
            canonical_model=canonical_model,
        )
        console.print(
            f"[bold green]Generated {info['mode'].title()} Audit PDF:[/bold green] {info['pdf_path']}\n"
            f"  Pages: {info['pages']} | Bookmarks: {info['bookmarks']} | Size: {info['size_mb']} MB | "
            f"SHA-256: {info['ledger_sha256'][:16]}... | Gate: {'PASSED' if info['validation_passed'] else 'FAILED'}"
        )





@app.command("query")
def query_pdf(
    pdf_path: Path = typer.Argument(..., exists=True, file_okay=True, dir_okay=False, help="Path to a Crucible Audit PDF."),
    entity: str | None = typer.Option(None, "--entity", "-e", help="Search by entity title/name or ID (e.g. 'Star Wars', 'Seat B14', '589')."),
    agent: str | None = typer.Option(None, "--agent", "-a", help="Inspect a specific agent by actor_id, username, or display name (e.g. 'user_0234')."),
    kind: str | None = typer.Option(None, "--kind", "-k", help="Filter by action kind (rate, review, watchlist_add, booking, order, event_log)."),
    endpoint: str | None = typer.Option(None, "--endpoint", help="Filter actions whose endpoint_id contains this substring (e.g. '/ratings')."),
    top: int = typer.Option(15, "--top", help="Number of top entities to display when no --entity or --agent filter is given."),
) -> None:
    """Query exact entity counts, rating distributions, or per-agent activity directly from a Crucible PDF."""
    from crucible.sim.audit_pdf import query_audit_pdf

    res = query_audit_pdf(
        pdf_path,
        entity=entity,
        agent_id=agent,
        action_kind=kind,
        endpoint_contains=endpoint,
        top_n=top,
    )
    mode = res["mode"]
    if mode == "entity":
        console.print(
            f"[bold]Entity Query:[/bold] {res['query']} | "
            f"[bold cyan]Unique Agents:[/bold cyan] {res['unique_agents']} | "
            f"Total Actions: {res['total_actions']} | "
            f"Avg Rating: {res['avg_rating']} | "
            f"Ratings By Score: {res.get('rating_distribution', {})} | "
            f"Breakdown: {res['by_action_kind']}"
        )
        for act in res["actions"][:25]:
            det = act.get("details") or {}
            console.print(
                f"  - {act['actor_id']} ({act['display_name']}): {act['action_kind']} "
                f"[{act['entity_id']}] {act['entity_label']} | {det}"
            )
    elif mode == "agent":
        console.print(f"[bold]Agent Query:[/bold] {res['query']} | Matched: {res['count']}")
        for ag in res["agents"]:
            console.print(
                f"  [bold cyan]{ag['actor_id']}[/bold cyan] ({ag['display_name']} | {ag['persona_id']} | db_id={ag['server_user_id']})"
            )
            for act in ag.get("actions", []):
                console.print(
                    f"    - {act['action_kind']} -> [{act['entity_id']}] {act['entity_label']} | {act.get('details')}"
                )
    else:
        console.print(
            f"[bold]Run {res['run_id']}[/bold] | Actors: {res['total_actors']} | "
            f"Actions: {res['total_actions']} | Distinct Entities: {res['distinct_entities']}"
        )
        if res.get("global_rating_distribution"):
            console.print(f"  Global Ratings: {res['global_rating_distribution']}")
        for idx, ent in enumerate(res["top_entities"], 1):
            rdist = ent.get("rating_distribution") or {}
            console.print(
                f"  {idx:2d}. [{ent['entity_id']}] {ent['entity_label']} - "
                f"{ent['unique_agents']} agents | reviews={ent['review_count']} | "
                f"avg={ent['avg_rating']} | scores={rdist} | {ent['by_action_kind']}"
            )



app.add_typer(benchmark_app, name="benchmark")



@app.command("repro-validate")
def repro_validate(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    target: str = typer.Option("http://127.0.0.1:8000", help="Running target base URL."),
    run_id: str | None = typer.Option(None, help="Run ID to validate; defaults to latest run."),
    reset_url: str | None = typer.Option(None, help="Optional POST URL called before each reproducer to reset state."),
    ground_truth: Path | None = typer.Option(None, help="Optional ground_truth.json to score Precision/Recall/F1."),
    timeout: float = typer.Option(30.0, min=5.0, help="Per-reproducer timeout in seconds."),
) -> None:
    """Execute exported pytest reproducers in isolation and record confirmed defects."""
    from crucible.verifier.pipeline import resolve_run_dir
    from crucible.verifier.reproducer_runner import evaluate_ground_truth, execute_reproducers
    from crucible.verifier.schemas import VerificationReport

    settings = get_settings()
    run_dir = resolve_run_dir(settings.workspace_path(repo.resolve()) / "runs", run_id=run_id)
    out_path = run_dir / "reproduction_result.json"
    summary = execute_reproducers(
        run_dir / "reproducers",
        target,
        timeout_seconds=timeout,
        reset_url=reset_url,
        output_path=out_path,
    )
    console.print(
        f"[bold]Reproducer Validation ({run_dir.name})[/bold]: "
        f"executed={summary.reproducers_executed}/{summary.reproducers_found} | "
        f"[red]confirmed={summary.confirmed}[/red] | "
        f"[green]not_reproduced={summary.not_reproduced}[/green] | "
        f"inconclusive={summary.inconclusive}"
    )
    if ground_truth and ground_truth.is_file() and (run_dir / "verification.json").is_file():
        report = VerificationReport.model_validate_json((run_dir / "verification.json").read_text(encoding="utf-8"))
        score = evaluate_ground_truth(report, summary, ground_truth)
        console.print(
            f"[bold]Ground-Truth Score[/bold]: "
            f"Precision={score['precision']:.2f} | Recall={score['recall']:.2f} | "
            f"F1={score['f1']:.2f} | Confirmed={score['confirmed_defects']}/{score['total_seeded_defects']}"
        )


if __name__ == "__main__":
    app()


@app.command("ui")
def ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host (defaults to localhost-only)."),
    port: int = typer.Option(8787, "--port", help="Port for the Crucible Control Plane."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open browser automatically."),
) -> None:
    """Launch the local Crucible Web Control Plane."""
    import threading
    import webbrowser
    import uvicorn

    url = f"http://{host}:{port}"
    typer.echo(f"Starting Crucible Control Plane at {url}")
    if open_browser:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    uvicorn.run("crucible.web.app:create_app", factory=True, host=host, port=port, log_level="info")
