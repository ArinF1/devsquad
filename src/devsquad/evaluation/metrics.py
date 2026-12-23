"""Derive measurements from trusted workflow records without parsing agent prose."""

from devsquad.config.settings import ProviderName, Role
from devsquad.models.base import Model
from devsquad.models.telemetry import AgentCall, CallResult
from devsquad.orchestration.state import Run, Status


def rate(count: int, total: int) -> float | None:
    return count / total if total else None


class Inspection(Model):
    ticket: str
    cycle: int
    qa: str
    review: str
    passed: int | None
    failed: int | None
    errors: int | None
    skipped: int | None


class Metrics(Model):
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
    # Current adapters expose only response text.
    tokens: int | None = None
    estimated_cost_usd: float | None = None
    acceptance_criteria_coverage: float | None = None


def measure(run: Run) -> Metrics:
    inspections = []
    first: dict[str, bool] = {}
    for attempt in run.attempts:
        report = attempt.report
        available = report.execution_error is None
        inspections.append(
            Inspection(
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
                attempt.cycle == 0
                and report.outcome == "PASSED"
                and attempt.review.verdict == "APPROVED",
            )

    tickets = len(run.tickets)
    completed = sum(t.status == "DONE" for t in run.tickets)
    qa = [i.qa for i in inspections if i.qa != "UNAVAILABLE"]
    metrics = Metrics(
        run_id=run.id,
        status=run.status,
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
        intervention_required=run.status in (Status.PENDING, Status.HUMAN),
    )
    if run.telemetry is not None:
        calls = run.telemetry.calls
        outcomes = [result for call in calls for result in call.attempts]
        metrics.agent_calls = calls
        metrics.duration_seconds = run.telemetry.duration_seconds
        metrics.provider_errors = sum(
            o in (CallResult.ERROR, CallResult.TIMEOUT) for o in outcomes
        )
        metrics.invalid_responses = outcomes.count(CallResult.INVALID)
        metrics.retries = len(outcomes) - len(calls)
    return metrics
