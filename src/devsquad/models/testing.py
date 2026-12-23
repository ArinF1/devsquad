from typing import Literal

from pydantic import Field

from .base import Model, Text
from .implementation import FileChange


class TestPlan(Model):
    files: list[FileChange] = Field(min_length=1, max_length=10)
    checks: list[Text] = Field(min_length=1)
    bugs: list[Text]


class TestReport(Model):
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
