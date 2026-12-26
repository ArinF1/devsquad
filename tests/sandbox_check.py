"""Optional runtime integration check. Run with uv run --extra qa pytest tests/sandbox_check.py."""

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


def test_interrupted_parcel_revision_resumes_with_pending_approvals(tmp_path):
    from devsquad.config.settings import Role, Settings
    from devsquad.evaluation.chain import CHAIN
    from devsquad.evaluation.metrics import measure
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
        state.status == Status.INTERRUPTED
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
    assert resumed.attempts[:2] == state.attempts
    assert measure(resumed).human_decisions == len(set(codes)) == len(codes) == 9
    assert measure(resumed).usage.total.calls == 18
