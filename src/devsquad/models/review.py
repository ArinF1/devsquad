from typing import Literal, Self

from pydantic import Field, model_validator

from .base import Model, Text


class Finding(Model):
    severity: Literal["low", "medium", "high", "critical"]
    file: Text
    line: int | None = Field(default=None, ge=1)
    explanation: Text
    suggestion: Text


class Review(Model):
    verdict: Literal["APPROVED", "CHANGES_REQUESTED"]
    findings: list[Finding]

    @model_validator(mode="after")
    def explain(self) -> Self:
        if self.verdict == "CHANGES_REQUESTED" and not self.findings:
            raise ValueError("Missing feedback")
        return self
