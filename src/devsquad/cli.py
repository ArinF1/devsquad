import json
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from pydantic_settings import SettingsError
from rich.console import Console
from rich.table import Table

from devsquad.config.settings import ProviderName, Settings
from devsquad.errors import SquadError
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Run, Status, Step
from devsquad.orchestration.storage import Store
from devsquad.providers.diagnostics import check_providers
from devsquad.tools.workspace import Workspace

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Local development team for Python projects.",
)
console = Console(markup=False, highlight=False)
Project = Annotated[
    Path,
    typer.Option(
        "--workspace", "-w", file_okay=False, help="Existing target directory."
    ),
]


@contextmanager
def handle_errors() -> Iterator[None]:
    try:
        yield
    except SquadError as exc:
        console.print(str(exc), style="red")
        raise typer.Exit(1) from None
    except (ValueError, SettingsError, OSError) as exc:
        console.print(
            f"Invalid input, configuration or workspace ({type(exc).__name__})",
            style="red",
        )
        raise typer.Exit(1) from None


def summary(state: Run) -> None:
    console.print(
        f"{state.id}  {state.status}  revisions {sum(a.cycle > 0 for a in state.attempts)}",
        style="bold",
    )
    if state.simulated:
        console.print(
            "SIMULATION | includes mock agents. No real feature certification.",
            style="yellow",
        )
    for ticket in state.tickets:
        console.print(f"{ticket.id}  {ticket.status}  {ticket.title}")
    for attempt in state.attempts:
        report = attempt.report
        console.print(
            f"{attempt.ticket} revision {attempt.cycle} | QA {report.outcome} | "
            f"{report.passed} passed, {len(report.failures)} failed, {len(report.errors)} errors, "
            f"{len(report.skipped)} skipped | Code review {attempt.review.verdict}"
        )
        for issue in report.failures + report.errors + report.skipped + report.bugs:
            console.print(issue)
        for finding in attempt.review.findings:
            console.print(
                f"{finding.severity} {finding.file}:{finding.line or '?'} {finding.explanation} -> {finding.suggestion}"
            )
    if state.error:
        console.print(state.error, style="red")
    if state.status == Status.PENDING:
        batch = "source" if state.step == Step.WRITE else "test"
        console.print(f"Waiting for your approval to write {batch} files.")
        console.print(f"Preview in this workspace with devsquad diff {state.id}")
    console.print(f"Artifacts in .devsquad/runs/{state.id}")


def finish(state: Run) -> None:
    summary(state)
    if state.status == Status.PENDING:
        raise typer.Exit(3)
    if state.status != Status.COMPLETED:
        raise typer.Exit(2 if state.status == Status.HUMAN else 1)


@app.command()
def init(workspace: Project = Path(".")) -> None:
    """Initialize local, Git-ignored artifact storage."""
    with handle_errors():
        Store(Workspace(workspace)).init()
        console.print("Initialized .devsquad")


def load_settings(config: Path | None) -> Settings:
    return (
        Settings(**tomllib.loads(config.read_text(encoding="utf-8")))
        if config
        else Settings()
    )


@app.command()
def doctor(
    provider: ProviderName | None = None,
    config: Path | None = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inventory tools offline, or require the tools selected by --provider or --config."""
    with handle_errors():
        selected = config is not None or provider is not None
        checks = check_providers(
            load_settings(config).providers(provider) if selected else None
        )
        if json_output:
            typer.echo(
                json.dumps(
                    {"mode": "offline", "checks": [c.model_dump() for c in checks]}
                )
            )
        else:
            console.print("Offline checks | authentication and inference untested")
            for check in checks:
                console.print(
                    check.name,
                    check.detail,
                    check.version or "",
                    style="green" if check.available else "yellow",
                )
        if selected and any(not c.available for c in checks):
            raise typer.Exit(1)


@app.command()
def run(
    request: str,
    workspace: Project = Path("."),
    provider: ProviderName | None = None,
    mock: bool = False,
    config: Path | None = None,
    allow_edits: bool = False,
    review_changes: Annotated[
        bool,
        typer.Option(
            "--review-changes",
            help="Pause before each source or test write for human approval.",
        ),
    ] = False,
) -> None:
    """Run a feature. Default to the offline doubling demo."""
    if mock and provider:
        raise typer.BadParameter("Choose --mock or --provider")
    with handle_errors():
        settings = load_settings(config)
        override = ProviderName.MOCK if mock else provider
        providers = settings.providers(override)
        if ProviderName.MOCK in providers.values():
            console.print(
                "SIMULATION | mock roles use the fixed double() demo", style="yellow"
            )
        runner = WorkflowRunner(workspace, progress=console.print)
        finish(runner.start(request, settings, override, allow_edits, review_changes))


@app.command()
def diff(run_id: str, workspace: Project = Path(".")) -> None:
    """Preview a pending batch and print its proposal ID without applying it."""
    with handle_errors():
        code, patch = WorkflowRunner(workspace).diff(run_id)
        typer.echo(patch, nl=False)
        typer.echo(f"Proposal ID {code}")


@app.command()
def approve(run_id: str, proposal_id: str, workspace: Project = Path(".")) -> None:
    """Apply the reviewed batch and continue with the run's saved providers."""
    with handle_errors():
        runner = WorkflowRunner(workspace, progress=console.print)
        finish(runner.decide(run_id, proposal_id, approve=True))


@app.command()
def reject(run_id: str, proposal_id: str, workspace: Project = Path(".")) -> None:
    """Stop the run, preserving previously approved changes."""
    with handle_errors():
        summary(WorkflowRunner(workspace).decide(run_id, proposal_id, approve=False))


@app.command()
def resume(run_id: str, workspace: Project = Path(".")) -> None:
    """Continue a trusted local checkpoint using its saved providers."""
    with handle_errors():
        finish(WorkflowRunner(workspace, progress=console.print).resume(run_id))


@app.command()
def status(workspace: Project = Path("."), run_id: str | None = None) -> None:
    """Show one run, defaulting to the latest."""
    with handle_errors():
        store = Store(Workspace(workspace))
        ids = [run_id] if run_id else store.history()
        if ids:
            summary(store.load(ids[0]))
        else:
            console.print("No runs yet")


@app.command()
def history(workspace: Project = Path(".")) -> None:
    """List local runs, most recently updated first."""
    with handle_errors():
        store = Store(Workspace(workspace))
        table = Table("Run ID", "Mode", "Status", "Tickets")
        for run_id in store.history():
            state = store.load(run_id)
            table.add_row(
                run_id,
                "simulation" if state.simulated else "live",
                state.status.value,
                str(len(state.tickets)),
            )
        console.print(table)
