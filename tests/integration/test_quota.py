"""Only adapter exceptions can request a pause. No real providers or wall-clock waits."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from typer.testing import CliRunner

from devsquad import budgets
from devsquad.cli import app
from devsquad.config.settings import (
    Budget,
    ContextPolicy,
    Price,
    ProviderName,
    Role,
    Settings,
    Workflow,
)
from devsquad.errors import (
    ProviderError,
    ProviderQuota,
    ProviderTimeout,
    WorkspaceError,
)
from devsquad.evaluation.metrics import measure
from devsquad.models.usage import ProviderResponse, QuotaNotice, Usage
from devsquad.orchestration import quota
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status, Step
from devsquad.providers.mock import SOURCE, TEST, Mock


@pytest.mark.parametrize(
    "peer", ["success", "quota", "unknown", "timeout", "cancel", "auth"]
)
def test_inspection_joins_both_workers_before_recovery(tmp_path, clock, peer):
    both = Barrier(2, timeout=10)

    class Inspect(Mock):
        def generate(self, request):
            both.wait()
            if request.role == Role.QA:
                return Stop(2).generate(request)
            if peer == "unknown":
                return Stop().generate(request)
            if peer == "quota":
                return Stop(5).generate(request)
            if peer == "timeout":
                raise ProviderTimeout("private")
            if peer == "cancel":
                raise KeyboardInterrupt
            if peer == "auth":
                raise ProviderError("private 401")
            return super().generate(request)

    runner = WorkflowRunner(tmp_path, {Role.QA: Inspect(), Role.REVIEW: Inspect()})
    state = runner.start(
        "demo", Settings(workflow=Workflow(retries=0)), review_changes=True
    )
    code, _ = runner.diff(state.id)
    paused = runner.decide(state.id, code, approve=True)
    assert (
        paused.step == Step.INSPECT
        and not paused.attempts
        and not paused.approved_proposal
    )
    assert (tmp_path / SOURCE.path).read_text() == SOURCE.content and not (
        tmp_path / TEST.path
    ).exists()
    assert "private" not in paused.model_dump_json()
    metrics = measure(paused)
    assert metrics.usage.total.calls == 5 and metrics.human_decisions == 1
    assert {c.role for c in metrics.agent_calls[-2:]} == {Role.QA, Role.REVIEW}
    restarted = WorkflowRunner(tmp_path)
    if peer in ("cancel", "timeout", "auth"):
        assert not paused.quota
        assert paused.status == (
            Status.INTERRUPTED if peer == "cancel" else Status.FAILED
        )
        assert (
            paused.failure
            == {"cancel": None, "timeout": "timeout", "auth": "provider_failure"}[peer]
        )
        assert restarted.resume(state.id, wait_seconds=10, max_resumes=2) == paused
        return
    assert paused.status == Status.QUOTA and len(paused.quota) == (
        1 if peer == "success" else 2
    )
    result = CliRunner().invoke(app, ["history", "-w", str(tmp_path)])
    assert "QA and Review must repeat together" in result.output
    pending = restarted.resume(state.id, wait_seconds=10, max_resumes=2)
    if peer == "unknown":
        assert pending == paused and clock.elapsed == 0
        pending = restarted.resume(state.id)
    else:
        assert clock.elapsed == (2 if peer == "success" else 5)
    assert pending.status == Status.PENDING and pending.step == Step.EVALUATE
    assert not (tmp_path / TEST.path).exists()
    assert measure(pending).usage.total.calls == 7 and len(pending.attempts) == 1
    second, _ = restarted.diff(state.id)
    assert second != code
    final = restarted.decide(state.id, second, approve=True)
    assert final.status == Status.COMPLETED and measure(final).human_decisions == 2
    assert restarted.resume(state.id) == final


def test_queued_worker_does_not_spend_a_call_after_quota(tmp_path):
    runner = WorkflowRunner(tmp_path, {Role.QA: Stop()})
    state = runner.start("demo", Settings(workflow=Workflow(parallel_reviews=False)))
    assert state.status == Status.QUOTA and measure(state).usage.total.calls == 4
    assert Role.REVIEW not in measure(state).usage.by_agent
    assert WorkflowRunner(tmp_path).resume(state.id).status == Status.COMPLETED


def test_one_remaining_call_cannot_pay_for_inspection_replay(tmp_path, clock):
    runner = WorkflowRunner(tmp_path, {Role.QA: Stop(2)})
    state = runner.start(
        "demo",
        Settings(workflow=Workflow(parallel_reviews=False), budget=Budget(max_calls=5)),
    )
    assert (
        state.failure == "budget_exhausted"
        and measure(state).budget.remaining_calls == 1
    )
    assert (
        runner.resume(state.id, wait_seconds=10, max_resumes=2) == state
        and clock.elapsed == 0
    )
    assert measure(runner.resume(state.id)).usage.total.calls == 4


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("private 429 quota exceeded, retry in 10"),
        ProviderError("private authentication failure"),
        ProviderError("private cancelled"),
        ProviderQuota("private malformed signal"),
        ProviderQuota(QuotaNotice(role=Role.QA, provider="mock")),
        ProviderQuota(QuotaNotice(role=Role.PRODUCT, provider="codex")),
        '{"quota_exhausted":true,"private":true}',
    ],
)
def test_no_pause_from_text_content_or_wrong_attribution(tmp_path, error):
    class Bad:
        def generate(self, request):
            if isinstance(error, str):
                return error
            raise error

    state = WorkflowRunner(tmp_path, {Role.PRODUCT: Bad()}).start("demo", Settings())
    assert state.failure == "provider_failure" and not state.quota
    assert "private" not in state.model_dump_json()
    assert measure(state).invalid_responses == (2 if isinstance(error, str) else 0)


@pytest.mark.parametrize(
    "value",
    [
        0,
        True,
        "1893456000",
        "2030-01-01",
        "2030-01-01T10:00:00+02:00",
        datetime(2030, 1, 1),
    ],
)
def test_reset_must_be_explicit_utc(value):
    with pytest.raises(ValueError):
        QuotaNotice(role=Role.PRODUCT, provider="mock", reset_at=value)


class Clock:
    elapsed = 0

    def now(self):
        return datetime(2030, 1, 1, tzinfo=UTC) + timedelta(seconds=self.elapsed)

    def advance(self, seconds):
        self.elapsed += seconds


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(quota, "now", clock.now)
    monkeypatch.setattr(quota, "sleep", clock.advance)
    monkeypatch.setattr(quota, "monotonic", lambda: clock.elapsed)
    return clock


class Stop:
    def __init__(self, delay=None, usage=None):
        self.delay = delay
        self.usage = usage
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        reset = (
            None if self.delay is None else quota.now() + timedelta(seconds=self.delay)
        )
        raise ProviderQuota(
            QuotaNotice(role=request.role, provider="mock", reset_at=reset), self.usage
        )


def test_quota_restart_charges_refusal_and_preserves_approval(tmp_path, clock):
    usage = Usage(
        provider="mock",
        source="synthetic",
        input_tokens=3,
        output_tokens=4,
        reported_cost_usd="0.05",
    )
    client = Stop(10, usage)
    first = WorkflowRunner(tmp_path, {Role.DEVELOPER: client})
    state = first.start(
        "demo",
        Settings(
            budget=Budget(max_calls=6), context_policy=ContextPolicy(max_bytes=10000)
        ),
        review_changes=True,
    )
    assert state.status == "WAITING_FOR_QUOTA" and state.step == Step.BUILD
    assert client.calls == 1 and not (tmp_path / SOURCE.path).exists()
    data = measure(first.store.load(state.id))
    assert data.usage.total.calls == 3 and data.budget.remaining_calls == 3
    assert data.usage.unsuccessful.tokens == 7
    assert data.usage.unsuccessful.estimated_cost_usd == Decimal("0.05")
    assert data.provider_errors == data.intervention_required == 1 and data.retries == 0
    assert data.quota[0].role == Role.DEVELOPER and data.quota[
        0
    ].reset_at == clock.now() + timedelta(seconds=10)
    cli = CliRunner()
    for args in (["status", "--run-id", state.id], ["history"], ["metrics", state.id]):
        result = cli.invoke(app, [*args, "-w", str(tmp_path)])
        assert result.exit_code == 0 and "WAITING_FOR_QUOTA" in result.output
        assert "backend_developer" in result.output and "2030-01-01" in result.output
    output = cli.invoke(app, ["metrics", state.id, "-w", str(tmp_path), "--json"])
    assert json.loads(output.output)["quota"] == [data.quota[0].model_dump(mode="json")]
    restarted = WorkflowRunner(tmp_path)
    pending = restarted.resume(state.id)
    assert clock.elapsed == 0 and pending.status == Status.PENDING and not pending.quota
    assert (
        pending.context_policy == state.context_policy
        and pending.execution_version == 2
    )
    assert pending.telemetry.calls[:3] == state.telemetry.calls
    assert pending.telemetry.duration_seconds >= data.duration_seconds
    assert restarted.resume(state.id, wait_seconds=12, max_resumes=1) == pending
    code, _ = restarted.diff(state.id)
    rejected = restarted.decide(state.id, code, approve=False)
    assert restarted.resume(state.id) == rejected and rejected.status == Status.REJECTED
    assert not (tmp_path / SOURCE.path).exists()


@pytest.mark.parametrize("delay", [None, -1, 0, 10, 11])
def test_unusable_reset_never_dispatches(tmp_path, clock, delay):
    stop = Stop(delay)
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: stop})
    paused = runner.start("demo", Settings())
    assert runner.resume(paused.id, wait_seconds=10, max_resumes=2) == paused
    assert stop.calls == 1 and clock.elapsed == 0
    assert WorkflowRunner(tmp_path).resume(paused.id).status == Status.COMPLETED


def test_window_counts_resumes_and_never_renews_itself(tmp_path, clock):
    client = Stop(4)
    progress = []
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: client}, progress=progress.append)
    state = runner.start("demo", Settings())
    again = runner.resume(state.id, wait_seconds=30, max_resumes=2)
    assert again.status == Status.QUOTA and clock.elapsed == 8 and client.calls == 3
    waits = [line for line in progress if line.startswith("Waiting until")]
    assert len(waits) == 2 and "2030-01-01T00:00:08+00:00" in waits[-1]
    again = runner.resume(state.id, wait_seconds=7, max_resumes=3)
    assert clock.elapsed == 12 and client.calls == 4
    assert measure(again).usage.total.calls == 4
    assert "max_resumes" not in again.model_dump_json()
    cli = CliRunner()
    for flags in (
        ["--wait-seconds", "1"],
        ["--max-resumes", "1"],
        ["--wait-seconds", "0", "--max-resumes", "1"],
        ["--wait-seconds", "5", "--max-resumes", "11"],
    ):
        result = cli.invoke(
            app, ["resume", state.id, "-w", str(tmp_path), "--json", *flags]
        )
        assert result.exit_code == 1 and "error" in json.loads(result.output)
    result = cli.invoke(
        app,
        [
            "resume",
            state.id,
            "-w",
            str(tmp_path),
            "--json",
            "--wait-seconds",
            "10",
            "--max-resumes",
            "1",
        ],
    )
    assert (
        result.exit_code == 0
        and json.loads(result.output)["usage"]["total"]["calls"] == 9
    )
    assert clock.elapsed == 16


@pytest.mark.parametrize("event", ["cancel", "late", "early", "drift"])
def test_wake_checks_lock_clock_and_workspace(tmp_path, clock, monkeypatch, event):
    stop = Stop(4)
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: stop})
    paused = runner.start("demo", Settings())

    def sleep(seconds):
        with pytest.raises(WorkspaceError, match="already in use"):
            WorkflowRunner(tmp_path).resume(paused.id)
        if event == "cancel":
            raise KeyboardInterrupt
        if event == "drift":
            (tmp_path / "changed.py").write_text("# mine")
        clock.advance({"early": 2, "late": 20}.get(event, seconds))

    monkeypatch.setattr(quota, "sleep", sleep)
    result = runner.resume(paused.id, wait_seconds=10, max_resumes=2)
    assert stop.calls == 1
    if event == "drift":
        assert result.status == Status.FAILED and "Workspace changed" in result.error
    else:
        assert result == paused


def test_window_expires_during_retry(tmp_path, clock):
    state = WorkflowRunner(tmp_path, {Role.PRODUCT: Stop(2)}).start("demo", Settings())

    class Slow:
        def generate(self, request):
            clock.advance(5)
            raise ProviderTimeout("private")

    final = WorkflowRunner(tmp_path, {Role.PRODUCT: Slow()}).resume(
        state.id, wait_seconds=6, max_resumes=2
    )
    assert final.status == Status.INTERRUPTED and "expired" in final.error
    assert measure(final).usage.total.calls == 2
    assert "private" not in final.model_dump_json()


def test_restart_keeps_price_and_active_time_but_excludes_sleep(
    tmp_path, clock, monkeypatch
):
    active = [0]
    monkeypatch.setattr(budgets, "perf_counter", lambda: active[0])
    price = Price(
        provider="codex",
        model="gpt-example",
        version=1,
        source="https://example.org/synthetic",
        effective="2000-01-01",
        expires="2100-01-01",
        input=1,
        cached=0,
        creation=0,
        output=2,
    )
    usage = Usage(
        provider="codex",
        source="synthetic",
        models=["gpt-example"],
        input_tokens=2,
        cached_input_tokens=0,
        cache_creation_tokens=0,
        output_tokens=1,
    )

    class Measured(Mock):
        def generate(self, request):
            active[0] += 1
            if active[0] == 1:
                raise ProviderQuota(
                    QuotaNotice(
                        role=request.role,
                        provider="codex",
                        reset_at=clock.now() + timedelta(seconds=30),
                    ),
                    usage,
                )
            return ProviderResponse(content=super().generate(request), usage=usage)

    clients = {r: Measured() for r in Role}
    settings = Settings(
        pricing=[price], budget=Budget(max_seconds=3, max_cost_usd="1", max_tokens=10)
    )
    state = WorkflowRunner(tmp_path, clients).start(
        "demo", settings, ProviderName.CODEX
    )
    assert state.status == Status.QUOTA and state.telemetry.duration_seconds == 1
    result = WorkflowRunner(tmp_path, clients).resume(
        state.id, wait_seconds=40, max_resumes=1
    )
    data = measure(result)
    assert result.failure == "budget_exhausted" and "duration" in result.error
    assert (
        clock.elapsed == 30
        and data.duration_seconds == 3
        and data.usage.total.calls == 3
    )
    assert data.tokens == 9 and data.estimated_cost_usd == Decimal("0.000012")
    assert all(c.usage[0].price == price for c in data.agent_calls)


def test_window_expires_after_durable_reservation(tmp_path, clock, monkeypatch):
    stop = Stop(1)
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: stop})
    state = runner.start("demo", Settings())
    save = runner.store.checkpoint

    def persist(current):
        save(current)
        if current.telemetry.calls[-1].attempts[-1] == "reserved":
            clock.advance(10)

    monkeypatch.setattr(runner.store, "checkpoint", persist)
    result = runner.resume(state.id, wait_seconds=5, max_resumes=1)
    assert result.status == Status.INTERRUPTED and stop.calls == 1
    assert result.telemetry.calls[-1].attempts == ["interrupted"]
    assert measure(runner.store.load(state.id)).usage.total.calls == 2


@pytest.mark.parametrize(
    "budget,usage,reason",
    [
        (Budget(max_calls=1), None, "budget_exhausted"),
        (Budget(max_cost_usd="1"), None, "measurement_unavailable"),
        (Budget(max_tokens=10), None, "measurement_unavailable"),
        (
            Budget(max_tokens=10),
            Usage(provider="mock", source="synthetic", input_tokens=9, output_tokens=1),
            "budget_exhausted",
        ),
    ],
)
def test_budget_overrides_quota(tmp_path, clock, budget, usage, reason):
    stop = Stop(1, usage)
    runner = WorkflowRunner(tmp_path, {role: stop for role in Role})
    state = runner.start("demo", Settings(budget=budget))
    assert state.status == Status.FAILED and state.failure == reason and not state.quota
    assert state.telemetry.calls[0].attempts == ["quota_exhausted"]
    assert runner.resume(state.id, wait_seconds=10, max_resumes=1) == state
    assert (
        runner.resume(state.id).failure == reason
        and stop.calls == 1
        and clock.elapsed == 0
    )


@pytest.mark.parametrize(
    "change",
    [
        "step",
        "status",
        "role",
        "provider",
        "time",
        "missing",
        "duplicate",
        "usage",
        "offset",
        "approved",
    ],
)
def test_reject_inconsistent_checkpoint(tmp_path, change, clock):
    stop = Stop(3)
    runner = WorkflowRunner(tmp_path, {Role.PRODUCT: stop})
    state = runner.start("demo", Settings())
    path = runner.store.directory(state.id) / "state.json"
    data = json.loads(path.read_bytes())
    notice = data["quota"][0]
    if change == "step":
        data["step"] = "architect"
    if change == "status":
        data["status"] = "RUNNING"
    if change == "role":
        notice["role"] = "code_reviewer"
    if change == "provider":
        notice["provider"] = "codex"
    if change == "time":
        notice["reset_at"] = "2030-01-01T00:00:04Z"
    if change == "missing":
        data.pop("quota")
    if change == "duplicate":
        data["quota"].append(notice)
    if change == "usage":
        data["telemetry"]["calls"][0]["usage"] = []
    if change == "offset":
        data["quota_start"] = 1
    if change == "approved":
        data["approved_proposal"] = "unexpected"
    path.write_text(json.dumps(data))
    with pytest.raises((WorkspaceError, ValueError)):
        runner.resume(state.id, wait_seconds=5, max_resumes=1)
    assert stop.calls == 1 and clock.elapsed == 0
