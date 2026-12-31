"""Foreground permission to retry a paused workflow. Never saved in a run."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep

from devsquad.config.settings import Role
from devsquad.errors import WindowExpired, WorkspaceError
from devsquad.models.telemetry import CallResult

from .state import Run, Status, Step


def provider_roles(step: Step) -> set[Role]:
    return {
        Step.PRODUCT: {Role.PRODUCT},
        Step.ARCHITECT: {Role.ARCHITECT},
        Step.BUILD: {Role.DEVELOPER},
        Step.INSPECT: {Role.QA, Role.REVIEW},
    }.get(step, set())


def validate_pause(state: Run) -> None:
    if state.status != Status.QUOTA:
        if state.quota or state.quota_start is not None:
            raise WorkspaceError("Unexpected quota notice")
        return
    expected = provider_roles(state.step)
    notices = {n.role: n for n in state.quota}
    if (
        not notices
        or len(notices) != len(state.quota)
        or not notices.keys() <= expected
        or any(n.provider != state.providers[n.role] for n in state.quota)
        or state.approved_proposal is not None
        or state.failure is not None
        or (state.telemetry is None) != (state.quota_start is None)
    ):
        raise WorkspaceError("Invalid quota checkpoint")
    if state.telemetry is None or state.quota_start is None:
        return  # Historical runs without measurements require manual resume.
    calls = state.telemetry.calls
    shared = state.step in (Step.PRODUCT, Step.ARCHITECT)
    if any(c.attempts[-1] == CallResult.PENDING for c in calls):
        raise WorkspaceError("Unfinished quota checkpoint")
    # Both inspectors may have started, or one may have stopped before admission.
    for call in calls[state.quota_start :]:
        if (
            call.role not in expected
            or call.ticket != (None if shared else state.current.id)
            or call.cycle != (None if shared else state.cycle)
            or not call.traces
            or not (trace := call.traces[-1])
            or call.attempts[-1] not in (CallResult.QUOTA, CallResult.OK)
            or trace.quota != notices.get(call.role)
            or not call.usage
            or not call.usage[-1]
            or call.usage[-1].provider != state.providers[call.role]
        ):
            raise WorkspaceError("Mismatched quota history")
        expected.remove(call.role)
        notices.pop(call.role, None)
    if notices:
        raise WorkspaceError("Missing quota history")


def now() -> datetime:
    return datetime.now(UTC)


class QuotaWindow:
    def __init__(self, seconds: int | None, retries: int | None):
        if (
            type(seconds) is not int
            or not 1 <= seconds <= 86400
            or type(retries) is not int
            or not 1 <= retries <= 10
        ):
            raise WorkspaceError(
                "Supply both --wait-seconds (1–86400) and --max-resumes (1–10)"
            )
        self.deadline = monotonic() + seconds
        self.until = now() + timedelta(seconds=seconds)
        self.remaining = retries

    def check(self) -> None:
        if monotonic() >= self.deadline or now() >= self.until:
            raise WindowExpired

    def wait(self, state: Run, progress: Callable[[str], None]) -> bool:
        if state.status != Status.QUOTA or not state.telemetry or not self.remaining:
            return False
        resets = [q.reset_at for q in state.quota if q.reset_at is not None]
        if not resets or len(resets) != len(state.quota):
            return False
        reset = max(resets)
        current = now()
        delay = (reset - current).total_seconds()
        if (
            min(resets) <= current
            or reset >= self.until
            or delay >= self.deadline - monotonic()
        ):
            return False
        progress(
            f"Waiting until {reset.isoformat()} | {self.remaining} resumes available | Ctrl+C to stop"
        )
        sleep(delay)
        if now() < reset:
            return False
        self.check()
        self.remaining -= 1
        return True
