"""Explain possible callers using only resolved edges from one snapshot at a time."""

from collections import defaultdict, deque
from typing import Literal

from devsquad.models.base import Model
from devsquad.tools.workspace import check_data, is_test

from .analysis import parse
from .models import Hash, Profile, Warning
from .storage import Status


class Impact(Model):
    fingerprint: Hash
    excluded: int
    pruned_directories: int
    warnings: list[Warning]
    unresolved_imports: int
    ambiguous_imports: int
    direct: list[list[str]]
    transitive: list[list[str]]
    affected_tests: list[str]


class InterfaceRisk(Model):
    path: str
    symbol: str | None = None
    reason: Literal["removed", "kind_changed", "parameters_changed", "unavailable"]


class ImpactReport(Model):
    cache: Status
    proposal_id: str | None = None
    changes: dict[str, Literal["specified", "added", "modified"]]
    current: Impact
    proposed: Impact | None = None
    interface_risks: list[InterfaceRisk] | None = None


def trace(profile: Profile, paths: set[str]) -> Impact:
    targets = {m.name: m.path for m in profile.modules if m.name}
    callers: dict[str, set[str]] = defaultdict(set)
    unresolved = ambiguous = 0
    for module in profile.modules:
        for edge in module.imports:
            if edge.target and edge.target in targets:
                callers[targets[edge.target]].add(module.path)
            elif edge.kind == "ambiguous":
                ambiguous += 1
            elif edge.kind in ("unresolved", "internal"):
                unresolved += 1

    # Breadth first from all changes. The first visit is a shortest explanation.
    seen = paths.intersection(f.path for f in profile.files)
    pending = deque([[path] for path in sorted(seen)])
    direct: list[list[str]] = []
    transitive: list[list[str]] = []
    while pending:
        chain = pending.popleft()
        for caller in sorted(callers[chain[-1]] - seen):
            seen.add(caller)
            route = [*chain, caller]
            (direct if len(chain) == 1 else transitive).append(route)
            pending.append(route)

    return Impact(
        fingerprint=profile.fingerprint,
        excluded=sum(profile.excluded.values()),
        pruned_directories=profile.pruned_directories,
        warnings=profile.warnings,
        unresolved_imports=unresolved,
        ambiguous_imports=ambiguous,
        direct=direct,
        transitive=transitive,
        affected_tests=sorted(path for path in seen if is_test(path)),
    )


def interface_risks(
    before: dict[str, str], after: dict[str, str]
) -> list[InterfaceRisk]:
    """Only compare edits with two versions. Never infer removals from a failed parse."""
    pairs = {
        path: text
        for path, text in before.items()
        if path in after and text != after[path] and path.endswith(".py")
    }
    signatures = parse(
        {f"old/{p}": text for p, text in pairs.items()}
        | {f"new/{p}": after[p] for p in pairs},
        interfaces=True,
    )
    check_data(signatures)
    risks = []
    for path in sorted(pairs):
        old = signatures[f"old/{path}"]
        new = signatures[f"new/{path}"]
        if old is None or new is None:
            risks.append(InterfaceRisk(path=path, reason="unavailable"))
            continue
        for name in sorted(old):
            if name not in new:
                risks.append(InterfaceRisk(path=path, symbol=name, reason="removed"))
            elif old[name] != new[name]:
                risks.append(
                    InterfaceRisk(
                        path=path,
                        symbol=name,
                        reason="kind_changed"
                        if old[name][0] != new[name][0]
                        else "parameters_changed",
                    )
                )
    return risks
