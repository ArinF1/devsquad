"""Validate one disposable project profile. Callers hold the writer lock for updates."""

import hashlib
import sys
from pathlib import Path
from typing import Literal

from devsquad.errors import WorkspaceError
from devsquad.models.base import Model
from devsquad.tools.workspace import (
    Snapshot,
    atomic_write,
    check_data,
    digest,
    safe_child,
)

from .analysis import analyze
from .models import Hash, Profile

MAX_BYTES = 16 * 1024 * 1024
Status = Literal["current", "stale", "missing", "invalid"]


class Artifact(Model):
    profile: Profile
    checksum: Hash


class Lookup(Model):
    previous: Status
    rebuilt: bool
    profile: Profile | None


def _checksum(profile: Profile) -> str:
    return hashlib.sha256(profile.model_dump_json().encode()).hexdigest()


def _load(path: Path, snapshot: Snapshot) -> tuple[Status, Profile | None]:
    if not path.exists():
        return "missing", None
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        return "invalid", None
    try:
        artifact = Artifact.model_validate_json(path.read_bytes(), strict=True)
        profile = artifact.profile
        check_data(profile.model_dump(mode="json"))
        if artifact.checksum != _checksum(profile):
            return "invalid", None
    except (ValueError, WorkspaceError):
        return "invalid", None
    if (
        profile.fingerprint != digest(snapshot.files)
        or profile.python_version != sys.version.split()[0]
        or profile.excluded != snapshot.excluded
        or profile.other_languages != snapshot.other_languages
        or profile.pruned_directories != snapshot.pruned_directories
    ):
        return "stale", None
    if [f.path for f in profile.files] != sorted(snapshot.files):
        return "invalid", None
    return "current", profile


def knowledge(
    storage: Path,
    snapshot: Snapshot,
    *,
    inspect_only: bool = False,
    refresh: bool = False,
) -> Lookup:
    path = safe_child(storage, "project.json")
    previous, profile = _load(path, snapshot)
    rebuilt = not inspect_only and (refresh or profile is None)
    if rebuilt:
        profile = analyze(snapshot)
        check_data(profile.model_dump(mode="json"))
        data = (
            Artifact(profile=profile, checksum=_checksum(profile))
            .model_dump_json()
            .encode()
        )
        if len(data) > MAX_BYTES:
            raise WorkspaceError("Project analysis exceeds storage limit")
        atomic_write(path, data)

    return Lookup(previous=previous, rebuilt=rebuilt, profile=profile)
