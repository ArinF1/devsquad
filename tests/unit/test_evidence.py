import json

import pytest

from devsquad.errors import SandboxTimeout, SquadError
from devsquad.evaluation import mutation
from devsquad.evaluation.metrics import counts
from devsquad.evaluation.regression import REGRESSION
from devsquad.models import testing as model
from devsquad.models.implementation import FileChange
from devsquad.tools import evidence, testing

PLAN = model.TestPlan(
    files=[FileChange(path="tests/test_new.py", content="# example")],
    checks=["Cases.test_value", "unknown", "test_new.Cases.test_value"],
    bugs=[],
)
CASE = {
    "module": "test_new",
    "name": "Cases.test_value",
    "outcome": "passed",
    "assertion": True,
    "source_call": True,
}
DATA = {"cases": [CASE], "failures": [], "errors": [], "skipped": []}


def inspect(monkeypatch, data, previous=None):
    monkeypatch.setattr(testing, "sandbox", lambda *_: json.dumps(data).encode())
    return evidence.inspect({}, PLAN, "revision", 5, set(), previous or {})


@pytest.mark.parametrize(
    "data",
    [
        DATA | {"passed": 100},
        DATA | {"cases": [CASE, CASE]},
        DATA | {"cases": [CASE | {"outcome": "failed"}]},
        DATA | {"cases": [CASE | {"outcome": "skipped"}]},
        DATA | {"cases": [CASE | {"outcome": "error"}]},
        DATA | {"cases": [CASE | {"module": "test_unknown"}]},
        DATA | {"cases": [CASE | {"name": "sk-" + "a" * 30}]},
        DATA | {"cases": [CASE | {"assertion": 1}]},
        DATA | {"cases": [CASE | {"name": "bad\\name\x1b"}]},
        DATA | {"errors": "oops"},
    ],
)
def test_untrusted_case_payload_cannot_certify_or_leak(monkeypatch, data):
    report = inspect(monkeypatch, data)
    assert (
        report.outcome == "ERROR" and report.execution_error and report.evidence is None
    )
    assert "a" * 30 not in report.model_dump_json()


def test_sensitive_diagnostic_retains_failure(monkeypatch):
    report = inspect(
        monkeypatch,
        DATA
        | {"cases": [CASE | {"outcome": "failed"}], "failures": ["sk-" + "a" * 30]},
    )
    assert report.outcome == "FAILED" and report.failures == [
        "Sensitive diagnostic withheld"
    ]
    assert report.evidence.cases[0].before is None
    assert counts(report.evidence, 3).uncompared == 1


@pytest.mark.parametrize("prior", ["passed", "failed", "error", "skipped"])
def test_disappearing_case_blocks_green_proposal(monkeypatch, prior):
    report = inspect(monkeypatch, DATA, {"test_old.Other.test_value": prior})
    assert report.outcome == "SKIPPED" and report.passed == 1
    assert report.evidence.missing == ["test_old.Other.test_value"]
    assert report.evidence.linked_checks == {
        1: "test_new.Cases.test_value",
        3: "test_new.Cases.test_value",
    }
    assert model.TestReport.model_validate_json(report.model_dump_json()) == report


def test_replay_keeps_original_provenance_and_ambiguous_names_do_not_link():
    plan = PLAN.model_copy(deep=True)
    plan.files.append(FileChange(path="tests/test_other.py", content="# other"))
    suite = model.Suite.model_validate(
        DATA | {"cases": [CASE, CASE | {"module": "test_other"}]}
    )
    result = evidence.compare(suite, plan, {"tests/test_new.py"}, set(), {})
    assert [c.origin for c in result.cases] == ["earlier", "existing"]
    assert result.linked_checks == {3: "test_new.Cases.test_value"}


def test_failure_comparisons_and_skips_stay_distinct():
    previous = {}
    cases = []
    for i, prior in enumerate(["passed", "failed", "error", "skipped", None]):
        case = model.Observation(
            **(CASE | {"name": f"C.test_{i}", "outcome": "failed"})
        )
        cases.append(case)
        if prior:
            previous[case.identity] = prior
    suite = model.Suite(cases=cases, failures=["case"] * 5, errors=[], skipped=[])
    metrics = counts(evidence.compare(suite, PLAN, set(), set(), previous), 3)
    assert (metrics.introduced, metrics.preexisting, metrics.uncompared) == (1, 2, 2)


@pytest.mark.parametrize(
    "failure,reason",
    [
        (SandboxTimeout(), "timeout"),
        (SquadError("private"), "runner"),
        ({"errors": ["broken"]}, "error"),
        ({"skipped": ["skipped"]}, "skip"),
        ({"cases": []}, "cases"),
        ({"failures": ["extra"]}, "cases"),
    ],
)
def test_mutations_require_comparable_execution(monkeypatch, failure, reason):
    def guest(files, timeout):
        assert timeout == 5 and files["allocation.py"] != "base + divmod(cents, count)"
        if isinstance(failure, Exception):
            raise failure
        return model.Suite.model_validate(DATA | failure)

    monkeypatch.setattr(mutation, "observe", guest)
    original = {"allocation.py": "base + divmod(cents, count)"}
    control = evidence.compare(model.Suite.model_validate(DATA), PLAN, set(), set(), {})
    probes = mutation.probe(REGRESSION["refunds"], original, control, lambda: None)
    assert len(probes) == 2 and all(
        p.outcome == "inconclusive" and p.reason == reason for p in probes
    )
    assert original == {"allocation.py": "base + divmod(cents, count)"}


def test_mutations_require_unique_targets_and_check_time_before_each(monkeypatch):
    from devsquad.budgets import BudgetStop

    monkeypatch.setattr(mutation, "observe", lambda *_: pytest.fail("unexpected guest"))
    checks = []

    def limit():
        if checks:
            raise BudgetStop("evaluation", "duration")
        checks.append(True)

    control = evidence.compare(model.Suite.model_validate(DATA), PLAN, set(), set(), {})
    files = {"allocation.py": "base + base +"}
    results = mutation.probe(REGRESSION["refunds"], files, control, lambda: None)
    assert [p.reason for p in results] == ["target", "target"]
    with pytest.raises(BudgetStop):
        mutation.probe(REGRESSION["refunds"], files, control, limit)
