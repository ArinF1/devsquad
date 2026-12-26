import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Budget, Settings
from devsquad.errors import SandboxTimeout, WorkspaceError
from devsquad.evaluation.metrics import measure
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Step
from devsquad.providers.mock import SOURCE, TEST
from devsquad.tools import testing
from devsquad.tools.workspace import digest

EXISTING = "tests/test_existing.py"


def payload(*modules):
    return json.dumps(
        {
            "cases": [
                {
                    "module": m,
                    "name": "Example.test_private",
                    "outcome": status,
                    "assertion": False,
                    "source_call": False,
                }
                for m, status in modules
            ],
            "failures": ["private diagnostic" for _, s in modules if s == "failed"],
            "skipped": [],
            "errors": [],
        }
    ).encode()


@pytest.fixture
def runner(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / EXISTING).write_text("# original")
    return WorkflowRunner(tmp_path, force_sandbox=True)


@pytest.mark.parametrize(
    "error,kind",
    [
        (SandboxTimeout(), "timeout"),
        (OSError(), "infrastructure_failure"),
        (KeyboardInterrupt(), None),
    ],
)
def test_baseline_failure_precedes_writes_and_resumes_without_replanning(
    tmp_path, runner, monkeypatch, error, kind
):
    def fail(*_):
        raise error

    monkeypatch.setattr(testing, "sandbox", fail)
    stopped = runner.start("demo", Settings(budget=Budget(max_calls=5)))
    assert (
        stopped.step == Step.BASELINE
        and stopped.failure == kind
        and stopped.baseline is None
    )
    assert measure(stopped).usage.total.calls == 2
    assert not (tmp_path / SOURCE.path).exists()
    outputs = iter(
        [
            payload(("test_existing", "failed")),
            payload(("test_existing", "passed"), ("test_squad_demo", "passed")),
        ]
    )
    monkeypatch.setattr(testing, "sandbox", lambda *_: next(outputs))
    final = WorkflowRunner(tmp_path).resume(stopped.id)
    data = measure(final)
    assert final.status == "COMPLETED" and data.usage.total.calls == 5
    assert data.baseline_failures == data.inspections[0].evidence.recovered == 1
    assert data.acceptance_criteria_coverage is None


def test_baseline_survives_partial_source_write_reinspection_and_test_approval(
    tmp_path, runner, monkeypatch
):
    snapshots = []

    def guest(files, *_):
        snapshots.append(files.copy())
        if len(snapshots) == 1:
            return payload(("test_existing", "passed"))
        if len(snapshots) == 2:
            raise SandboxTimeout()
        return payload(("test_existing", "passed"), ("test_squad_demo", "passed"))

    monkeypatch.setattr(testing, "sandbox", guest)
    state = runner.start("demo", Settings(), review_changes=True)
    root = runner.store.directory(state.id)
    assert state.status == "AWAITING_APPROVAL" and state.baseline.revision == digest(
        {EXISTING: "# original"}
    )
    assert (
        json.loads((root / "test_baseline.json").read_bytes())
        == state.baseline.model_dump()
    )
    apply = runner.workspace.apply

    def interrupt(*args):
        apply(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.workspace, "apply", interrupt)
    state = runner.decide(state.id, runner.diff(state.id)[0], approve=True)
    assert state.status == "INTERRUPTED" and state.step == Step.WRITE
    restarted = WorkflowRunner(tmp_path)
    failed = restarted.resume(state.id)
    assert failed.failure == "timeout" and failed.step == Step.INSPECT
    assert failed.attempts[0].decision == "reinspect"
    pending = restarted.resume(state.id)
    assert pending.status == "AWAITING_APPROVAL" and pending.step == Step.EVALUATE
    assert pending.baseline == state.baseline and not (tmp_path / TEST.path).exists()
    assert len(snapshots) == 3 and snapshots[1] == snapshots[2]
    assert snapshots[0] == {EXISTING: "# original"}
    assert (
        json.loads((root / "test_report.json").read_bytes())["evidence"]["cases"][1][
            "origin"
        ]
        == "proposed"
    )
    final = restarted.decide(state.id, restarted.diff(state.id)[0], approve=True)
    assert final.status == "COMPLETED" and len(snapshots) == 3
    data = measure(final)
    assert (
        data.usage.total.calls == 7
        and data.revisions == 0
        and data.human_decisions == 2
    )
    assert (
        data.inspections[0].qa == "UNAVAILABLE" and data.inspections[0].evidence is None
    )
    assert data.inspections[1].evidence.weak == 1
    args = ["metrics", state.id, "-w", str(tmp_path)]
    text = CliRunner().invoke(app, args)
    assert text.exit_code == 0 and "weak passes" in " ".join(text.output.split())
    output = CliRunner().invoke(app, [*args, "--json"])
    assert json.loads(output.output)["baseline_cases"] == 1
    for secret in (
        "test_private",
        EXISTING,
        TEST.path,
        "private diagnostic",
        "DoubleTests",
    ):
        assert secret not in output.output


def test_prior_failure_stays_blocking_and_disappearance_never_passes(
    runner, monkeypatch
):
    old = ("test_existing", "failed")
    new = ("test_squad_demo", "passed")
    outputs = iter([payload(old), payload(old, new), payload(new), payload(new)])
    monkeypatch.setattr(testing, "sandbox", lambda *_: next(outputs))
    state = runner.start("demo", Settings())
    assert state.status == "HUMAN_REVIEW_REQUIRED"
    first, second, third = measure(state).inspections
    assert first.evidence.preexisting == 1 and first.qa == "FAILED"
    assert first.evidence.proposed == 1 and second.evidence.earlier == 1
    assert second.qa == third.qa == "SKIPPED" and third.decision == "repeated"
    assert second.evidence.missing == third.evidence.missing == 1


def test_missing_baseline_rejected_before_publication(runner, monkeypatch):
    monkeypatch.setattr(testing, "sandbox", lambda *_: payload())
    state = runner.start("demo", Settings(), review_changes=True)
    state.baseline = None
    runner.store.checkpoint(state)
    with pytest.raises(WorkspaceError, match="evidence"):
        runner.resume(state.id)


def test_missing_previous_case_cannot_be_hidden_by_saved_pass(runner, monkeypatch):
    results = iter(
        [payload(("test_existing", "failed")), payload(("test_squad_demo", "passed"))]
    )
    monkeypatch.setattr(testing, "sandbox", lambda *_: next(results))
    state = runner.start("demo", Settings(), review_changes=True)
    state = runner.decide(state.id, runner.diff(state.id)[0], approve=True)
    code = runner.diff(state.id)[0]
    report = state.attempts[-1].report
    assert report.outcome == "SKIPPED"
    report.outcome = "PASSED"
    report.evidence.missing.clear()
    report.skipped.clear()
    runner.store.checkpoint(state)
    with pytest.raises(WorkspaceError, match="Inconsistent"):
        runner.decide(state.id, code, approve=True)
    assert not (runner.workspace.root / TEST.path).exists()


def test_legacy_execution_two_checkpoint_keeps_aggregate_qa(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    pending = runner.start("demo", Settings(), review_changes=True)
    raw = pending.model_dump(mode="json")
    assert raw["execution_version"] == 2 and "wasi_evidence_version" not in raw
    monkeypatch.setattr(
        testing, "sandbox", lambda *_: pytest.fail("unexpected WASI run")
    )
    pending = runner.decide(pending.id, runner.diff(pending.id)[0], approve=True)
    assert pending.attempts[0].report.evidence is None
    assert "evidence" not in measure(pending).inspections[0].model_dump()
