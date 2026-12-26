import hashlib
import json

import pytest

from devsquad.errors import WorkspaceError
from devsquad.evaluation import verification
from devsquad.evaluation.benchmarks import BENCHMARKS, Benchmark, catalog
from devsquad.evaluation.large_workspace import LARGE_WORKSPACE
from devsquad.evaluation.multi_module import MULTI_MODULE
from devsquad.providers.benchmark_mock import LARGE_SCRIPTS


def test_all_definitions_unique_and_controls_stable():
    catalog([*BENCHMARKS.values(), *MULTI_MODULE.values(), *LARGE_WORKSPACE.values()])
    assert LARGE_SCRIPTS.keys() == LARGE_WORKSPACE.keys()
    assert [
        hashlib.sha256(t.model_dump_json().encode()).hexdigest()
        for t in MULTI_MODULE.values()
    ] == [
        "d7496c4b395a320a4d69ebb14a292d34ebcd3b842a0754b714f56307a39eaba5",
        "f7d71ac28084477532aa3a6be17b7586615692b19aade28608dc71cfc63024e3",
    ]
    for task in LARGE_WORKSPACE.values():
        assert Benchmark.model_validate_json(task.model_dump_json()) == task
        assert task.targets == task.fixture.keys()
        changed = task.model_copy(deep=True)
        changed.background["legacy.py"] = "pass"
        assert changed.model_dump_json() != task.model_dump_json()


@pytest.mark.parametrize(
    "name,content",
    [
        ("../leak.py", "pass"),
        ("settings.py", "pass"),
        ("tests/test_dir/nested.py", "pass"),
        ("billing/access/window.py", "pass"),
        ("billing/access/WINDOW.py", "pass"),
        ("billing.py", "pass"),
        ("hidden.py", "password = 'example'"),
        ("huge.py", "x" * 60001),
    ],
)
def test_bad_background_never_staged(name, content):
    raw = LARGE_WORKSPACE["renewal"].model_dump()
    raw["background"][name] = content
    with pytest.raises((ValueError, WorkspaceError)):
        Benchmark.model_validate(raw)


@pytest.mark.parametrize("task", LARGE_WORKSPACE.values())
def test_background_and_answers_never_enter_independent_guests(task, monkeypatch):
    remaining = [(group, case) for group in task.criteria for case in group.cases]

    def guest(files, cwd, timeout, program, stdin):
        group, case = remaining.pop(0)
        assert not list(cwd.iterdir())
        assert files.keys() == task.required(group)
        assert not files.keys() & task.background.keys()
        assert json.loads(stdin) == [
            group.module or task.module,
            case.function,
            case.args,
        ]
        return b"null"

    monkeypatch.setattr(verification, "run_guest", guest)
    results = verification.verify(task, task.starters)
    assert not remaining and all(c.outcome == "mismatch" for c in results)
