import json

import pytest

from devsquad.models import testing as contracts
from devsquad.providers.mock import TEST
from devsquad.tools import testing


@pytest.mark.parametrize(
    ("field", "outcome"),
    [
        ("failures", "FAILED"),
        ("skipped", "SKIPPED"),
        ("errors", "ERROR"),
        (None, "SKIPPED"),
    ],
)
def test_test_classification(field, outcome, monkeypatch):
    payload = {
        "passed": 0,
        "modules": ["test_squad_demo"],
        "errors": [],
        "failures": [],
        "skipped": [],
    }
    if field:
        payload[field] = ["case"]
    monkeypatch.setattr(testing, "sandbox", lambda *_: json.dumps(payload).encode())
    report = testing.execute(
        {}, contracts.TestPlan(files=[TEST], checks=["x"], bugs=[]), "rev", 1, False
    )
    assert report.outcome == outcome and report.passed == 0


def test_demo_cannot_run_workspace_code():
    report = testing.execute(
        {"squad_demo.py": "raise Exception"},
        contracts.TestPlan(files=[TEST], checks=["x"], bugs=[]),
        "rev",
        1,
        True,
    )
    assert report.outcome == "ERROR" and report.execution_error


def test_existing_success_cannot_mask_an_empty_new_test(monkeypatch):
    payload = {
        "passed": 3,
        "modules": ["test_previous"],
        "errors": [],
        "failures": [],
        "skipped": [],
    }
    monkeypatch.setattr(testing, "sandbox", lambda *_: json.dumps(payload).encode())
    report = testing.execute(
        {}, contracts.TestPlan(files=[TEST], checks=["x"], bugs=[]), "rev", 1, False
    )
    assert report.outcome == "SKIPPED"
    assert TEST.path in report.skipped[0]
