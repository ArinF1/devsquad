"""Rank visible paths using task terms and resolved imports, never source prose."""

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

from devsquad.config.settings import Role
from devsquad.errors import WorkspaceError
from devsquad.models.telemetry import Reason
from devsquad.tools.workspace import digest, is_test

from .impact import trace
from .imports import module_name
from .models import Profile


@dataclass(frozen=True)
class Ranking:
    required: set[str]
    optional: list[str]
    reasons: dict[str, Reason]


def _mentions(
    text: str, files: dict[str, str], modules: dict[str, str]
) -> tuple[set[str], set[str], set[str]]:
    paths, named, terms = set(), set(), set()
    for word in re.findall(r"[\w./\\-]+", text):
        word = word.rstrip(".").removeprefix("./")
        if word in files:
            paths.add(word)
        elif word and "/" not in word and "\\" not in word and not word.endswith(".py"):
            # Prefer the longest module in a qualified reference like shop.cart.total.
            terms.add(word.casefold())
            # The analyzer accepts at most 512 characters in a module name.
            if len(word) > 512:
                word = word[:513].rpartition(".")[0]
            while word:
                if word in modules:
                    named.add(modules[word])
                    break
                word = word.rpartition(".")[0]
    return paths, named, terms


def rank(
    files: dict[str, str],
    profile: Profile,
    role: Role,
    task: str,
    *,
    changed: set[str],
    previous: set[str],
    feedback: str,
    planned: set[str] | None = None,
    prerequisites: set[str] | None = None,
) -> Ranking:
    if profile.fingerprint != digest(files):
        raise WorkspaceError("Context selection requires current project knowledge")

    # Paths and unique module names remain useful even if a file failed parsing.
    names = {p: module_name(p) for p in files if p.endswith(".py")}
    counts = Counter(names.values())
    modules = {n: p for p, n in names.items() if n and counts[n] == 1}
    paths, named, terms = _mentions(task, files, modules)
    feedback_paths, feedback_modules, feedback_terms = _mentions(
        feedback, files, modules
    )
    reasons: dict[str, Reason] = {}
    for group, reason in (
        (changed, Reason.IMPLEMENTATION),
        (previous, Reason.REVISION),
        (feedback_paths | feedback_modules, Reason.FEEDBACK),
        (paths, Reason.PATH),
        (named, Reason.MODULE),
        (planned or set(), Reason.PLAN),
        (prerequisites or set(), Reason.PREREQUISITE),
    ):
        for path in group.intersection(files):
            reasons.setdefault(path, reason)

    required = set(reasons)
    terms.update(feedback_terms)
    related = {
        p for n, p in modules.items() if n.split(".")[-1].casefold() in terms
    } - required
    roots = required or related
    impact = trace(profile, roots)
    dependencies = {
        modules[edge.target]
        for m in profile.modules
        if m.path in roots
        for edge in m.imports
        if edge.target is not None and edge.target in modules
    }
    callers = {route[-1]: len(route) - 1 for route in impact.direct + impact.transitive}
    packages = {
        (parent / "__init__.py").as_posix()
        for path in roots | dependencies | callers.keys()
        for parent in PurePosixPath(path).parents
        if parent.parts
    }

    # Shorter caller paths win within each group. Each role uses a different first group.
    priority = [Reason.DEPENDENCY, Reason.CALLER, Reason.TEST]
    if role == Role.QA:
        priority = [Reason.TEST, Reason.CALLER, Reason.DEPENDENCY]
    elif role == Role.REVIEW:
        priority = [Reason.CALLER, Reason.DEPENDENCY, Reason.TEST]
    priority += [Reason.TRANSITIVE, Reason.PACKAGE, Reason.NAME, Reason.FALLBACK]
    if not required:
        priority.remove(Reason.NAME)
        priority.insert(0, Reason.NAME)

    def order(path: str) -> tuple[int, int, str]:
        choices = [Reason.FALLBACK]
        if path in packages:
            choices.append(Reason.PACKAGE)
        if path in related:
            choices.append(Reason.NAME)
        if path in dependencies:
            choices.append(Reason.DEPENDENCY)
        if path in callers:
            if is_test(path):
                choices.append(Reason.TEST)
            else:
                choices.append(
                    Reason.CALLER if callers[path] == 1 else Reason.TRANSITIVE
                )
        reason = min(choices, key=priority.index)
        reasons[path] = reason
        distance = callers[path] if reason in (Reason.TRANSITIVE, Reason.TEST) else 0
        return priority.index(reason), distance, path

    return Ranking(required, sorted(files.keys() - required, key=order), reasons)
