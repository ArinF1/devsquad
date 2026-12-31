"""All provider and guest responses in these trials are synthetic."""

import json
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Budget, Role, Settings
from devsquad.errors import (
    ProviderError,
    ProviderQuota,
    ProviderTimeout,
    WorkspaceError,
)
from devsquad.evaluation import runner
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.scoring import Outcome, compare
from devsquad.evaluation.storage import EvaluationStore
from devsquad.models.usage import ProviderResponse, QuotaNotice, Usage
from devsquad.providers.benchmark_mock import BenchmarkMock
from devsquad.providers.claude_code import ClaudeCode
from devsquad.providers.codex import Codex

TASK = BENCHMARKS["calculator"]
pytestmark = pytest.mark.usefixtures("scripted_guest")


def test_repeat_groups_match_rounds_and_recheck_saved_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSQUAD_AGENTS__ARCHITECT__PROVIDER", "codex")
    store = EvaluationStore(tmp_path)
    cli = CliRunner()

    def invoke(*args, code=0, rich=False):
        result = cli.invoke(
            app,
            ["benchmark", *args, "-w", str(tmp_path), *([] if rich else ["--json"])],
        )
        assert result.exit_code == code, (result.exception, result.output)
        return result.output if rich else json.loads(result.output)

    good = invoke("run", "calculator", "--repeat", "2", "--max-calls", "10")
    bad = invoke(
        "run",
        "calculator",
        "--mock",
        "--scenario",
        "incorrect",
        "--repeat",
        "3",
        code=1,
    )
    assert good["schema_version"] == 4 and good["trials"]["repetitions"] == 2
    assert (
        set(good["trials"]["providers"].values()) == {"mock"}
        and good["trials"]["codex"] is None
    )
    assert good["summary"]["efficiency"]["total"]["calls"] == 10
    assert [r["repetition"] for r in good["results"]] == [1, 2]
    assert len({r["metrics"]["run_id"] for r in good["results"]}) == 2
    assert good == invoke("report", good["id"])
    assert "calculator #2" in invoke("report", good["id"], rich=True)
    stats = bad["summary"]["by_task"]["calculator"]
    assert stats["success"] == {"mean": 0, "measured": 3, "sample_variance": 0}
    assert stats["criteria_met"] == 6 and stats["criteria_checked"] == 9
    assert stats["cases_passed"] == 15 and stats["cases_checked"] == 18
    assert stats["evidence_reports"] == stats["final_qa_passes"] == 3
    assert stats["usage"]["tokens"] is stats["usage"]["estimated_cost_usd"] is None
    assert (
        stats["tokens"]["measured"] == 0 and stats["workflow_seconds"]["measured"] == 3
    )
    diff = invoke("compare", good["id"], bad["id"])
    assert [row["byte_change"] for row in diff["benchmarks"]] == [2, 2, None]
    assert [row["repetition"] for row in diff["benchmarks"]] == [1, 2, 3]
    assert "calculator #3" in invoke("compare", good["id"], bad["id"], rich=True)
    assert len(invoke("history")) == 2
    legacy = runner.evaluate([TASK])
    assert [d.byte_change for d in compare(legacy, store.load(bad["id"]))] == [
        2,
        None,
        None,
    ]
    assert "repetition" not in legacy.results[0].model_dump()
    for path, value in [
        (["results", 1, "repetition"], 1),
        (["results", 1, "definition_digest"], "changed"),
        (["results", 1, "metrics", "run_id"], good["results"][0]["metrics"]["run_id"]),
        (["trials", "providers", "architect"], "codex"),
        (["trials", "workflow_budget", "max_calls"], 1),
        (["summary", "by_task", "calculator", "verified"], 0),
    ]:
        raw = json.loads(json.dumps(good))
        node = raw
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        store.path(good["id"]).write_text(json.dumps(raw))
        with pytest.raises(WorkspaceError):
            store.load(good["id"])


@pytest.mark.parametrize("repeat", [0, -1, 11, True])
def test_repeat_bound_precedes_work(repeat, monkeypatch):
    monkeypatch.setattr(
        runner.WorkflowRunner, "start", lambda *_: pytest.fail("unexpected workflow")
    )
    with pytest.raises(ValueError):
        runner.evaluate([TASK], repeat=repeat)


def test_repeat_budget_counts_retries_and_parallel_inspection(tmp_path, monkeypatch):
    generate = BenchmarkMock.generate
    calls = []

    def retry(self, request):
        calls.append(request.role)
        return "{}" if len(calls) == 1 else generate(self, request)

    monkeypatch.setattr(BenchmarkMock, "generate", retry)
    report = runner.evaluate(
        [TASK], repeat=3, settings=Settings(evaluation_budget=Budget(max_calls=10))
    )
    first, second, third = report.results
    assert first.outcome == Outcome.SUCCESS and first.metrics.retries == 1
    assert second.outcome == Outcome.BUDGET and second.metrics.usage.total.calls == 4
    assert third.outcome == Outcome.SKIPPED and third.started_at is None
    assert len(calls) == 10 and report.budget.remaining_calls == 0
    stats = report.summary.by_task[TASK.id]
    assert stats.attempted == 2 and stats.verified == 1 and stats.retries.mean == 0.5
    assert stats.success.mean == stats.success.sample_variance == 0.5
    assert stats.first_attempt_success_rate == 0.5 and stats.usage.invalid == 1
    store = EvaluationStore(tmp_path)
    store.save(report)
    assert store.load(report.id) == report and len(calls) == 10


@pytest.mark.parametrize(
    "failure,outcome,count",
    [
        (KeyboardInterrupt(), Outcome.SKIPPED, 1),
        (ProviderError("Provider cancelled"), Outcome.PROVIDER, 1),
        (ProviderTimeout("private"), Outcome.TIMEOUT, 2),
        ("{", Outcome.PROVIDER, 2),
    ],
)
def test_repeat_stops_after_failure_and_preserves_partial_results(
    monkeypatch, tmp_path, failure, outcome, count
):
    generate = BenchmarkMock.generate
    calls = []

    def broken(self, request):
        calls.append(request.role)
        if len(calls) <= 5:
            return generate(self, request)
        if isinstance(failure, str):
            return failure
        raise failure

    monkeypatch.setattr(BenchmarkMock, "generate", broken)
    report = runner.evaluate([TASK, BENCHMARKS["tasks"]], repeat=2)
    assert [(r.benchmark, r.repetition) for r in report.results] == [
        ("calculator", 1),
        ("tasks", 1),
        ("calculator", 2),
        ("tasks", 2),
    ]
    assert [r.outcome for r in report.results] == [
        Outcome.SUCCESS,
        outcome,
        Outcome.SKIPPED,
        Outcome.SKIPPED,
    ]
    assert len(calls) == report.summary.efficiency.total.calls == 5 + count
    stats = report.summary.by_task["tasks"]
    assert (
        stats.verified == 0
        and stats.criteria_checked == 0
        and stats.success.sample_variance is None
    )
    assert "private" not in report.model_dump_json()
    store = EvaluationStore(tmp_path)
    store.save(report)
    assert store.load(report.id) == report and len(calls) == 5 + count


@pytest.mark.parametrize("missing", [False, True])
def test_repeated_cost_limit_with_partial_measurements(monkeypatch, missing):
    generate = BenchmarkMock.generate
    calls = []

    def synthetic(self, request):
        calls.append(request.role)
        response = generate(self, request)
        if missing and len(calls) == 6:
            return response
        return ProviderResponse(
            content=response,
            usage=Usage(
                provider="mock",
                source="synthetic",
                input_tokens=2,
                output_tokens=3,
                reported_cost_usd="0.01",
            ),
        )

    monkeypatch.setattr(BenchmarkMock, "generate", synthetic)
    report = runner.evaluate(
        [TASK],
        repeat=3,
        settings=Settings(evaluation_budget=Budget(max_cost_usd="0.06")),
    )
    stats = report.summary.by_task[TASK.id]
    assert report.results[1].outcome == (
        Outcome.UNAVAILABLE if missing else Outcome.BUDGET
    )
    assert stats.usage.calls == len(calls) == 6
    assert stats.tokens.measured == (1 if missing else 2)
    assert stats.usage.observed_cost_usd == Decimal("0.05" if missing else "0.06")
    assert stats.usage.estimated_cost_usd == (None if missing else Decimal("0.06"))


@pytest.mark.parametrize("repeat", [None, 2])
def test_quota_stops_evaluation_without_resumable_workspace(
    tmp_path, monkeypatch, repeat
):
    def exhausted(self, request):
        raise ProviderQuota(QuotaNotice(role=request.role, provider="mock"))

    monkeypatch.setattr(BenchmarkMock, "generate", exhausted)
    report = runner.evaluate([TASK, BENCHMARKS["tasks"]], repeat=repeat)
    assert report.schema_version == (4 if repeat else 3)
    first, *rest = report.results
    assert first.outcome == Outcome.PROVIDER and first.metrics.status == "FAILED"
    assert first.metrics.agent_calls[0].attempts == ["quota_exhausted"]
    assert all(r.outcome == Outcome.SKIPPED and r.started_at is None for r in rest)
    assert report.summary.efficiency.total.calls == 1
    store = EvaluationStore(tmp_path)
    store.save(report)
    assert store.load(report.id) == report


def test_evaluation_clock_spans_rounds(monkeypatch):
    from devsquad import budgets

    clock = [0.0]
    monkeypatch.setattr(budgets, "perf_counter", lambda: clock[0])
    generate = BenchmarkMock.generate

    def timed(self, request):
        clock[0] += 1
        return generate(self, request)

    monkeypatch.setattr(BenchmarkMock, "generate", timed)
    report = runner.evaluate(
        [TASK], repeat=2, settings=Settings(evaluation_budget=Budget(max_seconds=6))
    )
    first, second = report.results
    assert first.outcome == Outcome.SUCCESS and second.outcome == Outcome.BUDGET
    assert report.duration_seconds == 6 and report.budget.remaining_seconds == 0
    assert second.metrics.usage.total.calls == 1


def mixed_config(tmp_path):
    path = tmp_path / "trial.toml"
    path.write_text(
        '[codex]\nmodel="gpt-example"\nreasoning_effort="low"\n'
        + "".join(
            f'[agents.{role}]\nprovider="{("codex" if role in (Role.DEVELOPER, Role.QA) else "claude_code")}"\n'
            for role in Role
        )
    )
    return path


def test_mixed_preview_never_probes_or_uses_implicit_roles(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected provider access")

    for adapter in (Codex, ClaudeCode):
        monkeypatch.setattr(adapter, "probe", forbidden)
        monkeypatch.setattr(adapter, "generate", forbidden)
    config = mixed_config(tmp_path)
    cli = CliRunner()

    def invoke(*args, code=1):
        res = cli.invoke(
            app,
            ["benchmark", "run", "calculator", "--json", "-w", str(tmp_path), *args],
        )
        assert res.exit_code == code, res.output
        return json.loads(res.output)

    args = ["--config", str(config)]
    preview = invoke(*args, "--dry-run", "--mixed", "--repeat", "2", code=0)
    assert (
        preview["dry_run"] and preview["trials"]["providers"]["qa_engineer"] == "codex"
    )
    assert preview["trials"]["codex"]["model"] == "gpt-example"
    assert preview["missing_trial_limits"] == [
        "max_calls",
        "max_seconds",
        "max_cost_usd",
    ]
    assert preview["active_codex_prices"] == 0
    assert preview["tasks"][0]["workflow"]["retries"] == 1
    assert "criteria" not in json.dumps(preview) and TASK.feature not in json.dumps(
        preview
    )
    for extra in ([], ["--mock"]):
        default = invoke(*args, *extra, "--dry-run", code=0)
        assert set(default["trials"]["providers"].values()) == {"mock"}
    for selection in (["--mixed"], ["--provider", "codex", "--repeat", "2"]):
        assert "limits" in invoke(*args, *selection)["error"]
    for extra in (["--mock"], ["--provider", "codex"], ["--scenario", "incorrect"]):
        assert "error" in invoke(*args, "--mixed", "--dry-run", *extra)
    assert "error" in invoke("--mixed", "--dry-run")
    assert "error" in invoke("--repeat", "0")
    original = config.read_text()
    for incomplete in (
        original.split("[agents.code_reviewer]")[0],
        original.replace('provider="codex"', 'provider="mock"'),
        original.replace('"claude_code"', '"codex"'),
    ):
        config.write_text(incomplete)
        monkeypatch.setenv("DEVSQUAD_AGENTS__CODE_REVIEWER__PROVIDER", "claude_code")
        assert "error" in invoke(*args, "--mixed", "--dry-run")
    assert not (tmp_path / ".devsquad").exists()


@pytest.mark.parametrize("stale", [True, False])
def test_mixed_dispatch_uses_only_selected_options_and_active_prices(
    tmp_path, monkeypatch, stale
):
    from devsquad.providers import diagnostics, process

    config = mixed_config(tmp_path)
    with config.open("a") as out:
        out.write(f"""
[[pricing]]
version=1
provider="codex"
model="gpt-example"
source="https://example.org/synthetic"
effective=2000-01-01
expires={2001 if stale else 2100}-01-01
input=1
output=2
cached=0
creation=0
""")
    monkeypatch.setattr(diagnostics, "find_spec", lambda _: object())

    def probe(self):
        self.structured = True
        return "1.2.3"

    for adapter in (Codex, ClaudeCode):
        monkeypatch.setattr(adapter, "probe", probe)

    def respond(self, request):
        calls.append((request.role, self.name))
        text = BenchmarkMock(TASK.id, TASK.module, TASK.feature, False).generate(
            request
        )
        if isinstance(self, Codex):
            assert (
                self.options.model == "gpt-example"
                and self.options.reasoning_effort == "low"
            )
            return self.parse(
                "\n".join(
                    map(
                        json.dumps,
                        [
                            {"type": "turn.started", "model": "gpt-example"},
                            {
                                "type": "item.completed",
                                "item": {"type": "agent_message", "text": text},
                            },
                            {
                                "type": "turn.completed",
                                "usage": {
                                    "input_tokens": 10,
                                    "output_tokens": 5,
                                    "cached_input_tokens": 0,
                                    "cache_write_input_tokens": 0,
                                },
                            },
                        ],
                    )
                )
            )
        assert request.trace.requested is None
        return self.parse(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": text,
                    "total_cost_usd": 0.001,
                }
            )
        )

    calls = []
    monkeypatch.setattr(process.CLIProvider, "generate", respond)
    result = CliRunner().invoke(
        app,
        [
            "benchmark",
            "run",
            "calculator",
            "--mixed",
            "--repeat",
            "2",
            "--config",
            str(config),
            "--max-cost-usd",
            "1",
            "--max-calls",
            "10",
            "--max-seconds",
            "60",
            "--json",
            "-w",
            str(tmp_path),
        ],
    )
    assert result.exit_code == int(stale), result.output
    report = EvaluationStore(tmp_path).load(json.loads(result.output)["id"])
    assert report.provider == "mixed" and report.trials.pricing_digest
    if stale:
        assert not calls and report.results[0].outcome == Outcome.UNAVAILABLE
        assert report.results[1].outcome == Outcome.SKIPPED
        return
    assert len(calls) == 10 and {r for r, p in calls if p == "codex"} == {
        Role.QA,
        Role.DEVELOPER,
    }
    assert report.summary.efficiency.total.estimated_cost_usd == Decimal("0.00608")
    assert report.summary.efficiency.total.tokens is None
    assert report.summary.efficiency.total.observed_tokens == 60
    assert report.summary.by_task[TASK.id].verified == 2
    assert report.results[0].metrics.usage.by_provider["codex"].calls == 2
    store = EvaluationStore(tmp_path)
    report.trials.codex.model = "gpt-other"
    store.save(report)
    with pytest.raises(WorkspaceError, match="attribution"):
        store.load(report.id)
