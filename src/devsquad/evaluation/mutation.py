"""Paired QA sensitivity probes for the two fixed version-one mock fixtures."""

from collections.abc import Callable
from time import perf_counter
from typing import Literal

from devsquad.errors import SandboxTimeout, SquadError
from devsquad.models.base import Model
from devsquad.models.telemetry import Seconds
from devsquad.models.testing import Evidence
from devsquad.tools.evidence import observe
from devsquad.tools.workspace import check_limits, check_python

from .benchmarks import Benchmark

# Each substitution starts from the same unmodified final snapshot.
_TARGETS = {
    ("refunds", 1): (
        ("base +", "base + 1 +"),
        ("divmod(cents, count)", "(cents // count, 0)"),
    ),
    ("slots", 1): (
        ("a < d", "a > d"),
        ("a < d", "a <= d"),
    ),
}


Reason = Literal["timeout", "runner", "target", "cases", "error", "skip"]


class Probe(Model):
    outcome: Literal["killed", "survived", "inconclusive"]
    reason: Reason | None = None
    seconds: Seconds


def _probe(
    files: dict[str, str], path: str, old: str, new: str, expected: set[str]
) -> Probe:
    start = perf_counter()

    def unknown(reason: Reason) -> Probe:
        return Probe(
            outcome="inconclusive", reason=reason, seconds=perf_counter() - start
        )

    source = files.get(path, "")
    if source.count(old) != 1:
        return unknown("target")
    changed = source.replace(old, new)
    variant = files | {path: changed}
    try:
        check_python(path, changed, qa=False)
        check_limits(variant)
        suite = observe(variant, 5)
    except SandboxTimeout:
        return unknown("timeout")
    except SquadError:
        return unknown("runner")
    if suite.errors:
        return unknown("error")
    if suite.skipped:
        return unknown("skip")
    if not expected or {c.identity for c in suite.cases} != expected:
        return unknown("cases")
    failed = any(c.outcome == "failed" for c in suite.cases)
    if bool(suite.failures) != failed:
        return unknown("cases")
    return Probe(
        outcome="killed" if failed else "survived", seconds=perf_counter() - start
    )


def probe(
    task: Benchmark,
    files: dict[str, str],
    evidence: Evidence,
    check_time: Callable[[], None],
) -> list[Probe]:
    expected = {c.identity for c in evidence.cases if c.outcome == "passed"}
    results = []
    for old, new in _TARGETS.get((task.id, task.version), ()):
        check_time()
        results.append(_probe(files, task.filename, old, new, expected))
    return results
