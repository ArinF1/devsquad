from dataclasses import dataclass
from importlib.resources import files

from pydantic import ValidationError

from devsquad.config.settings import Role
from devsquad.errors import RetryableError, WorkspaceError
from devsquad.models.base import Model
from devsquad.providers.base import Provider, Request
from devsquad.tools.workspace import check_data


@dataclass(frozen=True)
class Agent[Input: Model, Output: Model]:
    role: Role
    input_type: type[Input]
    output_type: type[Output]
    permissions: tuple[str, ...]

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise WorkspaceError(f"{self.role} lacks permission for {permission}")

    def run(self, context: Input, provider: Provider, retries: int) -> Output:
        if "repository" in self.input_type.model_fields:
            self.require("snapshot")
        request = Request(
            role=self.role,
            instructions=files("devsquad.prompts")
            .joinpath(f"{self.role}.md")
            .read_text(encoding="utf-8"),
            context=self.input_type.model_validate(context).model_copy(deep=True),
            output_schema=self.output_type.model_json_schema(),
        )
        check_data(request.context.model_dump(mode="json"))
        for attempt in range(retries + 1):
            try:
                raw = provider.generate(request)
                if len(raw) > 500000:
                    raise RetryableError("Response too large")
                result = self.output_type.model_validate_json(raw, strict=True)
                check_data(result.model_dump(mode="json"))
                return result
            except (ValidationError, RetryableError) as exc:
                if attempt == retries:
                    if isinstance(exc, RetryableError):
                        raise
                    raise RetryableError(
                        f"Invalid structured output from {self.role}"
                    ) from None
        raise AssertionError("Invalid retry count")
