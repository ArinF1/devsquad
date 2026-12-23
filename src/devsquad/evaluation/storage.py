"""Local reports contain observations and digests, never generated source."""

import re
import subprocess
from pathlib import Path

from devsquad.errors import ProviderError, WorkspaceError
from devsquad.orchestration.storage import Store
from devsquad.providers.process import executable
from devsquad.tools.workspace import Workspace, atomic_write, check_data, safe_child

from .scoring import Evaluation, Outcome, score, summarize


def source_revision() -> str | None:
    # Identify the code running the experiment, never an unrelated output directory.
    root = Path(__file__).resolve().parents[3]
    if not (root / ".git").exists():
        return None

    def git(*args: str) -> str:
        return subprocess.check_output(
            [binary, "--no-optional-locks", *args],
            cwd=root,
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        ).strip()

    try:
        binary = executable("git")
        revision = git("rev-parse", "HEAD")
        dirty = git(
            "status", "--porcelain", "--", "src/devsquad", "pyproject.toml", "uv.lock"
        )
    except (OSError, ProviderError, subprocess.SubprocessError, UnicodeError):
        return None
    return (
        revision + ("-dirty" if dirty else "")
        if re.fullmatch("[0-9a-f]{40,64}", revision)
        else None
    )


class EvaluationStore:
    def __init__(self, root: Path):
        self.store = Store(Workspace(root))
        self.directory = safe_child(self.store.root, "evaluations")

    def path(self, evaluation_id: str) -> Path:
        if not re.fullmatch("[0-9a-f]{32}", evaluation_id):
            raise WorkspaceError("Invalid evaluation ID")
        return safe_child(self.directory, evaluation_id + ".json")

    def save(self, report: Evaluation) -> None:
        self.store.init()
        self.directory.mkdir(exist_ok=True)
        check_data(report.model_dump(mode="json"))
        atomic_write(self.path(report.id), report.model_dump_json(indent=2).encode())

    def load(self, evaluation_id: str) -> Evaluation:
        path = self.path(evaluation_id)
        if not path.is_file():
            raise WorkspaceError("Evaluation not found")
        report = Evaluation.model_validate_json(path.read_bytes())
        check_data(report.model_dump(mode="json"))
        if (
            report.id != evaluation_id
            or report.summary != summarize(report.results)
            or report.simulated != (report.provider == "mock")
            or len({r.benchmark for r in report.results}) != len(report.results)
        ):
            raise WorkspaceError("Invalid evaluation metadata")
        for result in report.results:
            if result.outcome not in (Outcome.SUCCESS, Outcome.INCORRECT):
                continue
            if score(result) != (result.outcome, result.criteria_met):
                raise WorkspaceError("Inconsistent verification evidence")
        return report

    def history(self) -> list[Evaluation]:
        reports = [
            self.load(p.stem)
            for p in self.directory.glob("*.json")
            if re.fullmatch("[0-9a-f]{32}", p.stem)
        ]
        return sorted(reports, key=lambda report: report.started_at, reverse=True)
