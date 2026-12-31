"""Optional runtime integration check. Run with uv run --extra qa pytest tests/sandbox_check.py."""

import pytest

from devsquad.models import testing
from devsquad.models.implementation import FileChange
from devsquad.tools.testing import execute


def test_real_sandbox_outcomes():
    tests = FileChange(
        path="tests/test_cases.py",
        content="""import unittest
from sample import double

class Cases(unittest.TestCase):
    def test_pass(self):
        print('stdout from project code')
        self.assertEqual(double(4), 8)

    def test_failure(self):
        self.assertEqual(double(4), 9)

    def test_error(self):
        raise RuntimeError('deliberate')

    @unittest.skip('demonstration')
    def test_skip(self):
        pass
""",
    )
    plan = testing.TestPlan(files=[tests], checks=["arithmetic"], bugs=[])
    report = execute(
        {tests.path: tests.content, "src/sample.py": "def double(x): return x*2"},
        plan,
        "revision",
        30,
        False,
    )
    assert report.execution_error is None
    assert report.outcome == "ERROR" and report.passed == 1
    assert len(report.failures) == len(report.errors) == len(report.skipped) == 1
    assert "AssertionError" in report.failures[0]
    assert "deliberate" in report.errors[0]
    assert "demonstration" in report.skipped[0]


def test_actual_failure_drives_a_fix(tmp_path):
    from devsquad.config.settings import ProviderName, Role, Settings
    from devsquad.orchestration.graph import WorkflowRunner
    from devsquad.orchestration.state import Status
    from devsquad.providers.mock import SOURCE, Mock

    class Developer(Mock):
        def generate(self, request):
            proposal = super().generate(request)
            if not request.context.feedback:
                return proposal.replace("value * 2", "value * 3")
            assert request.context.feedback[-1].report.failures
            return proposal

    # Force the live execution path while substituting every external provider.
    runner = WorkflowRunner(
        tmp_path,
        {role: Developer() if role == Role.DEVELOPER else Mock() for role in Role},
    )
    state = runner.start("Double numbers", Settings(), ProviderName.CODEX)
    assert state.status == Status.COMPLETED
    first, second = state.attempts
    assert len(first.report.failures) == 2
    assert second.report.passed == 2 and first.revision != second.revision
    assert (tmp_path / SOURCE.path).read_text() == SOURCE.content
    assert state.baseline.suite is None
    assert [c.origin for c in first.report.evidence.cases] == ["proposed"] * 2
    assert all(
        c.origin == "earlier" and c.before == "failed" and c.outcome == "passed"
        for c in second.report.evidence.cases
    )


def test_real_benchmarks_reject_bad_code_even_after_green_qa():
    from devsquad.evaluation.benchmarks import BENCHMARKS
    from devsquad.evaluation.runner import evaluate
    from devsquad.evaluation.scoring import Outcome

    tasks = list(BENCHMARKS.values())
    good = evaluate(tasks)
    bad = evaluate(tasks, scenario="incorrect")
    assert good.summary.task_completion_rate == 1
    assert good.summary.acceptance_criteria_coverage == 1
    assert bad.summary.task_completion_rate == 0
    for correct, broken in zip(good.results, bad.results, strict=True):
        assert correct.outcome == Outcome.SUCCESS
        assert broken.outcome == Outcome.INCORRECT
        assert broken.metrics.status == "COMPLETED"
        assert broken.metrics.inspections[0].passed == 1
        assert any(c.outcome == "mismatch" for c in broken.checks)


def test_guest_cannot_publish_its_own_verdict():
    from devsquad.evaluation.benchmarks import BENCHMARKS
    from devsquad.evaluation.verification import verify

    source = """
import os
assert set(os.listdir('/project')) == {'calculator.py'}
try:
    open('/project/grade.py', 'w').close()
except OSError:
    pass
else:
    raise AssertionError('unexpected writable mount')
print('{"passed": 100}')
def calculate(a, op, b):
    return 0
"""
    results = verify(BENCHMARKS["calculator"], {"calculator.py": source})
    assert all(c.outcome == "invalid_output" for c in results)


def test_real_package_regressions_survive_smoke_checks():
    from devsquad.evaluation.multi_module import MULTI_MODULE
    from devsquad.evaluation.runner import evaluate
    from devsquad.evaluation.scoring import Outcome

    tasks = list(MULTI_MODULE.values())
    good = evaluate(tasks)
    bad = evaluate(tasks, scenario="incorrect")
    for correct, broken in zip(good.results, bad.results, strict=True):
        assert correct.outcome == Outcome.SUCCESS and len(correct.checks) == 8
        assert broken.outcome == Outcome.INCORRECT
        assert correct.source_digest != broken.source_digest
        assert correct.definition_digest == broken.definition_digest
        for result in (correct, broken):
            assert result.metrics.status == "COMPLETED"
            assert result.metrics.qa_failure_rate == 0
            assert result.metrics.inspections[0].passed == 1
            assert result.metrics.context.total.attempts == 5
        assert {c.outcome for c in broken.checks} == {"passed", "mismatch"}
    assert [
        [i for i, check in enumerate(r.checks, 1) if check.outcome == "mismatch"]
        for r in bad.results
    ] == [[3, 7], [4, 6, 7]]


def test_real_package_guest_only_sees_declared_files():
    from devsquad.evaluation.multi_module import MULTI_MODULE
    from devsquad.evaluation.verification import verify

    task = MULTI_MODULE["shipping"]
    probe = """
import os
assert set(os.listdir('/project')) == {'delivery'}
assert set(os.listdir('/project/delivery')) == {'__init__.py', 'fees.py'}
try:
    open('/project/delivery/fees.py', 'w').close()
except OSError:
    pass
else:
    raise AssertionError('unexpected writable mount')
def postage(*args):
    return -1
"""
    files = task.starters | {
        "delivery/fees.py": probe,
        "delivery/other.py": "pass",
        "tests/test_smoke.py": "pass",
        "score.py": "pass",
    }
    results = verify(task, files)
    # The helper sees only delivery. Checkout guests also have store, tripping the probe.
    assert [c.outcome for c in results] == ["mismatch"] * 3 + ["guest_error"] * 5


def test_large_workspaces_preserve_evidence_and_detect_regressions(monkeypatch):
    from devsquad.config.settings import ContextPolicy, Role, Settings
    from devsquad.evaluation.large_workspace import LARGE_WORKSPACE
    from devsquad.evaluation.runner import evaluate
    from devsquad.evaluation.scoring import Outcome, compare
    from devsquad.providers.benchmark_mock import BenchmarkMock

    generate = BenchmarkMock.generate
    tasks = list(LARGE_WORKSPACE.values())
    observations = {}

    def observe(self, request):
        task = next(t for t in tasks if t.module == self.module)
        prompt = request.render()
        assert all(g.description not in prompt for g in task.criteria)
        assert "Straße" not in prompt and "STRASSE" not in prompt
        if request.role != Role.PRODUCT:
            paths = set(request.context.repository)
            assert task.filename in paths
            # Observe after selection. Never pass grading dependencies to the selector.
            evidence = task.targets | {"tests/test_existing.py"}
            assert len(evidence) == 7
            observations[task.id, request.role] = (len(paths), len(evidence & paths))
        return generate(self, request)

    monkeypatch.setattr(BenchmarkMock, "generate", observe)
    for scenario in ("standard", "incorrect"):
        observations.clear()
        full = evaluate(tasks, scenario=scenario)
        assert len(observations) == 8 and set(observations.values()) == {(51, 7)}
        observations.clear()
        selected = evaluate(
            tasks,
            scenario=scenario,
            settings=Settings(context_policy=ContextPolicy(max_bytes=3200)),
        )
        assert len(observations) == 8 and set(observations.values()) == {
            (9, 7),
            (10, 7),
        }
        # A larger limit can fit a competing direct caller before downstream files.
        observations.clear()
        larger = evaluate(
            tasks,
            scenario=scenario,
            settings=Settings(context_policy=ContextPolicy(max_bytes=4096)),
        )
        assert len(observations) == 8
        assert sum(count for _, count in observations.values()) == (
            50 if scenario == "standard" else 48
        )
        assert [r.checks for r in larger.results] == [r.checks for r in full.results]
        assert all(
            row.same_definition and row.byte_change < 0
            for row in compare(full, selected)
        )
        for before, after in zip(full.results, selected.results, strict=True):
            assert before.source_digest == after.source_digest
            assert before.checks == after.checks and len(after.checks) == 8
            for result in (before, after):
                assert result.metrics.inspections[0].passed == 2
                assert result.metrics.qa_failure_rate == 0
                if scenario == "standard":
                    assert (
                        result.outcome == Outcome.SUCCESS and result.criteria_met == 3
                    )
                else:
                    assert result.outcome == Outcome.INCORRECT
                    assert [
                        i
                        for i, c in enumerate(result.checks, 1)
                        if c.outcome == "mismatch"
                    ] == ([2, 5, 7] if result.benchmark == "renewal" else [4, 5, 7])
            for call in after.metrics.agent_calls:
                if call.role != Role.PRODUCT:
                    assert call.request.prompt.context_bytes <= 3200
                    assert call.request.selection.required_files == 1
                    assert (
                        call.request.selection.full_context_bytes
                        == before.metrics.context.by_agent[
                            call.role
                        ].prompt.context_bytes
                    )


def test_repeated_calculator_uses_independent_guests_and_one_budget(tmp_path):
    from devsquad.config.settings import Budget, Settings
    from devsquad.evaluation.benchmarks import BENCHMARKS
    from devsquad.evaluation.runner import evaluate
    from devsquad.evaluation.storage import EvaluationStore

    report = evaluate(
        [BENCHMARKS["calculator"]],
        scenario="incorrect",
        repeat=3,
        settings=Settings(evaluation_budget=Budget(max_calls=10)),
    )
    store = EvaluationStore(tmp_path)
    store.save(report)
    first, second, blocked = store.load(report.id).results
    assert first.metrics.run_id != second.metrics.run_id
    assert first.checks == second.checks and first.source_digest == second.source_digest
    assert blocked.outcome == "budget_exhausted" and blocked.metrics is None
    stats = report.summary.by_task["calculator"]
    assert stats.verified == stats.final_qa_passes == 2
    assert stats.cases_passed == 10 and stats.cases_checked == 12
    assert stats.outcomes == {"incorrect": 2, "budget_exhausted": 1}


def test_wasi_runs_tests_omitted_from_both_inspectors(tmp_path):
    from devsquad.config.settings import ContextPolicy, Role, Settings
    from devsquad.orchestration.graph import WorkflowRunner
    from devsquad.orchestration.state import Status
    from devsquad.providers.mock import Mock

    (tmp_path / "tests").mkdir()
    existing = "tests/test_existing.py"
    (tmp_path / existing).write_text(
        "import unittest\nfrom squad_demo import double\n"
        "class Existing(unittest.TestCase):\n"
        "    def test_existing(self): self.assertEqual(double(30),60)\n#" + "x" * 5000
    )

    class Inspector(Mock):
        def generate(self, request):
            assert existing not in request.context.repository
            assert request.context.snapshot_notice.omitted_files == 1
            return super().generate(request)

    runner = WorkflowRunner(
        tmp_path, {Role.REVIEW: Inspector(), Role.QA: Inspector()}, force_sandbox=True
    )
    state = runner.start("demo", Settings(context_policy=ContextPolicy(max_bytes=1800)))
    assert state.status == Status.COMPLETED
    assert state.attempts[0].report.passed == 3


def test_parcel_chain_revises_then_grades_only_final_behavior(monkeypatch):
    from devsquad.config.settings import ContextPolicy, Role, Settings
    from devsquad.evaluation import verification
    from devsquad.evaluation.chain import CHAIN
    from devsquad.evaluation.runner import evaluate
    from devsquad.providers.parcel_mock import ParcelMock

    task = CHAIN["parcels"]
    generate = ParcelMock.generate
    guest = verification.run_guest
    builds = []
    mounts = []

    def observe(self, request):
        text = request.render()
        assert all(g.description not in text for g in task.criteria)
        assert "[11,true]" not in text and "[0,true]" not in text
        if request.role == Role.DEVELOPER:
            builds.append(request.context)
        return generate(self, request)

    def inspect(files, cwd, timeout, program, stdin):
        mounts.append(set(files))
        assert "expected" not in program
        return guest(files, cwd, timeout, program, stdin)

    monkeypatch.setattr(verification, "run_guest", inspect)
    monkeypatch.setattr(ParcelMock, "generate", observe)
    for scenario in ("standard", "incorrect"):
        builds.clear()
        mounts.clear()
        report = evaluate(
            [task],
            scenario=scenario,
            settings=Settings(context_policy=ContextPolicy(max_bytes=3200)),
        )
        result = report.results[0]
        assert result.outcome == ("success" if scenario == "standard" else "incorrect")
        assert mounts == [task.required(g) for g in task.criteria for _ in g.cases]
        assert result.criteria_met == (5 if scenario == "standard" else 4)
        assert [
            i for i, c in enumerate(result.checks, 1) if c.outcome == "mismatch"
        ] == ([] if scenario == "standard" else [10])
        assert {c.outcome for c in result.checks} <= {"passed", "mismatch"}
        metrics = result.metrics
        assert metrics.tickets_completed == 4 and metrics.revisions == 1
        assert metrics.baseline_cases == 1 and metrics.baseline_failures == 0
        assert metrics.inspections[1].evidence.introduced == 1
        assert [
            (a.evidence.existing, a.evidence.earlier, a.evidence.proposed)
            for a in metrics.inspections
        ] == [(1, 0, 1), (1, 1, 1), (1, 2, 0), (1, 2, 1), (1, 3, 1)]
        assert metrics.retries == 0 and metrics.usage.total.calls == 17
        assert [(a.ticket, a.cycle, a.qa, a.passed) for a in metrics.inspections] == [
            ("zone", 0, "PASSED", 2),
            ("packing", 0, "FAILED", 2),
            ("packing", 1, "PASSED", 3),
            ("transport", 0, "PASSED", 4),
            ("quote", 0, "PASSED", 5),
        ]
        assert all(b.ticket.id == b.architecture.plan.ticket for b in builds)
        assert [len(b.feedback) for b in builds] == [0, 0, 1, 0, 0]
        assert "test_single" in builds[2].feedback[0].report.failures[0]
        assert builds[2].feedback[0].actions and builds[2].feedback[0].prior_files == [
            "packing.py"
        ]
        assert "units // 5" in builds[2].repository["packing.py"]
        assert "(units + 4)" in builds[3].repository["packing.py"]
        assert [p.ticket for p in builds[-1].prerequisites] == ["transport", "zone"]
        for item in builds[-1].prerequisites:
            assert item.files == sorted(
                [f"{item.ticket}.py", f"tests/test_{item.ticket}.py"]
            )
            assert set(item.files) <= builds[-1].repository.keys()
        final = next(
            c.request
            for c in metrics.agent_calls
            if c.ticket == "quote" and c.role == Role.DEVELOPER
        )
        assert (
            final.prompt.context_bytes <= 3200
            and final.prompt.field_bytes["prerequisites"] > 0
        )
        assert final.selection.included["prerequisite"] == 4
        for private in (
            "test_single",
            "tests/test_packing.py",
            "Keep public names",
            "units // 5",
        ):
            assert private not in metrics.model_dump_json()


@pytest.mark.parametrize("quota", [False, True])
def test_interrupted_parcel_revision_resumes_with_pending_approvals(tmp_path, quota):
    from devsquad.config.settings import Role, Settings
    from devsquad.errors import ProviderQuota
    from devsquad.evaluation.chain import CHAIN
    from devsquad.evaluation.metrics import measure
    from devsquad.models.usage import QuotaNotice
    from devsquad.orchestration.graph import WorkflowRunner
    from devsquad.orchestration.state import Status, Step
    from devsquad.providers.parcel_mock import ParcelMock

    task = CHAIN["parcels"]
    for path, content in task.starters.items():
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(content.encode())

    class Interrupt(ParcelMock):
        def generate(self, request):
            if request.role == Role.DEVELOPER and request.context.feedback:
                if quota:
                    raise ProviderQuota(QuotaNotice(role=request.role, provider="mock"))
                raise KeyboardInterrupt
            return super().generate(request)

    def runner(client):
        return WorkflowRunner(tmp_path, {r: client for r in Role}, force_sandbox=True)

    workflow = runner(Interrupt(False))
    state = workflow.start(
        task.feature, Settings(), allow_edits=True, review_changes=True
    )
    codes = []
    while state.status == Status.PENDING:
        code, _ = workflow.diff(state.id)
        codes.append(code)
        if state.step == Step.EVALUATE and state.current.id == "packing":
            assert state.attempts[-1].decision == "revise"
            assert workflow.resume(state.id) == state
        state = workflow.decide(state.id, code, approve=True)
    assert (
        state.status == (Status.QUOTA if quota else Status.INTERRUPTED)
        and state.step == Step.BUILD
        and state.cycle == 1
    )
    assert [t.status for t in state.tickets] == ["DONE", "IN_PROGRESS", "TODO", "TODO"]
    assert (
        state.attempts[-1].report.failures and state.attempts[-1].decision == "revise"
    )
    assert (tmp_path / "transport.py").read_text() == task.fixture["transport.py"]
    restarted = runner(ParcelMock(False))
    resumed = restarted.resume(state.id)
    while resumed.status == Status.PENDING:
        code, _ = restarted.diff(state.id)
        codes.append(code)
        resumed = restarted.decide(state.id, code, approve=True)
    assert resumed.status == Status.COMPLETED
    assert resumed.baseline == state.baseline and resumed.baseline is not None
    assert resumed.attempts[:2] == state.attempts
    assert measure(resumed).human_decisions == len(set(codes)) == len(codes) == 9
    assert measure(resumed).usage.total.calls == 18


def test_real_weak_execution_and_discovery():
    from devsquad.evaluation.metrics import counts
    from devsquad.tools import evidence

    tests = FileChange(
        path="tests/test_surface.py",
        content="""import unittest
from sample import double

class Cases(unittest.TestCase):
    def test_constant(self): self.assertTrue(True)
    def test_empty(self): pass
    def test_unused(self): double(3)
    def test_real(self): self.assertEqual(double(3), 6)
    @unittest.skip('later')
    def test_later(self): pass
    @unittest.expectedFailure
    def test_known(self): self.fail()
    def test_sub(self):
        for n in (1, 2):
            with self.subTest(n=n):
                self.assertEqual(double(n), 42)
""",
    )
    empty = FileChange(path="tests/test_empty.py", content="# no tests")
    plan = testing.TestPlan(
        files=[tests, empty], checks=["Cases.test_real", "Cases.test_unknown"], bugs=[]
    )
    repo = {"src/sample.py": "def double(n): return n*2"}
    report = evidence.inspect(repo, plan, "revision", 10, set(), {})
    assert report.outcome == "FAILED" and report.passed == 4
    assert len(report.failures) == 2 and len(report.skipped) == 3
    data = report.evidence
    assert data.undiscovered == [empty.path] and data.linked_checks == {
        1: "test_surface.Cases.test_real"
    }
    assert counts(data, 2).weak == 3
    assert {case.name for case in data.cases if case.weak} == {
        "Cases.test_empty",
        "Cases.test_unused",
        "Cases.test_constant",
    }
    assert {case.name for case in data.cases if case.outcome == "skipped"} == {
        "Cases.test_known",
        "Cases.test_later",
    }
    assert (
        evidence.inspect(
            repo,
            testing.TestPlan(files=[empty], checks=["claim"], bugs=[]),
            "revision",
            10,
            set(),
            {},
        ).outcome
        == "SKIPPED"
    )


def test_baseline_import_error_and_fixture_error_are_not_passing_cases():
    from devsquad.tools.evidence import baseline

    files = {
        "tests/test_import.py": "import missing_library",
        "tests/test_setup.py": """import unittest
class Broken(unittest.TestCase):
    @classmethod
    def setUpClass(cls): raise RuntimeError("unavailable")
    def test_value(self): pass
""",
    }
    initial = baseline(files, 10)
    assert len(initial.suite.errors) == 2 and not initial.suite.cases


def test_regression_probes_and_independent_cases(monkeypatch, tmp_path):
    from devsquad.evaluation import verification
    from devsquad.evaluation.regression import REGRESSION
    from devsquad.evaluation.runner import evaluate
    from devsquad.evaluation.storage import EvaluationStore
    from devsquad.providers.benchmark_mock import BenchmarkMock
    from devsquad.tools import testing as executor

    tasks = list(REGRESSION.values())
    generate = BenchmarkMock.generate
    run = verification.run_guest
    sandbox = executor.sandbox
    seen = []
    mounts = []

    def prompt(self, request):
        text = request.render()
        assert all(g.description not in text for t in tasks for g in t.criteria)
        assert "[17,5]" not in text and "[41,46,19,41]" not in text
        return generate(self, request)

    def guest(files, cwd, timeout, program, stdin):
        assert "expected" not in program
        mounts.append(set(files))
        return run(files, cwd, timeout, program, stdin)

    def observe(files, cwd, timeout, program):
        assert not list(cwd.iterdir())
        assert set(files) <= set().union(
            *(t.starters for t in tasks), {"tests/test_smoke.py"}
        )
        seen.append((cwd, timeout, files.copy()))
        return sandbox(files, cwd, timeout, program)

    monkeypatch.setattr(BenchmarkMock, "generate", prompt)
    monkeypatch.setattr(verification, "run_guest", guest)
    monkeypatch.setattr(executor, "sandbox", observe)
    store = EvaluationStore(tmp_path)
    for scenario in ("standard", "incorrect"):
        seen.clear()
        mounts.clear()
        report = evaluate(tasks, scenario=scenario)
        store.save(report)
        assert store.load(report.id) == report
        assert len({d for d, _, _ in seen}) == len(seen) == 8
        assert all(not d.exists() for d, _, _ in seen)
        assert mounts == [
            t.required(g) for t in tasks for g in t.criteria for _ in g.cases
        ]
        assert report.results[0].metrics.inspections[0].evidence.recovered == 1
        for i, (task, result) in enumerate(zip(tasks, report.results, strict=True)):
            original, control, first, second = seen[i * 4 : i * 4 + 4]
            assert original[2] == task.starters
            for variant in (first, second):
                assert variant[1] == 5 and variant[2].keys() == control[2].keys()
                assert {p for p, v in variant[2].items() if v != control[2][p]} == {
                    task.filename
                }
            assert [p.outcome for p in result.probes] == ["killed", "survived"]
            inspection = result.metrics.inspections[0]
            assert inspection.qa == "PASSED" and inspection.passed == 2
            assert (
                inspection.evidence.weak == 0 and inspection.evidence.linked_checks == 1
            )
            assert inspection.evidence.proposed == inspection.evidence.existing == 1
            assert result.outcome == (
                "success" if scenario == "standard" else "incorrect"
            )
            assert result.criteria_met == (3 if scenario == "standard" else 1)
            assert [
                j for j, c in enumerate(result.checks, 1) if c.outcome == "mismatch"
            ] == ([] if scenario == "standard" else [[4, 5, 6, 7], [4, 7]][i])
            assert all(c.outcome in ("passed", "mismatch") for c in result.checks)
            assert (
                "test_integer" not in result.model_dump_json()
                and "test_smoke.py" not in result.model_dump_json()
            )
