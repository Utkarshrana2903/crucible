from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

from crucible import __version__
from crucible.config import get_settings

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
) -> None:
    """Stage 1: Discover endpoints, data-flow edges, and candidate invariants."""
    settings = get_settings()
    workspace = settings.ensure_workspace(repo)
    console.print(
        Panel.fit(
            f"[bold]Stage 1 — Discovery[/bold]\n"
            f"Repo: {repo.resolve()}\n"
            f"Target: {target}\n"
            f"Workspace: {workspace}\n"
            f"LLM Synthesis: {'disabled' if no_llm else settings.llm_model}",
            title="Crucible",
        )
    )
    console.print("[yellow]Discovery pipeline will be wired in Milestone 2.[/yellow]")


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