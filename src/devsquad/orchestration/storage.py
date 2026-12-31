import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from devsquad.config.settings import Role
from devsquad.errors import WorkspaceError
from devsquad.models.architecture import PlannedArchitecture
from devsquad.tools.workspace import Workspace, atomic_write, check_data, safe_child

from .quota import validate_pause
from .state import Run, Status, Step


class Store:
    def __init__(self, workspace: Workspace):
        self.root = workspace.storage

    def init(self) -> None:
        self.root.mkdir(exist_ok=True)
        ignore = safe_child(self.root, ".gitignore")
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.init()
        with safe_child(self.root, "run.lock").open("a+b") as handle:
            try:
                import sys

                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise WorkspaceError("Workspace already in use") from None
            yield

    def directory(self, run_id: str) -> Path:
        if not re.fullmatch("[a-f0-9]{32}", run_id):
            raise WorkspaceError("Invalid run ID")
        return safe_child(self.root, "runs/" + run_id)

    def history(self) -> list[str]:
        runs = safe_child(self.root, "runs")
        if not runs.exists():
            return []
        states = [
            safe_child(self.directory(p.name), "state.json")
            for p in runs.iterdir()
            if re.fullmatch("[a-f0-9]{32}", p.name)
        ]
        return [
            p.parent.name
            for p in sorted(
                (p for p in states if p.is_file()),
                key=lambda p: p.stat().st_mtime_ns,
                reverse=True,
            )
        ]

    def load(self, run_id: str) -> Run:
        path = safe_child(self.directory(run_id), "state.json")
        if not path.is_file():
            raise WorkspaceError("Run not found")
        state = Run.model_validate_json(path.read_bytes())
        check_data(state.model_dump(mode="json"))
        if (
            state.id != run_id
            or set(state.providers) != set(Role)
            or state.cycle > state.workflow.max_revision_cycles
            or (
                state.context_policy
                and state.context_policy.version != state.execution_version
            )
            or (
                state.architecture is not None
                and isinstance(state.architecture, PlannedArchitecture)
                != (state.execution_version == 2)
            )
        ):
            raise WorkspaceError("Invalid run metadata")
        if state.status != Status.COMPLETED and state.step not in (
            Step.PRODUCT,
            Step.ARCHITECT,
        ):
            if state.index >= len(state.tickets) or not state.architecture:
                raise WorkspaceError("Incomplete checkpoint")
            if (
                state.step not in (Step.BASELINE, Step.BUILD)
                and not state.implementation
            ):
                raise WorkspaceError("Missing implementation")
            if state.step == Step.EVALUATE and not state.attempts:
                raise WorkspaceError("Missing inspection")
        if state.wasi_evidence_version and state.step not in (
            Step.PRODUCT,
            Step.ARCHITECT,
            Step.BASELINE,
        ):
            self._check_evidence(state)
        validate_pause(state)
        return state

    @staticmethod
    def _check_evidence(state: Run) -> None:
        if not state.baseline:
            raise WorkspaceError("Missing test evidence")
        suite = state.baseline.suite
        seen = {c.identity for c in suite.cases} if suite else set()
        for attempt in state.attempts:
            report = attempt.report
            if report.execution_error:
                continue
            evidence = report.evidence
            if evidence is None:
                raise WorkspaceError("Missing test evidence")
            current = {c.identity for c in evidence.cases}
            if (
                len(current) != len(evidence.cases)
                or set(evidence.missing) != seen - current
                or report.passed != sum(c.outcome == "passed" for c in evidence.cases)
                or (
                    report.outcome == "PASSED"
                    and (
                        not current
                        or report.passed != len(current)
                        or evidence.missing
                        or evidence.undiscovered
                        or report.errors
                        or report.failures
                        or report.bugs
                        or report.skipped
                        or not {f.path for f in attempt.plan.files}
                        <= {c.path for c in evidence.cases}
                    )
                )
            ):
                raise WorkspaceError("Inconsistent test evidence")
            seen.update(current)

    def save(self, state: Run) -> None:
        root = self.directory(state.id)
        root.mkdir(parents=True, exist_ok=True)

        def write(name: str, content: str) -> None:
            atomic_write(safe_child(root, name), content.encode())

        write(
            "tickets.json",
            json.dumps([ticket.model_dump() for ticket in state.tickets], indent=2),
        )
        if state.architecture:
            write("architecture.md", state.architecture.markdown())
        if state.implementation:
            write("implementation.json", state.implementation.model_dump_json(indent=2))
        if state.baseline:
            write("test_baseline.json", state.baseline.model_dump_json(indent=2))
        if state.attempts:
            last = state.attempts[-1]
            write("test_report.json", last.report.model_dump_json(indent=2))
            write("review.json", last.review.model_dump_json(indent=2))
        write("execution.log", "\n".join(state.events) + "\n")
        self.checkpoint(state)

    def checkpoint(self, state: Run) -> None:
        path = safe_child(self.directory(state.id), "state.json")
        atomic_write(path, state.model_dump_json(indent=2).encode())
