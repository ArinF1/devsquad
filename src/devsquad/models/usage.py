"""Normalized counters. Input includes both cache reads and cache writes."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, field_validator, model_validator

from devsquad.config.settings import ModelId, Price, ProviderName, Role

from .base import Model

Tokens = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Cost = Annotated[
    Decimal, Field(ge=0, allow_inf_nan=False, max_digits=44, decimal_places=22)
]


class QuotaNotice(Model):
    """Only a trusted adapter can assert exhaustion and an absolute UTC reset."""

    model_config = ConfigDict(frozen=True)
    role: Role
    provider: ProviderName
    reset_at: datetime | None = None

    @field_validator("reset_at", mode="before")
    @classmethod
    def utc_reset(cls, value: object) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, str) and value.endswith(("Z", "+00:00")):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
            raise ValueError("Expected an absolute UTC reset")
        return value

    def describe(self) -> str:
        reset = self.reset_at.isoformat() if self.reset_at else "unknown"
        return f"{self.role} | {self.provider} quota exhausted | reset {reset}"


class Usage(Model):
    provider: ProviderName
    source: Literal["codex_jsonl", "claude_json", "synthetic", "unavailable"]
    cli_version: str | None = Field(
        default=None, pattern=r"^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$", max_length=64
    )
    models: list[ModelId] = Field(default_factory=list, max_length=32)
    input_tokens: Tokens | None = None
    output_tokens: Tokens | None = None
    cached_input_tokens: Tokens | None = None
    cache_creation_tokens: Tokens | None = None
    reasoning_tokens: Tokens | None = None
    reported_cost_usd: Cost | None = None
    calculated_cost_usd: Cost | None = None
    price: Price | None = None
    currency: Literal["USD"] = "USD"

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (
            self.input_tokens is not None
            and (self.cached_input_tokens or 0) + (self.cache_creation_tokens or 0)
            > self.input_tokens
        ):
            raise ValueError("Cache counts exceed input")
        if (
            self.output_tokens is not None
            and (self.reasoning_tokens or 0) > self.output_tokens
        ):
            raise ValueError("Reasoning exceeds output")
        if self.source == "unavailable" and any(
            v is not None
            for v in (
                self.input_tokens,
                self.output_tokens,
                self.cached_input_tokens,
                self.cache_creation_tokens,
                self.reasoning_tokens,
                self.cost,
            )
        ):
            raise ValueError("Unavailable measurements cannot have values")
        if (self.source == "codex_jsonl" and self.provider != ProviderName.CODEX) or (
            self.source == "claude_json" and self.provider != ProviderName.CLAUDE
        ):
            raise ValueError("Mismatched provider")
        if (self.calculated_cost_usd is None) != (self.price is None):
            raise ValueError("Calculated costs require pricing evidence")
        if self.reported_cost_usd is not None and self.price:
            raise ValueError("Use only one estimate")
        return self

    @property
    def tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens

    @property
    def cost(self) -> Decimal | None:
        if self.reported_cost_usd is not None:
            return self.reported_cost_usd
        return self.calculated_cost_usd


class ProviderResponse(Model):
    content: str = Field(max_length=500000, repr=False)
    usage: Usage
    status: Literal["completed", "failed", "invalid"] = "completed"
