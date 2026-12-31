from langgraph.graph import END

from .state import Attempt, Decision, Run, Status, Step


def route(state: Run) -> str:
    return state.step.value if state.status == Status.RUNNING else END


def _failure_key(attempt: Attempt) -> tuple[object, ...]:
    # Publishing tests changes the full manifest even when source is identical.
    # Ignore provider explanations of implementation choices and list order.
    report = attempt.report
    return (
        attempt.source_revision,
        sorted((f.path, f.content) for f in attempt.implementation.files),
        report.outcome,
        sorted(report.failures),
        sorted(report.errors),
        sorted(report.skipped),
        sorted(report.bugs),
        attempt.review.verdict,
        sorted(f.model_dump_json() for f in attempt.review.findings),
    )


def assess(state: Run, attempt: Attempt) -> None:
    if attempt.report.revision != attempt.revision or (
        attempt.ticket,
        attempt.cycle,
    ) != (state.current.id, state.cycle):
        raise ValueError("Mismatched revision")
    attempt.decision = decision(state, attempt)


def decision(state: Run, attempt: Attempt) -> Decision:
    """Derive the same decision during inspection and read-only recovery."""
    if attempt.report.execution_error:
        return "reinspect"
    if attempt.passed:
        return "accepted"
    if (
        state.execution_version == 2
        and attempt.source_revision
        and any(
            prior.ticket == attempt.ticket
            and prior.cycle < attempt.cycle
            and prior.decision == "revise"
            and _failure_key(prior) == _failure_key(attempt)
            for prior in state.attempts
        )
    ):
        return "repeated"
    if attempt.cycle >= state.workflow.max_revision_cycles:
        return "limit"
    return "revise"


def actions(attempt: Attempt) -> list[str]:
    report = attempt.report
    result = []
    if report.execution_error:
        return ["Restore the test runner and repeat inspection of this revision."]
    if report.errors:
        result.append("Trace the reported errors and check imports and interfaces.")
    if report.failures or report.bugs:
        result.append("Compare actual and expected behavior for the reported cases.")
    if report.outcome == "SKIPPED" or report.skipped:
        result.append("Check discovery and skipped cases before claiming coverage.")
    if attempt.review.verdict == "CHANGES_REQUESTED":
        result.append("Address blocking findings at the cited locations.")
    return result


def evaluate(state: Run) -> None:
    attempt = state.attempts[-1]
    if attempt.decision == "accepted":
        state.current.status = "DONE"
        state.index += 1
        if state.index == len(state.tickets):
            state.status = Status.COMPLETED
        else:
            state.cycle = 0
            if state.execution_version == 2:
                state.implementation = None
            state.step = Step.BUILD
    elif attempt.decision in ("repeated", "limit"):
        state.status = Status.HUMAN
        reason = (
            "Repeated source and feedback"
            if attempt.decision == "repeated"
            else "Revision limit reached"
        )
        state.error = f"{reason}. Inspect attempts and reconcile the workspace before starting a new run."
    elif attempt.decision == "revise":
        state.cycle += 1
        state.step = Step.BUILD
    else:
        raise ValueError("Cannot publish an unavailable assessment")
