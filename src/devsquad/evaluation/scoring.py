"""One task, one vote. Agent verdicts cannot substitute for independent evidence."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import Field

from devsquad.config.settings import ProviderName, Workflow
from devsquad.models.base import Model
from devsquad.orchestration.state import Run, Status

from .benchmarks import Benchmark, Identifier
from .metrics import Metrics, rate
from .verification import Check


class Outcome(StrEnum):
    SUCCESS = "success"
    INCORRECT = "incorrect"
    INFRASTRUCTURE = "infrastructure_failure"
    PROVIDER = "provider_failure"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    HUMAN = "human_intervention"


class Result(Model):
    benchmark: Identifier
    version: int
    definition_digest: str
    workflow: Workflow
    case_timeout_seconds: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    outcome: Outcome = Outcome.SKIPPED
    reason: str | None = None
    metrics: Metrics | None = None
    source_digest: str | None = None
    criteria: int
    criteria_met: int | None = None
    expected_cases: int
    checks: list[Check] = Field(default_factory=list)


def workflow_outcome(run: Run) -> Outcome:
    if run.status in (Status.HUMAN, Status.REJECTED, Status.PENDING):
        return Outcome.HUMAN
    if run.status == Status.INTERRUPTED:
        return Outcome.SKIPPED
    if run.status == Status.FAILED and run.failure:
        return Outcome(run.failure)
    return Outcome.INFRASTRUCTURE


def score(result: Result, task: Benchmark | None = None) -> tuple[Outcome, int | None]:
    """Recheck saved evidence without requiring the original catalog to be installed."""
    if result.metrics is None or result.metrics.status != Status.COMPLETED:
        return Outcome.INFRASTRUCTURE, None
    if any(check.outcome == "timeout" for check in result.checks):
        return Outcome.TIMEOUT, None
    cases = [(c.criterion, c.case) for c in result.checks]
    groups = {c.criterion for c in result.checks}
    if (
        not cases
        or len(cases) != result.expected_cases
        or len(set(cases)) != len(cases)
        or len(groups) != result.criteria
        or any(c.outcome == "infrastructure_failure" for c in result.checks)
    ):
        return Outcome.INFRASTRUCTURE, None
    if task is not None:
        expected = [
            (c.description, n)
            for c in task.criteria
            for n in range(1, len(c.cases) + 1)
        ]
        if cases != expected:
            return Outcome.INFRASTRUCTURE, None
    failed = {c.criterion for c in result.checks if c.outcome != "passed"}
    return (Outcome.INCORRECT if failed else Outcome.SUCCESS), len(groups - failed)


class Summary(Model):
    selected: int
    attempted: int
    outcomes: dict[Outcome, int]
    task_completion_rate: float | None
    first_attempt_success_rate: float | None
    human_intervention_rate: float | None
    acceptance_criteria_coverage: float | None


def summarize(results: list[Result]) -> Summary:
    counts = {o: sum(r.outcome == o for r in results) for o in Outcome}
    attempted = len(results) - counts[Outcome.SKIPPED]
    verified = [r for r in results if r.outcome in (Outcome.SUCCESS, Outcome.INCORRECT)]
    first = sum(
        1
        for r in results
        if r.outcome == Outcome.SUCCESS
        and r.metrics
        and r.metrics.first_attempt_success_rate == 1
        and not r.metrics.revisions
    )
    return Summary(
        selected=len(results),
        attempted=attempted,
        outcomes=counts,
        task_completion_rate=rate(counts[Outcome.SUCCESS], attempted),
        first_attempt_success_rate=rate(first, attempted),
        human_intervention_rate=rate(counts[Outcome.HUMAN], attempted),
        acceptance_criteria_coverage=rate(
            sum(r.criteria_met for r in verified if r.criteria_met is not None),
            sum(r.criteria for r in verified),
        ),
    )


class Evaluation(Model):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-f0-9]{32}$")
    provider: ProviderName
    simulated: bool
    scenario: Literal["standard", "incorrect"]
    source_revision: str | None
    started_at: datetime
    finished_at: datetime
    results: list[Result]
    summary: Summary


class Difference(Model):
    benchmark: Identifier
    same_definition: bool
    first: Outcome | None
    second: Outcome | None
    first_seconds: float | None
    second_seconds: float | None


def compare(first: Evaluation, second: Evaluation) -> list[Difference]:
    left = {r.benchmark: r for r in first.results}
    right = {r.benchmark: r for r in second.results}
    rows = []
    for key in sorted(left.keys() | right.keys()):
        a, b = left.get(key), right.get(key)
        rows.append(
            Difference(
                benchmark=key,
                same_definition=bool(
                    a and b and a.definition_digest == b.definition_digest
                ),
                first=a.outcome if a else None,
                second=b.outcome if b else None,
                first_seconds=a.metrics.duration_seconds if a and a.metrics else None,
                second_seconds=b.metrics.duration_seconds if b and b.metrics else None,
            )
        )
    return rows
