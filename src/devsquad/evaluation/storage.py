"""Local reports contain observations and digests, never generated source."""

import re
import subprocess
from pathlib import Path

from devsquad.budgets import balance
from devsquad.config.settings import ProviderName, Role
from devsquad.errors import ProviderError, WorkspaceError
from devsquad.orchestration.storage import Store
from devsquad.providers.process import executable
from devsquad.tools.workspace import Workspace, atomic_write, check_data, safe_child

from .context import context_report
from .metrics import Metrics, breakdown
from .scoring import Evaluation, Outcome, score, summarize


def _check_usage(metrics: Metrics, version: int) -> None:
    if (
        metrics.agent_calls is None
        or metrics.budget is None
        or set(metrics.providers) != set(Role)
    ):
        raise WorkspaceError("Missing workflow telemetry")
    usage = breakdown(metrics.agent_calls, metrics.providers)
    if (
        metrics.usage != usage
        or (version >= 3 and metrics.context != context_report(metrics.agent_calls))
        or metrics.tokens != usage.total.tokens
        or metrics.estimated_cost_usd != usage.total.estimated_cost_usd
        or metrics.budget
        != balance(metrics.budget.limits, usage.total, metrics.duration_seconds)
    ):
        raise WorkspaceError("Inconsistent workflow usage")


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


def _check_trials(report: Evaluation) -> None:
    plan = report.trials
    if report.schema_version < 4:
        if (
            plan
            or report.provider == "mixed"
            or any(r.repetition is not None for r in report.results)
            or len({r.benchmark for r in report.results}) != len(report.results)
        ):
            raise WorkspaceError("Invalid evaluation metadata")
        return
    if (
        not plan
        or not report.results
        or not report.budget
        or report.duration_seconds is None
    ):
        raise WorkspaceError("Missing trial settings")
    providers = set(plan.providers.values())
    expected = (
        {ProviderName.CODEX, ProviderName.CLAUDE}
        if report.provider == "mixed"
        else {report.provider}
    )
    if (
        set(plan.providers) != set(Role)
        or providers != expected
        or (plan.codex is not None) != (ProviderName.CODEX in providers)
        or (report.scenario == "incorrect" and not report.simulated)
    ):
        raise WorkspaceError("Inconsistent trial providers")
    tasks = [r for r in report.results if r.repetition == 1]
    if len(tasks) * plan.repetitions != len(report.results) or len(
        {r.benchmark for r in tasks}
    ) != len(tasks):
        raise WorkspaceError("Invalid trial count")
    seen = set()
    stopped = False
    for index, result in enumerate(report.results):
        round_index, task_index = divmod(index, len(tasks))
        original = tasks[task_index]
        if (
            result.repetition != round_index + 1
            or result.benchmark != original.benchmark
            or result.version != original.version
            or result.definition_digest != original.definition_digest
            or result.workflow != original.workflow
            or result.case_timeout_seconds != original.case_timeout_seconds
            or result.criteria != original.criteria
            or result.expected_cases != original.expected_cases
        ):
            raise WorkspaceError("Inconsistent trial definition or order")
        if stopped and (
            result.started_at or result.metrics or result.outcome != Outcome.SKIPPED
        ):
            raise WorkspaceError("Trial continued after a stop")
        stopped = result.outcome not in (Outcome.SUCCESS, Outcome.INCORRECT)
        if not (metrics := result.metrics):
            continue
        if (
            metrics.run_id in seen
            or metrics.providers != plan.providers
            or metrics.simulated != report.simulated
            or not metrics.budget
            or metrics.budget.limits != plan.workflow_budget
        ):
            raise WorkspaceError("Inconsistent trial workflow")
        seen.add(metrics.run_id)
        for call in metrics.agent_calls or []:
            provider = plan.providers[call.role]
            requested = plan.codex if provider == ProviderName.CODEX else None
            if any(
                u
                and (
                    u.provider != provider
                    or (u.source == "synthetic" and not report.simulated)
                )
                for u in call.usage
            ) or any(t and t.requested != requested for t in call.traces):
                raise WorkspaceError("Inconsistent trial attribution")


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
            or report.summary
            != summarize(
                report.results,
                version=report.schema_version,
                duration_seconds=report.duration_seconds,
            )
            or report.simulated != (report.provider == "mock")
        ):
            raise WorkspaceError("Invalid evaluation metadata")
        _check_trials(report)
        efficiency = report.summary.efficiency
        if efficiency and (
            report.budget is None
            or report.budget
            != balance(report.budget.limits, efficiency.total, report.duration_seconds)
        ):
            raise WorkspaceError("Inconsistent evaluation budget")
        for result in report.results:
            if report.schema_version >= 2 and result.metrics:
                _check_usage(result.metrics, report.schema_version)
                if result.metrics.context_policy != report.context_policy:
                    raise WorkspaceError("Inconsistent evaluation context policy")
                for call in result.metrics.agent_calls or []:
                    selection = call.request.selection if call.request else None
                    expected = (
                        None if call.role == Role.PRODUCT else report.context_policy
                    )
                    if (selection.policy if selection else None) != expected:
                        raise WorkspaceError("Inconsistent request context policy")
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
