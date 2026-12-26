from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from devsquad.models.base import Model
from devsquad.tools.workspace import check_text


class Role(StrEnum):
    PRODUCT = "product_manager"
    ARCHITECT = "architect"
    DEVELOPER = "backend_developer"
    QA = "qa_engineer"
    REVIEW = "code_reviewer"


class ProviderName(StrEnum):
    MOCK = "mock"
    CODEX = "codex"
    CLAUDE = "claude_code"


Money = Annotated[
    Decimal, Field(ge=0, max_digits=24, decimal_places=16, allow_inf_nan=False)
]
ModelId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,95}$")]


class ContextPolicy(Model):
    """Hard limit on each technical role's serialized INPUT object."""

    version: Literal[1, 2] = 2
    max_bytes: int = Field(gt=0)


class Budget(Model):
    max_calls: int | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    max_cost_usd: Money | None = None
    max_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class Price(Model):
    """Opt-in flat USD rates per million tokens for one exact model."""

    version: int = Field(ge=1)
    provider: ProviderName
    model: ModelId
    source: str = Field(pattern=r"^https://[a-zA-Z0-9./_-]{1,180}$")
    effective: date
    expires: date
    input: Money
    cached: Money
    creation: Money
    output: Money

    @property
    def active(self) -> bool:
        return self.effective <= datetime.now(UTC).date() < self.expires

    @model_validator(mode="after")
    def valid_interval(self) -> Self:
        if self.expires <= self.effective or self.provider == ProviderName.MOCK:
            raise ValueError("Invalid price interval or provider")
        return self


class AgentConfig(Model):
    provider: ProviderName


class CodexOptions(Model):
    """Optional requests, never evidence of provider usage or pricing."""

    model: str | None = Field(
        default=None, pattern=r"^((gpt-|codex-)[a-zA-Z0-9]|o[1-9])[a-zA-Z0-9._-]{0,79}$"
    )
    reasoning_effort: Literal["low", "medium", "high", "xhigh"] | None = None

    @field_validator("model")
    @classmethod
    def safe_identifier(cls, value: str | None) -> str | None:
        if value is not None:
            check_text(value)
        return value


class Workflow(Model):
    max_revision_cycles: int = Field(default=3, ge=0, le=10)
    parallel_reviews: bool = True
    require_human_merge_approval: Literal[True] = True
    timeout_seconds: int = Field(default=180, ge=1, le=1800)
    retries: int = Field(default=1, ge=0, le=3)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DEVSQUAD_",
        env_nested_delimiter="__",
        extra="forbid",
        hide_input_in_errors=True,
    )
    agents: dict[Role, AgentConfig] = Field(default_factory=dict)
    codex: CodexOptions = Field(default_factory=CodexOptions)
    workflow: Workflow = Field(default_factory=Workflow)
    context_policy: ContextPolicy | None = None
    budget: Budget = Field(default_factory=Budget)
    evaluation_budget: Budget = Field(default_factory=Budget)
    pricing: list[Price] = Field(default_factory=list)

    def providers(
        self, override: ProviderName | None = None
    ) -> dict[Role, ProviderName]:
        return {
            r: override
            or (self.agents[r].provider if r in self.agents else ProviderName.MOCK)
            for r in Role
        }
