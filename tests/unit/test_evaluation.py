import json

import pytest
from pydantic import ValidationError

from devsquad.errors import SandboxTimeout
from devsquad.evaluation import verification
from devsquad.evaluation.benchmarks import BENCHMARKS, Benchmark, catalog
from devsquad.evaluation.scoring import Outcome, summarize
from devsquad.providers.benchmark_mock import SCRIPTS
from devsquad.tools import testing

TASK = BENCHMARKS["calculator"]


def test_catalog_is_complete_and_unique():
    assert len(BENCHMARKS) >= 5
    assert BENCHMARKS.keys() == SCRIPTS.keys()
    for task in BENCHMARKS.values():
        assert Benchmark.model_validate_json(task.model_dump_json()) == task
        assert task.criteria and all(c.cases for c in task.criteria)
    with pytest.raises(ValueError):
        catalog([TASK, TASK])


@pytest.mark.parametrize(
    "field,value",
    [
        ("module", "../escape"),
        ("id", "bad id"),
        ("case_timeout_seconds", 0),
        ("criteria", []),
        ("criteria", [TASK.criteria[0]] * 2),
        ("version", 0),
    ],
)
def test_bad_definition_rejected(field, value):
    with pytest.raises(ValidationError):
        Benchmark.model_validate(TASK.model_dump() | {field: value})


def test_each_guest_only_receives_target_and_input(monkeypatch):
    inputs = []

    def inspect(files, cwd, timeout, program, stdin):
        assert files == {"calculator.py": "candidate"}
        assert not list(cwd.iterdir())
        assert timeout == TASK.case_timeout_seconds
        module, function, args = json.loads(stdin)
        assert module == "calculator" and function == "calculate"
        assert "expected" not in program
        inputs.append(args)
        return b'{"passed": 100}'

    monkeypatch.setattr(verification, "run_guest", inspect)
    checks = verification.verify(
        TASK,
        {
            "calculator.py": "candidate",
            "json.py": "spoof",
            "tests/test_fake.py": "always pass",
        },
    )
    assert len(inputs) == len(checks) == 6
    assert all(c.outcome == "mismatch" for c in checks)


@pytest.mark.parametrize(
    "output,expected",
    [
        (b"true", "mismatch"),
        (b"2.0", "mismatch"),
        (b"2", "passed"),
        (b"2\n2", "invalid_output"),
        (b"NaN", "invalid_output"),
        (b"", "invalid_output"),
    ],
)
def test_verification_fails_closed(monkeypatch, output, expected):
    monkeypatch.setattr(verification, "run_guest", lambda *_: output)
    checks = verification.verify(TASK, {TASK.filename: "x"})
    assert checks[0].outcome == expected
    assert all(c.outcome == "missing_module" for c in verification.verify(TASK, {}))


def test_deadline_is_distinct_from_guest_exit(tmp_path, monkeypatch):
    class Fake:
        trapped = "deadline"
        exit_code = None

        def run(self, *args, **kwargs):
            return self

        def Grant(self, *args):
            return None

    wasi = Fake()
    monkeypatch.setattr(testing, "import_module", lambda _: wasi)
    with pytest.raises(SandboxTimeout):
        testing.sandbox({}, tmp_path, 1)
    wasi.trapped = None
    wasi.exit_code = 1
    with pytest.raises(testing.GuestError):
        testing.sandbox({}, tmp_path, 1)


def test_empty_summary_has_no_rates():
    summary = summarize([])
    assert summary.outcomes[Outcome.SUCCESS] == 0
    assert summary.task_completion_rate is summary.first_attempt_success_rate is None
    assert (
        summary.acceptance_criteria_coverage is summary.human_intervention_rate is None
    )
