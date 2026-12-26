"""Offline graph tests. The optional sandbox suite also exercises real guests."""

import json
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Budget, ProviderName, Settings
from devsquad.errors import (
    ProviderError,
    ProviderTimeout,
    SandboxTimeout,
    WorkspaceError,
)
from devsquad.evaluation import runner, verification
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.multi_module import MULTI_MODULE
from devsquad.evaluation.scoring import Outcome, compare, score, summarize
from devsquad.evaluation.storage import EvaluationStore
from devsquad.models.usage import ProviderResponse, Usage
from devsquad.providers.benchmark_mock import BenchmarkMock
from devsquad.providers.codex import Codex
from devsquad.tools import testing

TASK = BENCHMARKS["calculator"]


@pytest.fixture(autouse=True)
def scripted_guest(monkeypatch):
    monkeypatch.setattr(runner, "find_spec", lambda _: object())
    monkeypatch.setattr(
        testing,
        "sandbox",
        lambda *_: json.dumps(
            {
                "cases": [
                    {
                        "module": "test_smoke",
                        "name": "Smoke.test_example",
                        "outcome": "passed",
                        "assertion": True,
                        "source_call": True,
                    }
                ],
                "failures": [],
                "skipped": [],
                "errors": [],
            }
        ).encode(),
    )

    def guest(files, cwd, timeout, program, stdin):
        module, function, args = json.loads(stdin)
        task = next(t for t in BENCHMARKS.values() if t.module == module)
        if args == [7, "/", 2] and "//" in files[TASK.filename]:
            return b"3"
        return json.dumps(
            next(
                c.expected
                for group in task.criteria
                for c in group.cases
                if c.function == function and c.args == args
            )
        ).encode()

    monkeypatch.setattr(verification, "run_guest", guest)


def test_scoring_requires_exact_independent_evidence():
    good = runner.evaluate([TASK])
    bad = runner.evaluate([TASK], scenario="incorrect")
    a, b = good.results[0], bad.results[0]
    assert a.metrics.status == b.metrics.status == "COMPLETED"
    assert a.metrics.qa_failure_rate == b.metrics.qa_failure_rate == 0
    assert a.outcome == Outcome.SUCCESS and b.outcome == Outcome.INCORRECT
    assert b.metrics.acceptance_criteria_coverage == 2 / 3
    assert good.summary.first_attempt_success_rate == 1
    assert bad.summary.first_attempt_success_rate == 0
    assert summarize([a, b]).task_completion_rate == 0.5
    assert a.source_digest != b.source_digest
    assert compare(good, bad)[0].same_definition
    b.definition_digest = "changed"
    assert not compare(good, bad)[0].same_definition
    bad.results.clear()
    assert compare(good, bad)[0].second is None
    a.checks[-1] = a.checks[0]
    assert score(a, TASK) == (Outcome.INFRASTRUCTURE, None)
    a.checks.clear()
    assert score(a, TASK) == (Outcome.INFRASTRUCTURE, None)


def test_disposable_workspace_and_hidden_cases(tmp_path, monkeypatch):
    roots = []
    prompts = []
    original = runner.WorkflowRunner.start
    generate = BenchmarkMock.generate

    def capture(self, *args, **kwargs):
        roots.append(self.workspace.root)
        assert not self.workspace.snapshot()
        return original(self, *args, **kwargs)

    def inspect(self, request):
        prompts.append(request.render())
        return generate(self, request)

    monkeypatch.setattr(runner.WorkflowRunner, "start", capture)
    monkeypatch.setattr(BenchmarkMock, "generate", inspect)
    private = tmp_path / "calculator.py"
    private.write_text("local user work")
    command = ["benchmark", "run", TASK.id, "--mock", "-w", str(tmp_path)]
    for _ in range(2):
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 0, result.output
    assert len(set(roots)) == 2 and all(not p.exists() for p in roots)
    assert private.read_text() == "local user work"
    assert len(prompts) == 10
    for secret in ("local user work", "Signed addition and subtraction", "3.5"):
        assert not any(secret in p for p in prompts)
    assert not (tmp_path / ".devsquad" / "runs").exists()


@pytest.mark.parametrize(
    "error,outcome,retries",
    [
        (ProviderError("private diagnostic"), Outcome.PROVIDER, 0),
        (ProviderTimeout("timed out"), Outcome.TIMEOUT, 1),
        (KeyboardInterrupt(), Outcome.SKIPPED, 0),
    ],
)
def test_failure_classification(monkeypatch, error, outcome, retries):
    def fail(*_):
        raise error

    monkeypatch.setattr(BenchmarkMock, "generate", fail)
    report = runner.evaluate([TASK, BENCHMARKS["median"]])
    result = report.results[0]
    assert result.outcome == outcome and not result.checks
    assert (
        result.metrics.retries == retries
        and result.metrics.ticket_completion_rate is None
    )
    assert report.summary.acceptance_criteria_coverage is None
    assert "private diagnostic" not in report.model_dump_json()
    if outcome == Outcome.SKIPPED:
        assert report.results[1].started_at is None
        assert report.summary.task_completion_rate is None


def test_invalid_structure_exhausts_retries(monkeypatch):
    monkeypatch.setattr(BenchmarkMock, "generate", lambda *_: "{}")
    result = runner.evaluate([TASK]).results[0]
    assert result.outcome == Outcome.PROVIDER
    assert result.metrics.invalid_responses == 2
    assert result.metrics.retries == 1 and result.metrics.provider_errors == 0


def test_revision_exhaustion_requires_human(monkeypatch):
    monkeypatch.setattr(
        testing,
        "sandbox",
        lambda *_: (
            b'{"cases":[{"module":"test_smoke","name":"Smoke.test_example","outcome":"failed","assertion":true,"source_call":true}],"failures":["defect"],"errors":[],"skipped":[]}'
        ),
    )
    report = runner.evaluate([TASK])
    result = report.results[0]
    assert result.outcome == Outcome.HUMAN and result.metrics.revisions == 1
    assert result.metrics.intervention_required and not result.checks
    assert report.summary.human_intervention_rate == 1


@pytest.mark.parametrize(
    "error,outcome",
    [(SandboxTimeout(), Outcome.TIMEOUT), (OSError(), Outcome.INFRASTRUCTURE)],
)
def test_verification_stops_on_runtime_failure(monkeypatch, error, outcome):
    def fail(*_):
        raise error

    monkeypatch.setattr(verification, "run_guest", fail)
    result = runner.evaluate([TASK]).results[0]
    assert result.outcome == outcome and len(result.checks) == 1
    assert result.criteria_met is None


def test_missing_sandbox_stops_before_live_call(monkeypatch):
    monkeypatch.setattr(runner, "find_spec", lambda _: None)
    monkeypatch.setattr(
        runner.WorkflowRunner, "start", lambda *_: pytest.fail("live call")
    )
    report = runner.evaluate([TASK], ProviderName.CODEX)
    assert not report.simulated
    assert report.results[0].outcome == Outcome.INFRASTRUCTURE
    assert report.results[0].metrics is None


def test_offline_preflight_timeout_is_not_a_generation(monkeypatch):
    from devsquad.providers import diagnostics

    def timeout(*_):
        raise ProviderTimeout("Timed out")

    monkeypatch.setattr(diagnostics, "find_spec", lambda _: object())
    monkeypatch.setattr(Codex, "probe", timeout)
    monkeypatch.setattr(Codex, "generate", lambda *_: pytest.fail("live call"))
    report = runner.evaluate([TASK], ProviderName.CODEX)
    result = report.results[0]
    assert result.outcome == Outcome.TIMEOUT
    assert result.metrics.agent_calls == [] and result.metrics.retries == 0


def test_qa_failure_is_unavailable_not_zero(monkeypatch):
    monkeypatch.setattr(testing, "sandbox", lambda *_: b"bad data")
    result = runner.evaluate([TASK]).results[0]
    assert result.outcome == Outcome.INFRASTRUCTURE
    assert result.metrics.inspections[0].passed is None
    assert result.metrics.qa_failure_rate is None


def test_report_round_trip_and_path_validation(tmp_path):
    store = EvaluationStore(tmp_path)
    report = runner.evaluate([TASK])
    store.save(report)
    assert store.history() == [report]
    with pytest.raises(WorkspaceError):
        store.load("../other")
    store.path(report.id).write_text(
        report.model_dump_json().replace(report.id, "0" * 32)
    )
    with pytest.raises(WorkspaceError):
        store.load(report.id)


def test_saved_success_needs_complete_evidence(tmp_path):
    store = EvaluationStore(tmp_path)
    report = runner.evaluate([TASK])
    store.save(report)
    report.results[0].checks.pop()
    store.path(report.id).write_text(report.model_dump_json())
    with pytest.raises(WorkspaceError, match="evidence"):
        store.load(report.id)


def test_comparison_cannot_use_unsubstantiated_tokens(tmp_path):
    store = EvaluationStore(tmp_path)
    report = runner.evaluate([TASK])
    report.results[0].metrics.tokens = 123
    store.save(report)
    with pytest.raises(WorkspaceError, match="usage"):
        store.load(report.id)


def test_benchmark_cli_json_and_tables(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSQUAD_AGENTS__ARCHITECT__PROVIDER", "codex")

    def cli(*args, expected=0, rich=False):
        command = ["benchmark", *args]
        if args[0] != "list":
            command.extend(["-w", str(tmp_path)])
        if not rich:
            command.append("--json")
        result = CliRunner().invoke(app, command)
        assert result.exit_code == expected, (result.exception, result.output)
        return result.output if rich else json.loads(result.output)

    assert len(cli("list")) == len(BENCHMARKS)
    assert "calculator" in cli("list", rich=True)
    good = cli("run", "calculator")
    assert good["simulated"] and good["provider"] == "mock"
    assert good["schema_version"] == 3
    assert good["summary"]["efficiency"]["context"]["total"]["measured"] == 5
    bad = cli("run", "calculator", "--mock", "--scenario", "incorrect", expected=1)
    assert bad == cli("report", bad["id"])
    assert "mismatch" in cli("report", bad["id"], rich=True)
    assert [r["id"] for r in cli("history")] == [bad["id"], good["id"]]
    assert good["id"] in cli("history", rich=True)
    ids = good["id"], bad["id"]
    row = cli("compare", *ids)["benchmarks"][0]
    assert row["first"] == "success" and row["second"] == "incorrect"
    assert row["second_bytes"] - row["first_bytes"] == row["byte_change"] == 2
    assert row["relative_byte_change"] == 2 / row["first_bytes"]
    assert bad["summary"]["efficiency"]["bytes_per_success"] is None
    assert "SIMULATION" in cli("compare", *ids, rich=True)
    assert "error" in cli("run", "unknown", expected=1)
    assert "error" in cli("run", "--mock", "--provider", "codex", expected=1)
    assert "error" in cli(
        "run", "--provider", "codex", "--scenario", "incorrect", expected=1
    )
    assert "error" in cli("report", "../bad", expected=1)


def test_evaluation_budget_survives_task_boundaries(tmp_path):
    command = [
        "benchmark",
        "run",
        "--mock",
        "--max-calls",
        "6",
        "-w",
        str(tmp_path),
        "--json",
    ]
    result = CliRunner().invoke(app, command)
    assert result.exit_code == 1
    data = json.loads(result.output)
    report = EvaluationStore(tmp_path).load(data["id"])
    assert report.results[0].outcome == Outcome.SUCCESS
    assert report.results[1].metrics.usage.total.calls == 1
    assert all(r.outcome == Outcome.BUDGET for r in report.results[1:])
    assert report.summary.efficiency.budget_exhaustion_rate == 0.8
    assert (
        report.summary.efficiency.total.calls == 6
        and report.budget.remaining_calls == 0
    )
    assert report.summary.efficiency.tokens_per_success is None


def test_synthetic_efficiency_needs_success_and_complete_usage(monkeypatch, tmp_path):
    generate = BenchmarkMock.generate

    def measured(self, request):
        return ProviderResponse(
            content=generate(self, request),
            usage=Usage(
                provider="mock",
                source="synthetic",
                input_tokens=5,
                output_tokens=2,
                reported_cost_usd=Decimal("0.001"),
            ),
        )

    monkeypatch.setattr(BenchmarkMock, "generate", measured)
    priced = runner.evaluate(
        [TASK, BENCHMARKS["tasks"]],
        settings=Settings(evaluation_budget=Budget(max_tokens=42)),
    )
    assert priced.results[1].outcome == Outcome.BUDGET
    data = priced.summary.efficiency
    assert data.tokens_per_success == 42 and data.estimated_usd_per_success == Decimal(
        "0.006"
    )
    assert data.unsuccessful_tasks.tokens == 7 and data.total.synthetic == 6
    store = EvaluationStore(tmp_path)
    store.save(priced)
    assert store.load(priced.id) == priced
    bad = runner.evaluate([TASK], scenario="incorrect")
    assert bad.summary.efficiency.estimated_usd_per_success is None
    assert bad.summary.efficiency.tokens_per_success is None
    assert bad.summary.efficiency.unsuccessful_tasks.tokens == 35
    assert compare(priced, bad)[0].second_estimated_usd == Decimal("0.005")


def test_legacy_report_stays_unmeasured(tmp_path):
    report = runner.evaluate([TASK])
    store = EvaluationStore(tmp_path)
    store.save(report)
    raw = json.loads(store.path(report.id).read_bytes())
    del raw["schema_version"], raw["budget"], raw["duration_seconds"]
    summary = raw["summary"]
    del (
        summary["efficiency"],
        summary["outcomes"]["budget_exhausted"],
        summary["outcomes"]["measurement_unavailable"],
    )
    metrics = raw["results"][0]["metrics"]
    del metrics["usage"], metrics["budget"], metrics["failure"]
    for call in metrics["agent_calls"]:
        del call["usage"], call["ticket"], call["cycle"]
    store.path(report.id).write_text(json.dumps(raw))
    legacy = store.load(report.id)
    assert (
        legacy.summary.efficiency is None and legacy.results[0].metrics.tokens is None
    )
    assert legacy.summary.task_completion_rate == 1


def test_evaluation_duration_zero_stops_before_setup(monkeypatch):
    monkeypatch.setattr(
        runner.WorkflowRunner, "start", lambda *_: pytest.fail("unexpected workflow")
    )
    report = runner.evaluate(
        [TASK], settings=Settings(evaluation_budget=Budget(max_seconds=0))
    )
    assert report.results[0].outcome == Outcome.BUDGET
    assert report.summary.efficiency.total.calls == 0


def test_standard_request_bounds():
    # Measured upper bounds for the v1 standard fixtures. See docs/context-efficiency.md.
    limits = {
        "calculator": 15910,
        "validation": 15440,
        "tasks": 16839,
        "median": 16241,
        "refactor": 16452,
    }
    report = runner.evaluate(list(BENCHMARKS.values()))
    assert report.summary.task_completion_rate == 1
    for result in report.results:
        context = result.metrics.context
        assert context.total.attempts == context.total.measured == 5
        assert context.total.prompt.utf8_bytes <= limits[result.benchmark]
        assert context.total.prompt.source_references == 2
        assert context.by_ticket["TASK-1"].attempts == 3
        assert context.by_agent["product_manager"].prompt.repository_files == 0
        assert (
            result.verification_seconds >= 0
            and result.metrics.inspections[0].qa_seconds >= 0
        )
    efficiency = report.summary.efficiency
    assert efficiency.context.total.prompt.schema_bytes <= 24895
    assert efficiency.context.total.prompt.repository_files == 14
    assert efficiency.context.by_ticket == {}
    assert (
        efficiency.bytes_per_task
        == efficiency.bytes_per_success
        == efficiency.context.total.prompt.utf8_bytes / 5
    )
    assert efficiency.seconds_per_success == report.duration_seconds / 5
    assert efficiency.tokens_per_success is None
    assert TASK.feature not in report.model_dump_json()


def test_multi_cli_keeps_cases_private_and_records_all_sources(tmp_path, monkeypatch):
    seen = []
    generate = BenchmarkMock.generate
    task = MULTI_MODULE["shipping"]

    def observe(self, request):
        text = request.render()
        assert all(group.description not in text for group in task.criteria)
        assert "1734" not in text and "1234" not in text
        if hasattr(request.context, "repository"):
            assert request.context.repository.keys() == task.fixture.keys()
        seen.append(request.role)
        return generate(self, request)

    def guest(files, cwd, timeout, program, stdin):
        module, function, args = json.loads(stdin)
        if args == [0, True] and "if express" in files["delivery/fees.py"]:
            return b"400"
        case = next(
            c
            for group in task.criteria
            for c in group.cases
            if (group.module or task.module) == module
            and c.function == function
            and c.args == args
        )
        return json.dumps(case.expected).encode()

    monkeypatch.setattr(BenchmarkMock, "generate", observe)
    monkeypatch.setattr(verification, "run_guest", guest)
    cli = CliRunner()
    listing = cli.invoke(app, ["benchmark", "list", "--suite", "multi", "--json"])
    assert [row["id"] for row in json.loads(listing.output)] == list(MULTI_MODULE)
    assert "criteria" not in listing.output and "fixture" not in listing.output
    args = ["benchmark", "run", "--mock", "-w", str(tmp_path), "--json"]
    result = cli.invoke(app, [*args, "--suite", "multi", "--max-calls", "5"])
    assert result.exit_code == 1, result.output
    store = EvaluationStore(tmp_path)
    report = store.load(json.loads(result.output)["id"])
    good, blocked = report.results
    assert good.outcome == Outcome.SUCCESS and blocked.outcome == Outcome.BUDGET
    assert len(seen) == 5 and good.metrics.context.total.prompt.source_references == 4
    assert report.budget.remaining_calls == 0
    # Only the dependency differs. The digest must bind it as well as checkout.
    result = cli.invoke(app, [*args, "shipping", "--scenario", "incorrect"])
    assert result.exit_code == 1, result.output
    other = store.load(json.loads(result.output)["id"]).results[0]
    assert other.outcome == Outcome.INCORRECT
    assert good.definition_digest == other.definition_digest
    assert good.source_digest != other.source_digest
    assert cli.invoke(app, [*args, "shipping", "--suite", "multi"]).exit_code == 1


def test_context_policy_cli_report_and_benchmark_stop(tmp_path):
    cli = CliRunner()
    large = cli.invoke(app, ["benchmark", "list", "--suite", "large", "--json"])
    assert [b["id"] for b in json.loads(large.output)] == ["renewal", "recipients"]
    assert "criteria" not in large.output and "background" not in large.output
    args = [
        "benchmark",
        "run",
        "--mock",
        "-w",
        str(tmp_path),
        "--json",
        "--max-context-bytes",
    ]
    stopped = cli.invoke(app, [*args, "100", "--suite", "large"])
    assert stopped.exit_code == 1, stopped.output
    store = EvaluationStore(tmp_path)
    report = store.load(json.loads(stopped.output)["id"])
    assert report.summary.outcomes["context_limit"] == 2
    assert all(
        r.metrics.usage.total.calls == 1 and not r.checks for r in report.results
    )
    assert all("architect" in r.reason for r in report.results)
    assert report.context_policy.max_bytes == 100
    ok = cli.invoke(app, [*args, "4000", "calculator"])
    assert ok.exit_code == 0, ok.output
    raw = json.loads(ok.output)
    saved = store.load(raw["id"])
    baseline = runner.evaluate([TASK])
    assert compare(baseline, saved)[0].byte_change == 0
    raw["context_policy"]["max_bytes"] += 1
    store.path(saved.id).write_text(json.dumps(raw))
    with pytest.raises(WorkspaceError, match="context policy"):
        store.load(saved.id)


def test_inconsistent_context_rejected_and_v2_read_without_backfill(tmp_path):
    report = runner.evaluate([TASK])
    store = EvaluationStore(tmp_path)
    store.save(report)
    raw = json.loads(store.path(report.id).read_bytes())
    metrics = raw["results"][0]["metrics"]
    metrics["context"]["total"]["measured"] -= 1
    store.path(report.id).write_text(json.dumps(raw))
    with pytest.raises(WorkspaceError, match="usage"):
        store.load(report.id)

    raw["schema_version"] = 2
    del metrics["context"], raw["results"][0]["verification_seconds"]
    for inspection in metrics["inspections"]:
        del inspection["qa_seconds"]
    for call in metrics["agent_calls"]:
        del call["request"], call["traces"]
    for key in (
        "context",
        "bytes_per_task",
        "bytes_per_success",
        "seconds_per_success",
    ):
        del raw["summary"]["efficiency"][key]
    store.path(report.id).write_text(json.dumps(raw))
    before = store.path(report.id).read_bytes()
    legacy = store.load(report.id)
    assert store.path(report.id).read_bytes() == before
    assert legacy.summary.efficiency.context is None
    assert legacy.summary.efficiency.total == report.summary.efficiency.total
    (diff,) = compare(legacy, report)
    assert diff.first_bytes is diff.byte_change is diff.relative_byte_change is None
    assert diff.second_bytes > 0
