"""Small, optional import maps. The full snapshot remains authoritative."""

import json
import re

from devsquad.config.settings import Role
from devsquad.tools.workspace import is_test

from .imports import module_name
from .models import Profile

ImportMap = dict[str, list[str]]


def import_map(
    profile: Profile,
    files: dict[str, str],
    role: Role,
    *,
    task: str = "",
    changed: set[str] | None = None,
) -> ImportMap | None:
    # Only emit names independently derivable from current, visible paths.
    names = {path: module_name(path) for path in files if path.endswith(".py")}
    allowed = set(names.values())
    touched = {names.get(path) for path in changed or ()}
    terms = set(re.findall(r"\w+", task.casefold()))
    result: ImportMap = {}
    for module in profile.modules:
        source = names.get(module.path)
        if not source or source != module.name:
            continue
        targets = {i.target for i in module.imports if i.target and i.target in allowed}
        if role == Role.ARCHITECT:
            if is_test(module.path):
                continue
        elif role == Role.DEVELOPER:
            if not terms.intersection(source.casefold().split(".")):
                targets = {
                    t for t in targets if terms.intersection(t.casefold().split("."))
                }
        elif role == Role.QA:
            if not is_test(module.path):
                continue
            targets = targets.intersection(touched)
        elif role == Role.REVIEW:
            if source not in touched:
                targets = targets.intersection(touched)
        else:
            return None
        if targets:
            result[source] = sorted(targets)
    # Omit an oversized hint as a whole. Never truncate the underlying sources.
    if not result or len(json.dumps(result, separators=(",", ":")).encode()) > 512:
        return None
    return result
