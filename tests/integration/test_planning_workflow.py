import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Budget, ContextPolicy, Role, Settings
from devsquad.errors import ProviderError, WorkspaceError
from devsquad.evaluation.metrics import measure
from devsquad.models.usage import ProviderResponse, Usage
from devsquad.orchestration import graph
from devsquad.orchestration.graph import WorkflowRunner, manifest
from devsquad.orchestration.state import Status, Step
from devsquad.providers.mock import SOURCE, TEST, Mock


class Planner(Mock):
    def __init__(self, mode):
        self.mode = mode
        self.calls = []

    def generate(self, request):
        self.calls.append(request)
        raw = super().generate(request)
        if request.role != Role.ARCHITECT:
            return raw
        data = json.loads(raw)
        plan = data["plans"][0]
        if self.mode == "invalid":
            plan["evidence"] = ["private_marker.py"]
        if self.mode == "blocked":
            plan.update(
                feasibility="blocked",
                constraints="Need an unavailable runtime",
                create=[],
                tests=[],
            )
        if self.mode == "leak":
            plan["steps"] = ["sk-" + "a" * 30]
        if self.mode == "retry":
            self.mode = "valid"
            plan["requires"] = ["fake"]
        return ProviderResponse(
            content=json.dumps(data),
            usage=Usage(
                provider="mock", source="synthetic", input_tokens=7, output_tokens=3
            ),
        )


def run_with(root, client):
    return WorkflowRunner(root, {r: client for r in Role})


def test_invalid_plan_spends_retry_and_recovers_without_replanning_product(tmp_path):
    client = Planner("invalid")
    state = run_with(tmp_path, client).start("demo", Settings())
    assert state.step == Step.ARCHITECT and state.failure == "provider_failure"
    assert (
        "evidence" in state.error and state.architecture is state.implementation is None
    )
    assert "private_marker" not in state.model_dump_json()
    assert [r.role for r in client.calls] == [
        Role.PRODUCT,
        Role.ARCHITECT,
        Role.ARCHITECT,
    ]
    assert measure(state).usage.by_agent[Role.ARCHITECT].tokens == 20
    assert not (tmp_path / SOURCE.path).exists()
    recovered = WorkflowRunner(tmp_path).resume(state.id)
    assert recovered.status == Status.COMPLETED
    data = measure(recovered)
    assert data.usage.total.calls == 7 and data.invalid_responses == 2
    assert data.usage.by_agent[Role.PRODUCT].calls == 1


@pytest.mark.parametrize("cap", [2, 6])
def test_semantic_retry_respects_budget(tmp_path, cap):
    client = Planner("retry")
    state = run_with(tmp_path, client).start(
        "demo", Settings(budget=Budget(max_calls=cap))
    )
    data = measure(state)
    assert data.usage.total.calls == cap and data.invalid_responses == 1
    if cap == 2:
        assert state.failure == "budget_exhausted" and not state.architecture
        assert (
            measure(WorkflowRunner(tmp_path).resume(state.id)).usage.total.calls == cap
        )
    else:
        assert (
            state.status == Status.COMPLETED
            and data.retries == 1
            and not data.revisions
        )
        assert data.agent_calls[1].attempts == ["invalid_response", "ok"]
        assert client.calls[1].render() == client.calls[2].render()


def test_blocked_plan_read_only_cli(tmp_path):
    client = Planner("blocked")
    state = run_with(tmp_path, client).start("demo", Settings(), review_changes=True)
    assert state.status == Status.HUMAN and state.step == Step.ARCHITECT
    assert not state.attempts and len(client.calls) == 2
    assert state.current.status == "TODO" and not state.approved_proposal
    assert WorkflowRunner(tmp_path).resume(state.id) == state
    path = tmp_path / ".devsquad" / "runs" / state.id
    before = (path / "state.json").read_bytes()
    args = ["plan", state.id, "-w", str(tmp_path)]
    cli = CliRunner()
    text = cli.invoke(app, args)
    assert text.exit_code == 0 and "DEMO-1 (blocked)" in text.output
    assert text.output.strip() == (path / "architecture.md").read_text().strip()
    assert "unavailable runtime" in text.output
    assert "unavailable runtime" not in measure(state).model_dump_json()
    assert measure(state).plan_status == "blocked"
    assert (
        json.loads(cli.invoke(app, [*args, "--json"]).output)
        == state.architecture.model_dump()
    )
    assert cli.invoke(app, ["resume", *args[1:]]).exit_code == 2
    assert (path / "state.json").read_bytes() == before


def test_plan_secret_fails_closed_before_retry_or_persistence(tmp_path):
    client = Planner("leak")
    state = run_with(tmp_path, client).start("demo", Settings())
    assert state.status == Status.FAILED and len(client.calls) == 2
    assert "a" * 30 not in state.model_dump_json() and state.architecture is None
    assert state.telemetry.calls[-1].attempts == ["blocked"]


def test_selected_plan_evidence_cannot_be_silently_removed_at_build(tmp_path):
    (tmp_path / "required.py").write_text("#" * 1300)
    (tmp_path / "noise.py").write_text("#" * 4000)

    class Evidence(Mock):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.ARCHITECT:
                assert "required.py" in request.context.repository
                data["plans"][0]["evidence"] = ["required.py"]
            return json.dumps(data)

    state = run_with(tmp_path, Evidence()).start(
        "demo", Settings(context_policy=ContextPolicy(max_bytes=2000))
    )
    assert state.step == Step.BUILD and state.failure == "context_limit"
    assert measure(state).usage.total.calls == 2


@pytest.mark.parametrize("cap", [None, 900])
def test_legacy_checkpoint_keeps_original_contract_and_limits(tmp_path, cap):
    class Stop(Mock):
        def generate(self, request):
            raise ProviderError("stop")

    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: Stop()})
    state = runner.start("demo", Settings())
    old = state.model_dump(mode="json", exclude={"execution_version"})
    if cap:
        old["context_policy"] = {"version": 1, "max_bytes": cap}
        (tmp_path / "extra.py").write_text("#" * 5000)
        old["manifest"] = manifest(runner.workspace.snapshot())
    path = runner.store.directory(state.id) / "state.json"
    path.write_text(json.dumps(old))
    recovered = WorkflowRunner(tmp_path).resume(state.id)
    assert recovered.execution_version == 1 and not hasattr(
        recovered.architecture, "plans"
    )
    assert (recovered.context_policy.version if cap else recovered.context_policy) == (
        1 if cap else None
    )
    if cap:
        assert recovered.failure == "context_limit" and recovered.step == Step.INSPECT
        assert measure(recovered).usage.total.calls == 4
        recovered.context_policy.version = 2
        runner.store.checkpoint(recovered)
        with pytest.raises(WorkspaceError, match="metadata"):
            runner.store.load(state.id)
    else:
        assert recovered.status == Status.COMPLETED


class Dependent(Mock):
    def generate(self, request):
        data = json.loads(super().generate(request))
        if request.role == Role.PRODUCT:
            ticket = data["tickets"][0]
            data["tickets"].append(
                ticket | {"id": "next", "dependencies": [ticket["id"]]}
            )
        return json.dumps(data)


def test_accepted_prerequisite_survives_build_interruption(tmp_path):
    class Stop(Dependent):
        def generate(self, request):
            if request.role == Role.DEVELOPER and request.context.ticket.id == "next":
                raise KeyboardInterrupt
            return super().generate(request)

    state = run_with(tmp_path, Stop()).start("demo", Settings())
    assert (
        state.status == Status.INTERRUPTED
        and state.index == 1
        and state.implementation is None
    )
    assert state.attempts[0].decision == "accepted"
    client = Planner("valid")
    resumed = run_with(tmp_path, client).resume(state.id)
    assert resumed.status == Status.COMPLETED
    build = client.calls[0].context
    assert not build.feedback and build.architecture.plan.ticket == "next"
    assert build.prerequisites[0].files == [SOURCE.path, TEST.path]
    assert build.prerequisites[0].passed == 2
    assert resumed.attempts[0] == state.attempts[0]
    assert resumed.attempts[-1].cycle == 0


def test_missing_acceptance_blocks_dependent_on_restart(tmp_path):
    runner = run_with(tmp_path, Dependent())
    state = runner.start("demo", Settings(budget=Budget(max_calls=5)))
    assert (
        state.index == 1
        and state.step == Step.BUILD
        and state.failure == "budget_exhausted"
    )
    # Simulate incomplete prerequisite evidence at a saved boundary.
    state.budget = Budget()
    state.attempts.clear()
    runner.store.checkpoint(state)
    before = (runner.store.directory(state.id) / "state.json").read_bytes()
    with pytest.raises(WorkspaceError, match="ticket or revision history"):
        WorkflowRunner(tmp_path).resume(state.id)
    assert (runner.store.directory(state.id) / "state.json").read_bytes() == before
    assert measure(state).usage.total.calls == 5


def test_repeated_failure_never_unblocks_later_work(tmp_path):
    class Broken(Dependent):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.QA:
                data["bugs"] = ["wrong boundary"]
            return json.dumps(data)

    state = run_with(tmp_path, Broken()).start("demo", Settings())
    assert state.status == Status.HUMAN and state.index == 0
    assert state.tickets[1].status == "TODO" and not state.approved_proposal
    assert [a.decision for a in state.attempts] == ["revise", "repeated"]
    assert all(c.ticket != "next" for c in state.telemetry.calls)


def test_reinspection_after_runner_failure_is_not_a_revision(tmp_path, monkeypatch):
    execute = graph.execute

    def unavailable(*args):
        result = execute(*args)
        result.outcome = "ERROR"
        result.execution_error = "Runner unavailable"
        return result

    with monkeypatch.context() as local:
        local.setattr(graph, "execute", unavailable)
        state = WorkflowRunner(tmp_path).start("demo", Settings())
    assert state.status == Status.FAILED and state.step == Step.INSPECT
    assert state.attempts[0].decision == "reinspect"
    recovered = WorkflowRunner(tmp_path).resume(state.id)
    assert recovered.status == Status.COMPLETED
    a, b = recovered.attempts
    assert (
        a.revision == b.revision
        and a.cycle == b.cycle == 0
        and b.decision == "accepted"
    )
    assert (
        measure(recovered).revisions == 0 and measure(recovered).usage.total.calls == 7
    )


def test_new_files_in_prerequisite_can_exceed_next_input_before_dispatch(tmp_path):
    class LargeHandoff(Dependent):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.DEVELOPER:
                data["files"].append({"path": "value.py", "content": "#" * 1200})
            if request.role == Role.QA:
                data["files"].append(
                    {"path": "tests/test_extra.py", "content": "#" * 1800}
                )
            return json.dumps(data)

    state = run_with(tmp_path, LargeHandoff()).start(
        "demo", Settings(context_policy=ContextPolicy(max_bytes=3100))
    )
    assert (
        state.step == Step.BUILD
        and state.failure == "context_limit"
        and state.index == 1
    )
    assert state.tickets[0].status == "DONE" and state.implementation is None
    assert measure(state).usage.total.calls == 5
    assert "value.py" not in measure(state).model_dump_json()


def test_json_listing_keeps_parcel_grading_private():
    result = CliRunner().invoke(
        app, ["benchmark", "list", "--suite", "chain", "--json"]
    )
    assert result.exit_code == 0 and [r["id"] for r in json.loads(result.output)] == [
        "parcels"
    ]
    assert "criteria" not in result.output and "test_existing" not in result.output


def test_legacy_pending_write_retains_id_and_old_revision_bound(tmp_path):
    class Reject(Dependent):
        def generate(self, request):
            data = json.loads(super().generate(request))
            if request.role == Role.QA:
                data["bugs"] = ["still broken"]
            return json.dumps(data)

    runner = run_with(tmp_path, Reject())
    state = runner.start("demo", Settings(), review_changes=True)
    code, _ = runner.diff(state.id)
    raw = state.model_dump(mode="json", exclude={"execution_version"})
    del raw["architecture"]["plans"]
    path = runner.store.directory(state.id) / "state.json"
    path.write_text(json.dumps(raw))
    restored = runner.decide(state.id, code, approve=True)
    assert restored.status == Status.PENDING and restored.step == Step.EVALUATE
    code, _ = runner.diff(state.id)
    result = runner.decide(state.id, code, approve=True)
    assert result.status == Status.HUMAN and result.attempts[-1].decision == "limit"
    assert len(result.attempts) == 4 and result.tickets[1].status == "TODO"


def test_mismatched_inspection_cannot_publish_tests(tmp_path):
    runner = WorkflowRunner(tmp_path)
    state = runner.start("demo", Settings(), review_changes=True)
    code, _ = runner.diff(state.id)
    pending = runner.decide(state.id, code, approve=True)
    assert pending.step == Step.EVALUATE
    code, _ = runner.diff(state.id)
    pending.attempts[-1].report.revision = "different"
    runner.store.checkpoint(pending)
    with pytest.raises(WorkspaceError, match="inspection"):
        runner.diff(state.id)
    with pytest.raises(WorkspaceError, match="inspection"):
        runner.decide(state.id, code, approve=True)
    assert not (tmp_path / TEST.path).exists()
