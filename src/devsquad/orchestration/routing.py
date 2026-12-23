from langgraph.graph import END

from .state import Run, Status, Step


def route(state: Run) -> str:
    return state.step.value if state.status == Status.RUNNING else END


def evaluate(state: Run) -> None:
    attempt = state.attempts[-1]
    if attempt.report.revision != attempt.revision:
        raise ValueError("Mismatched revision")
    if attempt.report.outcome == "PASSED" and attempt.review.verdict == "APPROVED":
        state.current.status = "DONE"
        state.index += 1
        if state.index == len(state.tickets):
            state.status = Status.COMPLETED
        else:
            state.cycle = 0
            state.step = Step.BUILD
    elif state.cycle >= state.workflow.max_revision_cycles:
        state.status = Status.HUMAN
    else:
        state.cycle += 1
        state.step = Step.BUILD
