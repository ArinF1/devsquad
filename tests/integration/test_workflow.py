import json
from threading import Barrier

import pytest

from devsquad.config.settings import Role, Settings, Workflow
from devsquad.errors import ProviderError
from devsquad.evaluation.metrics import measure
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status, Step
from devsquad.providers.mock import SOURCE, Mock


class Scripted(Mock):
    def __init__(self, reject=None, failures=1):
        self.reject = reject
        self.failures = failures
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        data = json.loads(super().generate(request))
        if self.reject == request.role and self.failures:
            self.failures -= 1
            if request.role == Role.QA:
                data["bugs"] = ["Wrong output for negative values"]
            elif request.role == Role.REVIEW:
                data = {
                    "verdict": "CHANGES_REQUESTED",
                    "findings": [
                        {
                            "severity": "high",
                            "file": "squad_demo.py",
                            "line": 2,
                            "explanation": "Incorrect",
                            "suggestion": "Double input",
                        }
                    ],
                }
        return json.dumps(data)


def execute(tmp_path, client, limit=3, parallel=True):
    runner = WorkflowRunner(tmp_path, {r: client for r in Role})
    settings = Settings(
        workflow=Workflow(max_revision_cycles=limit, parallel_reviews=parallel)
    )
    state = runner.start("demo", settings)
    assert runner.store.load(state.id) == state
    return state


def test_full_workflow(tmp_path):
    state = execute(tmp_path, Scripted())
    assert state.status == Status.COMPLETED
    assert (tmp_path / SOURCE.path).read_text() == SOURCE.content
    assert state.attempts[0].report.passed == 2
    assert state.attempts[0].report.simulated
    assert state.tickets[0].status == "DONE"
    assert len(state.events) == 7
    path = tmp_path / ".devsquad" / "runs" / state.id
    assert {
        "tickets.json",
        "architecture.md",
        "implementation.json",
        "test_report.json",
        "review.json",
        "execution.log",
        "state.json",
    } <= {p.name for p in path.iterdir()}
    assert "qa_and_review" in (path / "execution.log").read_text()


@pytest.mark.parametrize("role", [Role.QA, Role.REVIEW])
def test_feedback_loop(tmp_path, role):
    client = Scripted(role)
    state = execute(tmp_path, client, parallel=False)
    assert state.status == Status.COMPLETED
    assert [a.cycle for a in state.attempts] == [0, 1]
    builds = [r.context for r in client.requests if r.role == Role.DEVELOPER]
    assert not builds[0].feedback
    feedback = builds[1].feedback[0]
    requests = [r for r in client.requests if r.role == Role.DEVELOPER]
    assert all(r.render().endswith(r.context.model_dump_json()) for r in requests)
    assert (
        requests[1].rendered.size.field_bytes["feedback"]
        > requests[0].rendered.size.field_bytes["feedback"]
    )
    stats = measure(state).context
    assert stats.retries.attempts == 0
    assert stats.by_ticket["DEMO-1"].attempts == 6
    assert stats.by_agent[Role.DEVELOPER].prompt.utf8_bytes == sum(
        len(r.render().encode()) for r in requests
    )
    assert feedback.report == state.attempts[0].report
    assert feedback.review == state.attempts[0].review
    if role == Role.QA:
        assert feedback.report.outcome == "FAILED"
    else:
        assert feedback.review.findings[0].line == 2


@pytest.mark.parametrize("limit", [0, 2])
def test_revision_bound(tmp_path, limit):
    class ChangingDiagnostics(Scripted):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.REVIEW:
                data["findings"][0]["line"] = self.failures
            return json.dumps(data)

    state = execute(tmp_path, ChangingDiagnostics(Role.REVIEW, 10), limit)
    assert state.status == Status.HUMAN
    assert state.attempts[-1].decision == "limit"
    assert len(state.attempts) == limit + 1
    assert WorkflowRunner(tmp_path).resume(state.id) == state


@pytest.mark.parametrize("role", [Role.QA, Role.REVIEW])
def test_same_rejected_work_stops_early_across_test_publication(tmp_path, role):
    state = execute(tmp_path, Scripted(role, 10))
    assert state.status == Status.HUMAN and "Repeated" in state.error
    first, second = state.attempts
    assert first.revision != second.revision
    assert first.source_revision == second.source_revision
    assert [a.decision for a in state.attempts] == ["revise", "repeated"]
    assert measure(state).revisions == 1
    assert state.current.status == "IN_PROGRESS"
    assert WorkflowRunner(tmp_path).resume(state.id) == state


def test_dependency_order(tmp_path):
    class Dependent(Mock):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.PRODUCT:
                ticket = data["tickets"][0]
                data["tickets"].insert(
                    0, dict(ticket, id="followup", dependencies=[ticket["id"]])
                )
            return json.dumps(data)

    state = execute(tmp_path, Dependent())
    assert [a.ticket for a in state.attempts] == ["DEMO-1", "followup"]
    metrics = measure(state)
    assert {k: v.attempts for k, v in metrics.context.by_ticket.items()} == {
        "DEMO-1": 3,
        "followup": 3,
    }
    assert all(
        "tickets" not in c.request.prompt.field_bytes
        for c in metrics.agent_calls
        if c.ticket
    )
    assert state.status == Status.COMPLETED


def test_same_revision_parallel_independent_inputs(tmp_path):
    gate = Barrier(2, timeout=5)
    revisions = []

    class Check(Mock):
        def generate(self, request):
            if request.role in (Role.QA, Role.REVIEW):
                revisions.append(request.context.revision)
                if request.role == Role.QA:
                    request.context.repository.clear()
                gate.wait()
                if request.role == Role.REVIEW:
                    assert SOURCE.path in request.context.repository
            return super().generate(request)

    state = execute(tmp_path, Check())
    assert revisions == [state.attempts[0].report.revision] * 2
    qa, review = [measure(state).context.by_agent[r] for r in (Role.QA, Role.REVIEW)]
    assert qa.prompt.field_bytes == review.prompt.field_bytes
    assert qa.prompt.source_references == review.prompt.source_references == 1
    assert qa.validation.measured == review.validation.measured == 1


@pytest.mark.parametrize(
    "error", [KeyboardInterrupt(), ProviderError("Provider cancelled")]
)
def test_persistence_recovery(tmp_path, error):
    class Broken:
        def generate(self, _request):
            raise error

    state = WorkflowRunner(tmp_path, {Role.REVIEW: Broken()}).start("demo", Settings())
    assert state.status == (
        Status.INTERRUPTED if isinstance(error, KeyboardInterrupt) else Status.FAILED
    )
    assert state.step == Step.INSPECT
    resumed = WorkflowRunner(tmp_path).resume(state.id)
    assert resumed.status == Status.COMPLETED
    assert sum("backend_developer" in e for e in resumed.events) == 1


def test_resume_rejects_external_changes(tmp_path):
    class Stop:
        def generate(self, _request):
            raise KeyboardInterrupt

    state = WorkflowRunner(tmp_path, {Role.QA: Stop()}).start("demo", Settings())
    (tmp_path / SOURCE.path).write_text("mine")
    resumed = WorkflowRunner(tmp_path).resume(state.id)
    assert resumed.status == Status.FAILED
    assert (tmp_path / SOURCE.path).read_text() == "mine"


def test_interrupted_write_replay(tmp_path, monkeypatch):
    runner = WorkflowRunner(tmp_path)
    apply = runner.workspace.apply

    def interrupt(*args):
        apply(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.workspace, "apply", interrupt)
    state = runner.start("demo", Settings())
    assert state.step == Step.WRITE and state.status == Status.INTERRUPTED
    assert WorkflowRunner(tmp_path).resume(state.id).status == Status.COMPLETED
