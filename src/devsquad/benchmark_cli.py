"""Rich views and scriptable JSON for evaluations and ordinary runs."""

import json
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.table import Table

from devsquad.cli_common import JsonOutput, Project, console, handle_errors
from devsquad.config.settings import ProviderName
from devsquad.errors import SquadError
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.metrics import measure
from devsquad.evaluation.runner import evaluate
from devsquad.evaluation.scoring import Evaluation, Outcome, compare
from devsquad.evaluation.storage import EvaluationStore
from devsquad.orchestration.storage import Store
from devsquad.tools.workspace import Workspace

benchmark = typer.Typer(
    no_args_is_help=True, help="Evaluate development tasks in disposable workspaces."
)


def percent(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else "n/a"


def seconds(value: float | None) -> str:
    return f"{value:.4f}s" if value is not None else "n/a"


def label(report: Evaluation) -> str:
    return (
        f"SIMULATION ({report.scenario})"
        if report.simulated
        else f"LIVE ({report.provider})"
    )


@benchmark.command("list")
def list_benchmarks(json_output: JsonOutput = False) -> None:
    """List the installed tasks without exposing hidden cases."""
    tasks = list(BENCHMARKS.values())
    if json_output:
        typer.echo(
            json.dumps(
                [
                    t.model_dump(include={"id", "description", "difficulty", "version"})
                    for t in tasks
                ]
            )
        )
        return
    table = Table("Benchmark", "Version", "Difficulty", "Description")
    for task in tasks:
        table.add_row(task.id, str(task.version), task.difficulty, task.description)
    console.print(table)


def display(report: Evaluation, json_output: bool) -> None:
    if json_output:
        typer.echo(report.model_dump_json())
        return
    console.print(report.id, label(report), style="bold")
    table = Table("Task", "Outcome", "Checks passed", "Criteria", "Workflow")
    notes = []
    for result in report.results:
        passed = sum(c.outcome == "passed" for c in result.checks)
        table.add_row(
            f"{result.benchmark} v{result.version}",
            result.outcome,
            f"{passed}/{result.expected_cases}"
            if result.criteria_met is not None
            else "n/a",
            f"{result.criteria_met}/{result.criteria}"
            if result.criteria_met is not None
            else "n/a",
            seconds(result.metrics.duration_seconds if result.metrics else None),
        )
        if result.reason:
            notes.append(f"{result.benchmark} | {result.reason}")
        for check in result.checks:
            if check.outcome != "passed":
                notes.append(
                    f"{result.benchmark} | {check.criterion} #{check.case} | {check.outcome}"
                )
    console.print(table)
    if any(r.metrics for r in report.results):
        stats = Table(
            "Task", "Tickets", "Revisions", "Retries", "Provider errors", "Invalid"
        )
        for result in report.results:
            data = result.metrics
            if data:
                stats.add_row(
                    result.benchmark,
                    f"{data.tickets_completed}/{data.tickets}",
                    str(data.revisions),
                    *[
                        str(n) if n is not None else "n/a"
                        for n in (
                            data.retries,
                            data.provider_errors,
                            data.invalid_responses,
                        )
                    ],
                )
        console.print(stats)
    for note in notes:
        console.print(note)
    summary = report.summary
    console.print(
        f"Verified {summary.outcomes[Outcome.SUCCESS]}/{summary.attempted} ({percent(summary.task_completion_rate)}) | "
        f"First attempt {percent(summary.first_attempt_success_rate)} | "
        f"Coverage {percent(summary.acceptance_criteria_coverage)} | "
        f"Human intervention {percent(summary.human_intervention_rate)}"
    )


@benchmark.command("run")
def run_benchmarks(
    task: Annotated[str | None, typer.Argument()] = None,
    mock: bool = False,
    provider: Annotated[
        ProviderName | None,
        typer.Option(help="Override offline mock. Live providers may incur charges."),
    ] = None,
    scenario: Literal["standard", "incorrect"] = "standard",
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
) -> None:
    """Run one task or all tasks. Only the evaluation report goes to the workspace."""
    with handle_errors(json_output):
        if mock and provider:
            raise SquadError("Choose --mock or --provider")
        if task is not None and task not in BENCHMARKS:
            raise SquadError("Unknown task. Use benchmark list")
        tasks = [BENCHMARKS[task]] if task else list(BENCHMARKS.values())
        store = EvaluationStore(workspace)
        selected = provider or ProviderName.MOCK

        def progress(name: str) -> None:
            if not json_output:
                console.print(f"Running {name} with {selected} ...")

        report = evaluate(tasks, selected, scenario, progress)
        store.save(report)
        display(report, json_output)
        if any(result.outcome != Outcome.SUCCESS for result in report.results):
            raise typer.Exit(1)


@benchmark.command("history")
def history(workspace: Project = Path("."), json_output: JsonOutput = False) -> None:
    """List saved evaluations, newest first."""
    with handle_errors(json_output):
        reports = EvaluationStore(workspace).history()
        if json_output:
            typer.echo(
                json.dumps(
                    [r.model_dump(mode="json", exclude={"results"}) for r in reports]
                )
            )
            return
        table = Table()
        table.add_column("Evaluation ID", min_width=32)
        table.add_column("UTC")
        table.add_column("Mode")
        table.add_column("Verified")
        for r in reports:
            table.add_row(
                r.id,
                r.started_at.strftime("%Y-%m-%d\n%H:%M"),
                label(r).replace(" (", "\n("),
                percent(r.summary.task_completion_rate),
            )
        console.print(table)


@benchmark.command("report")
def report(
    evaluation_id: str, workspace: Project = Path("."), json_output: JsonOutput = False
) -> None:
    """Show verification results and any failing cases."""
    with handle_errors(json_output):
        display(EvaluationStore(workspace).load(evaluation_id), json_output)


@benchmark.command("compare")
def comparison(
    first_id: str,
    second_id: str,
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
) -> None:
    """Compare two saved evaluations by task and definition."""
    with handle_errors(json_output):
        store = EvaluationStore(workspace)
        a, b = store.load(first_id), store.load(second_id)
        rows = compare(a, b)
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "first": a.model_dump(mode="json", exclude={"results"}),
                        "second": b.model_dump(mode="json", exclude={"results"}),
                        "different_modes": a.simulated != b.simulated,
                        "benchmarks": [r.model_dump() for r in rows],
                    }
                )
            )
            return
        for position, item in (("A", a), ("B", b)):
            console.print(
                position,
                item.id,
                label(item),
                percent(item.summary.task_completion_rate),
            )
        if a.simulated != b.simulated:
            console.print(
                "Simulation and live results are not comparable.", style="yellow"
            )
        table = Table("Benchmark", "Same definition", "A", "Time A", "B", "Time B")
        for row in rows:
            table.add_row(
                row.benchmark,
                "yes" if row.same_definition else "no",
                row.first or "-",
                seconds(row.first_seconds),
                row.second or "-",
                seconds(row.second_seconds),
            )
        console.print(table)


def metrics(
    run_id: str, workspace: Project = Path("."), json_output: JsonOutput = False
) -> None:
    """Measure an ordinary saved workflow, including retries and inspections."""
    with handle_errors(json_output):
        data = measure(Store(Workspace(workspace)).load(run_id))
        if json_output:
            typer.echo(data.model_dump_json())
            return
        console.print(run_id, "SIMULATION" if data.simulated else "LIVE", data.status)
        table = Table("Metric", "Value")
        table.add_row("Workflow duration", seconds(data.duration_seconds))
        table.add_row(
            "Tickets completed",
            f"{data.tickets_completed}/{data.tickets} ({percent(data.ticket_completion_rate)})",
        )
        table.add_row(
            "First inspection success", percent(data.first_attempt_success_rate)
        )
        table.add_row("QA failure", percent(data.qa_failure_rate))
        table.add_row("Review rejection", percent(data.review_rejection_rate))
        for key in (
            "revisions",
            "human_decisions",
            "intervention_required",
            "retries",
            "provider_errors",
            "invalid_responses",
            "tokens",
            "estimated_cost_usd",
        ):
            value = getattr(data, key)
            table.add_row(
                key.replace("_", " ").capitalize(),
                "n/a" if value is None else str(value),
            )
        console.print(table)
        if data.agent_calls:
            calls = Table("Agent", "Duration", "Attempts")
            for call in data.agent_calls:
                calls.add_row(
                    call.role, seconds(call.duration_seconds), ", ".join(call.attempts)
                )
            console.print(calls)
        for i in data.inspections:
            console.print(i.ticket, f"revision {i.cycle}", i.qa, i.review)
            if i.passed is not None:
                console.print(
                    f"{i.passed} passed, {i.failed} failed, {i.errors} errors, {i.skipped} skipped"
                )
