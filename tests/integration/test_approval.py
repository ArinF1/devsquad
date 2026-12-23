import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Settings
from devsquad.errors import WorkspaceError
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status, Step
from devsquad.providers.mock import SOURCE, TEST


def test_approval_cli_separates_source_and_test_batches(tmp_path):
    def invoke(*args, expected=0):
        result = CliRunner().invoke(app, [*args, "-w", str(tmp_path)])
        assert result.exit_code == expected, (result.exception, result.output)
        return result.output

    output = invoke("run", "demo", "--mock", "--review-changes", expected=3)
    assert "AWAITING_APPROVAL" in output
    run_id = WorkflowRunner(tmp_path).store.history()[0]
    source = tmp_path / SOURCE.path
    tests = tmp_path / TEST.path
    assert not source.exists() and not tests.exists()
    patch = invoke("diff", run_id)
    assert "--- /dev/null" in patch and "+    return value * 2" in patch
    first = patch.split()[-1]
    invoke("resume", run_id, expected=3)
    assert not source.exists()
    invoke("approve", run_id, first, expected=3)
    assert source.read_text() == SOURCE.content and not tests.exists()
    second = invoke("diff", run_id).split()[-1]
    assert second != first
    invoke("approve", run_id, first, expected=1)
    assert not tests.exists()
    assert "COMPLETED" in invoke("approve", run_id, second)
    assert tests.read_text() == TEST.content
    state = WorkflowRunner(tmp_path).store.load(run_id)
    assert len(state.attempts) == 1
    assert sum("approved" in event for event in state.events) == 2
    invoke("approve", run_id, second, expected=1)


def test_rejection_stops_without_overwriting_user_source(tmp_path):
    source = tmp_path / SOURCE.path
    source.write_text("original")
    runner = WorkflowRunner(tmp_path)
    run = runner.start("demo", Settings(), allow_edits=True, review_changes=True)
    code, patch = runner.diff(run.id)
    assert "-original" in patch and "No newline at end of file" in patch
    result = CliRunner().invoke(app, ["reject", run.id, code, "-w", str(tmp_path)])
    assert result.exit_code == 0 and "REJECTED" in result.output
    assert runner.resume(run.id).status == Status.REJECTED
    assert source.read_text() == "original"


def test_approval_does_not_expand_edit_permissions(tmp_path):
    source = tmp_path / SOURCE.path
    source.write_text("mine")
    state = WorkflowRunner(tmp_path).start("demo", Settings(), review_changes=True)
    assert state.status == Status.FAILED
    assert source.read_text() == "mine"


def test_stale_snapshot_and_replaced_proposal_are_blocked(tmp_path):
    runner = WorkflowRunner(tmp_path)
    run = runner.start("demo", Settings(), review_changes=True)
    code, _ = runner.diff(run.id)
    run.implementation.files[0].content = "unexpected"
    runner.store.save(run)
    with pytest.raises(WorkspaceError, match="ID mismatch"):
        runner.decide(run.id, code, approve=True)
    code, _ = runner.diff(run.id)
    (tmp_path / "other.py").write_text("outside change")
    with pytest.raises(WorkspaceError, match="Workspace changed"):
        runner.decide(run.id, code, approve=True)
    assert not (tmp_path / SOURCE.path).exists()


def test_crash_after_approved_write_never_approves_the_next_batch(
    tmp_path, monkeypatch
):
    runner = WorkflowRunner(tmp_path)
    run = runner.start("demo", Settings(), review_changes=True)
    code, _ = runner.diff(run.id)
    apply = runner.workspace.apply

    def interrupted(*args):
        apply(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.workspace, "apply", interrupted)
    assert runner.decide(run.id, code, approve=True).status == Status.INTERRUPTED
    restored = WorkflowRunner(tmp_path).resume(run.id)
    assert restored.status == Status.PENDING and restored.step == Step.EVALUATE
    assert restored.approved_proposal is None
    assert not (tmp_path / TEST.path).exists()
