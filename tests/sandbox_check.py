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
