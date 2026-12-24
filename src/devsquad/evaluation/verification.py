"""The guest receives one input. Only this process knows the expected result."""

import json
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from devsquad.errors import SandboxTimeout, SquadError
from devsquad.models.base import Model
from devsquad.tools.testing import GuestError, run_guest

from .benchmarks import Benchmark, Case, check_sources

CALL = """
import importlib, json, sys
module, function, args = json.load(sys.stdin)
target = getattr(importlib.import_module(module), function)
print(json.dumps(target(*args), allow_nan=False))
"""


class Check(Model):
    criterion: str
    case: int
    outcome: Literal[
        "passed",
        "mismatch",
        "invalid_output",
        "guest_error",
        "missing_module",
        "timeout",
        "infrastructure_failure",
    ]


def check_case(
    module: str, case: Case, files: dict[str, str], timeout: int, check: Check
) -> None:
    data = json.dumps([module, case.function, case.args]).encode()
    try:
        with TemporaryDirectory() as directory:
            output = run_guest(
                files,
                Path(directory),
                timeout,
                CALL,
                data,
            )
    except SandboxTimeout:
        check.outcome = "timeout"
    except GuestError:
        check.outcome = "guest_error"
    except (SquadError, ImportError, OSError, RuntimeError, TypeError, ValueError):
        check.outcome = "infrastructure_failure"
    else:
        try:
            # JSON encoding distinguishes true from 1, and 2.0 from 2.
            actual = json.dumps(json.loads(output), sort_keys=True, allow_nan=False)
            check.outcome = (
                "passed"
                if actual == json.dumps(case.expected, sort_keys=True)
                else "mismatch"
            )
        except (ValueError, RecursionError):
            check.outcome = "invalid_output"


def verify(
    task: Benchmark,
    files: dict[str, str],
    check_time: Callable[[], None] = lambda: None,
) -> list[Check]:
    results = []
    check_sources({p: files[p] for p in task.targets if p in files})
    for criterion in task.criteria:
        required = task.required(criterion)
        sources = {p: files[p] for p in sorted(required) if p in files}
        for index, case in enumerate(criterion.cases, 1):
            check_time()
            check = Check(
                criterion=criterion.description, case=index, outcome="missing_module"
            )
            if sources.keys() == required:
                check_case(
                    criterion.module or task.module,
                    case,
                    sources,
                    task.case_timeout_seconds,
                    check,
                )
            results.append(check)
            if check.outcome in ("timeout", "infrastructure_failure"):
                return results
    return results
