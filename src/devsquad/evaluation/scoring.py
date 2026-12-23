"""One task, one vote. Agent verdicts cannot substitute for independent evidence."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import Field

from devsquad.accounting import Totals, totals
from devsquad.budgets import Balance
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
    BUDGET = "budget_exhausted"
    UNAVAILABLE = "measurement_unavailable"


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


class Efficiency(Model):
    total: Totals
    retries: Totals
    unsuccessful_tasks: Totals
    provider_success_rate: float | None
    budget_exhaustion_rate: float | None
    tokens_per_success: float | None
    estimated_usd_per_success: Decimal | None


class Summary(Model):
    selected: int
    attempted: int
    outcomes: dict[Outcome, int]
    task_completion_rate: float | None
    first_attempt_success_rate: float | None
    human_intervention_rate: float | None
    acceptance_criteria_coverage: float | None
    efficiency: Efficiency | None = None


def summarize(results: list[Result], *, legacy: bool = False) -> Summary:
    counts = {o: sum(r.outcome == o for r in results) for o in Outcome}
    if legacy:
        del counts[Outcome.BUDGET], counts[Outcome.UNAVAILABLE]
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
    summary = Summary(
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
    if legacy or any(
        r.started_at
        and r.outcome not in (Outcome.BUDGET, Outcome.UNAVAILABLE)
        and (not r.metrics or r.metrics.agent_calls is None)
        for r in results
    ):
        return summary
    calls = [c for r in results if r.metrics for c in r.metrics.agent_calls or []]
    failed = [
        c
        for r in results
        if r.outcome != Outcome.SUCCESS and r.metrics
        for c in r.metrics.agent_calls or []
    ]
    total = totals(calls)
    wins = counts[Outcome.SUCCESS]
    summary.efficiency = Efficiency(
        total=total,
        retries=totals(calls, retries=True),
        unsuccessful_tasks=totals(failed),
        provider_success_rate=rate(total.successful, total.calls),
        budget_exhaustion_rate=rate(counts[Outcome.BUDGET], attempted),
        tokens_per_success=rate(total.tokens, wins)
        if total.tokens is not None
        else None,
        estimated_usd_per_success=total.estimated_cost_usd / wins
        if wins and total.estimated_cost_usd is not None
        else None,
    )
    return summary


class Evaluation(Model):
    schema_version: Literal[1, 2] = 1
    budget: Balance | None = None
    duration_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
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
    first_tokens: int | None
    second_tokens: int | None
    first_estimated_usd: Decimal | None
    second_estimated_usd: Decimal | None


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
                first_tokens=a.metrics.tokens if a and a.metrics else None,
                second_tokens=b.metrics.tokens if b and b.metrics else None,
                first_estimated_usd=a.metrics.estimated_cost_usd
                if a and a.metrics
                else None,
                second_estimated_usd=b.metrics.estimated_cost_usd
                if b and b.metrics
                else None,
            )
        )
    return rows
