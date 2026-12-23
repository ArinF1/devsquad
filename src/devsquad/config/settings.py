from enum import StrEnum
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from devsquad.models.base import Model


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


class AgentConfig(Model):
    provider: ProviderName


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
    workflow: Workflow = Field(default_factory=Workflow)

    def providers(
        self, override: ProviderName | None = None
    ) -> dict[Role, ProviderName]:
        return {
            r: override
            or (self.agents[r].provider if r in self.agents else ProviderName.MOCK)
            for r in Role
        }
