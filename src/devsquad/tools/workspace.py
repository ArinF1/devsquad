"""The only boundary through which proposed source edits reach disk."""

import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from devsquad.errors import WorkspaceError
from devsquad.models.implementation import FileChange

# Exclude whole files rather than sending partially redacted sources for rewriting.
SECRET = re.compile(
    r"(?i)-----BEGIN [\w ]*PRIVATE KEY|(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)[\w-]{12,}"
    r"|(?:password|passwd|secret|token|api[_-]?key|authorization)[\"']?\s*[:=]\s*[\"']?[^\s\"']{4,}"
    r"|://[^/\s:]+:[^/\s]+@|bearer\s+[\w.-]{8,}"
)
IGNORED = {
    "build",
    "dist",
    "env",
    "venv",
    "node_modules",
    "__pycache__",
    "site-packages",
}
SENSITIVE = re.compile(
    "credential|secret|password|token|private[_-]?key|settings|sitecustomize|usercustomize|conftest",
    re.IGNORECASE,
)


def check_text(text: str) -> None:
    if SECRET.search(text) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        raise WorkspaceError("Potential secret or control character detected")


def check_data(value: object) -> None:
    """Scan decoded values so JSON escaping cannot hide quotes or control bytes."""
    if isinstance(value, str):
        check_text(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            check_data(key)
            check_data(item)
    elif isinstance(value, list):
        for item in value:
            check_data(item)


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def check_path(relative: str) -> None:
    for part in relative.split("/"):
        if (
            not re.fullmatch(r"[a-zA-Z0-9_.-]+", part)
            or part.endswith(".")
            or re.fullmatch(
                r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", part.split(".")[0], re.IGNORECASE
            )
            or len(part) > 128
        ):
            raise WorkspaceError("Unsafe path")


def safe_child(root: Path, relative: str) -> Path:
    check_path(relative)
    path = root
    for part in relative.split("/"):
        path /= part
        if linked(path) or (path / ".git").exists(follow_symlinks=False):
            raise WorkspaceError("Linked paths and nested repositories are forbidden")
        if path.is_file() and path.stat().st_nlink != 1:
            raise WorkspaceError("Hard links are forbidden")
        if path.exists() and not (path.is_dir() or path.is_file()):
            raise WorkspaceError("Special files are forbidden")
    if not path.resolve().is_relative_to(root):
        raise WorkspaceError("Path outside workspace")
    return path


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def digest(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def is_test(name: str) -> bool:
    path = Path(name.lower())
    return (
        "tests" in path.parts
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
    )


Exclusion = Literal["protected", "oversized", "encoding", "unsupported"]
LANGUAGES = {
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".rs": "Rust",
    ".go": "Go",
    ".java": "Java",
    ".rb": "Ruby",
    ".c": "C",
    ".cpp": "C++",
    ".cs": "C#",
}


@dataclass
class Snapshot:
    files: dict[str, str] = field(default_factory=dict, repr=False)
    excluded: Counter[Exclusion] = field(default_factory=Counter)
    pruned_directories: int = 0
    other_languages: Counter[str] = field(default_factory=Counter)


def check_limits(files: dict[str, str]) -> None:
    if len(files) > 300 or sum(map(len, files.values())) > 200000:
        raise WorkspaceError("Proposal exceeds workspace snapshot limit")


def proposed_files(files: dict[str, str], changes: list[FileChange]) -> dict[str, str]:
    updated = files | {edit.path: edit.content for edit in changes}
    check_limits(updated)
    return updated


def check_python(name: str, content: str, qa: bool) -> None:
    """Validate a proposed Python file before resolving it against a real root."""
    parts = name.split("/")
    if (
        not name.endswith(".py")
        or SENSITIVE.search(name)
        or len(parts) > 20
        or any(p.startswith(".") or p.lower() in IGNORED for p in parts)
        or is_test(name) != qa
        or (qa and not re.fullmatch(r"tests/test_\w+\.py", name))
    ):
        raise WorkspaceError("File outside agent permissions")
    check_path(name)
    check_text(name)
    check_text(content)
    if len(content.encode()) > 60000:
        raise WorkspaceError("Proposed file too large")


def _unreadable(error: OSError) -> None:
    raise WorkspaceError("Cannot enumerate workspace") from None


class Workspace:
    def __init__(self, root: Path):
        absolute = root.absolute()
        if any(linked(p) for p in (*reversed(absolute.parents), absolute)):
            raise WorkspaceError("Select an unlinked project directory")
        self.root = root.resolve(strict=True)
        if (
            not self.root.is_dir()
            or self.root.parent == self.root
            or self.root == Path.home()
        ):
            raise WorkspaceError("Select a project directory")
        self.storage = safe_child(self.root, ".devsquad")

    def snapshot(self) -> dict[str, str]:
        return self.scan().files

    def scan(self) -> Snapshot:
        result = Snapshot()
        files = result.files
        size = 0
        for directory, dirs, names in self.root.walk(on_error=_unreadable):
            if directory == self.root and ".devsquad" in dirs:
                dirs.remove(".devsquad")
            before = len(dirs)
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".")
                and d.lower() not in IGNORED
                and not linked(directory / d)
                and not (directory / d / ".git").exists(follow_symlinks=False)
            )
            result.pruned_directories += before - len(dirs)
            for name in sorted(names):
                if not (
                    name.endswith(".py") or name in {"pyproject.toml", "README.md"}
                ):
                    result.excluded["unsupported"] += 1
                    # Inventory only the extension. Never open unsupported content.
                    language = LANGUAGES.get(Path(name).suffix.lower())
                    if (
                        language
                        and not name.startswith(".")
                        and not SENSITIVE.search(name)
                    ):
                        result.other_languages[language] += 1
                    continue
                rel = (directory / name).relative_to(self.root).as_posix()
                try:
                    check_text(rel)
                    path = safe_child(self.root, rel)
                    if (
                        SENSITIVE.search(rel)
                        or name.startswith(".")
                        or not path.is_file()
                    ):
                        result.excluded["protected"] += 1
                        continue
                    if path.stat().st_size > 60000:
                        result.excluded["oversized"] += 1
                        continue
                    data = path.read_bytes().decode()
                    check_text(data)
                except UnicodeError:
                    result.excluded["encoding"] += 1
                    continue
                except WorkspaceError:
                    result.excluded["protected"] += 1
                    continue
                size += len(data)
                if size > 200000 or len(files) >= 300:
                    raise WorkspaceError(
                        "Select a smaller Python workspace (200k characters, 300 files)"
                    )
                files[rel] = data
        return result

    def validate(self, changes: list[FileChange], qa: bool) -> None:
        seen = set()
        for change in changes:
            name = change.path
            if name.lower() in seen:
                raise WorkspaceError("File outside agent permissions")
            check_python(name, change.content, qa)
            safe_child(self.root, name)
            seen.add(name.lower())

    def preflight(
        self,
        changes: list[FileChange],
        before: dict[str, str],
        owned: set[str],
        allow_edits: bool,
        qa: bool,
    ) -> None:
        self.validate(changes, qa)
        for edit in changes:
            target = safe_child(self.root, edit.path)
            if target.exists() and edit.path not in before:
                raise WorkspaceError("Refusing to overwrite an excluded file")
            if edit.path not in before or before[edit.path] == edit.content:
                continue
            if qa:
                raise WorkspaceError("QA cannot replace an existing test")
            if edit.path not in owned and not allow_edits:
                raise WorkspaceError(
                    "Existing files protected. Use --allow-edits for source edits"
                )

    def apply(
        self,
        changes: list[FileChange],
        before: dict[str, str],
        owned: set[str],
        allow_edits: bool,
        backup: Path,
        qa: bool,
    ) -> None:
        """Check the entire batch again immediately before writing."""
        self.preflight(changes, before, owned, allow_edits, qa)
        for edit in changes:
            target = safe_child(self.root, edit.path)
            previous = before.get(edit.path)
            if previous == edit.content:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if previous is None:
                with target.open("xb") as stream:
                    stream.write(edit.content.encode())
            else:
                if target.read_bytes() != previous.encode():
                    raise WorkspaceError("Workspace changed during write")
                original = safe_child(backup, edit.path + ".bak")
                original.parent.mkdir(parents=True, exist_ok=True)
                if not original.exists():
                    with original.open("xb") as stream:
                        stream.write(previous.encode())
                atomic_write(target, edit.content.encode())
