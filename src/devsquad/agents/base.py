from dataclasses import dataclass
from importlib.resources import files
from time import perf_counter

from pydantic import ValidationError

from devsquad.config.settings import Role
from devsquad.errors import (
    ProviderError,
    ProviderTimeout,
    RetryableError,
    WorkspaceError,
)
from devsquad.models.base import Model
from devsquad.models.telemetry import AgentCall, CallResult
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

    def run(
        self,
        context: Input,
        provider: Provider,
        retries: int,
        calls: list[AgentCall] | None = None,
    ) -> Output:
        started = perf_counter()
        attempts: list[CallResult] = []
        try:
            return self._generate(context, provider, retries, attempts)
        finally:
            if calls is not None and attempts:
                calls.append(
                    AgentCall(
                        role=self.role,
                        duration_seconds=perf_counter() - started,
                        attempts=attempts,
                    )
                )

    def _generate(
        self,
        context: Input,
        provider: Provider,
        retries: int,
        attempts: list[CallResult],
    ) -> Output:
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
                    raise InvalidResponse("Response too large")
                result = self.output_type.model_validate_json(raw, strict=True)
                check_data(result.model_dump(mode="json"))
            except (ValidationError, InvalidResponse):
                attempts.append(CallResult.INVALID)
                if attempt == retries:
                    raise InvalidResponse(
                        f"Invalid structured output from {self.role}"
                    ) from None
            except ProviderError as exc:
                attempts.append(
                    CallResult.TIMEOUT
                    if isinstance(exc, ProviderTimeout)
                    else CallResult.ERROR
                )
                if attempt == retries or not isinstance(exc, RetryableError):
                    raise
            except KeyboardInterrupt:
                attempts.append(CallResult.INTERRUPTED)
                raise
            except WorkspaceError:
                attempts.append(CallResult.BLOCKED)
                raise
            else:
                attempts.append(CallResult.OK)
                return result
        raise AssertionError("Invalid retry count")


class InvalidResponse(RetryableError):
    """The provider returned data outside the response contract."""
