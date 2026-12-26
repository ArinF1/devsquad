"""Run one fixed unittest command. No provider-supplied shell or test command."""

import json
import subprocess
import sys
import tempfile
from importlib import import_module
from pathlib import Path

from devsquad.errors import SandboxTimeout, SquadError
from devsquad.models.testing import TestPlan, TestReport
from devsquad.providers.mock import SOURCE, TEST

from .workspace import check_text, safe_child

# The guest receives a read-only copy of Python files, never the workspace.
RUNNER = """
import contextlib, io, json, unittest
class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.modules = set()
        self.passed = 0

    def startTest(self, test):
        super().startTest(test)
        self.modules.add(type(test).__module__)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1

result = Result()
with contextlib.redirect_stdout(io.StringIO()):
    load_suite().run(result)
def details(items):
    return [str(test) + ': ' + str(info)[-1000:] for test,info in items]
print(json.dumps(dict(
    passed=result.passed, modules=sorted(result.modules),
    failures=details(result.failures) + [str(t) for t in result.unexpectedSuccesses],
    errors=details(result.errors),
    skipped=details(result.skipped + result.expectedFailures)
)))
"""

GUEST = (
    """
def load_suite():
    return unittest.defaultTestLoader.discover('/project/tests', pattern='test_*.py')
"""
    + RUNNER
)


def demo(files: dict[str, str], cwd: Path, timeout: int) -> bytes:
    if files.get(SOURCE.path) != SOURCE.content or files.get(TEST.path) != TEST.content:
        raise SquadError("Mock QA only runs the bundled demo")
    # Only package constants reach the host interpreter, even on resume.
    code = SOURCE.content + TEST.content.replace("from squad_demo import double", "")
    code += "\ndef load_suite(): return unittest.defaultTestLoader.loadTestsFromTestCase(DoubleTests)\n"
    return subprocess.run(
        [sys.executable, "-I", "-S", "-c", code + RUNNER],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=timeout,
    ).stdout


class GuestError(SquadError):
    """The guest ran but exited abnormally or exceeded its output limit."""


def run_guest(
    files: dict[str, str],
    cwd: Path,
    timeout: int,
    program: str,
    stdin: bytes | None = None,
) -> bytes:
    try:
        wasi = import_module("wasi_python")
    except ImportError:
        raise SquadError("Install the qa extra with uv sync --extra qa") from None
    for name, content in files.items():
        if name.endswith(".py"):
            path = safe_child(cwd, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
    result = wasi.run(
        ["-c", program],
        stdin=stdin,
        grants=[wasi.Grant(cwd, "/project")],
        import_path=["/project", "/project/src"],
        deadline_s=timeout,
        output_bytes=64000,
    )
    if result.trapped == "deadline":
        raise SandboxTimeout("Sandbox deadline exceeded")
    if result.exit_code != 0 or result.trapped or result.truncated:
        raise GuestError("Sandbox command failed or exceeded its limits")
    return bytes(result.stdout)


def sandbox(
    files: dict[str, str], cwd: Path, timeout: int, program: str = GUEST
) -> bytes:
    return run_guest(files, cwd, timeout, program)


def classify(report: TestReport) -> None:
    if report.errors:
        report.outcome = "ERROR"
    elif report.failures or report.bugs:
        report.outcome = "FAILED"
    elif report.skipped or not report.passed:
        report.outcome = "SKIPPED"
    else:
        report.outcome = "PASSED"


def execute(
    files: dict[str, str], plan: TestPlan, revision: str, timeout: int, simulated: bool
) -> TestReport:
    report = TestReport(
        revision=revision,
        checks=plan.checks,
        bugs=plan.bugs,
        outcome="ERROR",
        simulated=simulated,
    )
    try:
        with tempfile.TemporaryDirectory() as directory:
            runner = demo if simulated else sandbox
            output = runner(files, Path(directory), timeout)
        data = json.loads(output)
        for key in ("errors", "failures", "skipped"):
            messages = data[key]
            if not isinstance(messages, list) or not all(
                isinstance(item, str) for item in messages
            ):
                raise ValueError
            setattr(
                report,
                key,
                [diagnostic(m) for m in messages],
            )
        if type(data["passed"]) is not int or data["passed"] < 0:
            raise ValueError
        report.passed = data["passed"]
        if not simulated:
            discovered = set(data["modules"])
            for change in plan.files:
                if Path(change.path).stem not in discovered:
                    report.skipped.append(f"No tests discovered in {change.path}")
        classify(report)
    except (SandboxTimeout, subprocess.TimeoutExpired):
        report.timed_out = True
        report.execution_error = "Test execution timed out"
    except SquadError as exc:
        report.execution_error = str(exc)
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
        OSError,
    ):
        report.execution_error = "Test execution failed or produced invalid results"
    return report


def diagnostic(message: str) -> str:
    try:
        check_text(message)
    except SquadError:
        return "Sensitive diagnostic withheld"
    return message
