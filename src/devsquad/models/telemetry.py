"""Checkpoint-safe observations. Never record prompts, output or diagnostics."""

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from devsquad.config.settings import Role

from .base import Model
from .usage import Usage


class CallResult(StrEnum):
    PENDING = "reserved"
    OK = "ok"
    INVALID = "invalid_response"
    ERROR = "provider_error"
    TIMEOUT = "timeout"
    BLOCKED = "blocked"
    INTERRUPTED = "interrupted"


class AgentCall(Model):
    role: Role
    ticket: str | None = None
    cycle: int | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(ge=0, allow_inf_nan=False)
    attempts: list[CallResult] = Field(min_length=1)
    usage: list[Usage | None] = Field(default_factory=list)

    @model_validator(mode="after")
    def aligned(self) -> "AgentCall":
        if self.usage and len(self.usage) != len(self.attempts):
            raise ValueError("Attempt count and usage history differ")
        if CallResult.PENDING in self.attempts[:-1]:
            raise ValueError("Only the last attempt can be outstanding")
        return self


class Telemetry(Model):
    schema_version: Literal[1, 2] = 1
    duration_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    duration_complete: bool = True
    calls: list[AgentCall] = Field(default_factory=list)
