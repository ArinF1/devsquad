from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from importlib.resources import files
from time import perf_counter, perf_counter_ns

from pydantic import ValidationError

from devsquad.budgets import Meter, Recorder
from devsquad.config.settings import Budget, Role
from devsquad.errors import (
    ProviderError,
    ProviderQuota,
    ProviderTimeout,
    RetryableError,
    WindowExpired,
    WorkspaceError,
)
from devsquad.models.base import Model
from devsquad.models.telemetry import (
    AgentCall,
    AttemptTrace,
    CallResult,
    RequestProfile,
    Selection,
)
from devsquad.models.usage import ProviderResponse, QuotaNotice, Usage
from devsquad.providers.base import Provider, Request
from devsquad.tools.workspace import check_data


def _elapsed(start_ns: int) -> float:
    return (perf_counter_ns() - start_ns) / 1_000_000_000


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
        recorder: Recorder | None = None,
        *,
        selection: Selection | None = None,
        validate: Callable[[Output], None] | None = None,
        planned: bool = False,
    ) -> Output:
        started = perf_counter()
        if recorder is None:
            meter = Meter("workflow", Budget())
            if calls is not None:
                meter.calls = calls
            recorder = Recorder([meter], lambda: None, {}, [], None, None)
        if "repository" in self.input_type.model_fields:
            self.require("snapshot")
        building = perf_counter_ns()
        prompts = files("devsquad.prompts")
        instructions = prompts.joinpath(f"{self.role}.md").read_text(encoding="utf-8")
        if planned:
            instructions += "\n" + prompts.joinpath(f"{self.role}_plan.md").read_text(
                encoding="utf-8"
            )
        request = Request(
            role=self.role,
            instructions=instructions,
            context=self.input_type.model_validate(context).model_copy(deep=True),
            output_schema=self.output_type.model_json_schema(),
        )
        construction = _elapsed(building)
        serializing = perf_counter_ns()
        profile = RequestProfile(
            selection=selection,
            prompt=request.rendered.size,
            construction_seconds=construction,
            serialization_seconds=_elapsed(serializing),
        )
        call = None
        try:
            for attempt in range(retries + 1):
                waiting = perf_counter_ns()
                with recorder.serial or nullcontext():
                    call = recorder.reserve(self.role, call, profile)
                    request.trace = AttemptTrace(admission_seconds=_elapsed(waiting))
                    usage: Usage | None = None
                    outcome = CallResult.ERROR
                    try:
                        recorder.check_dispatch()
                        response = provider.generate(request)
                        if isinstance(response, ProviderResponse):
                            usage = response.usage
                        validating = perf_counter_ns()
                        try:
                            result = self._validate(response)
                            if validate:
                                validate(result)
                        finally:
                            request.trace.validation_seconds = _elapsed(validating)
                    except (ValidationError, InvalidResponse) as error:
                        outcome = CallResult.INVALID
                        if attempt == retries:
                            if isinstance(error, InvalidPlan):
                                raise
                            if self.role == Role.ARCHITECT and validate:
                                raise InvalidPlan(
                                    "Invalid architect response. Supply one complete plan per ticket "
                                    "with valid paths, prerequisites and verification steps."
                                ) from None
                            raise InvalidResponse(
                                f"Invalid structured output from {self.role}"
                            ) from None
                    except ProviderQuota as exc:
                        notice = exc.notice
                        if (
                            not isinstance(notice, QuotaNotice)
                            or notice.role != self.role
                            or notice.provider != recorder.providers.get(self.role)
                            or (exc.usage and exc.usage.provider != notice.provider)
                        ):
                            raise ProviderError("Invalid quota attribution") from None
                        usage = exc.usage
                        request.trace.quota = notice
                        outcome = CallResult.QUOTA
                        raise
                    except ProviderError as exc:
                        usage = exc.usage or usage
                        if isinstance(exc, ProviderTimeout):
                            outcome = CallResult.TIMEOUT
                        if attempt == retries or not isinstance(exc, RetryableError):
                            if isinstance(exc, ProviderTimeout):
                                raise ProviderTimeout("Provider timed out") from None
                            raise ProviderError("Provider execution failed") from None
                    except (KeyboardInterrupt, WindowExpired):
                        outcome = CallResult.INTERRUPTED
                        raise
                    except WorkspaceError:
                        outcome = CallResult.BLOCKED
                        raise
                    else:
                        outcome = CallResult.OK
                        return result
                    finally:
                        request.trace.elapsed_seconds = _elapsed(waiting)
                        recorder.finish(call, outcome, usage, request.trace)
            raise AssertionError("Invalid retry count")
        finally:
            if call is not None:
                recorder.complete(call, perf_counter() - started)

    def _validate(self, response: str | ProviderResponse) -> Output:
        if isinstance(response, ProviderResponse):
            if response.status == "failed":
                raise ProviderError("Provider execution failed")
            if response.status == "invalid":
                raise InvalidResponse("Invalid provider envelope")
            raw = response.content
        else:
            raw = response
        if not isinstance(raw, str) or len(raw) > 500000:
            raise InvalidResponse("Invalid response")
        result = self.output_type.model_validate_json(raw, strict=True)
        check_data(result.model_dump(mode="json"))
        return result


class InvalidResponse(RetryableError):
    """The provider returned data outside the response contract."""


class InvalidPlan(InvalidResponse):
    """Fixed local diagnostics only. Never include provider text or paths."""
