"""Case observations for versioned WASI workflows. No project imports on the host."""

import tempfile
from pathlib import Path
from time import perf_counter

from devsquad.errors import SandboxTimeout, SquadError
from devsquad.models.testing import (
    Baseline,
    CaseEvidence,
    CaseOutcome,
    Evidence,
    Suite,
    TestPlan,
    TestReport,
)

from . import testing
from .workspace import check_text, digest, proposed_files

# Keep discovery and the profiling hook entirely inside the disposable guest.
PROGRAM = """
import contextlib, io, json, sys, unittest

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases = []

    def profile(self, frame, event, arg):
        if event != 'call':
            return
        code = frame.f_code
        if frame.f_globals.get('__name__') == 'unittest.case' and code.co_name.startswith('assert'):
            self.assertion = True
        path = code.co_filename
        if (path.startswith('/project/') and not path.startswith('/project/tests/')
                and code.co_name != '<module>'):
            self.source_call = True

    def counts(self):
        return (len(self.errors), len(self.failures) + len(self.unexpectedSuccesses),
                len(self.skipped) + len(self.expectedFailures))

    def startTest(self, test):
        super().startTest(test)
        self.before = self.counts()
        self.assertion = self.source_call = self.success = False
        sys.setprofile(self.profile)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.success = True

    def stopTest(self, test):
        sys.setprofile(None)
        super().stopTest(test)
        cls = type(test)
        if cls.__module__ == 'unittest.loader':
            return  # Failed imports are diagnostics, never actual project cases.
        for kind, old, new in zip(('error','failed','skipped'), self.before, self.counts()):
            if new > old:
                break
        else:
            if not self.success:
                raise RuntimeError('No result')
            kind = 'passed'
        self.cases.append(dict(module=cls.__module__,
                               name=cls.__qualname__ + '.' + test._testMethodName,
                               outcome=kind, assertion=self.assertion, source_call=self.source_call))

result = Result()
with contextlib.redirect_stdout(io.StringIO()):
    unittest.defaultTestLoader.discover('/project/tests', pattern='test_*.py').run(result)
def details(items):
    return [str(test) + ': ' + str(info)[-1000:] for test,info in items]
print(json.dumps(dict(
    cases=result.cases,
    failures=details(result.failures) + [str(t) for t in result.unexpectedSuccesses],
    errors=details(result.errors),
    skipped=details(result.skipped + result.expectedFailures)
)))
"""


def observe(files: dict[str, str], timeout: int) -> Suite:
    try:
        with tempfile.TemporaryDirectory() as directory:
            output = testing.sandbox(files, Path(directory), timeout, PROGRAM)
        suite = Suite.model_validate_json(output, strict=True)
        for case in suite.cases:
            check_text(case.identity)
            if case.path not in files or not all(
                part.isidentifier() for part in case.identity.split(".")
            ):
                raise ValueError
        for items in (suite.failures, suite.errors, suite.skipped):
            items[:] = [testing.diagnostic(m) for m in items]
        return suite
    except SandboxTimeout:
        raise
    except (SquadError, ValueError, TypeError, RuntimeError, OSError, ImportError):
        raise SquadError(
            "Test execution failed or produced invalid case evidence"
        ) from None


def baseline(files: dict[str, str], timeout: int) -> Baseline:
    started = perf_counter()
    suite = None
    if any(p.startswith("tests/") and Path(p).match("test_*.py") for p in files):
        suite = observe(files, timeout)
    return Baseline(
        revision=digest(files), seconds=perf_counter() - started, suite=suite
    )


def compare(
    suite: Suite,
    plan: TestPlan,
    owned: set[str],
    proposed: set[str],
    previous: dict[str, CaseOutcome],
) -> Evidence:
    cases = []
    modules = {Path(f.path).stem for f in plan.files}
    names: dict[str, list[str]] = {}
    for case in suite.cases:
        cases.append(
            CaseEvidence(
                **case.model_dump(),
                origin="proposed"
                if case.path in proposed
                else "earlier"
                if case.path in owned
                else "existing",
                before=previous.get(case.identity),
            )
        )
        if case.module in modules:
            for name in (case.identity, case.name):
                names.setdefault(name, []).append(case.identity)
    seen = {case.module for case in cases}
    ran = {case.identity for case in cases if case.outcome != "skipped"}
    return Evidence(
        cases=cases,
        missing=sorted(previous.keys() - {case.identity for case in cases}),
        undiscovered=[f.path for f in plan.files if Path(f.path).stem not in seen],
        linked_checks={
            i: names[check][0]
            for i, check in enumerate(plan.checks[:500], 1)
            if len(names.get(check, [])) == 1 and names[check][0] in ran
        },
    )


def inspect(
    repo: dict[str, str],
    plan: TestPlan,
    revision: str,
    timeout: int,
    owned: set[str],
    previous: dict[str, CaseOutcome],
) -> TestReport:
    report = TestReport(
        revision=revision, checks=plan.checks, bugs=plan.bugs, outcome="ERROR"
    )
    files = proposed_files(repo, plan.files)
    try:
        suite = observe(files, timeout)
    except SandboxTimeout:
        report.timed_out = True
        report.execution_error = "Test execution timed out"
        return report
    except SquadError as exc:
        report.execution_error = str(exc)
        return report
    evidence = compare(suite, plan, owned, files.keys() - repo.keys(), previous)
    report.evidence = evidence
    report.passed = sum(c.outcome == "passed" for c in suite.cases)
    report.failures = suite.failures
    report.errors = suite.errors
    report.skipped = [
        *suite.skipped,
        *(f"No tests discovered in {p}" for p in evidence.undiscovered),
        *(f"Previously observed test missing: {name}" for name in evidence.missing),
    ]
    testing.classify(report)
    return report
