"""Configuration and descriptive statistics for bounded benchmark repetitions."""

import hashlib
import json
from collections import Counter
from statistics import mean, variance
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field

from devsquad.accounting import Totals, totals
from devsquad.config.settings import Budget, CodexOptions, ProviderName, Role, Settings
from devsquad.errors import SquadError
from devsquad.models.base import Model

from .metrics import rate

if TYPE_CHECKING:
    from .scoring import Result

Selection = ProviderName | Literal["mixed"]
MAX_REPETITIONS = 10
Repetition = Annotated[int, Field(strict=True, ge=1, le=MAX_REPETITIONS)]


class TrialSettings(Model):
    repetitions: Repetition
    providers: dict[Role, ProviderName]
    codex: CodexOptions | None
    workflow_budget: Budget
    pricing_digest: str | None = Field(pattern=r"^[a-f0-9]{64}$")

    def missing_limits(self, budget: Budget) -> list[str]:
        if ProviderName.MOCK in self.providers.values():
            return []
        return [
            name
            for name in ("max_calls", "max_seconds", "max_cost_usd")
            if getattr(budget, name) is None
        ]


def configuration(
    settings: Settings,
    provider: Selection,
    scenario: Literal["standard", "incorrect"],
    repeat: int,
) -> TrialSettings:
    if provider == "mixed":
        providers = settings.providers()
        if set(providers.values()) != {ProviderName.CODEX, ProviderName.CLAUDE}:
            raise SquadError(
                "Mixed trials require both live providers and no mock roles"
            )
    else:
        providers = settings.providers(ProviderName(provider))
    if scenario == "incorrect" and provider != ProviderName.MOCK:
        raise SquadError("The incorrect scenario requires mock providers")
    prices = [
        p.model_dump(mode="json")
        for p in settings.pricing
        if p.provider in providers.values()
    ]
    return TrialSettings(
        repetitions=repeat,
        providers=providers,
        codex=settings.codex if ProviderName.CODEX in providers.values() else None,
        workflow_budget=settings.budget,
        pricing_digest=hashlib.sha256(
            json.dumps(prices, sort_keys=True).encode()
        ).hexdigest()
        if prices
        else None,
    )


class Sample(Model):
    measured: int
    mean: float | None
    sample_variance: float | None


def sample(values: list[float | None]) -> Sample:
    observed = [v for v in values if v is not None]
    return Sample(
        measured=len(observed),
        mean=mean(observed) if observed else None,
        sample_variance=variance(observed) if len(observed) > 1 else None,
    )


class TrialStats(Model):
    attempted: int
    outcomes: dict[str, int]
    verified: int
    success: Sample
    first_attempt_success_rate: float | None
    criteria_met: int
    criteria_checked: int
    cases_passed: int
    cases_checked: int
    inspections: int
    evidence_reports: int
    weak_passes: int | None
    introduced_failures: int | None
    final_qa_passes: int
    revisions: Sample
    retries: Sample
    workflow_seconds: Sample
    tokens: Sample
    usage: Totals | None


def missing_calls(results: list["Result"]) -> bool:
    return any(
        r.started_at
        and r.outcome not in ("budget_exhausted", "measurement_unavailable")
        and (not r.metrics or r.metrics.agent_calls is None)
        for r in results
    )


def observations(results: list["Result"]) -> TrialStats:
    attempted = [r for r in results if r.outcome != "skipped"]
    verified = [r for r in results if r.outcome in ("success", "incorrect")]
    recorded = [r.metrics for r in results if r.metrics]
    inspections = [i for m in recorded for i in m.inspections]
    evidence = [i.evidence for i in inspections if i.evidence]
    calls = [c for m in recorded for c in m.agent_calls or []]
    incomplete = missing_calls(results)
    return TrialStats(
        attempted=len(attempted),
        outcomes=dict(Counter(r.outcome for r in results)),
        verified=len(verified),
        success=sample([float(r.outcome == "success") for r in attempted]),
        first_attempt_success_rate=rate(
            sum(first_pass(r) for r in attempted), len(attempted)
        ),
        criteria_met=sum(r.criteria_met or 0 for r in verified),
        criteria_checked=sum(r.criteria for r in verified),
        cases_passed=sum(c.outcome == "passed" for r in verified for c in r.checks),
        cases_checked=sum(len(r.checks) for r in verified),
        inspections=len(inspections),
        evidence_reports=len(evidence),
        weak_passes=sum(e.weak for e in evidence) if evidence else None,
        introduced_failures=sum(e.introduced for e in evidence) if evidence else None,
        final_qa_passes=sum(
            bool(m.inspections and m.inspections[-1].qa == "PASSED") for m in recorded
        ),
        revisions=sample([m.revisions for m in recorded]),
        retries=sample([m.retries for m in recorded]),
        workflow_seconds=sample([m.duration_seconds for m in recorded]),
        tokens=sample([m.tokens for m in recorded if m.agent_calls]),
        usage=None if incomplete else totals(calls),
    )


def first_pass(result: "Result") -> bool:
    return bool(
        result.outcome == "success"
        and result.metrics
        and result.metrics.first_attempt_success_rate == 1
        and not result.metrics.revisions
    )
