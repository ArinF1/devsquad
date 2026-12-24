"""Run as an isolated script. Only the standard library and JSON cross this boundary."""

import ast
import hashlib
import json
import re
import sys
import tomllib
import warnings
from collections.abc import Iterator
from typing import Any


def _name(value: str) -> str:
    if not 1 <= len(value) <= 512:
        raise ValueError
    return value


def _symbol(
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef, owner: str = ""
) -> dict[str, object]:
    kind = "method" if owner else "function"
    if isinstance(node, ast.ClassDef):
        kind = "class"
    elif isinstance(node, ast.AsyncFunctionDef):
        kind = "async " + kind
    return {
        "name": _name(owner + node.name),
        "line": node.lineno,
        "kind": kind,
        "public_by_name": not (node.name.startswith("_") or owner.startswith("_")),
    }


def _main(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    return (
        len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _definitions(
    tree: ast.Module,
) -> Iterator[tuple[str, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef]]:
    for item in tree.body:
        if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield "", item
        if isinstance(item, ast.ClassDef):
            for method in item.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield item.name + ".", method


def interfaces(source: str) -> dict[str, tuple[object, str]]:
    """Compare parameter syntax without returning defaults or annotations."""
    result = {}
    for owner, node in _definitions(ast.parse(source)):
        symbol = _symbol(node, owner)
        if symbol["public_by_name"]:
            signature = (
                ""
                if isinstance(node, ast.ClassDef)
                else hashlib.sha256(ast.dump(node.args).encode()).hexdigest()
            )
            result[owner + node.name] = (symbol["kind"], signature)
    return result


def python(source: str) -> dict[str, object]:
    tree = ast.parse(source)
    symbols = [_symbol(node, owner) for owner, node in _definitions(tree)]
    imports: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update((_name(a.name), "") for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _name("." * node.level + (node.module or ""))
            imports.update((base, _name(a.name)) for a in node.names)
    # One long base name can otherwise be repeated once per imported member.
    if sum(len(base) + len(member) for base, member in imports) > 10 * len(source):
        raise ValueError
    return {
        "symbols": symbols,
        "imports": sorted(imports),
        "main_guard": any(map(_main, tree.body)),
    }


def _distribution(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", value
    ):
        raise ValueError
    return _name(value)


def _dependencies(values: list[str]) -> list[str]:
    if not isinstance(values, list):
        raise TypeError
    names = set()
    for item in values:
        match = re.match(r"\s*([a-zA-Z0-9_.-]+)(?=[\s\[<>=!~;@()]|$)", item)
        if not match:
            raise ValueError
        names.add(_distribution(match[1]))
    return sorted(names)


def configuration(source: str) -> dict[str, object]:
    project = tomllib.loads(source).get("project", {})
    name = _distribution(project["name"]) if "name" in project else None
    scripts = {}
    for command, target in project.get("scripts", {}).items():
        if not re.fullmatch(r"\w+(?:\.\w+)*(?::\w+(?:\.\w+)*)?", target):
            raise ValueError
        scripts[_distribution(command)] = _name(target)
    return {
        "name": name,
        "scripts": scripts,
        "dependencies": _dependencies(project.get("dependencies", [])),
        "optional_dependencies": {
            _distribution(group): _dependencies(values)
            for group, values in project.get("optional-dependencies", {}).items()
        },
    }


if __name__ == "__main__":
    # A warning may contain a line of source. Never forward diagnostics.
    warnings.simplefilter("ignore")
    result: dict[str, Any] = {}
    for path, source in json.load(sys.stdin.buffer).items():
        try:
            if path.endswith(".py"):
                result[path] = (
                    interfaces(source) if "--interfaces" in sys.argv else python(source)
                )
            elif path == "pyproject.toml":
                result[path] = configuration(source)
        except (
            ValueError,
            SyntaxError,
            RecursionError,
            OverflowError,
            TypeError,
            AttributeError,
        ):
            result[path] = None
    sys.stdout.buffer.write(json.dumps(result).encode())
