"""Derive measurements from trusted workflow records without parsing agent prose."""

from decimal import Decimal
from typing import Literal

from pydantic import Field

from devsquad.accounting import Totals, totals
from devsquad.budgets import Balance, balance
from devsquad.config.settings import ContextPolicy, ProviderName, Role
from devsquad.models.architecture import PlannedArchitecture
from devsquad.models.base import Model
from devsquad.models.telemetry import AgentCall, CallResult, Count, Seconds
from devsquad.models.testing import Evidence
from devsquad.models.usage import QuotaNotice
from devsquad.orchestration.state import Decision, Run, Status

from .context import ContextReport, context_report


def rate(count: int, total: int) -> float | None:
    return count / total if total else None


class EvidenceCounts(Model):
    existing: Count
    earlier: Count
    proposed: Count
    introduced: Count
    preexisting: Count
    uncompared: Count
    recovered: Count
    missing: Count
    undiscovered: Count
    weak: Count
    linked_checks: Count
    claims: Count


def counts(evidence: Evidence, claims: int) -> EvidenceCounts:
    cases = evidence.cases
    bad = {"failed", "error"}
    failing = [c for c in cases if c.outcome in bad]
    return EvidenceCounts(
        existing=sum(c.origin == "existing" for c in cases),
        earlier=sum(c.origin == "earlier" for c in cases),
        proposed=sum(c.origin == "proposed" for c in cases),
        introduced=sum(c.before == "passed" for c in failing),
        preexisting=sum(c.before in bad for c in failing),
        uncompared=sum(c.before in (None, "skipped") for c in failing),
        recovered=sum(c.before in bad and c.outcome == "passed" for c in cases),
        missing=len(evidence.missing),
        undiscovered=len(evidence.undiscovered),
        weak=sum(c.weak for c in cases),
        linked_checks=len(evidence.linked_checks),
        claims=claims,
    )


class Inspection(Model):
    evidence: EvidenceCounts | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    decision: Decision | None = Field(default=None, exclude_if=lambda v: v is None)
    qa_seconds: Seconds | None = None
    ticket: str
    cycle: int
    qa: str
    review: str
    passed: int | None
    failed: int | None
    errors: int | None
    skipped: int | None


class Breakdown(Model):
    total: Totals
    retries: Totals
    unsuccessful: Totals
    by_agent: dict[Role, Totals]
    by_provider: dict[ProviderName, Totals]
    by_ticket: dict[str, Totals]
    shared: Totals
    agent_seconds: dict[Role, float | None]


def breakdown(calls: list[AgentCall], providers: dict[Role, ProviderName]) -> Breakdown:
    agents = {role: [c for c in calls if c.role == role] for role in Role}
    tickets = sorted({c.ticket for c in calls if c.ticket is not None})
    return Breakdown(
        total=totals(calls),
        retries=totals(calls, retries=True),
        unsuccessful=totals(calls, failed=True),
        by_agent={role: totals(group) for role, group in agents.items() if group},
        by_provider={
            name: totals([c for c in calls if providers[c.role] == name])
            for name in sorted({providers[c.role] for c in calls})
        },
        by_ticket={
            ticket: totals([c for c in calls if c.ticket == ticket])
            for ticket in tickets
        },
        shared=totals([c for c in calls if c.ticket is None]),
        agent_seconds={
            role: None
            if any(c.duration_seconds is None for c in group)
            else sum(
                c.duration_seconds for c in group if c.duration_seconds is not None
            )
            for role, group in agents.items()
            if group
        },
    )


class Metrics(Model):
    quota: list[QuotaNotice] = Field(default_factory=list, exclude_if=lambda v: not v)
    baseline_seconds: Seconds | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    baseline_cases: Count | None = Field(default=None, exclude_if=lambda v: v is None)
    baseline_failures: Count | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    baseline_errors: Count | None = Field(default=None, exclude_if=lambda v: v is None)
    baseline_skipped: Count | None = Field(default=None, exclude_if=lambda v: v is None)
    plan_status: Literal["blocked", "provisional"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    context_policy: ContextPolicy | None = Field(
        default=None, exclude_if=lambda p: p is None
    )
    context_error: str | None = Field(default=None, exclude_if=lambda e: e is None)
    run_id: str
    status: Status
    providers: dict[Role, ProviderName]
    simulated: bool
    tickets: int
    tickets_completed: int
    ticket_completion_rate: float | None
    first_attempt_success_rate: float | None
    revisions: int
    qa_failure_rate: float | None
    review_rejection_rate: float | None
    inspections: list[Inspection]
    human_decisions: int
    intervention_required: bool
    duration_seconds: float | None = None
    agent_calls: list[AgentCall] | None = None
    provider_errors: int | None = None
    invalid_responses: int | None = None
    retries: int | None = None
    usage: Breakdown | None = None
    context: ContextReport | None = None
    budget: Balance | None = None
    failure: str | None = None
    tokens: int | None = None
    estimated_cost_usd: Decimal | None = None
    acceptance_criteria_coverage: float | None = None


def measure(run: Run) -> Metrics:
    inspections = []
    first: dict[str, bool] = {}
    for attempt in run.attempts:
        report = attempt.report
        available = report.execution_error is None
        inspections.append(
            Inspection(
                evidence=counts(report.evidence, len(report.checks))
                if available and report.evidence
                else None,
                decision=attempt.decision,
                qa_seconds=attempt.qa_seconds,
                ticket=attempt.ticket,
                cycle=attempt.cycle,
                qa=report.outcome if available else "UNAVAILABLE",
                review=attempt.review.verdict,
                passed=report.passed if available else None,
                failed=len(report.failures) if available else None,
                errors=len(report.errors) if available else None,
                skipped=len(report.skipped) if available else None,
            )
        )
        if available:
            first.setdefault(
                attempt.ticket,
                attempt.cycle == 0 and attempt.passed,
            )

    tickets = len(run.tickets)
    completed = sum(t.status == "DONE" for t in run.tickets)
    qa = [i.qa for i in inspections if i.qa != "UNAVAILABLE"]
    metrics = Metrics(
        quota=run.quota,
        context_policy=run.context_policy,
        context_error=run.error if run.failure == "context_limit" else None,
        run_id=run.id,
        status=run.status,
        failure=run.failure,
        providers=run.providers,
        simulated=run.simulated,
        tickets=tickets,
        tickets_completed=completed,
        ticket_completion_rate=rate(completed, tickets),
        first_attempt_success_rate=rate(sum(first.values()), len(first)),
        revisions=len({(i.ticket, i.cycle) for i in inspections if i.cycle > 0}),
        qa_failure_rate=rate(sum(q != "PASSED" for q in qa), len(qa)),
        review_rejection_rate=rate(
            sum(i.review == "CHANGES_REQUESTED" for i in inspections), len(inspections)
        ),
        inspections=inspections,
        human_decisions=sum(
            len(parts := event.split()) == 4 and parts[1] in ("approved", "rejected")
            for event in run.events
        ),
        intervention_required=run.status
        in (Status.PENDING, Status.HUMAN, Status.QUOTA),
    )
    if run.baseline:
        metrics.baseline_seconds = run.baseline.seconds
        if suite := run.baseline.suite:
            metrics.baseline_cases = len(suite.cases)
            metrics.baseline_failures = len(suite.failures)
            metrics.baseline_errors = len(suite.errors)
            metrics.baseline_skipped = len(suite.skipped)
    if isinstance(run.architecture, PlannedArchitecture):
        metrics.plan_status = "blocked" if run.architecture.blocked else "provisional"
    if run.telemetry is not None:
        calls = run.telemetry.calls
        outcomes = [result for call in calls for result in call.attempts]
        metrics.agent_calls = calls
        metrics.context = context_report(calls)
        if run.telemetry.duration_complete and CallResult.PENDING not in outcomes:
            metrics.duration_seconds = run.telemetry.duration_seconds
        usage = breakdown(calls, run.providers)
        metrics.usage = usage
        metrics.tokens = usage.total.tokens
        metrics.estimated_cost_usd = usage.total.estimated_cost_usd
        metrics.budget = balance(run.budget, usage.total, metrics.duration_seconds)
        metrics.provider_errors = sum(
            o in (CallResult.ERROR, CallResult.TIMEOUT, CallResult.QUOTA)
            for o in outcomes
        )
        metrics.invalid_responses = outcomes.count(CallResult.INVALID)
        metrics.retries = len(outcomes) - len(calls)
    return metrics
