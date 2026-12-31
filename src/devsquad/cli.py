import json
from pathlib import Path
from typing import Annotated

import typer

from devsquad.accounting import totals
from devsquad.benchmark_cli import (
    available,
    benchmark,
    evidence_summary,
    metrics,
    show_quota,
)
from devsquad.cli_common import (
    JsonOutput,
    MaxCalls,
    MaxContextBytes,
    MaxCost,
    MaxSeconds,
    MaxTokens,
    Project,
    console,
    handle_errors,
    load_settings,
    with_limits,
)
from devsquad.config.settings import ProviderName
from devsquad.errors import WorkspaceError
from devsquad.evaluation.metrics import counts, measure
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.routing import actions
from devsquad.orchestration.state import Run, Status, Step
from devsquad.orchestration.storage import Store
from devsquad.project_cli import analyze, impact, project
from devsquad.providers.diagnostics import check_providers
from devsquad.tools.workspace import Workspace

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Local development team for Python projects.",
)
app.add_typer(benchmark, name="benchmark")
app.command()(metrics)
app.command()(analyze)
app.command()(project)
app.command()(impact)


def consumption(state: Run) -> str:
    if not state.telemetry:
        return "Usage unavailable"
    usage = totals(state.telemetry.calls)
    line = (
        f"Calls {usage.calls} | Tokens {available(usage.tokens)} | "
        f"Est. USD {available(usage.estimated_cost_usd)}"
    )
    if usage.tokens is None and usage.observed_tokens is not None:
        line += f" | Observed tokens {usage.observed_tokens} ({usage.token_measurements}/{usage.calls} calls)"
    if usage.estimated_cost_usd is None and usage.observed_cost_usd is not None:
        line += f" | Observed USD {usage.observed_cost_usd} ({usage.cost_measurements}/{usage.calls} calls)"
    return line


def summary(state: Run) -> None:
    console.print(
        f"{state.id}  {state.status}  revisions {len({(a.ticket, a.cycle) for a in state.attempts if a.cycle})}",
        style="bold",
    )
    if state.simulated:
        console.print(
            "SIMULATION | includes mock agents. No real feature certification.",
            style="yellow",
        )
    for ticket in state.tickets:
        console.print(f"{ticket.id}  {ticket.status}  {ticket.title}")
    if state.architecture:
        console.print(f"Design and plan in .devsquad/runs/{state.id}/architecture.md")
    for attempt in state.attempts:
        report = attempt.report
        console.print(
            f"{attempt.ticket} revision {attempt.cycle} | QA {report.outcome} | "
            f"{report.passed} passed, {len(report.failures)} failed, {len(report.errors)} errors, "
            f"{len(report.skipped)} skipped | Code review {attempt.review.verdict}"
        )
        if report.evidence:
            console.print(evidence_summary(counts(report.evidence, len(report.checks))))
            for case in report.evidence.cases:
                if case.weak:
                    console.print(
                        "Review test",
                        case.identity,
                        "in test_report.json or state.json",
                    )
        for issue in report.failures + report.errors + report.skipped + report.bugs:
            console.print(issue)
        for finding in attempt.review.findings:
            console.print(
                f"{finding.severity} {finding.file}:{finding.line or '?'} {finding.explanation} -> {finding.suggestion}"
            )
        if attempt.decision:
            console.print(f"Assessment {attempt.decision}", *actions(attempt))
    console.print(consumption(state))
    if state.quota:
        show_quota(state.quota)
        console.print(
            "Check provider availability and remaining limits before manual resume."
        )
    if state.error:
        console.print(state.error, style="red")
    if state.status == Status.PENDING:
        batch = "source" if state.step == Step.WRITE else "test"
        console.print(f"Waiting for your approval to write {batch} files.")
        console.print(f"Preview in this workspace with devsquad diff {state.id}")
    console.print(f"Artifacts in .devsquad/runs/{state.id}")


def finish(state: Run, json_output: bool = False) -> None:
    if json_output:
        typer.echo(measure(state).model_dump_json())
    else:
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


@app.command()
def doctor(
    provider: ProviderName | None = None,
    config: Path | None = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inventory tools offline, or require the tools selected by --provider or --config."""
    with handle_errors(json_output):
        selected = config is not None or provider is not None
        settings = load_settings(config) if selected else None
        checks = check_providers(
            settings.providers(provider) if settings else None,
            settings.codex if settings else None,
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
    max_calls: MaxCalls = None,
    max_context_bytes: MaxContextBytes = None,
    max_tokens: MaxTokens = None,
    max_cost_usd: MaxCost = None,
    max_seconds: MaxSeconds = None,
    json_output: JsonOutput = False,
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
        if json_output:
            typer.echo(json.dumps({"error": "Choose --mock or --provider"}))
            raise typer.Exit(2)
        raise typer.BadParameter("Choose --mock or --provider")
    with handle_errors(json_output):
        settings = load_settings(config, max_context_bytes)
        settings.budget = with_limits(
            settings.budget, max_calls, max_tokens, max_cost_usd, max_seconds
        )
        override = ProviderName.MOCK if mock else provider
        providers = settings.providers(override)
        if not json_output and ProviderName.MOCK in providers.values():
            console.print(
                "SIMULATION | mock roles use the fixed double() demo", style="yellow"
            )
        runner = WorkflowRunner(
            workspace, progress=(lambda _: None) if json_output else console.print
        )
        finish(
            runner.start(request, settings, override, allow_edits, review_changes),
            json_output,
        )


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
def resume(
    run_id: str,
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
    wait_seconds: Annotated[
        int | None,
        typer.Option(
            help="Authorize foreground quota recovery for 1–86400 seconds. Requires --max-resumes."
        ),
    ] = None,
    max_resumes: Annotated[
        int | None,
        typer.Option(
            help="Allow 1–10 quota resumes during --wait-seconds. Each may spend multiple calls."
        ),
    ] = None,
) -> None:
    """Continue a trusted local checkpoint using its saved providers."""
    with handle_errors(json_output):
        runner = WorkflowRunner(
            workspace, progress=(lambda _: None) if json_output else console.print
        )
        finish(
            runner.resume(run_id, wait_seconds=wait_seconds, max_resumes=max_resumes),
            json_output,
        )


@app.command()
def plan(
    run_id: str, workspace: Project = Path("."), json_output: JsonOutput = False
) -> None:
    """Read the saved design and ticket plans offline. Project text is untrusted."""
    with handle_errors(json_output):
        state = Store(Workspace(workspace)).load(run_id)
        if state.architecture is None:
            raise WorkspaceError(
                state.error or "No validated plan yet. Check run status."
            )
        typer.echo(
            state.architecture.model_dump_json()
            if json_output
            else state.architecture.markdown()
        )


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
        for run_id in store.history():
            state = store.load(run_id)
            console.print(
                run_id,
                "simulation" if state.simulated else "live",
                state.status.value,
                f"Tickets {len(state.tickets)}",
            )
            console.print(consumption(state))
            show_quota(state.quota)
