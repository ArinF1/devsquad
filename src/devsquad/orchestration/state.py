from enum import StrEnum
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from devsquad.config.settings import (
    Budget,
    CodexOptions,
    ContextPolicy,
    Price,
    ProviderName,
    Role,
    Workflow,
)
from devsquad.models.architecture import Architecture, PlannedArchitecture
from devsquad.models.base import Model, Text
from devsquad.models.implementation import Implementation
from devsquad.models.review import Review
from devsquad.models.task import Ticket
from devsquad.models.telemetry import Seconds, Telemetry
from devsquad.models.testing import Baseline, CaseOutcome, TestPlan, TestReport
from devsquad.models.usage import QuotaNotice


class Status(StrEnum):
    RUNNING = "RUNNING"
    PENDING = "AWAITING_APPROVAL"
    QUOTA = "WAITING_FOR_QUOTA"
    REJECTED = "REJECTED"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"
    HUMAN = "HUMAN_REVIEW_REQUIRED"
    COMPLETED = "COMPLETED"


class Step(StrEnum):
    PRODUCT = "product_manager"
    ARCHITECT = "architect"
    BASELINE = "test_baseline"
    BUILD = "backend_developer"
    WRITE = "apply_source"
    INSPECT = "qa_and_review"
    EVALUATE = "evaluate"


Decision = Literal["reinspect", "accepted", "revise", "repeated", "limit"]


class Attempt(Model):
    qa_seconds: Seconds | None = None
    ticket: str
    cycle: int
    implementation: Implementation
    revision: str
    plan: TestPlan
    report: TestReport
    review: Review
    source_revision: str | None = None
    decision: Decision | None = None

    @property
    def passed(self) -> bool:
        return (
            self.report.revision == self.revision
            and self.report.execution_error is None
            and self.report.outcome == "PASSED"
            and self.review.verdict == "APPROVED"
        )


class Run(Model):
    # Checkpoints predating ticket plans have no execution version.
    execution_version: Literal[1, 2] = 1
    wasi_evidence_version: Literal[1] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    baseline: Baseline | None = Field(default=None, exclude_if=lambda v: v is None)
    id: Annotated[str, Field(pattern="^[0-9a-f]{32}$")] = Field(
        default_factory=lambda: uuid4().hex
    )
    request: Text
    workflow: Workflow
    context_policy: ContextPolicy | None = Field(
        default=None, exclude_if=lambda p: p is None
    )
    codex: CodexOptions = Field(default_factory=CodexOptions)
    budget: Budget = Field(default_factory=Budget)
    pricing: list[Price] = Field(default_factory=list)
    providers: dict[Role, ProviderName]
    allow_edits: bool = False
    review_changes: bool = False
    approved_proposal: str | None = None
    status: Status = Status.RUNNING
    quota: list[QuotaNotice] = Field(
        default_factory=list, max_length=2, exclude_if=lambda v: not v
    )
    quota_start: int | None = Field(
        default=None, strict=True, ge=0, exclude_if=lambda v: v is None
    )
    step: Step = Step.PRODUCT
    tickets: list[Ticket] = Field(default_factory=list)
    index: int = Field(default=0, ge=0)
    cycle: int = Field(default=0, ge=0)
    architecture: PlannedArchitecture | Architecture | None = None
    implementation: Implementation | None = None
    attempts: list[Attempt] = Field(default_factory=list)
    manifest: dict[str, str] = Field(default_factory=dict)
    owned: list[str] = Field(default_factory=list)
    error: str | None = None
    failure: (
        Literal[
            "provider_failure",
            "infrastructure_failure",
            "timeout",
            "budget_exhausted",
            "measurement_unavailable",
            "context_limit",
        ]
        | None
    ) = None
    telemetry: Telemetry | None = None
    events: list[str] = Field(default_factory=list)

    @property
    def current(self) -> Ticket:
        return self.tickets[self.index]

    @property
    def simulated(self) -> bool:
        return ProviderName.MOCK in self.providers.values()

    def previous_cases(self) -> dict[str, CaseOutcome]:
        """Retain the original comparison and every subsequently observed identity."""
        if self.baseline is None:
            raise ValueError("Missing test baseline")
        previous = (
            {c.identity: c.outcome for c in self.baseline.suite.cases}
            if self.baseline.suite
            else {}
        )
        for attempt in self.attempts:
            if evidence := attempt.report.evidence:
                for case in evidence.cases:
                    previous.setdefault(case.identity, case.outcome)
        return previous
