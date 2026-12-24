from functools import cached_property
from typing import Protocol

from pydantic import Field

from devsquad.config.settings import Role
from devsquad.models.base import Model
from devsquad.models.telemetry import AttemptTrace
from devsquad.models.usage import ProviderResponse
from devsquad.prompts.render import Rendered, render
from devsquad.tools.workspace import check_data


class Request(Model):
    role: Role
    instructions: str
    context: Model
    output_schema: dict[str, object]
    trace: AttemptTrace = Field(default_factory=AttemptTrace, exclude=True)

    @cached_property
    def rendered(self) -> Rendered:
        data = self.context.model_dump(mode="json")
        # Scan the entire decoded input before projecting the provider-facing view.
        check_data(data)
        return render(self.instructions, self.output_schema, data)

    def render(self) -> str:
        return self.rendered.text


class Provider(Protocol):
    def generate(self, request: Request) -> str | ProviderResponse: ...
