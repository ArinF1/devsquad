"""Exercise accounting in actual graph nodes, including both inspection workers."""

import json
from decimal import Decimal
from threading import Lock

import pytest
from typer.testing import CliRunner

from devsquad import budgets
from devsquad.cli import app
from devsquad.config.settings import Budget, Role, Settings
from devsquad.errors import ProviderError
from devsquad.evaluation.metrics import measure
from devsquad.models.usage import ProviderResponse, Usage
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.providers.mock import Mock


class Synthetic(Mock):
    def __init__(self, fail_once=False):
        self.fail_once = fail_once
        self.calls = []
        self.lock = Lock()

    def generate(self, request):
        with self.lock:
            self.calls.append(request.role)
            if self.fail_once:
                content = "private invalid transcript"
                self.fail_once = False
            else:
                content = super().generate(request)
        return ProviderResponse(
            content=content,
            usage=Usage(
                source="synthetic",
                provider="mock",
                input_tokens=8,
                output_tokens=2,
                reported_cost_usd=Decimal("0.01"),
            ),
        )


def graph(tmp_path, client):
    return WorkflowRunner(tmp_path, {role: client for role in Role})


def test_per_attempt_retry_ticket_and_workflow(tmp_path):
    runner = graph(tmp_path, Synthetic(True))
    run = runner.start(
        "demo", Settings(budget=Budget(max_calls=6, max_tokens=60, max_cost_usd="0.06"))
    )
    metrics = measure(runner.store.load(run.id))
    assert metrics.status == "COMPLETED" and metrics.retries == 1
    assert metrics.usage.total.calls == metrics.usage.total.synthetic == 6
    assert metrics.usage.by_provider["mock"].invalid == 1
    assert metrics.usage.by_agent[Role.PRODUCT].tokens == 20
    assert metrics.usage.shared.tokens == metrics.usage.by_ticket["DEMO-1"].tokens == 30
    assert metrics.usage.retries.tokens == metrics.usage.unsuccessful.tokens == 10
    assert metrics.estimated_cost_usd == Decimal("0.06")
    assert (
        metrics.budget.remaining_cost_usd
        == metrics.budget.remaining_tokens
        == metrics.budget.remaining_calls
        == 0
    )
    assert "private invalid transcript" not in run.model_dump_json()


@pytest.mark.parametrize(
    "limits",
    [
        Budget(max_calls=4),
        Budget(max_tokens=40),
        Budget(max_cost_usd="0.04"),
        Budget(max_cost_usd="0.035"),
        Budget(max_tokens=39),
    ],
)
def test_last_slot_is_atomic_and_resume_does_not_refill(tmp_path, limits):
    client = Synthetic()
    runner = graph(tmp_path, client)
    run = runner.start("demo", Settings(budget=limits))
    assert run.failure == "budget_exhausted" and len(client.calls) == 4
    assert len(set(client.calls) & {Role.QA, Role.REVIEW}) == 1
    resumed = graph(tmp_path, client).resume(run.id)
    assert resumed.failure == "budget_exhausted" and len(client.calls) == 4
    assert measure(resumed).tokens == 40


def test_invalid_response_cannot_retry_without_reservation(tmp_path):
    client = Synthetic(True)
    run = graph(tmp_path, client).start("demo", Settings(budget=Budget(max_calls=1)))
    data = measure(run)
    assert len(client.calls) == 1 and data.invalid_responses == 1 and data.retries == 0
    assert data.failure == "budget_exhausted" and data.tokens == 10


def test_saved_reservation_survives_abrupt_stop(tmp_path):
    snapshots = []

    class Crash(Mock):
        def generate(self, request):
            saved = runner.store.load(runner.store.history()[0])
            assert saved.telemetry.calls[0].attempts == ["reserved"]
            assert not saved.tickets
            snapshots.append(saved)
            raise KeyboardInterrupt

    runner = graph(tmp_path, Crash())
    runner.start("demo", Settings(budget=Budget(max_calls=1)))
    # Restore exactly what a process kill before finally would have left on disk.
    runner.store.checkpoint(snapshots[0])
    recovered = WorkflowRunner(tmp_path).resume(runner.store.history()[0])
    assert recovered.failure == "budget_exhausted"
    data = measure(recovered)
    assert data.agent_calls[0].attempts == ["interrupted"]
    assert data.context.total.measured == 1
    assert data.context.total.elapsed.observed_seconds is None
    assert data.context.total.subprocess.measured == 0
    assert data.tokens is data.duration_seconds is None


def test_missing_usage_after_error_stops_retry_and_resume(tmp_path):
    class Fail(Mock):
        def generate(self, request):
            raise ProviderError("private diagnostic")

    runner = graph(tmp_path, Fail())
    run = runner.start("demo", Settings(budget=Budget(max_tokens=100)))
    assert (
        run.failure == "measurement_unavailable"
        and "private" not in run.model_dump_json()
    )
    data = measure(graph(tmp_path, Synthetic()).resume(run.id))
    assert data.usage.total.calls == 1 and data.usage.total.token_measurements == 0
    assert data.tokens is data.budget.remaining_tokens is None


def test_interrupt_keeps_consumed_call(tmp_path):
    class Stop(Mock):
        def generate(self, request):
            raise KeyboardInterrupt

    run = graph(tmp_path, Stop()).start("demo", Settings(budget=Budget(max_calls=1)))
    assert run.status == "INTERRUPTED"
    resumed = WorkflowRunner(tmp_path).resume(run.id)
    assert (
        resumed.failure == "budget_exhausted"
        and measure(resumed).budget.remaining_calls == 0
    )


def test_duration_includes_work_before_resume(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(budgets, "perf_counter", lambda: now[0])

    class Slow(Synthetic):
        def generate(self, request):
            now[0] += 3
            return super().generate(request)

    run = graph(tmp_path, Slow()).start("demo", Settings(budget=Budget(max_seconds=5)))
    assert run.failure == "budget_exhausted" and measure(run).duration_seconds == 6
    now[0] += 500
    data = measure(WorkflowRunner(tmp_path).resume(run.id))
    assert data.duration_seconds == 6 and data.budget.remaining_seconds == 0
    assert data.usage.total.calls == 2


def test_cli_settings_override_and_old_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSQUAD_BUDGET__MAX_CALLS", "10")
    config = tmp_path / "test.toml"
    config.write_text("[budget]\nmax_calls=3\n")
    cli = CliRunner()

    def invoke(*args):
        return cli.invoke(app, [*args, "-w", str(tmp_path), "--json"])

    first = invoke("run", "demo", "--mock", "--config", str(config), "--max-calls", "2")
    data = json.loads(first.output)
    assert first.exit_code == 1 and data["failure"] == "budget_exhausted"
    assert data["usage"]["total"]["calls"] == 2
    run_id = data["run_id"]
    assert json.loads(invoke("resume", run_id).output)["budget"]["remaining_calls"] == 0
    old = tmp_path / ".devsquad" / "runs" / run_id / "state.json"
    state = json.loads(old.read_bytes())
    del state["budget"], state["pricing"], state["telemetry"]["schema_version"]
    for call in state["telemetry"]["calls"]:
        del call["usage"], call["ticket"], call["cycle"]
    old.write_text(json.dumps(state))
    metrics = json.loads(invoke("metrics", run_id).output)
    assert metrics["tokens"] is None and metrics["usage"]["total"]["calls"] == 2
    assert metrics["usage"]["total"]["token_measurements"] == 0


def test_known_unsupported_budget_stops_before_mock(tmp_path):
    data = measure(
        WorkflowRunner(tmp_path).start(
            "demo", Settings(budget=Budget(max_cost_usd="1"))
        )
    )
    assert data.failure == "measurement_unavailable" and data.agent_calls == []


@pytest.mark.parametrize("revision", [False, True])
def test_next_ticket_or_revision_shares_budget(tmp_path, revision):
    class MoreWork(Synthetic):
        def generate(self, request):
            response = super().generate(request)
            data = json.loads(response.content)
            if request.role == Role.PRODUCT and not revision:
                ticket = data["tickets"][0]
                data["tickets"].append(
                    ticket | {"id": "NEXT", "dependencies": [ticket["id"]]}
                )
            if request.role == Role.QA and revision:
                data["bugs"] = ["Repeat this ticket"]
            response.content = json.dumps(data)
            return response

    run = graph(tmp_path, MoreWork()).start(
        "demo", Settings(budget=Budget(max_calls=6))
    )
    assert run.failure == "budget_exhausted"
    data = measure(run)
    last = data.agent_calls[-1]
    assert last.cycle == int(revision)
    assert last.ticket == ("DEMO-1" if revision else "NEXT")
    assert data.usage.by_ticket[last.ticket].tokens == (40 if revision else 10)


def test_approval_process_reuses_saved_limits(tmp_path):
    runner = WorkflowRunner(tmp_path)
    run = runner.start(
        "demo", Settings(budget=Budget(max_calls=3)), review_changes=True
    )
    code, _ = runner.diff(run.id)
    result = WorkflowRunner(tmp_path).decide(run.id, code, approve=True)
    assert (
        result.failure == "budget_exhausted" and measure(result).usage.total.calls == 3
    )


def test_account_for_failed_provider_envelope_without_recording_text(tmp_path):
    class Failed(Synthetic):
        def generate(self, request):
            response = super().generate(request)
            response.status = "failed"
            response.content = "private diagnostic"
            return response

    run = graph(tmp_path, Failed()).start("demo", Settings())
    metrics = measure(run)
    assert metrics.usage.unsuccessful.tokens == 10 and metrics.provider_errors == 1
    assert metrics.estimated_cost_usd == Decimal("0.01")
    assert "private diagnostic" not in run.model_dump_json()
