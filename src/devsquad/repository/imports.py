"""Resolve import candidates without consulting the host environment."""

import sys
from pathlib import PurePosixPath

from .models import Import, Module


def module_name(path: str) -> str | None:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[0] == "src" and len(parts) > 1:
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    name = ".".join(parts)
    return (
        name
        if name and len(name) <= 512 and all(p.isidentifier() for p in parts)
        else None
    )


def resolve(
    source: str,
    member: str,
    owner: Module,
    local: set[str],
    ambiguous: set[str],
    declared: set[str],
) -> Import:
    edge = Import(source=source, member=member or None, kind="unresolved")
    base = source.lstrip(".")
    level = len(source) - len(base)
    if level:
        if not owner.name:
            return edge
        package = owner.name.split(".")
        if not owner.package:
            package.pop()
        if level > len(package):
            return edge
        base = ".".join(package[: len(package) + 1 - level] + ([base] if base else []))

    # From-imports may refer to a submodule or to a name defined in the base.
    candidates = [base + "." + member, base] if member else [base]
    for name in candidates:
        if name in ambiguous:
            edge.kind = "ambiguous"
            return edge
        if name in local:
            return Import(
                source=source, member=member or None, kind="internal", target=name
            )
    root = base.partition(".")[0]
    if not level and root not in local and root not in ambiguous:
        if root in sys.stdlib_module_names:
            edge.kind = "stdlib"
        elif root.lower() in declared:
            edge.kind = "declared"
    return edge


def cycles(modules: list[Module]) -> list[list[str]]:
    """Group mutually reachable modules, including direct self-imports."""
    graph = {
        m.name: {i.target for i in m.imports if i.target} for m in modules if m.name
    }

    def reachable(start: str) -> set[str]:
        seen: set[str] = set()
        pending = list(graph[start])
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                pending.extend(graph.get(name, set()) - seen)
        return seen

    paths = {name: reachable(name) for name in graph}
    groups = []
    grouped: set[str] = set()
    for name in sorted(paths):
        if name in paths[name] and name not in grouped:
            group = sorted(
                other for other in paths[name] if name in paths.get(other, set())
            )
            grouped.update(group)
            groups.append(group)
    return groups
