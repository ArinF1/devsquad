from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from langgraph.graph import START, StateGraph
from langsmith import tracing_context

from devsquad.agents import team
from devsquad.agents.context import prepare
from devsquad.budgets import BudgetStop, Meter, Recorder
from devsquad.config.settings import ProviderName, Role, Settings
from devsquad.errors import (
    ContextLimit,
    ProviderError,
    ProviderQuota,
    ProviderTimeout,
    SandboxTimeout,
    SquadError,
    WindowExpired,
    WorkspaceError,
)
from devsquad.models.architecture import Architecture
from devsquad.models.implementation import FileChange
from devsquad.models.telemetry import CallResult, Telemetry
from devsquad.providers.base import Provider
from devsquad.providers.diagnostics import check_providers, provider
from devsquad.providers.process import CLIProvider
from devsquad.repository.models import Profile
from devsquad.repository.storage import knowledge
from devsquad.tools import evidence
from devsquad.tools.testing import execute
from devsquad.tools.workspace import (
    Workspace,
    check_text,
    content_hash,
    digest,
    is_test,
    proposed_files,
    safe_child,
)

from .approval import pending_changes, preview, proposal_id
from .planning import focus, prerequisites, validate_dependencies, validate_plan
from .quota import QuotaWindow
from .routing import actions, assess, evaluate, route
from .state import Attempt, Run, Status, Step
from .storage import Store


def manifest(files: dict[str, str]) -> dict[str, str]:
    return {path: content_hash(data) for path, data in files.items()}


def source_digest(files: dict[str, str]) -> str:
    return digest({p: text for p, text in files.items() if not is_test(p)})


def check_revision(state: Run, files: dict[str, str]) -> None:
    if state.step != Step.EVALUATE:
        return
    # QA cannot replace tests. Exclude only new files from a partially published
    # batch after the manifest check has verified their exact contents.
    inspected = {p: text for p, text in files.items() if p in state.manifest}
    attempt = state.attempts[-1]
    if digest(inspected) != attempt.revision or (
        attempt.source_revision is not None
        and source_digest(inspected) != attempt.source_revision
    ):
        raise WorkspaceError("Inspection does not match the saved revision")


class WorkflowRunner:
    def __init__(
        self,
        root: Path,
        overrides: Mapping[Role, Provider] | None = None,
        progress: Callable[[str], None] = lambda _: None,
        *,
        force_sandbox: bool = False,
        evaluation: Meter | None = None,
    ):
        self.workspace = Workspace(root)
        self.store = Store(self.workspace)
        self.overrides = overrides or {}
        self.progress = progress
        self.force_sandbox = force_sandbox
        self.evaluation = evaluation

    def start(
        self,
        request: str,
        settings: Settings,
        override: ProviderName | None = None,
        allow_edits: bool = False,
        review_changes: bool = False,
    ) -> Run:
        check_text(request)
        if settings.context_policy and settings.context_policy.version != 2:
            raise WorkspaceError("New runs require context policy version 2.")
        with self.store.lock():
            providers = settings.providers(override)
            state = Run(
                execution_version=2,
                wasi_evidence_version=1
                if self.force_sandbox or providers[Role.QA] != ProviderName.MOCK
                else None,
                telemetry=Telemetry(schema_version=3),
                codex=settings.codex,
                budget=settings.budget,
                pricing=settings.pricing,
                request=request,
                workflow=settings.workflow,
                context_policy=settings.context_policy,
                providers=providers,
                allow_edits=allow_edits,
                review_changes=review_changes,
                manifest=manifest(self.workspace.snapshot()),
            )
            self.store.save(state)
            return self._run(state)

    def resume(
        self,
        run_id: str,
        *,
        wait_seconds: int | None = None,
        max_resumes: int | None = None,
    ) -> Run:
        window = (
            QuotaWindow(wait_seconds, max_resumes)
            if wait_seconds is not None or max_resumes is not None
            else None
        )
        with self.store.lock():
            state = self.store.load(run_id)
            if window:
                # Keep the writer lock across sleep so two waiters cannot replay one node.
                try:
                    while window.wait(state, self.progress):
                        state = self._continue(state, window)
                except (KeyboardInterrupt, WindowExpired):
                    return self.store.load(run_id)
                return state
            if state.status in (
                Status.COMPLETED,
                Status.HUMAN,
                Status.PENDING,
                Status.REJECTED,
            ):
                return state
            if state.step == Step.EVALUATE:
                # Check the binding before provider preflight or a new checkpoint.
                # Leave external drift and partially written files to the writer.
                files = self.workspace.snapshot()
                original = {p: text for p, text in files.items() if p in state.manifest}
                if manifest(original) == state.manifest:
                    check_revision(state, original)
            if state.status == Status.RUNNING and state.telemetry:
                # The process vanished between commits. The last interval is unknowable.
                state.telemetry.duration_complete = False
            return self._continue(state)

    def _continue(self, state: Run, window: QuotaWindow | None = None) -> Run:
        state.status = Status.RUNNING
        state.quota = []
        state.quota_start = None
        state.error = None
        state.failure = None
        return self._run(state, window)

    def diff(self, run_id: str) -> tuple[str, str]:
        with self.store.lock():
            state = self.store.load(run_id)
            changes = pending_changes(state)
            files = self.workspace.snapshot()
            if manifest(files) != state.manifest:
                raise WorkspaceError("Workspace changed since proposal")
            check_revision(state, files)
            self.workspace.validate(changes, state.step == Step.EVALUATE)
            return proposal_id(state, changes), preview(files, changes)

    def decide(self, run_id: str, code: str, *, approve: bool) -> Run:
        with self.store.lock():
            state = self.store.load(run_id)
            changes = pending_changes(state)
            if proposal_id(state, changes) != code:
                raise WorkspaceError("Proposal ID mismatch. Review the current diff")
            if approve:
                files = self.workspace.snapshot()
                if manifest(files) != state.manifest:
                    raise WorkspaceError("Workspace changed since proposal")
                check_revision(state, files)
                self.workspace.preflight(
                    changes,
                    files,
                    set(state.owned),
                    state.allow_edits,
                    state.step == Step.EVALUATE,
                )
                proposed_files(files, changes)
            decision = "approved" if approve else "rejected"
            state.events.append(
                f"{datetime.now(UTC).isoformat()} {decision} {state.step} {code}"
            )
            state.status = Status.RUNNING if approve else Status.REJECTED
            state.approved_proposal = code if approve else None
            self.store.save(state)
            return self._run(state) if approve else state

    def _run(self, state: Run, window: QuotaWindow | None = None) -> Run:
        meter = Meter(
            "workflow",
            state.budget,
            state.telemetry.duration_seconds if state.telemetry else 0,
        )
        meters = [meter] if self.evaluation is None else [meter, self.evaluation]
        if state.telemetry:
            for call in state.telemetry.calls:
                if call.attempts[-1] == CallResult.PENDING:
                    call.attempts[-1] = CallResult.INTERRUPTED
                    state.telemetry.duration_complete = False

        def record_duration(current: Run) -> None:
            if current.telemetry:
                current.telemetry.duration_seconds = meter.elapsed

        clients = {
            r: self.overrides.get(r)
            or provider(state.providers[r], state.workflow.timeout_seconds, state.codex)
            for r in Role
        }
        graph = StateGraph(Run)
        graph.add_conditional_edges(START, route)

        def log(message: str) -> None:
            state.events.append(f"{datetime.now(UTC).isoformat()} {message}")
            self.progress(message)

        def advance(state: Run) -> Run:
            checkpoint(state)
            log(f"{state.step} | ticket {state.index + 1} | revision {state.cycle}")
            # Commit a complete node or keep the last valid checkpoint.
            updated = state.model_copy(deep=True)
            start = len(updated.telemetry.calls) if updated.telemetry else None
            if updated.telemetry:
                updated.telemetry.schema_version = 3
                meter.calls = updated.telemetry.calls

            def persist() -> None:
                # The previous node is still authoritative until _step succeeds.
                record_duration(updated)
                state.telemetry = updated.telemetry
                self.store.checkpoint(state)

            shared = updated.step in (Step.PRODUCT, Step.ARCHITECT)
            recorder = Recorder(
                meters,
                persist,
                updated.providers,
                updated.pricing,
                None if shared else updated.current.id,
                None if shared else updated.cycle,
                window.check if window else lambda: None,
            )
            try:
                for limit in meters:
                    limit.check_time()
                self._step(updated, clients, recorder)
                for limit in meters:
                    limit.check_time()
                record_duration(updated)
                self.store.save(updated)
            except BaseException as exc:
                # Keep observations even when the node's domain changes roll back.
                state.telemetry = updated.telemetry
                if isinstance(exc, ProviderQuota) and recorder.quotas:
                    for limit in meters:
                        # A partial inspection cannot be committed or reused.
                        limit.check(
                            before=True,
                            required_calls=2 if state.step == Step.INSPECT else 1,
                        )
                    if self.evaluation is None:
                        state.quota = sorted(recorder.quotas, key=lambda n: n.role)
                        state.quota_start = start
                raise
            checkpoint(updated)
            return updated

        def checkpoint(current: Run) -> None:
            nonlocal state
            state = current

        for step in Step:
            graph.add_node(step.value, advance, input_schema=Run)
            graph.add_conditional_edges(step.value, route)
        try:
            if not state.telemetry and any(
                v is not None for v in state.budget.model_dump().values()
            ):
                raise BudgetStop("workflow", "history", missing=True)
            if (
                state.budget.max_seconds is not None
                and state.telemetry
                and not state.telemetry.duration_complete
            ):
                raise BudgetStop("workflow", "duration", missing=True)
            if state.budget.max_seconds is not None:
                self.store.checkpoint(state)
            if state.telemetry:
                meter.calls = state.telemetry.calls
            replay_inspection = state.step == Step.INSPECT and any(
                call.attempts[-1] == CallResult.QUOTA for call in meter.calls[-2:]
            )
            for limit in meters:
                limit.check(
                    before=state.step not in (Step.WRITE, Step.EVALUATE),
                    required_calls=2 if replay_inspection else 1,
                )
            # Catch a missing downstream CLI before the first billable request.
            checks = check_providers(
                {
                    role: name
                    for role, name in state.providers.items()
                    if role not in self.overrides
                },
                state.codex,
            )
            errors = [f"{c.name} {c.detail}" for c in checks if not c.available]
            if errors:
                if any(c.timed_out for c in checks):
                    raise ProviderTimeout(" | ".join(errors))
                if any(c.name == "WASI QA" and not c.available for c in checks):
                    raise SquadError(" | ".join(errors))
                raise ProviderError(" | ".join(errors))
            for role, client in clients.items():
                if role in self.overrides:
                    continue
                name = state.providers[role]
                check = next(c for c in checks if c.name == name)
                if isinstance(client, CLIProvider) and check.version != "unknown":
                    client.version = check.version
                for limit in meters:
                    if limit.needs_usage and not check.structured_output:
                        raise BudgetStop(limit.scope, f"{name} usage", missing=True)
                    if (
                        limit.limits.max_cost_usd is not None
                        and name == ProviderName.CODEX
                        and not any(
                            p.provider == name and p.active for p in state.pricing
                        )
                    ):
                        raise BudgetStop(limit.scope, f"{name} pricing", missing=True)
            # Even a globally configured LangSmith client must not upload repository data.
            with tracing_context(enabled=False):
                graph.compile().invoke(
                    state,
                    {
                        "recursion_limit": 10
                        + 25 * 4 * (1 + state.workflow.max_revision_cycles)
                    },
                )
        except ProviderQuota:
            if state.quota:
                state.status = Status.QUOTA
            else:
                state.status = Status.FAILED
                state.failure = "provider_failure"
                state.error = "Provider quota exhausted"
        except WindowExpired:
            state.status = Status.INTERRUPTED
            state.error = "Automatic resume window expired"
        except KeyboardInterrupt:
            state.status = Status.INTERRUPTED
        except (SquadError, ValueError, RuntimeError, OSError) as exc:
            state.status = Status.FAILED
            if isinstance(exc, BudgetStop):
                state.failure = exc.kind
            elif isinstance(exc, ContextLimit):
                state.failure = "context_limit"
            elif isinstance(exc, (ProviderTimeout, SandboxTimeout)):
                state.failure = "timeout"
            elif isinstance(exc, ProviderError):
                state.failure = "provider_failure"
            else:
                state.failure = "infrastructure_failure"
            state.error = (
                str(exc)
                if isinstance(exc, SquadError)
                else f"Step failed ({type(exc).__name__})"
            )
        log(state.status.value)
        record_duration(state)
        self.store.save(state)
        return state

    def _apply(
        self, state: Run, files: dict[str, str], changes: list[FileChange], qa: bool
    ) -> bool:
        if qa:
            team.qa.require("test_proposal")
        else:
            team.developer.require("source_proposal")
        # A crash can leave a subset already written. Only accept the exact staged bytes.
        expected = dict(state.manifest)
        actual = manifest(files)
        for edit in changes:
            if files.get(edit.path) == edit.content:
                expected[edit.path] = actual[edit.path]
        if expected != actual:
            raise WorkspaceError("Workspace changed since checkpoint")
        check_revision(state, files)
        updated = proposed_files(files, changes)
        if state.review_changes and state.approved_proposal != proposal_id(
            state, changes
        ):
            if actual != state.manifest:
                raise WorkspaceError("Workspace changed since checkpoint")
            if updated != files:
                self.workspace.preflight(
                    changes, files, set(state.owned), state.allow_edits, qa
                )
                state.status = Status.PENDING
                return False
        backup = safe_child(self.store.directory(state.id), "backups")
        self.workspace.apply(
            changes, files, set(state.owned), state.allow_edits, backup, qa
        )
        if self.workspace.snapshot() != updated:
            raise WorkspaceError("Workspace changed while applying proposal")
        state.owned.extend(
            edit.path for edit in changes if edit.path not in state.manifest
        )
        state.manifest = manifest(updated)
        state.approved_proposal = None
        return True

    def _step(self, s: Run, clients: dict[Role, Provider], recorder: Recorder) -> None:
        snapshot = self.workspace.scan()
        repo = snapshot.files
        retries = s.workflow.retries
        planned = s.execution_version == 2
        if s.step not in (Step.WRITE, Step.EVALUATE) and manifest(repo) != s.manifest:
            raise WorkspaceError("Workspace changed since checkpoint")

        def current_profile() -> Profile:
            profile = knowledge(self.store.root, snapshot).profile
            assert profile
            return profile

        match s.step:
            case Step.PRODUCT:
                backlog = team.product_manager.run(
                    team.Feature(request=s.request),
                    clients[Role.PRODUCT],
                    retries,
                    recorder=recorder,
                    planned=planned,
                    validate=validate_dependencies if planned else None,
                )
                s.tickets = backlog.tickets
                s.step = Step.ARCHITECT
            case Step.ARCHITECT:
                design, selection = prepare(
                    team.DesignInput(
                        tickets=s.tickets,
                        repository=repo,
                        allow_edits=s.allow_edits if planned else None,
                    ),
                    current_profile(),
                    Role.ARCHITECT,
                    s.context_policy,
                )
                if planned:
                    design_result = team.architect.run(
                        design,
                        clients[Role.ARCHITECT],
                        retries,
                        recorder=recorder,
                        selection=selection,
                        planned=True,
                        validate=lambda result: validate_plan(
                            result, s, design.repository, self.workspace
                        ),
                    )
                    s.architecture = design_result
                    if design_result.blocked:
                        s.status = Status.HUMAN
                        s.error = "Plan blocked. Inspect constraints in architecture.md and resolve them before starting a new run."
                        return
                else:
                    s.architecture = team.legacy_architect.run(
                        design,
                        clients[Role.ARCHITECT],
                        retries,
                        recorder=recorder,
                        selection=selection,
                    )
                s.step = Step.BASELINE if s.wasi_evidence_version else Step.BUILD
            case Step.BASELINE:
                team.qa.require("unittest")
                s.baseline = evidence.baseline(repo, s.workflow.timeout_seconds)
                s.step = Step.BUILD
            case Step.BUILD:
                assert s.architecture
                s.current.status = "IN_PROGRESS"
                attempts = [
                    a
                    for a in s.attempts
                    if a.ticket == s.current.id
                    and (not planned or not a.report.execution_error)
                ]
                build, selection = prepare(
                    team.BuildInput(
                        ticket=s.current,
                        architecture=focus(s) if planned else s.architecture,
                        prerequisites=prerequisites(s) if planned else [],
                        repository=repo,
                        editable=[
                            p
                            for p in repo
                            if p.endswith(".py")
                            and not is_test(p)
                            and (s.allow_edits or p in s.owned)
                        ],
                        feedback=[
                            team.Feedback(
                                # Private case identities and profiling stay out of role inputs.
                                report=a.report.model_copy(update={"evidence": None}),
                                review=a.review,
                                actions=actions(a) if planned else [],
                                prior_files=[f.path for f in a.implementation.files]
                                if planned
                                else [],
                            )
                            for a in attempts
                        ],
                    ),
                    current_profile(),
                    Role.DEVELOPER,
                    s.context_policy,
                    previous={
                        f.path
                        for a in attempts
                        for f in a.implementation.files + a.plan.files
                    },
                )
                s.implementation = team.developer.run(
                    build,
                    clients[Role.DEVELOPER],
                    retries,
                    recorder=recorder,
                    selection=selection,
                    planned=planned,
                )
                self.workspace.validate(s.implementation.files, False)
                if any(
                    f.path in repo and f.path not in build.repository
                    for f in s.implementation.files
                ):
                    raise WorkspaceError(
                        "Cannot edit an omitted file. Start a new run with more context."
                    )
                s.step = Step.WRITE
            case Step.WRITE:
                assert s.implementation
                if self._apply(s, repo, s.implementation.files, False):
                    s.step = Step.INSPECT
            case Step.INSPECT:
                self._inspect(s, repo, clients, recorder, current_profile())
                s.step = Step.EVALUATE
            case Step.EVALUATE:
                attempt = s.attempts[-1]
                # Check the binding before publishing any tests, including on replay.
                assess(s, attempt)
                if attempt.report.execution_error:
                    s.step = Step.INSPECT
                    s.error = attempt.report.execution_error
                    s.failure = (
                        "timeout"
                        if attempt.report.timed_out
                        else "infrastructure_failure"
                    )
                    s.status = Status.FAILED
                    return
                if self._apply(s, repo, attempt.plan.files, True):
                    evaluate(s)

    def _inspect(
        self,
        s: Run,
        repo: dict[str, str],
        clients: dict[Role, Provider],
        recorder: Recorder,
        profile: Profile,
    ) -> None:
        assert s.implementation and s.architecture
        context = team.Inspection(
            ticket=s.current,
            # Inspectors assess the shared design and actual revision independently.
            architecture=Architecture.model_validate(
                s.architecture.model_dump(exclude={"plans"})
            ),
            repository=repo,
            implementation=s.implementation,
            revision=digest(repo),
        )
        # Check both inputs before either inspector can spend a provider call.
        qa_input, qa_selection = prepare(context, profile, Role.QA, s.context_policy)
        review_input, review_selection = prepare(
            context, profile, Role.REVIEW, s.context_policy
        )

        with ThreadPoolExecutor(
            max_workers=2 if s.workflow.parallel_reviews else 1
        ) as pool:
            qa = pool.submit(
                team.qa.run,
                qa_input,
                clients[Role.QA],
                s.workflow.retries,
                recorder=recorder,
                selection=qa_selection,
            )
            review = pool.submit(
                team.reviewer.run,
                review_input,
                clients[Role.REVIEW],
                s.workflow.retries,
                recorder=recorder,
                selection=review_selection,
            )
            # Join both before deciding. Never auto-resume a conflicting failure.
            try:
                errors = [exc for job in (qa, review) if (exc := job.exception())]
            except KeyboardInterrupt:
                # The foreground thread receives Ctrl+C while worker calls can still finish.
                with recorder.lock:
                    recorder.interrupted = True
                raise
            if errors:
                for category in (KeyboardInterrupt, BudgetStop, WindowExpired):
                    for error in errors:
                        if isinstance(error, category):
                            raise error
                raise next(
                    (e for e in errors if not isinstance(e, ProviderQuota)), errors[0]
                )
            plan = qa.result()
            verdict = review.result()
        team.qa.require("test_proposal")
        team.qa.require("unittest")
        self.workspace.preflight(plan.files, repo, set(s.owned), s.allow_edits, qa=True)
        started = perf_counter()
        if s.wasi_evidence_version:
            report = evidence.inspect(
                repo,
                plan,
                context.revision,
                s.workflow.timeout_seconds,
                set(s.owned),
                s.previous_cases(),
            )
        else:
            report = execute(
                proposed_files(repo, plan.files),
                plan,
                context.revision,
                s.workflow.timeout_seconds,
                s.providers[Role.QA] == ProviderName.MOCK and not self.force_sandbox,
            )
        attempt = Attempt(
            qa_seconds=perf_counter() - started,
            ticket=s.current.id,
            cycle=s.cycle,
            implementation=s.implementation,
            revision=context.revision,
            plan=plan,
            report=report,
            review=verdict,
            source_revision=source_digest(repo) if s.execution_version == 2 else None,
        )
        assess(s, attempt)
        s.attempts.append(attempt)
