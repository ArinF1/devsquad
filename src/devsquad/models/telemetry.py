"""Checkpoint-safe observations. Never record prompts, output or diagnostics."""

from enum import StrEnum

from pydantic import Field

from devsquad.config.settings import Role

from .base import Model


class CallResult(StrEnum):
    OK = "ok"
    INVALID = "invalid_response"
    ERROR = "provider_error"
    TIMEOUT = "timeout"
    BLOCKED = "blocked"
    INTERRUPTED = "interrupted"


class AgentCall(Model):
    role: Role
    duration_seconds: float = Field(ge=0)
    attempts: list[CallResult] = Field(min_length=1)


class Telemetry(Model):
    duration_seconds: float = Field(default=0, ge=0)
    calls: list[AgentCall] = Field(default_factory=list)
