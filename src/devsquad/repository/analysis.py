"""Build a static profile from one immutable view of the workspace."""

import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from time import perf_counter
from typing import Any

from devsquad.errors import WorkspaceError
from devsquad.tools.workspace import Snapshot, check_data, digest, is_test

from .imports import cycles, module_name, resolve
from .models import File, Kind, Module, Profile, Project, Summary, Warning


def parse(files: dict[str, str], *, interfaces: bool = False) -> dict[str, Any]:
    inputs = {
        p: text
        for p, text in files.items()
        if p.endswith(".py") or p == "pyproject.toml"
    }
    if not inputs:
        return {}
    # Use the installed parser, never a program or search path supplied by the project.
    try:
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(Path(__file__).with_name("parser.py").resolve()),
                    *(["--interfaces"] if interfaces else []),
                ],
                input=json.dumps(inputs).encode(),
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=5,
            )
        parsed: dict[str, Any] = json.loads(result.stdout)
        return parsed
    except (OSError, ValueError, subprocess.SubprocessError):
        raise WorkspaceError(
            "Static parser unavailable or exceeded its limit"
        ) from None


def analyze(snapshot: Snapshot) -> Profile:
    started = perf_counter()
    files = snapshot.files
    parsed = parse(files)
    project = Project()
    inventory = []
    modules = []
    warnings = []
    for path, text in sorted(files.items()):
        kind: Kind = (
            "python"
            if path.endswith(".py")
            else "configuration"
            if path.endswith(".toml")
            else "documentation"
        )
        inventory.append(
            File(
                path=path,
                kind=kind,
                utf8_bytes=len(text.encode()),
                lines=len(text.splitlines()),
            )
        )
        if kind == "documentation":
            continue
        data = parsed.get(path)
        try:
            check_data(data)
        except WorkspaceError:
            data = None
        if data is None:
            warnings.append(
                Warning(
                    path=path,
                    reason="python_parse"
                    if kind == "python"
                    else "configuration_parse",
                )
            )
        elif kind == "python":
            name = module_name(path)
            if not name:
                warnings.append(Warning(path=path, reason="module_name"))
            modules.append(
                Module(
                    path=path,
                    name=name,
                    package=PurePosixPath(path).name == "__init__.py",
                    test=is_test(path),
                    symbols=data["symbols"],
                    main_guard=data["main_guard"],
                    imports=[],
                )
            )
        elif path == "pyproject.toml":
            project = Project.model_validate(data)

    names = Counter(m.name for m in modules if m.name)
    ambiguous = {name for name, count in names.items() if count > 1}
    local = set(names) - ambiguous
    packages = project.dependencies + [
        p for group in project.optional_dependencies.values() for p in group
    ]
    declared = {p.lower().replace("-", "_") for p in packages}
    frameworks = set()
    for module in modules:
        if module.name in ambiguous:
            warnings.append(Warning(path=module.path, reason="ambiguous_module"))
            module.name = None
        for source, member in parsed[module.path]["imports"]:
            edge = resolve(source, member, module, local, ambiguous, declared)
            module.imports.append(edge)
            root = source.partition(".")[0]
            if (
                module.test
                and root in {"unittest", "pytest"}
                and edge.kind in {"stdlib", "declared", "unresolved"}
            ):
                frameworks.add(root)

    return Profile(
        schema_version=1,
        python_version=sys.version.split()[0],
        fingerprint=digest(files),
        files=inventory,
        excluded=dict(snapshot.excluded),
        other_languages=dict(snapshot.other_languages),
        pruned_directories=snapshot.pruned_directories,
        project=project,
        modules=modules,
        cycles=cycles(modules),
        warnings=warnings,
        test_framework_imports=sorted(frameworks),
        analysis_seconds=perf_counter() - started,
    )


def summarize(profile: Profile) -> Summary:
    files = profile.files
    python = [f for f in files if f.kind == "python"]
    failed = sum(
        w.reason in ("python_parse", "configuration_parse") for w in profile.warnings
    )
    excluded = sum(profile.excluded.values())

    def directories(test: bool) -> list[str]:
        return sorted(
            {
                str(PurePosixPath(f.path).parent)
                for f in python
                if is_test(f.path) == test
            }
        )

    return Summary(
        profile_bytes=len(profile.model_dump_json().encode()),
        examined=len(files) + excluded,
        analyzed=len(files) - failed,
        excluded=excluded,
        parsing_failures=failed,
        complete=not (excluded or profile.pruned_directories or profile.warnings),
        languages=({"Python": len(python)} if python else {}) | profile.other_languages,
        source_bytes=sum(f.utf8_bytes for f in python),
        source_lines=sum(f.lines for f in python),
        source_directories=directories(False),
        test_directories=directories(True),
        documentation=[f.path for f in files if f.kind == "documentation"],
        configuration=[f.path for f in files if f.kind == "configuration"],
        entry_points=[
            m.path
            for m in profile.modules
            if m.main_guard or PurePosixPath(m.path).name == "__main__.py"
        ]
        + [f"{k}={v}" for k, v in sorted(profile.project.scripts.items())],
        internal_edges=sum(
            i.kind == "internal" for m in profile.modules for i in m.imports
        ),
        symbols=sum(len(m.symbols) for m in profile.modules),
    )
