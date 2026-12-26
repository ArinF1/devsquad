from typing import Literal, Self

from pydantic import Field, model_validator

from .base import Model, Text
from .implementation import FileChange
from .telemetry import Count, Seconds

CaseOutcome = Literal["passed", "failed", "error", "skipped"]


class Observation(Model):
    module: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=512)
    outcome: CaseOutcome
    assertion: bool
    source_call: bool

    @property
    def identity(self) -> str:
        return f"{self.module}.{self.name}"

    @property
    def path(self) -> str:
        return "tests/" + self.module.replace(".", "/") + ".py"


class Suite(Model):
    cases: list[Observation] = Field(max_length=500)
    failures: list[Text]
    errors: list[Text]
    skipped: list[Text]

    @model_validator(mode="after")
    def reconcile(self) -> Self:
        if len({c.identity for c in self.cases}) != len(self.cases):
            raise ValueError("Ambiguous test identity")
        # A subtest can add multiple diagnostics. Fixture errors may precede startTest.
        for outcome, messages in (
            ("failed", self.failures),
            ("error", self.errors),
            ("skipped", self.skipped),
        ):
            if sum(c.outcome == outcome for c in self.cases) > len(messages):
                raise ValueError("Missing test diagnostics")
        return self


class Baseline(Model):
    revision: str
    seconds: Seconds
    suite: Suite | None


class CaseEvidence(Observation):
    origin: Literal["existing", "earlier", "proposed"]
    before: CaseOutcome | None

    @property
    def weak(self) -> bool:
        return (
            self.origin != "existing"
            and self.outcome == "passed"
            and not (self.assertion and self.source_call)
        )


class Evidence(Model):
    cases: list[CaseEvidence] = Field(max_length=500)
    missing: list[str]
    undiscovered: list[str]
    # One-based positions in the QA checks list, never criterion numbers.
    linked_checks: dict[Count, str] = Field(max_length=500)


class TestPlan(Model):
    files: list[FileChange] = Field(min_length=1, max_length=10)
    checks: list[Text] = Field(min_length=1)
    bugs: list[Text]


class TestReport(Model):
    evidence: Evidence | None = Field(default=None, exclude_if=lambda v: v is None)
    revision: str
    outcome: Literal["PASSED", "FAILED", "ERROR", "SKIPPED"]
    passed: int = Field(default=0, ge=0)
    failures: list[Text] = Field(default_factory=list)
    errors: list[Text] = Field(default_factory=list)
    skipped: list[Text] = Field(default_factory=list)
    checks: list[Text] = Field(default_factory=list)
    bugs: list[Text] = Field(default_factory=list)
    simulated: bool = False
    execution_error: Text | None = None
    timed_out: bool = False
