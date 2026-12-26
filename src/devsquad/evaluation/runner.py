"""Run the real graph in fresh workspaces. Grading starts after the graph exits."""

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal

from devsquad.accounting import totals
from devsquad.budgets import BudgetStop, Meter, balance
from devsquad.config.settings import ProviderName, Role, Settings
from devsquad.errors import SquadError
from devsquad.orchestration.graph import WorkflowRunner, manifest
from devsquad.orchestration.state import Status
from devsquad.providers.benchmark_mock import BenchmarkMock
from devsquad.providers.parcel_mock import ParcelMock
from devsquad.tools.workspace import digest, safe_child

from .benchmarks import Benchmark
from .metrics import measure
from .mutation import probe
from .scoring import Evaluation, Outcome, Result, score, summarize, workflow_outcome
from .storage import source_revision
from .verification import verify


def _run_task(
    task: Benchmark,
    result: Result,
    root: Path,
    provider: ProviderName,
    incorrect: bool,
    settings: Settings,
    meter: Meter,
) -> None:
    if find_spec("wasi_python") is None:
        result.outcome = Outcome.INFRASTRUCTURE
        result.reason = "WASI unavailable. Install the qa extra."
        return
    # Revalidate mutable nested fixtures before staging anything.
    task = Benchmark.model_validate(task.model_dump())
    for path, content in task.starters.items():
        target = safe_child(root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode())

    overrides = {}
    if provider == ProviderName.MOCK:
        mock = (
            ParcelMock(incorrect)
            if task.id == "parcels"
            else BenchmarkMock(task.id, task.module, task.feature, incorrect)
        )
        overrides = {role: mock for role in Role}
    runner = WorkflowRunner(root, overrides, force_sandbox=True, evaluation=meter)
    state = runner.start(
        task.feature,
        settings.model_copy(update={"workflow": task.workflow}),
        provider,
        allow_edits=True,
    )
    result.metrics = measure(state)
    if state.status != Status.COMPLETED:
        result.outcome = workflow_outcome(state)
        result.reason = (
            state.error
            if result.outcome in (Outcome.BUDGET, Outcome.UNAVAILABLE, Outcome.CONTEXT)
            else f"{state.status} at {state.step}"
        )
        return

    files = runner.workspace.snapshot()
    if manifest(files) != state.manifest:
        raise SquadError("Benchmark workspace changed")
    targets = {p: files[p] for p in task.targets if p in files}
    result.source_digest = digest(targets)
    if provider == ProviderName.MOCK and (
        evidence := state.attempts[-1].report.evidence
    ):
        result.probes = probe(task, files, evidence, meter.check_time)
    started = perf_counter()
    try:
        result.checks = verify(task, targets, meter.check_time)
    finally:
        result.verification_seconds = perf_counter() - started
    meter.check_time()
    result.outcome, result.criteria_met = score(result, task)
    if result.criteria_met is not None:
        result.metrics.acceptance_criteria_coverage = (
            result.criteria_met / result.criteria
        )


def evaluate(
    tasks: list[Benchmark],
    provider: ProviderName = ProviderName.MOCK,
    scenario: Literal["standard", "incorrect"] = "standard",
    progress: Callable[[str], None] = lambda _: None,
    settings: Settings | None = None,
) -> Evaluation:
    if scenario == "incorrect" and provider != ProviderName.MOCK:
        raise SquadError("The incorrect scenario requires mock providers")
    settings = settings or Settings()
    meter = Meter("evaluation", settings.evaluation_budget)
    started = datetime.now(UTC)
    revision = source_revision()
    results = []
    interrupted = False
    for task in tasks:
        result = Result(
            benchmark=task.id,
            version=task.version,
            definition_digest=hashlib.sha256(
                task.model_dump_json().encode()
            ).hexdigest(),
            workflow=task.workflow,
            case_timeout_seconds=task.case_timeout_seconds,
            criteria=len(task.criteria),
            expected_cases=sum(len(c.cases) for c in task.criteria),
        )
        results.append(result)
        if interrupted:
            result.reason = "Earlier task interrupted"
            continue
        result.started_at = datetime.now(UTC)
        try:
            meter.check(before=True)
            progress(task.id)
            with TemporaryDirectory(prefix="devsquad-") as directory:
                _run_task(
                    task,
                    result,
                    Path(directory).resolve(),
                    provider,
                    scenario == "incorrect",
                    settings,
                    meter,
                )
        except BudgetStop as exc:
            result.reason = str(exc)
            result.outcome = Outcome(exc.kind)
        except KeyboardInterrupt:
            result.reason = "Interrupted"
            result.outcome = Outcome.SKIPPED
        except (OSError, SquadError, RuntimeError, ValueError):
            result.reason = "Could not prepare, execute or verify the task"
            result.outcome = Outcome.INFRASTRUCTURE
        result.finished_at = datetime.now(UTC)
        interrupted = result.outcome == Outcome.SKIPPED

    duration = meter.elapsed
    return Evaluation(
        schema_version=3,
        context_policy=settings.context_policy,
        budget=balance(meter.limits, totals(meter.calls), duration),
        duration_seconds=duration,
        provider=provider,
        simulated=provider == ProviderName.MOCK,
        scenario=scenario,
        started_at=started,
        finished_at=datetime.now(UTC),
        source_revision=revision,
        results=results,
        summary=summarize(results, duration_seconds=duration),
    )
