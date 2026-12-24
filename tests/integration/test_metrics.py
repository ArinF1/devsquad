import json

import pytest
from typer.testing import CliRunner

from devsquad.agents import base
from devsquad.cli import app
from devsquad.config.settings import Role, Settings, Workflow
from devsquad.errors import ProviderError, ProviderTimeout
from devsquad.evaluation.metrics import measure
from devsquad.models.telemetry import CallResult
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status
from devsquad.providers.mock import Mock


def test_retries_recorded_separately_from_revisions(tmp_path, monkeypatch):
    outcomes = iter(["invalid", "timeout", "ok"])
    clock = iter([1.0, 3.5])

    class Flaky(Mock):
        def generate(self, request):
            match next(outcomes):
                case "invalid":
                    return '{"tickets":[]}'
                case "timeout":
                    raise ProviderTimeout("Provider timed out")
            return super().generate(request)

    monkeypatch.setattr(base, "perf_counter", lambda: next(clock, 4.0))
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: Flaky()})
    run = runner.start("demo", Settings(workflow=Workflow(retries=2)))
    metrics = measure(runner.store.load(run.id))
    assert metrics.duration_seconds > 0
    assert len(metrics.agent_calls) == 5
    assert metrics.agent_calls[0].duration_seconds == 2.5
    assert metrics.agent_calls[0].attempts == [
        CallResult.INVALID,
        CallResult.TIMEOUT,
        CallResult.OK,
    ]
    assert metrics.retries == 2 and metrics.revisions == 0
    assert metrics.provider_errors == metrics.invalid_responses == 1
    assert metrics.ticket_completion_rate == metrics.first_attempt_success_rate == 1
    assert metrics.qa_failure_rate == metrics.review_rejection_rate == 0
    assert metrics.inspections[0].passed == 2
    assert (
        metrics.tokens
        is metrics.estimated_cost_usd
        is metrics.acceptance_criteria_coverage
        is None
    )


@pytest.mark.parametrize("role", [Role.QA, Role.REVIEW])
def test_revision_rates(tmp_path, role):
    class RejectOnce(Mock):
        calls = 0

        def generate(self, request):
            self.calls += 1
            response = json.loads(super().generate(request))
            if self.calls == 1:
                if role == Role.QA:
                    response["bugs"] = ["Boundary defect"]
                else:
                    response = {
                        "verdict": "CHANGES_REQUESTED",
                        "findings": [
                            {
                                "severity": "high",
                                "file": "squad_demo.py",
                                "explanation": "Defect",
                                "suggestion": "Fix",
                            }
                        ],
                    }
            return json.dumps(response)

    run = WorkflowRunner(tmp_path, {role: RejectOnce()}).start("demo", Settings())
    metrics = measure(run)
    assert metrics.revisions == 1 and metrics.retries == 0
    assert (
        metrics.first_attempt_success_rate == 0 and metrics.ticket_completion_rate == 1
    )
    assert metrics.qa_failure_rate == (0.5 if role == Role.QA else 0)
    assert metrics.review_rejection_rate == (0.5 if role == Role.REVIEW else 0)


def test_failed_parallel_node_preserves_calls_and_resume_accumulates(tmp_path):
    class Broken:
        def generate(self, request):
            raise ProviderError("Provider cancelled")

    runner = WorkflowRunner(tmp_path, {Role.REVIEW: Broken()})
    state = runner.start("demo", Settings())
    failed = measure(runner.store.load(state.id))
    assert failed.provider_errors == 1 and len(failed.agent_calls) == 5
    assert failed.inspections == [] and failed.qa_failure_rate is None
    assert state.failure == "provider_failure"
    resumed = WorkflowRunner(tmp_path).resume(state.id)
    data = measure(resumed)
    assert resumed.status == Status.COMPLETED and resumed.failure is None
    assert data.duration_seconds > failed.duration_seconds
    assert data.provider_errors == 1 and len(data.agent_calls) == 7
    assert data.context.total.measured == 7
    assert data.context.total.prompt.utf8_bytes > failed.context.total.prompt.utf8_bytes


def test_metrics_cli_decisions_and_old_checkpoint(tmp_path):
    runner = WorkflowRunner(tmp_path)
    pending = runner.start("demo", Settings(), review_changes=True)
    assert measure(pending).intervention_required
    code, _ = runner.diff(pending.id)
    state = runner.decide(pending.id, code, approve=False)
    args = ["metrics", state.id, "-w", str(tmp_path)]
    rich = CliRunner().invoke(app, args)
    assert rich.exit_code == 0 and "Human decisions" in rich.output
    assert "Application prompts" in rich.output
    current = json.loads(CliRunner().invoke(app, [*args, "--json"]).output)
    assert current["context"]["total"]["prompt"]["utf8_bytes"] > 0
    path = runner.store.directory(state.id) / "state.json"
    old = state.model_dump(mode="json", exclude={"telemetry", "failure"})
    path.write_text(json.dumps(old))
    result = CliRunner().invoke(app, [*args, "--json"])
    data = json.loads(result.output)
    assert data["human_decisions"] == 1 and data["status"] == "REJECTED"
    assert data["duration_seconds"] is data["agent_calls"] is data["retries"] is None
    assert data["context"] is None
    assert data["ticket_completion_rate"] == 0
    assert data["first_attempt_success_rate"] is None


def test_pre_telemetry_checkpoint_can_still_finish(tmp_path):
    class Broken:
        def generate(self, request):
            raise ProviderError("Provider cancelled")

    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: Broken()})
    run = runner.start("demo", Settings())
    path = runner.store.directory(run.id) / "state.json"
    path.write_text(run.model_dump_json(exclude={"failure", "telemetry"}))
    data = measure(WorkflowRunner(tmp_path).resume(run.id))
    assert data.status == Status.COMPLETED and data.ticket_completion_rate == 1
    assert data.agent_calls is data.duration_seconds is data.retries is None


def test_v2_checkpoint_resume_preserves_partial_coverage(tmp_path):
    class Broken:
        def generate(self, request):
            raise ProviderError("provider cancelled")

    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: Broken()})
    run = runner.start("demo", Settings())
    old = run.model_dump(mode="json", exclude={"codex"})
    old["telemetry"]["schema_version"] = 2
    for call in old["telemetry"]["calls"]:
        del call["request"], call["traces"]
    path = runner.store.directory(run.id) / "state.json"
    path.write_text(json.dumps(old))
    data = measure(WorkflowRunner(tmp_path).resume(run.id))
    assert data.status == Status.COMPLETED
    assert data.context.total.prompt is None
    assert data.context.total.measured == 5 and data.context.total.attempts == 6
    assert data.context.by_agent[Role.PRODUCT].prompt is None
    assert data.context.by_agent[Role.ARCHITECT].prompt.utf8_bytes > 0
    assert data.context.total.observed_bytes > 0
