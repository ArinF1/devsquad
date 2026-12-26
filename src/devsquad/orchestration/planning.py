"""Verify proposed work against the Architect's view and the real write boundary."""

from devsquad.agents.base import InvalidPlan
from devsquad.agents.team import Prerequisite, TicketDesign
from devsquad.errors import WorkspaceError
from devsquad.models.architecture import PlannedArchitecture, TicketPlan
from devsquad.models.task import Backlog, Ticket
from devsquad.tools.workspace import Workspace, check_python, is_test, safe_child

from .state import Run


def validate_dependencies(backlog: Backlog) -> None:
    for ticket in backlog.tickets:
        if len(set(ticket.dependencies)) != len(ticket.dependencies):
            raise InvalidPlan("Declare each prerequisite only once per ticket.")


def check_order(tickets: list[Ticket], design: PlannedArchitecture) -> None:
    if [p.ticket for p in design.plans] != [t.id for t in tickets]:
        raise InvalidPlan("Supply exactly one plan per ticket in backlog order.")
    for ticket, plan in zip(tickets, design.plans, strict=True):
        if plan.requires != ticket.dependencies:
            raise InvalidPlan("Copy each ticket's declared prerequisites exactly.")
        if plan.feasibility != "blocked" and (
            not plan.steps or len(plan.verify) != len(ticket.acceptance_criteria)
        ):
            raise InvalidPlan(
                "Supply implementation steps and one check per acceptance criterion."
            )


def validate_plan(
    design: PlannedArchitecture,
    state: Run,
    visible: dict[str, str],
    workspace: Workspace,
) -> None:
    check_order(state.tickets, design)
    ancestors: dict[str, set[str]] = {}
    writers: dict[str, str] = {}
    names = {path.lower() for path in state.manifest}
    for plan in design.plans:
        prior = set(plan.requires)
        for parent in plan.requires:
            prior.update(ancestors[parent])
        ancestors[plan.ticket] = prior
        if (
            len(set(plan.evidence)) != len(plan.evidence)
            or not set(plan.evidence) <= visible.keys()
        ):
            raise InvalidPlan(
                "Cite distinct evidence files in the selected snapshot only."
            )
        if plan.feasibility == "blocked":
            if plan.create or plan.edit or plan.tests or plan.reuse:
                raise InvalidPlan(
                    "Describe a blocker in constraints and leave its work lists empty."
                )
            continue
        _check_batch(plan)
        for path in plan.edit + plan.reuse:
            if path in writers:
                if writers[path] not in prior:
                    raise InvalidPlan(
                        "Order overlapping work through a declared prerequisite."
                    )
            elif path not in visible:
                raise InvalidPlan(
                    "Edit or reuse only visible files or prerequisite outputs."
                )
            elif path in plan.edit and not state.allow_edits:
                raise InvalidPlan(
                    "Existing files protected. Use --allow-edits for intended source edits."
                )
        for path in plan.create + plan.tests:
            if path.lower() in names:
                raise InvalidPlan(
                    "New files must be unique. Check omitted files and existing tests."
                )
            try:
                target = safe_child(workspace.root, path)
                if target.exists() or any(
                    parent.is_file()
                    for parent in target.parents
                    if parent.is_relative_to(workspace.root)
                ):
                    raise WorkspaceError("Unavailable target")
            except WorkspaceError:
                raise InvalidPlan(
                    "Choose a new, unprotected file in a valid project directory."
                ) from None
            names.add(path.lower())
        for path in plan.create + plan.tests + plan.edit:
            writers[path] = plan.ticket
    if len(names) > 300 or any(
        "/".join(path.split("/")[:i]) in names
        for path in names
        for i in range(1, len(path.split("/")))
    ):
        raise InvalidPlan(
            "Keep the workspace within 300 files and avoid file/directory conflicts."
        )


def _check_batch(plan: TicketPlan) -> None:
    work = plan.create + plan.edit + plan.tests + plan.reuse
    if len({p.lower() for p in work}) != len(work):
        raise InvalidPlan(
            "Use each work path once per ticket. Separate new and existing files."
        )
    sources = plan.create + plan.edit + [p for p in plan.reuse if not is_test(p)]
    tests = plan.tests + [p for p in plan.reuse if is_test(p)]
    if not 1 <= len(sources) <= 20 or not 1 <= len(tests) <= 10:
        raise InvalidPlan(
            "Plan 1-20 Python sources and 1-10 unittest files per ticket."
        )
    try:
        for path in work:
            check_python(path, "", qa=path in tests)
    except WorkspaceError:
        raise InvalidPlan(
            "Use safe Python sources and tests/test_name.py paths only."
        ) from None


def focus(state: Run) -> TicketDesign:
    design = state.architecture
    if not isinstance(design, PlannedArchitecture):
        raise WorkspaceError("Missing ticket plans.")
    check_order(state.tickets, design)
    if design.blocked:
        raise WorkspaceError("Resolve the blocked plan before implementation.")
    plan = design.plans[state.index]
    if not set(plan.edit + plan.reuse + plan.evidence) <= state.manifest.keys():
        raise WorkspaceError(
            "Missing planned input. Inspect the preceding ticket outputs."
        )
    if not state.cycle and state.manifest.keys() & set(plan.create + plan.tests):
        raise WorkspaceError(
            "A planned new path is already occupied. Review earlier work."
        )
    return TicketDesign(
        system_architecture=design.system_architecture,
        api_contracts=design.api_contracts,
        database_schema=design.database_schema,
        tradeoffs=design.tradeoffs,
        plan=plan,
    )


def prerequisites(state: Run) -> list[Prerequisite]:
    """Use actual accepted work, including files retained across corrections."""
    completed = {t.id for t in state.tickets[: state.index] if t.status == "DONE"}
    result = []
    for ticket in state.current.dependencies:
        assessed = [
            a
            for a in state.attempts
            if a.ticket == ticket and not a.report.execution_error
        ]
        if (
            ticket not in completed
            or not assessed
            or assessed[-1].decision != "accepted"
            or not assessed[-1].passed
        ):
            raise WorkspaceError(
                "Missing accepted prerequisite. Inspect ticket history before continuing."
            )
        paths = {
            f.path for a in assessed for f in a.implementation.files + a.plan.files
        }
        if not paths <= state.manifest.keys():
            raise WorkspaceError("Prerequisite files missing from the workspace.")
        result.append(
            Prerequisite(
                ticket=ticket, files=sorted(paths), passed=assessed[-1].report.passed
            )
        )
    return result
