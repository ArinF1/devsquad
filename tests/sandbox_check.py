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
