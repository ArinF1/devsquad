"""Construct technical role inputs before any reservation or parallel dispatch."""

from collections import Counter

from devsquad.config.settings import ContextPolicy, Role
from devsquad.errors import ContextLimit
from devsquad.models.task import Ticket
from devsquad.models.telemetry import Selection
from devsquad.prompts.render import compact_bytes, context_bytes
from devsquad.repository.context import import_map
from devsquad.repository.models import Profile
from devsquad.repository.ranking import Ranking, rank
from devsquad.tools.workspace import check_data

from .team import BuildInput, DesignInput, Inspection, SnapshotNotice, TicketDesign

type TechnicalInput = DesignInput | BuildInput | Inspection


def _task(ticket: Ticket) -> str:
    return " ".join(
        [
            ticket.title,
            ticket.description,
            ticket.user_story,
            *ticket.acceptance_criteria,
        ]
    )


def _feedback(context: TechnicalInput) -> str:
    if not isinstance(context, BuildInput):
        return ""
    text = []
    for item in context.feedback:
        report = item.report
        text.extend([*report.failures, *report.errors, *report.skipped, *report.bugs])
        for finding in item.review.findings:
            text.extend([finding.file, finding.explanation, finding.suggestion])
    return " ".join(text)


def _size(context: TechnicalInput) -> int:
    return context_bytes(context.model_dump(mode="json"))


def _pack(context: TechnicalInput, ranking: Ranking, limit: int, role: Role) -> None:
    """Start with all mandatory fields and files. Optional files never change references."""
    files = context.repository
    chosen = set(ranking.required)
    editable = set(context.editable) if isinstance(context, BuildInput) else set()

    def project() -> None:
        context.repository = {p: files[p] for p in sorted(chosen)}
        if isinstance(context, BuildInput):
            context.editable = sorted(editable & chosen)
        omitted = len(files) - len(chosen)
        context.snapshot_notice = (
            SnapshotNotice(omitted_files=omitted) if omitted else None
        )

    project()
    size = _size(context)
    if size > limit:
        raise ContextLimit(
            f"{role} requires {size} context bytes, limit {limit}. "
            "Start a new run with a larger --max-context-bytes or disable selection."
        )

    # Only the two containers and the omitted count vary. Charge commas when
    # nonempty and account for the digit lost at e.g. 10 -> 9 omitted files.
    has_editable = bool(chosen & editable)
    for path in ranking.optional:
        left = len(files) - len(chosen)
        extra = compact_bytes({path: files[path]}) - 2 + bool(chosen)
        if path in editable:
            extra += compact_bytes(path) + has_editable
        extra += len(str(left - 1)) - len(str(left))
        if size + extra <= limit:
            chosen.add(path)
            size += extra
            has_editable |= path in editable
    project()


def prepare[T: (DesignInput, BuildInput, Inspection)](
    context: T,
    profile: Profile,
    role: Role,
    policy: ContextPolicy | None,
    *,
    previous: set[str] | None = None,
) -> tuple[T, Selection | None]:
    files = context.repository
    task = (
        " ".join(map(_task, context.tickets))
        if isinstance(context, DesignInput)
        else _task(context.ticket)
    )
    changed: set[str] = (
        {f.path for f in context.implementation.files}
        if isinstance(context, Inspection)
        else set()
    )
    view = context.model_copy()
    view.internal_imports = import_map(profile, files, role, task=task, changed=changed)
    if policy is None:
        return view, None

    check_data(view.model_dump(mode="json"))
    planned: set[str] = set()
    prerequisites: set[str] = set()
    if isinstance(context, BuildInput) and isinstance(
        context.architecture, TicketDesign
    ):
        plan = context.architecture.plan
        planned.update(plan.evidence + plan.edit + plan.reuse + plan.create)
        prerequisites.update(p for item in context.prerequisites for p in item.files)
    ranking = rank(
        files,
        profile,
        role,
        task,
        changed=changed,
        previous=previous or set(),
        feedback=_feedback(context),
        planned=planned,
        prerequisites=prerequisites,
    )
    full = _size(view)
    if full > policy.max_bytes:
        # Files take precedence over the optional, all-or-nothing hint.
        view.internal_imports = None
        if _size(view) > policy.max_bytes:
            _pack(view, ranking, policy.max_bytes, role)
            view.internal_imports = import_map(
                profile, view.repository, role, task=task, changed=changed
            )
            if _size(view) > policy.max_bytes:
                view.internal_imports = None

    return view, Selection(
        policy=policy,
        full_context_bytes=full,
        required_files=len(ranking.required),
        included=Counter(ranking.reasons[p] for p in view.repository),
        omitted=Counter(ranking.reasons[p] for p in files if p not in view.repository),
    )
