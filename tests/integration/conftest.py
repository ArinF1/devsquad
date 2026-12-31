"""Shared scripted QA and independent guest for offline evaluation tests."""

import json

import pytest

from devsquad.evaluation import runner, verification
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.tools import testing


@pytest.fixture
def scripted_guest(monkeypatch):
    calculator = BENCHMARKS["calculator"]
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
        if args == [7, "/", 2] and "//" in files[calculator.filename]:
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
