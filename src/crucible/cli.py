from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from crucible import __version__
from crucible.config import get_settings
from crucible.discovery.pipeline import run_discovery_pipeline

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
    engine: str = typer.Option("k6", help="Load generator target: k6 or locust."),
) -> None:
    """Stage 2: Compile api_graph.json into load scripts and chaos missions."""
    settings = get_settings()
    graph_path = settings.workspace_path(repo) / "api_graph.json"
    if not graph_path.exists():
        console.print(f"[red]Missing {graph_path}. Run `crucible discover` first.[/red]")
        raise typer.Exit(code=1)
    console.print(f"[yellow]Workload compiler ({engine}) will be wired in Milestone 3.[/yellow]")


@app.command()
def run(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    target: str = typer.Option("http://localhost:8000", help="Running target base URL."),
    agents: int = typer.Option(10, min=1, help="Number of concurrent live chaos agents."),
    duration: str = typer.Option("60s", help="Background load duration (e.g., 30s, 2m)."),
) -> None:
    """Stage 3: Run background deterministic load + live stateful chaos swarm."""
    settings = get_settings()
    workspace = settings.ensure_workspace(repo)
    console.print(
        f"[bold]Stage 3 — Hybrid Run[/bold] against {target} "
        f"({agents} agents, duration={duration}, workspace={workspace})"
    )
    console.print("[yellow]Hybrid execution engine will be wired in Milestone 4.[/yellow]")


@app.command()
def verify(
    repo: Path = typer.Option(..., exists=True, file_okay=False, help="Path to target repository."),
    run_id: str | None = typer.Option(None, help="Specific run timestamp; defaults to latest run."),
) -> None:
    """Stage 4: Evaluate universal + domain invariants and export minimal reproducers."""
    settings = get_settings()
    runs_dir = settings.workspace_path(repo) / "runs"
    console.print(f"[bold]Stage 4 — Verify[/bold] (runs_dir={runs_dir}, run_id={run_id or 'latest'})")
    console.print("[yellow]Invariant verifier & auto-reproducer will be wired in Milestone 5.[/yellow]")


if __name__ == "__main__":
    app()