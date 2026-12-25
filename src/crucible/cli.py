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
from crucible.verifier.pipeline import run_verify_pipeline
from crucible.verifier.schemas import CheckSeverity
from crucible.verifier.universal_checks import UniversalCheckConfig

app = typer.Typer(
    name="crucible",
    help="Repo-agnostic Hybrid Traffic & Chaos Agent Swarm.",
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


if __name__ == "__main__":
    app()