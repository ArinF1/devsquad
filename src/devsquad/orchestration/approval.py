"""Bind a human decision to one batch and its original workspace snapshot."""

import hashlib
import json
from difflib import unified_diff

from devsquad.errors import WorkspaceError
from devsquad.models.implementation import FileChange

from .state import Run, Status, Step


def pending_changes(state: Run) -> list[FileChange]:
    if state.status == Status.PENDING:
        if state.step == Step.WRITE and state.implementation:
            return state.implementation.files
        if state.step == Step.EVALUATE and state.attempts:
            return state.attempts[-1].plan.files
    raise WorkspaceError("No proposal awaiting approval")


def proposal_id(state: Run, changes: list[FileChange]) -> str:
    payload = [
        state.id,
        state.step,
        state.index,
        state.cycle,
        state.manifest,
        [edit.model_dump() for edit in changes],
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def preview(before: dict[str, str], changes: list[FileChange]) -> str:
    lines = []
    for edit in changes:
        old = before.get(edit.path)
        if old == edit.content:
            continue
        diff = unified_diff(
            (old or "").splitlines(keepends=True),
            edit.content.splitlines(keepends=True),
            fromfile="/dev/null" if old is None else f"a/{edit.path}",
            tofile=f"b/{edit.path}",
        )
        for line in diff:
            lines.append(line.replace("\r", r"\r"))
            if not line.endswith("\n"):
                lines.append("\n\\ No newline at end of file\n")
    return "".join(lines)
