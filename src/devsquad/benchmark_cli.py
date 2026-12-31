"""Rich views and scriptable JSON for evaluations and ordinary runs."""

import json
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.table import Table

from devsquad.accounting import Totals
from devsquad.budgets import Balance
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
from devsquad.config.settings import ProviderName, Role
from devsquad.errors import SquadError
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.chain import CHAIN
from devsquad.evaluation.context import ContextReport, Timing, context_report
from devsquad.evaluation.large_workspace import LARGE_WORKSPACE
from devsquad.evaluation.metrics import EvidenceCounts, measure
from devsquad.evaluation.multi_module import MULTI_MODULE
from devsquad.evaluation.regression import REGRESSION
from devsquad.evaluation.runner import evaluate, task_metadata
from devsquad.evaluation.scoring import Evaluation, Outcome, compare
from devsquad.evaluation.storage import EvaluationStore, source_revision
from devsquad.evaluation.trials import MAX_REPETITIONS, Selection, configuration
from devsquad.models.telemetry import AgentCall
from devsquad.models.usage import QuotaNotice
from devsquad.orchestration.storage import Store
from devsquad.tools.workspace import Workspace

benchmark = typer.Typer(
    no_args_is_help=True, help="Evaluate development tasks in disposable workspaces."
)
SUITES = {
    "original": BENCHMARKS,
    "multi": MULTI_MODULE,
    "large": LARGE_WORKSPACE,
    "chain": CHAIN,
    "regression": REGRESSION,
}
Suite = Literal["original", "multi", "large", "chain", "regression"]


def percent(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else "n/a"


def seconds(value: float | None) -> str:
    return f"{value:.4f}s" if value is not None else "n/a"


def available(value: object) -> str:
    return "n/a" if value is None else str(value)


def show_usage(rows: dict[str, Totals], budget: Balance | None) -> None:
    table = Table("Scope", "Calls", "Invalid", "Tokens", "Est. USD", "Measured")
    for name, usage in rows.items():
        table.add_row(
            name,
            str(usage.calls),
            str(usage.invalid),
            available(usage.tokens),
            available(usage.estimated_cost_usd),
            f"{usage.token_measurements}/{usage.calls}  {usage.cost_measurements}/{usage.calls}",
        )
    console.print(table)
    console.print(
        "Measured shows calls reporting tokens and estimated USD. n/a means incomplete."
    )
    if any(u.synthetic for u in rows.values()):
        console.print("Includes synthetic measurements")
    if budget:
        for resource in ("calls", "tokens", "cost_usd", "seconds"):
            maximum = getattr(budget.limits, "max_" + resource)
            if maximum is not None:
                left = getattr(budget, "remaining_" + resource)
                console.print(f"{resource} remaining {available(left)} of {maximum}")


def show_context(context: ContextReport, calls: list[AgentCall]) -> None:
    sizes = Table(
        "Agent", "Chars", "Bytes", "Role", "Shared", "Schema", "Context", "Repo"
    )
    tokens = Table("Agent", "Input", "Output", "Cached", "Hit %", "In/out")
    times = Table("Agent", "Build", "JSON", "Admit", "Prep", "CLI", "Parse", "Check")
    rows = {
        role.name.title() if role.name != "QA" else "QA": group
        for role, group in context.by_agent.items()
    }
    rows["All"] = context.total
    if context.retries.attempts:
        rows["Retries"] = context.retries
    for label, row in rows.items():
        p = row.prompt
        sizes.add_row(
            label,
            *(
                [
                    str(p.characters),
                    str(p.utf8_bytes),
                    str(p.role_bytes),
                    str(p.shared_bytes),
                    str(p.schema_bytes),
                    str(p.context_bytes),
                    available(p.field_bytes.get("repository")),
                ]
                if p
                else ["n/a"] * 7
            ),
        )
        tokens.add_row(
            label,
            available(row.input_tokens),
            available(row.output_tokens),
            available(row.cached_input_tokens),
            percent(row.cached_fraction),
            f"{row.input_output_ratio:.2f}"
            if row.input_output_ratio is not None
            else "n/a",
        )
        times.add_row(
            label,
            _milliseconds(row.construction, row.invocations),
            _milliseconds(row.serialization, row.invocations),
            *[
                _milliseconds(t, row.attempts)
                for t in (
                    row.admission,
                    row.preparation,
                    row.subprocess,
                    row.parsing,
                    row.validation,
                )
            ],
        )
    total = context.total
    console.print(
        f"Application prompts | measured {total.measured}/{total.attempts} attempts"
    )
    console.print(sizes)
    for call in calls:
        if call.request and (selection := call.request.selection):
            console.print(
                f"{call.role} | selection v{selection.policy.version} | "
                f"Input {call.request.prompt.context_bytes}/{selection.policy.max_bytes} bytes "
                f"(full {selection.full_context_bytes}) | Required {selection.required_files}"
            )
            for name, counts in (
                ("Included", selection.included),
                ("Omitted", selection.omitted),
            ):
                details = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
                console.print(f"  {name} {sum(counts.values())}", details)
    if p := total.prompt:
        console.print(
            "Context bytes | "
            + " | ".join(f"{k} {v}" for k, v in sorted(p.field_bytes.items())),
            f"| framing {p.framing_bytes}\nFile appearances {p.repository_files} | "
            f"Source references {p.source_references} | Repeated value bytes {p.repeated_value_bytes}",
        )
    console.print("Provider tokens | Local token estimates unavailable")
    console.print(tokens)
    requested = sorted(
        {
            f"{t.requested.model or 'default'} (effort {t.requested.reasoning_effort or 'default'})"
            for c in calls
            for t in c.traces
            if t and t.requested
        }
    )
    reported = sorted({m for c in calls for u in c.usage if u for m in u.models})
    console.print(
        "Requested",
        ", ".join(requested) or "n/a",
        "| Reported models",
        ", ".join(reported) or "n/a",
        "| Reported effort n/a",
    )
    console.print("Observed milliseconds | * partial | Concurrent times overlap")
    console.print(times)


def _milliseconds(timing: Timing, expected: int) -> str:
    if timing.observed_seconds is None:
        return "n/a"
    suffix = "*" if timing.measured < expected else ""
    return f"{timing.observed_seconds * 1000:.2f}{suffix}"


def show_efficiency(report: Evaluation) -> None:
    data = report.summary.efficiency
    if not data:
        console.print("Evaluation usage unavailable")
        return
    console.print(
        f"Elapsed {seconds(report.duration_seconds)} | Valid responses {percent(data.provider_success_rate)} | "
        f"Budget exhaustion {percent(data.budget_exhaustion_rate)}\n"
        f"Per verified success | Tokens {available(data.tokens_per_success)} | "
        f"Estimated USD {available(data.estimated_usd_per_success)}"
    )
    rows = {
        "Evaluation": data.total,
        "Retries": data.retries,
        "Unsuccessful tasks": data.unsuccessful_tasks,
    }
    for result in report.results:
        if result.metrics and result.metrics.usage:
            rows[result.label] = result.metrics.usage.total
    show_usage(rows, report.budget)
    console.print(
        f"Bytes/task {available(data.bytes_per_task)} | Bytes/success {available(data.bytes_per_success)} | "
        f"Time/success {seconds(data.seconds_per_success)}"
    )


def label(report: Evaluation) -> str:
    mode = (
        f"SIMULATION ({report.scenario})"
        if report.simulated
        else f"LIVE ({report.provider})"
    )
    if report.trials:
        mode += f" | {report.trials.repetitions} rounds"
    if report.context_policy:
        policy = report.context_policy
        return f"{mode} | context v{policy.version}, {policy.max_bytes} bytes"
    return mode


@benchmark.command("list")
def list_benchmarks(json_output: JsonOutput = False, suite: Suite = "original") -> None:
    """List tasks in a suite without exposing hidden cases."""
    tasks = list(SUITES[suite].values())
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


def evidence_summary(e: EvidenceCounts) -> str:
    parts = [
        f"Cases {e.existing} existing, {e.earlier} earlier QA, {e.proposed} new",
        f"QA names linked {e.linked_checks}/{e.claims}",
    ]
    if e.introduced or e.preexisting or e.uncompared:
        parts.append(
            f"Failures and errors {e.introduced} new, {e.preexisting} prior, {e.uncompared} without comparison"
        )
    if e.recovered:
        parts.append(f"{e.recovered} previously failing now pass")
    if e.missing or e.undiscovered:
        parts.append(
            f"Check discovery for {e.missing} missing cases and {e.undiscovered} empty proposals"
        )
    if e.weak:
        parts.append(
            f"Inspect {e.weak} weak passes for missing assertions or project calls"
        )
    return " | ".join(parts)


def show_trials(report: Evaluation) -> None:
    plan = report.trials
    if not plan:
        return
    console.print(
        f"{plan.repetitions} rounds | "
        + ", ".join(f"{r}={p}" for r, p in plan.providers.items())
    )
    if plan.codex:
        console.print(
            "Codex requested",
            plan.codex.model or "default",
            "| Effort",
            plan.codex.reasoning_effort or "default",
        )
    for name, stats in (report.summary.by_task or {}).items():
        times = stats.workflow_seconds
        console.print(
            f"{name} | Attempted {stats.attempted}/{plan.repetitions} | Independently checked {stats.verified} | "
            f"Success {percent(stats.success.mean)} | First attempt {percent(stats.first_attempt_success_rate)}\n"
            f"Cases {stats.cases_passed}/{stats.cases_checked} | Criteria {stats.criteria_met}/{stats.criteria_checked} | "
            f"Last QA passed {stats.final_qa_passes} | Weak passes {available(stats.weak_passes)} across {stats.evidence_reports} evidence reports\n"
            f"Workflow mean {seconds(times.mean)} (n={times.measured}) | Sample variance (s²) {available(times.sample_variance)} | "
            f"Mean revisions {available(stats.revisions.mean)} | Mean retries {available(stats.retries.mean)}",
        )
        console.print(
            ", ".join(f"{outcome} {count}" for outcome, count in stats.outcomes.items())
        )


def display(report: Evaluation, json_output: bool) -> None:
    if json_output:
        typer.echo(report.model_dump_json())
        return
    console.print(report.id, label(report), style="bold")
    show_trials(report)
    table = Table(
        "Task",
        "Outcome",
        "Checks",
        "Criteria",
        "Workflow",
        "QA",
        "Verify",
        padding=(0, 0),
    )
    notes = []
    for result in report.results:
        passed = sum(c.outcome == "passed" for c in result.checks)
        qa = (
            [i.qa_seconds for i in result.metrics.inspections] if result.metrics else []
        )
        table.add_row(
            f"{result.label} v{result.version}",
            result.outcome,
            f"{passed}/{result.expected_cases}"
            if result.criteria_met is not None
            else "n/a",
            f"{result.criteria_met}/{result.criteria}"
            if result.criteria_met is not None
            else "n/a",
            seconds(result.metrics.duration_seconds if result.metrics else None),
            seconds(
                sum(t for t in qa if t is not None) if qa and None not in qa else None
            ),
            seconds(result.verification_seconds),
        )
        if result.reason:
            notes.append(f"{result.label} | {result.reason}")
        if result.metrics:
            for item in result.metrics.inspections:
                if item.evidence:
                    notes.append(
                        f"{result.label} {item.ticket} r{item.cycle} | {evidence_summary(item.evidence)}"
                    )
        for index, probe in enumerate(result.probes, 1):
            notes.append(
                f"{result.label} variant {index} | {probe.outcome} {probe.reason or ''} | {seconds(probe.seconds)}"
            )
        for check in result.checks:
            if check.outcome != "passed":
                notes.append(
                    f"{result.label} | {check.criterion} #{check.case} | {check.outcome}"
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
                    result.label,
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
    show_efficiency(report)
    if summary.efficiency:
        calls = [
            c for r in report.results if r.metrics for c in r.metrics.agent_calls or []
        ]
        show_context(
            summary.efficiency.context or context_report(calls, suite=True), calls
        )


@benchmark.command("run")
def run_benchmarks(
    task: Annotated[str | None, typer.Argument()] = None,
    suite: Suite | None = None,
    mock: bool = False,
    provider: Annotated[
        ProviderName | None,
        typer.Option(help="Override offline mock. Live providers may incur charges."),
    ] = None,
    mixed: Annotated[
        bool,
        typer.Option(
            "--mixed",
            help="Use both live providers as assigned in --config. May incur charges.",
        ),
    ] = False,
    repeat: Annotated[
        int | None,
        typer.Option(
            help=f"Run 1 to {MAX_REPETITIONS} rounds with a shared evaluation budget."
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview effective trial settings offline without probing providers.",
        ),
    ] = False,
    scenario: Literal["standard", "incorrect"] = "standard",
    config: Path | None = None,
    max_calls: MaxCalls = None,
    max_context_bytes: MaxContextBytes = None,
    max_tokens: MaxTokens = None,
    max_cost_usd: MaxCost = None,
    max_seconds: MaxSeconds = None,
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
) -> None:
    """Run one named task or a suite (default original). Limits apply to the evaluation."""
    with handle_errors(json_output):
        if repeat is not None and not 1 <= repeat <= MAX_REPETITIONS:
            raise SquadError(f"Choose between 1 and {MAX_REPETITIONS} repetitions")
        if sum((mock, provider is not None, mixed)) > 1:
            raise SquadError("Choose one of --mock, --provider or --mixed")
        if task is not None:
            if suite is not None:
                raise SquadError("Choose a task or --suite")
            catalog = {
                key: task
                for suite_tasks in SUITES.values()
                for key, task in suite_tasks.items()
            }
            if task not in catalog:
                raise SquadError(
                    "Unknown task. Use benchmark list with --suite original, multi, large, chain or regression"
                )
            tasks = [catalog[task]]
        else:
            tasks = list(SUITES[suite or "original"].values())
        selected: Selection = "mixed" if mixed else provider or ProviderName.MOCK

        def progress(name: str) -> None:
            if not json_output:
                console.print(f"Running {name} with {selected} ...")

        settings = load_settings(config, max_context_bytes, require_roles=mixed)
        settings.evaluation_budget = with_limits(
            settings.evaluation_budget, max_calls, max_tokens, max_cost_usd, max_seconds
        )
        if dry_run:
            plan = configuration(
                settings, selected, scenario, repeat if repeat is not None else 1
            )
            preview = {
                "dry_run": True,
                "provider": selected,
                "simulated": selected == ProviderName.MOCK,
                "missing_trial_limits": plan.missing_limits(settings.evaluation_budget)
                if mixed or repeat is not None
                else [],
                "active_codex_prices": sum(
                    price.provider == ProviderName.CODEX
                    and price.active
                    and (not plan.codex.model or price.model == plan.codex.model)
                    for price in settings.pricing
                )
                if plan.codex
                else None,
                "source_revision": source_revision(),
                "scenario": scenario,
                "trials": plan.model_dump(mode="json"),
                "context_policy": settings.context_policy.model_dump()
                if settings.context_policy
                else None,
                "evaluation_budget": settings.evaluation_budget.model_dump(mode="json"),
                "tasks": [
                    task_metadata(t).model_dump(
                        mode="json",
                        include={
                            "benchmark",
                            "version",
                            "definition_digest",
                            "workflow",
                            "case_timeout_seconds",
                        },
                    )
                    for t in tasks
                ],
            }
            typer.echo(json.dumps(preview, indent=None if json_output else 2))
            return
        store = EvaluationStore(workspace)
        report = evaluate(tasks, selected, scenario, progress, settings, repeat=repeat)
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
                        "benchmarks": [r.model_dump(mode="json") for r in rows],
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
                "first attempt",
                percent(item.summary.first_attempt_success_rate),
            )
            show_trials(item)
            show_efficiency(item)
        if a.simulated != b.simulated:
            console.print(
                "Simulation and live results are not comparable.", style="yellow"
            )
        sizes = Table("Benchmark", "Bytes A", "Bytes B", "B minus A", "Change")
        table = Table("Benchmark", "Same definition", "A", "Time A", "B", "Time B")
        for row in rows:
            task = (
                f"{row.benchmark} #{row.repetition}"
                if row.repetition
                else row.benchmark
            )
            sizes.add_row(
                task,
                available(row.first_bytes),
                available(row.second_bytes),
                available(row.byte_change),
                percent(row.relative_byte_change),
            )
            table.add_row(
                task,
                "yes" if row.same_definition else "no",
                row.first or "-",
                seconds(row.first_seconds),
                row.second or "-",
                seconds(row.second_seconds),
            )
        console.print(table)
        console.print(sizes)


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
        show_quota(data.quota)
        if data.failure:
            console.print(data.context_error or data.failure, style="red")
        table = Table("Metric", "Value")
        table.add_row("Workflow duration", seconds(data.duration_seconds))
        if data.plan_status:
            table.add_row("Plan", data.plan_status)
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
        if data.usage:
            usage = data.usage
            groups = {
                "Workflow": usage.total,
                "Retries": usage.retries,
                "Unsuccessful calls": usage.unsuccessful,
                "Shared / unassigned": usage.shared,
            }
            groups.update({str(role): value for role, value in usage.by_agent.items()})
            groups.update(
                {str(name): value for name, value in usage.by_provider.items()}
            )
            groups.update(
                {f"Ticket {key}": value for key, value in usage.by_ticket.items()}
            )
            show_usage(groups, data.budget)
        if data.agent_calls:
            if data.context:
                show_context(data.context, data.agent_calls)
            calls = Table("Agent", "Duration", "Attempts")
            for call in data.agent_calls:
                calls.add_row(
                    call.role, seconds(call.duration_seconds), ", ".join(call.attempts)
                )
            console.print(calls)
        if data.baseline_seconds is not None:
            console.print(
                "Initial tests",
                seconds(data.baseline_seconds),
                "No matching files"
                if data.baseline_cases is None
                else f"{data.baseline_cases} cases, {data.baseline_failures} failures, {data.baseline_errors} errors, {data.baseline_skipped} skipped",
            )
        for i in data.inspections:
            console.print(
                i.ticket,
                f"revision {i.cycle}",
                i.qa,
                i.review,
                i.decision or "",
                "QA execution",
                seconds(i.qa_seconds),
            )
            if i.passed is not None:
                console.print(
                    f"{i.passed} passed, {i.failed} failed, {i.errors} errors, {i.skipped} skipped"
                )
            if i.evidence:
                console.print(evidence_summary(i.evidence))


def show_quota(notices: list[QuotaNotice]) -> None:
    for notice in notices:
        console.print(notice.describe(), style="yellow")
    if any(n.role in (Role.QA, Role.REVIEW) for n in notices):
        console.print("QA and Review must repeat together. Both consume new calls.")
