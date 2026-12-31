"""Cross-check durable workflow state without advancing it or touching project files."""

import re
from collections import Counter

from devsquad.config.settings import Role
from devsquad.errors import WorkspaceError
from devsquad.models.architecture import PlannedArchitecture
from devsquad.models.telemetry import CallResult
from devsquad.tools.workspace import content_hash

from .approval import proposal_id
from .planning import check_order
from .quota import provider_roles, validate_pause
from .routing import decision
from .state import Run, Status, Step

# These fields have defaults for new runs, but even the first writer saved them.
_PROGRESS_FIELDS = {
    "status",
    "step",
    "tickets",
    "index",
    "cycle",
    "attempts",
    "manifest",
    "owned",
}


def validate_checkpoint(state: Run, run_id: str) -> None:
    planned = state.execution_version == 2
    design = state.architecture
    if (
        state.id != run_id
        or not _PROGRESS_FIELDS <= state.model_fields_set
        or (planned and "review_changes" not in state.model_fields_set)
        or set(state.providers) != set(Role)
        or state.cycle > state.workflow.max_revision_cycles
        or (
            state.context_policy
            and state.context_policy.version != state.execution_version
        )
        or (design is not None and isinstance(design, PlannedArchitecture) != planned)
        or (state.failure is not None and state.status != Status.FAILED)
        or (state.wasi_evidence_version and not planned)
        or (state.baseline and not state.wasi_evidence_version)
        or len(set(state.owned)) != len(state.owned)
        or not set(state.owned) <= state.manifest.keys()
    ):
        raise WorkspaceError("Invalid run metadata")
    if isinstance(design, PlannedArchitecture):
        check_order(state.tickets, design)
    _progress(state)
    _approval(state)
    _reservations(state)
    validate_pause(state)


def _progress(state: Run) -> None:
    step = state.step
    tickets = state.tickets
    blocked = (
        isinstance(state.architecture, PlannedArchitecture)
        and state.architecture.blocked
    )
    complete = state.status == Status.COMPLETED
    early = step in (Step.PRODUCT, Step.ARCHITECT, Step.BASELINE)
    if (
        bool(tickets) != (step != Step.PRODUCT)
        or len(tickets) > 25
        or (step == Step.BASELINE and not state.wasi_evidence_version)
        or (
            early
            and (
                state.index
                or state.cycle
                or state.attempts
                or state.implementation
                or state.baseline
                or state.owned
            )
        )
        or bool(state.architecture)
        != (step not in (Step.PRODUCT, Step.ARCHITECT) or blocked)
        or (blocked and (step != Step.ARCHITECT or state.status != Status.HUMAN))
        or (state.status == Status.HUMAN and not blocked and step != Step.EVALUATE)
        or (complete and (step != Step.EVALUATE or state.index != len(tickets)))
        or (not early and not complete and state.index >= len(tickets))
    ):
        raise WorkspaceError("Inconsistent workflow step")

    seen: set[str] = set()
    for i, ticket in enumerate(tickets):
        expected = "TODO"
        if i < state.index:
            expected = "DONE"
        elif i == state.index and (
            state.cycle or step in (Step.WRITE, Step.INSPECT, Step.EVALUATE)
        ):
            expected = "IN_PROGRESS"
        if (
            ticket.id in seen
            or not set(ticket.dependencies) <= seen
            or ticket.status != expected
        ):
            raise WorkspaceError("Inconsistent ticket progress")
        seen.add(ticket.id)
    if early:
        return

    # A revision keeps its prior proposal. Only the legacy graph carries one across tickets.
    if step == Step.BUILD:
        prior = (
            state.attempts[-1].implementation
            if state.attempts and (state.cycle or state.execution_version == 1)
            else None
        )
        if state.implementation != prior:
            raise WorkspaceError("Inconsistent build checkpoint")
    elif not state.implementation:
        raise WorkspaceError("Missing implementation")
    elif step != Step.WRITE and any(
        state.manifest.get(f.path) != content_hash(f.content)
        for f in state.implementation.files
    ):
        raise WorkspaceError("Implementation differs from saved manifest")
    _inspections(state)


def _inspections(state: Run) -> None:
    # Each committed assessment advances exactly one cursor. The last evaluation
    # still awaits publication unless the workflow has reached a terminal state.
    index = cycle = 0
    evaluating = state.step == Step.EVALUATE
    if evaluating and not state.attempts:
        raise WorkspaceError("Missing inspection")
    for position, attempt in enumerate(state.attempts):
        report = attempt.report
        result = decision(state, attempt)
        last = position == len(state.attempts) - 1
        if (
            index >= len(state.tickets)
            or (attempt.ticket, attempt.cycle) != (state.tickets[index].id, cycle)
            or report.revision != attempt.revision
            or not re.fullmatch("[0-9a-f]{64}", attempt.revision)
            or report.checks != attempt.plan.checks
            or report.bugs != attempt.plan.bugs
            or (report.evidence and not state.wasi_evidence_version)
            or (
                attempt.source_revision is not None
                and not re.fullmatch("[0-9a-f]{64}", attempt.source_revision)
            )
            or (
                state.execution_version == 2
                and (not attempt.source_revision or not attempt.decision)
            )
            or (attempt.decision and attempt.decision != result)
        ):
            raise WorkspaceError("Inconsistent inspection history")
        # Published tests can be replayed but never replaced by a later batch.
        published = not (last and evaluating) or state.status in (
            Status.COMPLETED,
            Status.HUMAN,
        )
        if (
            published
            and result != "reinspect"
            and any(
                state.manifest.get(f.path) != content_hash(f.content)
                for f in attempt.plan.files
            )
        ):
            raise WorkspaceError("Published tests differ from saved manifest")
        if last and evaluating:
            if attempt.implementation != state.implementation:
                raise WorkspaceError("Inconsistent inspection proposal")
            if state.status == Status.COMPLETED:
                if result != "accepted":
                    raise WorkspaceError("Missing final acceptance")
                index += 1
            elif state.status == Status.HUMAN and result not in ("limit", "repeated"):
                raise WorkspaceError("Invalid review stop")
        elif result == "accepted":
            index += 1
            cycle = 0
        elif result == "revise":
            cycle += 1
        elif result == "reinspect":
            following = (
                state.implementation
                if last
                else state.attempts[position + 1].implementation
            )
            if following != attempt.implementation or (
                last and state.step != Step.INSPECT
            ):
                raise WorkspaceError("Inconsistent reinspection")
        else:
            raise WorkspaceError("Unexpected work after review stop")
    if (index, cycle) != (state.index, state.cycle):
        raise WorkspaceError("Inconsistent ticket or revision history")


def _approval(state: Run) -> None:
    saved = state.approved_proposal
    if saved is None and state.status not in (Status.PENDING, Status.REJECTED):
        return
    if not state.review_changes or (
        saved is not None
        and state.status not in (Status.RUNNING, Status.INTERRUPTED, Status.FAILED)
    ):
        raise WorkspaceError("Inconsistent approval status")
    if state.step == Step.WRITE and state.implementation:
        changes = state.implementation.files
    elif state.step == Step.EVALUATE and not state.attempts[-1].report.execution_error:
        changes = state.attempts[-1].plan.files
    else:
        raise WorkspaceError("Invalid approval step")
    if saved is not None and saved != proposal_id(state, changes):
        raise WorkspaceError("Saved approval does not match proposal")
    if all(state.manifest.get(f.path) == content_hash(f.content) for f in changes):
        raise WorkspaceError("Empty approval batch")


def _reservations(state: Run) -> None:
    telemetry = state.telemetry
    if telemetry is None:
        return
    calls = telemetry.calls
    if not {"calls", "duration_seconds"} <= telemetry.model_fields_set or (
        telemetry.schema_version >= 2
        and (
            "budget" not in state.model_fields_set
            or not set(type(state.budget).model_fields) <= state.budget.model_fields_set
            or "duration_complete" not in telemetry.model_fields_set
        )
    ):
        raise WorkspaceError("Incomplete reservation history")

    # Old calls may lack ticket attribution and usage. Even then, each committed
    # output needs at least one successful invocation of the corresponding role.
    required = Counter(
        {
            Role.PRODUCT: int(bool(state.tickets)),
            Role.ARCHITECT: int(bool(state.architecture)),
            Role.QA: len(state.attempts),
            Role.REVIEW: len(state.attempts),
        }
    )
    builds = {(a.ticket, a.cycle) for a in state.attempts}
    if state.step in (Step.WRITE, Step.INSPECT):
        builds.add((state.current.id, state.cycle))
    required[Role.DEVELOPER] = len(builds)
    available = provider_roles(state.step)
    first_possible = len(calls) - len(available)
    tickets = {t.id for t in state.tickets[: state.index + 1]}
    for i, call in enumerate(calls):
        if (
            any(u and u.provider != state.providers[call.role] for u in call.usage)
            or (call.ticket is None) != (call.cycle is None)
            or (
                call.ticket is not None
                and (
                    call.ticket not in tickets
                    or call.role in (Role.PRODUCT, Role.ARCHITECT)
                )
            )
            or (
                call.cycle is not None
                and call.cycle > state.workflow.max_revision_cycles
            )
        ):
            raise WorkspaceError("Inconsistent provider history")
        if call.attempts[-1] == CallResult.OK:
            required[call.role] -= 1
        if call.attempts[-1] != CallResult.PENDING:
            continue
        shared = state.step in (Step.PRODUCT, Step.ARCHITECT)
        if (
            state.status not in (Status.RUNNING, Status.INTERRUPTED, Status.FAILED)
            or call.role not in available
            or i < first_possible
            or call.ticket != (None if shared else state.current.id)
            or call.cycle != (None if shared else state.cycle)
            or call.duration_seconds is not None
            or not call.usage
            or call.usage[-1] is not None
            or (call.traces and call.traces[-1] is not None)
        ):
            raise WorkspaceError("Inconsistent outstanding reservation")
        available.remove(call.role)
    if any(count > 0 for count in required.values()):
        raise WorkspaceError("Missing successful provider calls")
