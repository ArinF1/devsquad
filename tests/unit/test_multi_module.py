import hashlib
import json

import pytest

from devsquad.errors import WorkspaceError
from devsquad.evaluation import verification
from devsquad.evaluation.benchmarks import BENCHMARKS, Benchmark, catalog
from devsquad.evaluation.multi_module import MULTI_MODULE
from devsquad.providers.benchmark_mock import MULTI_SCRIPTS

TASK = MULTI_MODULE["shipping"]


def test_original_contract_bytes_are_unchanged():
    assert {
        task.id: hashlib.sha256(task.model_dump_json().encode()).hexdigest()
        for task in BENCHMARKS.values()
    } == {
        "calculator": "c9ff3dbb672c6a4260830b5caadf06fb176c3e383424eff653fc9bfc3b97cafc",
        "validation": "10f0d71fb21b82e182453d8d1cbf55f6911facefeb9d37383a53c2b737e70e39",
        "tasks": "7d25047b81ff44a061dac68d695cde9841883638110e74760f979de28138906c",
        "median": "d775a977421619351329a4b1f8bd2098977d80a3ab043641739cc27b48af85e2",
        "refactor": "92bc4ce77a6cecb7e6b433acfa373ec3e7b6eae9699f70ca433995746dac8f23",
    }


def test_multi_contracts_round_trip_and_bind_every_starter():
    catalog([*BENCHMARKS.values(), *MULTI_MODULE.values()])
    assert MULTI_MODULE.keys() == MULTI_SCRIPTS.keys()
    for task in MULTI_MODULE.values():
        assert Benchmark.model_validate_json(task.model_dump_json()) == task
        assert task.targets == task.starters.keys()
        changed = task.model_copy(deep=True)
        for path in task.starters:
            changed.fixture[path] += "# edited"
            assert changed.model_dump_json() != task.model_dump_json()
            changed.fixture[path] = task.fixture[path]


@pytest.mark.parametrize(
    "module",
    ["../other", "abc.def", "aux", "test_extra", "settings", "env.module", "a..b"],
)
def test_unsafe_modules_are_rejected(module):
    raw = TASK.model_dump()
    raw["module"] = module
    raw["fixture"].pop(TASK.filename)
    raw["fixture"].pop("store/__init__.py")
    raw["fixture"][module.replace(".", "/") + ".py"] = "pass"
    if "." in module:
        raw["fixture"][module.split(".")[0] + "/__init__.py"] = ""
    with pytest.raises((ValueError, WorkspaceError)):
        Benchmark.model_validate(raw)


@pytest.mark.parametrize(
    "change",
    [
        "extra",
        "missing",
        "both",
        "alias",
        "dependency",
        "oversize",
        "secret",
        "aggregate",
    ],
)
def test_invalid_fixtures_never_reach_staging(change):
    raw = TASK.model_dump()
    files = raw["fixture"]
    match change:
        case "extra":
            files["tests/test_leak.py"] = "pass"
        case "missing":
            del files["delivery/__init__.py"]
        case "both":
            raw["initial_source"] = "pass"
        case "alias":
            files["store.py"] = "pass"
            raw["criteria"][1]["dependencies"].append("store")
        case "dependency":
            raw["criteria"][1]["dependencies"].append("elsewhere.helper")
        case "oversize":
            files[TASK.filename] = "é" * 30001
        case "secret":
            files[TASK.filename] = "password='example'"
        case "aggregate":
            raw["fixture"] = dict.fromkeys(files, "x" * 50001)
    with pytest.raises((ValueError, WorkspaceError)):
        Benchmark.model_validate(raw)


def test_one_call_and_minimal_sources_per_guest(monkeypatch):
    inputs = []
    directories = set()

    def inspect(files, cwd, timeout, program, stdin):
        assert not list(cwd.iterdir())
        directories.add(cwd)
        module, function, args = json.loads(stdin)
        inputs.append((module, function, args))
        allowed = {"delivery/fees.py", "delivery/__init__.py"}
        if module == TASK.module:
            allowed.update({"store/checkout.py", "store/__init__.py"})
        assert files == {p: TASK.fixture[p] for p in allowed}
        assert "expected" not in program
        return b'{"passed":100}'

    monkeypatch.setattr(verification, "run_guest", inspect)
    checks = verification.verify(
        TASK,
        TASK.fixture
        | {
            "tests/test_smoke.py": "pass",
            "delivery/fake.py": "pass",
            "json.py": "pass",
            "README.md": "pass",
        },
    )
    assert all(c.outcome == "mismatch" for c in checks)
    assert inputs == [
        (g.module or TASK.module, c.function, c.args)
        for g in TASK.criteria
        for c in g.cases
    ]
    assert len(directories) == len(inputs) == 8
    assert all(not path.exists() for path in directories)


def test_missing_or_invalid_dependency_never_reaches_guest(monkeypatch):
    monkeypatch.setattr(
        verification, "run_guest", lambda *_: pytest.fail("unexpected guest")
    )
    files = TASK.fixture.copy()
    del files["delivery/__init__.py"]
    assert all(c.outcome == "missing_module" for c in verification.verify(TASK, files))
    for content in ("x" * 60001, "password='example'", "\x00"):
        files["delivery/__init__.py"] = content
        with pytest.raises(WorkspaceError):
            verification.verify(TASK, files)
