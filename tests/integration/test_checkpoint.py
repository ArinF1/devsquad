"""Exercise the state a different process will read, including unclean exits."""

import json
import subprocess
import sys
from pathlib import Path
from threading import Barrier

import pytest

from devsquad.config.settings import Budget, ProviderName, Role, Settings
from devsquad.errors import WorkspaceError
from devsquad.evaluation.metrics import measure
from devsquad.models.implementation import FileChange
from devsquad.models.telemetry import CallResult
from devsquad.orchestration import graph
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status, Step
from devsquad.providers.mock import TEST, Mock


def pending(runner, *, tests=False):
    state = runner.start("demo", Settings(), ProviderName.MOCK, review_changes=True)
    if tests:
        state = runner.decide(state.id, runner.diff(state.id)[0], approve=True)
    assert state.status == Status.PENDING
    return state


def assert_rejected(runner, state, monkeypatch, code=None):
    path = runner.store.directory(state.id) / "state.json"
    before = path.read_bytes()
    files = runner.workspace.snapshot()
    with monkeypatch.context() as patch:
        patch.setattr(graph, "provider", lambda *_: pytest.fail("provider setup"))
        with pytest.raises(WorkspaceError):
            runner.resume(state.id)
        if code:
            with pytest.raises(WorkspaceError):
                runner.decide(state.id, code, approve=True)
    assert path.read_bytes() == before and runner.workspace.snapshot() == files


def test_source_decision_requires_a_reviewable_batch(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner)
    code = runner.diff(state.id)[0]
    for changes in (
        {"review_changes": False},
        {"step": Step.INSPECT},
        {"approved_proposal": code},
        {"cycle": 1},
        {"status": Status.COMPLETED},
        {"status": Status.HUMAN},
        {"status": Status.RUNNING, "approved_proposal": "old"},
        {"status": Status.REJECTED, "approved_proposal": code},
    ):
        runner.store.checkpoint(state.model_copy(update=changes))
        assert_rejected(runner, state, monkeypatch, code)


def test_approval_requires_matching_test_inspection(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner, tests=True)
    code = runner.diff(state.id)[0]
    for field, value in (
        ("ticket", "other"),
        ("cycle", 1),
        ("decision", "revise"),
        ("source_revision", None),
    ):
        changed = state.model_copy(deep=True)
        setattr(changed.attempts[-1], field, value)
        runner.store.checkpoint(changed)
        assert_rejected(runner, state, monkeypatch, code)
    for change in ("proposal", "status", "history", "report", "reservation"):
        changed = state.model_copy(deep=True)
        if change == "proposal":
            changed.implementation.files[0].content = "# unrelated"
        elif change == "status":
            changed.current.status = "DONE"
        elif change == "history":
            changed.telemetry.calls.pop()
        elif change == "report":
            changed.attempts[-1].report.checks = []
        else:
            changed.telemetry.calls[-1].attempts[-1] = CallResult.PENDING
        runner.store.checkpoint(changed)
        assert_rejected(runner, state, monkeypatch, code)


def test_missing_limits_and_reservations_cannot_restart_a_budget(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    state = runner.start(
        "demo", Settings(budget=Budget(max_calls=1)), ProviderName.MOCK
    )
    path = runner.store.directory(state.id) / "state.json"
    original = path.read_bytes()
    for section, key in (
        ("telemetry", "calls"),
        ("telemetry", "duration_complete"),
        ("budget", "max_calls"),
    ):
        data = json.loads(original)
        del data[section][key]
        path.write_text(json.dumps(data))
        assert_rejected(runner, state, monkeypatch)
    path.write_bytes(original)
    assert runner.resume(state.id).failure == "budget_exhausted"


def test_rejection_keeps_the_source_even_after_workspace_drift(tmp_path):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner, tests=True)
    code = runner.diff(state.id)[0]
    changed = tmp_path / "other.py"
    changed.write_text("# outside edit")
    with pytest.raises(WorkspaceError, match="Workspace changed"):
        runner.decide(state.id, code, approve=True)
    rejected = runner.decide(state.id, code, approve=False)
    assert rejected.status == Status.REJECTED and runner.resume(state.id) == rejected
    assert changed.read_text() == "# outside edit"
    assert not (tmp_path / TEST.path).exists()


@pytest.mark.parametrize("source_only", [False, True])
def test_consistent_but_unrelated_digest_cannot_authorize_tests(
    tmp_path, source_only, monkeypatch
):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner, tests=True)
    code = runner.diff(state.id)[0]
    last = state.attempts[-1]
    if source_only:
        last.source_revision = "0" * 64
    else:
        last.revision = last.report.revision = "0" * 64
    runner.store.checkpoint(state)
    with pytest.raises(WorkspaceError, match="revision"):
        runner.decide(state.id, code, approve=True)
    assert runner.store.load(state.id).status == Status.PENDING
    state.status = Status.RUNNING
    state.approved_proposal = code
    runner.store.checkpoint(state)
    assert_rejected(runner, state, monkeypatch)
    assert not (tmp_path / TEST.path).exists()


def test_completed_run_keeps_final_cycle_and_has_no_current_ticket(
    tmp_path, monkeypatch
):
    class RejectOnce(Mock):
        first = True

        def generate(self, request):
            data = json.loads(super().generate(request))
            if self.first:
                data["bugs"] = ["check again"]
                self.first = False
            return json.dumps(data)

    runner = WorkflowRunner(tmp_path, {Role.QA: RejectOnce()})
    state = runner.start("demo", Settings(), ProviderName.MOCK)
    assert state.cycle == 1 and state.index == len(state.tickets)
    assert runner.resume(state.id) == state
    for changes in (
        {"cycle": 0},
        {"index": 0},
        {"step": Step.BUILD},
        {"status": Status.RUNNING},
    ):
        runner.store.checkpoint(state.model_copy(update=changes))
        assert_rejected(runner, state, monkeypatch)


@pytest.mark.parametrize("version", [None, 1, 2, 3])
def test_unversioned_test_approval_with_historical_measurements(tmp_path, version):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner, tests=True)
    code = runner.diff(state.id)[0]
    raw = state.model_dump(mode="json", exclude={"execution_version"})
    del raw["architecture"]["plans"]
    del raw["attempts"][0]["decision"], raw["attempts"][0]["source_revision"]
    if version is None:
        del raw["telemetry"]
    elif version < 3:
        telemetry = raw["telemetry"]
        telemetry["schema_version"] = version
        for call in telemetry["calls"]:
            del call["request"], call["traces"]
            if version == 1:
                del call["ticket"], call["cycle"], call["usage"]
        if version == 1:
            del telemetry["schema_version"], telemetry["duration_complete"]
            del raw["budget"], raw["pricing"]
    path = runner.store.directory(state.id) / "state.json"
    path.write_text(json.dumps(raw))
    result = WorkflowRunner(tmp_path).decide(state.id, code, approve=True)
    assert result.status == Status.COMPLETED and result.execution_version == 1
    assert runner.store.load(state.id) == result
    data = measure(result)
    if version:
        assert data.usage.total.calls == 5 and data.tokens is None
    else:
        assert data.agent_calls is None


def resume_process(root: Path, run_id: str, expected: int):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "devsquad.main",
            "resume",
            run_id,
            "--json",
            "-w",
            str(root),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == expected, (result.stdout, result.stderr)
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "tests,written", [(False, 0), (False, 1), (True, 1), (True, 2)]
)
def test_process_restart_after_approval(tmp_path, tests, written):
    runner = WorkflowRunner(tmp_path)
    state = pending(runner, tests=tests)
    batch = state.attempts[-1].plan.files if tests else state.implementation.files
    extra = "tests/test_more.py" if tests else "more.py"
    batch.append(FileChange(path=extra, content="# second file"))
    runner.store.checkpoint(state)
    code = runner.diff(state.id)[0]
    # Exit after the decision is durable, before the graph can save a new manifest.
    crash = """
import os, sys
from pathlib import Path
from devsquad.orchestration.graph import WorkflowRunner
runner = WorkflowRunner(Path(sys.argv[1]))
apply = runner.workspace.apply
def stop(changes, *args):
    count = int(sys.argv[4])
    if count:
        apply(changes[:count], *args)
    os._exit(17)
runner.workspace.apply = stop
runner.decide(sys.argv[2], sys.argv[3], approve=True)
"""
    stopped = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            crash,
            str(tmp_path),
            state.id,
            code,
            str(written),
        ],
        timeout=60,
        check=False,
    )
    assert stopped.returncode == 17
    saved = runner.store.load(state.id)
    assert saved.status == Status.RUNNING and saved.approved_proposal == code
    assert sum((tmp_path / edit.path).exists() for edit in batch) == written
    result = resume_process(tmp_path, state.id, 0 if tests else 3)
    assert result["usage"]["total"]["calls"] == 5
    assert result["human_decisions"] == (2 if tests else 1)
    restored = runner.store.load(state.id)
    assert restored.approved_proposal is None
    assert all((tmp_path / f.path).read_text() == f.content for f in batch)
    if tests:
        assert restored.status == Status.COMPLETED
    else:
        assert restored.step == Step.EVALUATE and restored.status == Status.PENDING
        assert runner.diff(state.id)[0] != code and not (tmp_path / TEST.path).exists()


def test_outstanding_inspectors_remain_chargeable(tmp_path, monkeypatch):
    # Capture the atomic file after both reservations, before either finishes.
    both = Barrier(2, timeout=15)
    snapshots = []

    class Stop(Mock):
        def generate(self, request):
            both.wait()
            snapshots.append(path.read_bytes())
            both.wait()
            raise KeyboardInterrupt

    runner = WorkflowRunner(tmp_path, {Role.QA: Stop(), Role.REVIEW: Stop()})
    state = runner.start(
        "demo",
        Settings(budget=Budget(max_calls=5)),
        ProviderName.MOCK,
        review_changes=True,
    )
    path = runner.store.directory(state.id) / "state.json"
    runner.decide(state.id, runner.diff(state.id)[0], approve=True)
    assert snapshots[0] == snapshots[1]
    raw = json.loads(snapshots[0])
    calls = raw["telemetry"]["calls"]
    assert [c["attempts"] for c in calls[-2:]] == [["reserved"], ["reserved"]]
    for changes in (
        {"role": calls[-2]["role"]},
        {"cycle": 1},
        {"ticket": "other"},
        {"duration_seconds": 0.1},
        {"usage": calls[0]["usage"]},
        {"traces": calls[0]["traces"]},
    ):
        changed = calls[:-1] + [calls[-1] | changes]
        path.write_text(
            json.dumps(raw | {"telemetry": raw["telemetry"] | {"calls": changed}})
        )
        assert_rejected(runner, state, monkeypatch)
    path.write_bytes(snapshots[0])
    result = resume_process(tmp_path, state.id, 1)
    assert result["failure"] == "budget_exhausted"
    assert result["budget"]["remaining_calls"] == 0
    assert result["duration_seconds"] is result["tokens"] is None
    assert [c["attempts"] for c in result["agent_calls"][-2:]] == [
        ["interrupted"],
        ["interrupted"],
    ]
    assert not (tmp_path / TEST.path).exists()
