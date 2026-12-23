"""Offline graph tests. The optional sandbox suite also exercises real guests."""

import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import ProviderName
from devsquad.errors import (
    ProviderError,
    ProviderTimeout,
    SandboxTimeout,
    WorkspaceError,
)
from devsquad.evaluation import runner, verification
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.scoring import Outcome, compare, score, summarize
from devsquad.evaluation.storage import EvaluationStore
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
                "passed": 1,
                "failures": [],
                "skipped": [],
                "errors": [],
                "modules": ["test_smoke"],
            }
        ).encode(),
    )

    def guest(files, cwd, timeout, program, stdin):
        _, _, args = json.loads(stdin)
        if args == [7, "/", 2] and "//" in files[TASK.filename]:
            return b"3"
        return json.dumps(
            next(
                c.expected
                for group in TASK.criteria
                for c in group.cases
                if c.args == args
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
            b'{"passed":0,"failures":["defect"],"errors":[],"skipped":[],"modules":["test_smoke"]}'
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
    bad = cli("run", "calculator", "--mock", "--scenario", "incorrect", expected=1)
    assert bad == cli("report", bad["id"])
    assert "mismatch" in cli("report", bad["id"], rich=True)
    assert [r["id"] for r in cli("history")] == [bad["id"], good["id"]]
    assert good["id"] in cli("history", rich=True)
    ids = good["id"], bad["id"]
    row = cli("compare", *ids)["benchmarks"][0]
    assert row["first"] == "success" and row["second"] == "incorrect"
    assert "SIMULATION" in cli("compare", *ids, rich=True)
    assert "error" in cli("run", "unknown", expected=1)
    assert "error" in cli("run", "--mock", "--provider", "codex", expected=1)
    assert "error" in cli(
        "run", "--provider", "codex", "--scenario", "incorrect", expected=1
    )
    assert "error" in cli("report", "../bad", expected=1)
