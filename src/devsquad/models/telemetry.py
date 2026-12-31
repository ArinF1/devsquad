"""Checkpoint-safe observations. Never record prompts, output or diagnostics."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from devsquad.config.settings import CodexOptions, ContextPolicy, Role

from .base import Model
from .usage import QuotaNotice, Usage

Count = Annotated[int, Field(strict=True, ge=0)]
Seconds = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
Component = Literal[
    "request",
    "tickets",
    "ticket",
    "architecture",
    "repository",
    "internal_imports",
    "snapshot_notice",
    "implementation",
    "revision",
    "editable",
    "feedback",
    "prerequisites",
    "allow_edits",
    "other",
]


class PromptSize(Model):
    characters: Count
    utf8_bytes: Count
    role_bytes: Count
    shared_bytes: Count
    schema_bytes: Count
    context_bytes: Count
    field_bytes: dict[Component, Count]
    framing_bytes: Count
    repository_files: Count
    repeated_value_bytes: Count
    source_references: Count

    @model_validator(mode="after")
    def reconcile(self) -> Self:
        if (
            self.utf8_bytes
            != (
                self.role_bytes
                + self.shared_bytes
                + self.schema_bytes
                + self.context_bytes
            )
            or not self.characters <= self.utf8_bytes <= 4 * self.characters
        ):
            raise ValueError("Inconsistent prompt size")
        if (
            self.context_bytes != sum(self.field_bytes.values()) + self.framing_bytes
            or self.repeated_value_bytes > self.context_bytes
            or self.repository_files > self.field_bytes.get("repository", 0)
            or self.source_references > self.field_bytes.get("implementation", 0)
        ):
            raise ValueError("Inconsistent context size")
        return self


class Reason(StrEnum):
    IMPLEMENTATION = "implementation"
    REVISION = "revision"
    FEEDBACK = "feedback"
    PATH = "ticket_path"
    MODULE = "ticket_module"
    PLAN = "plan"
    PREREQUISITE = "prerequisite"
    DEPENDENCY = "dependency"
    CALLER = "caller"
    TEST = "affected_test"
    TRANSITIVE = "indirect_caller"
    PACKAGE = "package"
    NAME = "related_name"
    FALLBACK = "fallback"


class Selection(Model):
    policy: ContextPolicy
    full_context_bytes: Count
    required_files: Count
    included: dict[Reason, Count]
    omitted: dict[Reason, Count]

    @model_validator(mode="after")
    def check_required(self) -> Self:
        required = {
            Reason.IMPLEMENTATION,
            Reason.REVISION,
            Reason.FEEDBACK,
            Reason.PATH,
            Reason.MODULE,
        }
        added = {Reason.PLAN, Reason.PREREQUISITE}
        if self.policy.version == 1 and added.intersection(self.included):
            raise ValueError("Planning evidence requires context policy 2")
        required.update(added)
        if required.intersection(self.omitted) or self.required_files != sum(
            self.included.get(reason, 0) for reason in required
        ):
            raise ValueError("Inconsistent required context")
        return self


class RequestProfile(Model):
    prompt: PromptSize
    construction_seconds: Seconds
    serialization_seconds: Seconds
    selection: Selection | None = Field(default=None, exclude_if=lambda s: s is None)

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        if self.selection:
            s = self.selection
            if (
                self.prompt.context_bytes
                > min(s.policy.max_bytes, s.full_context_bytes)
                or sum(s.included.values()) != self.prompt.repository_files
                or s.required_files > self.prompt.repository_files
                or bool(s.omitted) != ("snapshot_notice" in self.prompt.field_bytes)
            ):
                raise ValueError("Inconsistent context selection")
        return self


class AttemptTrace(Model):
    quota: QuotaNotice | None = Field(default=None, exclude_if=lambda v: v is None)
    admission_seconds: Seconds | None = None
    preparation_seconds: Seconds | None = None
    subprocess_seconds: Seconds | None = None
    parsing_seconds: Seconds | None = None
    validation_seconds: Seconds | None = None
    elapsed_seconds: Seconds | None = None
    requested: CodexOptions | None = None

    @model_validator(mode="after")
    def bounded(self) -> Self:
        stages = (
            self.admission_seconds,
            self.preparation_seconds,
            self.subprocess_seconds,
            self.parsing_seconds,
            self.validation_seconds,
        )
        if self.elapsed_seconds is not None and (
            sum(s for s in stages if s is not None) > self.elapsed_seconds + 1e-9
        ):
            raise ValueError("Attempt stages exceed elapsed time")
        return self


class CallResult(StrEnum):
    PENDING = "reserved"
    OK = "ok"
    INVALID = "invalid_response"
    ERROR = "provider_error"
    QUOTA = "quota_exhausted"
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
    request: RequestProfile | None = None
    traces: list[AttemptTrace | None] = Field(default_factory=list)

    @model_validator(mode="after")
    def aligned(self) -> "AgentCall":
        if self.usage and len(self.usage) != len(self.attempts):
            raise ValueError("Attempt count and usage history differ")
        if self.request or self.traces:
            if not self.request or len(self.traces) != len(self.attempts):
                raise ValueError("Attempt count and request telemetry differ")
            for trace, outcome in zip(self.traces, self.attempts, strict=True):
                notice = trace.quota if trace else None
                if bool(notice) != (outcome == CallResult.QUOTA) or (
                    notice and notice.role != self.role
                ):
                    raise ValueError("Inconsistent quota observation")
                if trace is None and outcome not in (
                    CallResult.PENDING,
                    CallResult.INTERRUPTED,
                ):
                    raise ValueError("Missing attempt trace")
        if CallResult.PENDING in self.attempts[:-1]:
            raise ValueError("Only the last attempt can be outstanding")
        if CallResult.QUOTA in self.attempts and (
            not self.traces or CallResult.QUOTA in self.attempts[:-1]
        ):
            raise ValueError("Quota must end an invocation")
        return self


class Telemetry(Model):
    schema_version: Literal[1, 2, 3] = 1
    duration_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    duration_complete: bool = True
    calls: list[AgentCall] = Field(default_factory=list)
