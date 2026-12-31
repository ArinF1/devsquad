"""Admission control shared by retries, parallel agents and successive benchmarks."""

from collections.abc import Callable
from decimal import Decimal
from threading import Lock
from time import perf_counter
from typing import Literal

from devsquad.accounting import Totals, estimate, totals
from devsquad.config.settings import Budget, Price, ProviderName, Role
from devsquad.errors import ProviderError, ProviderQuota, ProviderTimeout, SquadError
from devsquad.models.base import Model
from devsquad.models.telemetry import (
    AgentCall,
    AttemptTrace,
    CallResult,
    RequestProfile,
)
from devsquad.models.usage import QuotaNotice, Usage


class BudgetStop(SquadError):
    def __init__(self, scope: str, resource: str, *, missing: bool = False):
        self.kind: Literal["budget_exhausted", "measurement_unavailable"] = (
            "measurement_unavailable" if missing else "budget_exhausted"
        )
        reason = "measurement unavailable" if missing else "budget exhausted"
        super().__init__(
            f"{scope} {resource} {reason}. Check usage and limits before starting a new run."
        )


class Balance(Model):
    limits: Budget
    remaining_calls: int | None = None
    remaining_tokens: int | None = None
    remaining_cost_usd: Decimal | None = None
    remaining_seconds: float | None = None


def balance(limits: Budget, usage: Totals, seconds: float | None) -> Balance:
    result = Balance(limits=limits)
    if limits.max_calls is not None:
        result.remaining_calls = max(0, limits.max_calls - usage.calls)
    if limits.max_tokens is not None and usage.tokens is not None:
        result.remaining_tokens = max(0, limits.max_tokens - usage.tokens)
    if limits.max_cost_usd is not None and usage.estimated_cost_usd is not None:
        result.remaining_cost_usd = max(
            Decimal(0), limits.max_cost_usd - usage.estimated_cost_usd
        )
    if limits.max_seconds is not None and seconds is not None:
        result.remaining_seconds = max(0, limits.max_seconds - seconds)
    return result


class Meter:
    def __init__(self, scope: str, limits: Budget, elapsed: float = 0):
        self.scope = scope
        self.limits = limits
        self.started = perf_counter() - elapsed
        self.calls: list[AgentCall] = []

    @property
    def elapsed(self) -> float:
        return perf_counter() - self.started

    @property
    def needs_usage(self) -> bool:
        return (
            self.limits.max_tokens is not None or self.limits.max_cost_usd is not None
        )

    def check_time(self) -> None:
        if (
            self.limits.max_seconds is not None
            and self.elapsed >= self.limits.max_seconds
        ):
            raise BudgetStop(self.scope, "duration")

    def check(self, *, before: bool, required_calls: int = 1) -> None:
        self.check_time()
        limits = self.limits
        if (
            before
            and limits.max_calls is not None
            and sum(len(c.attempts) for c in self.calls) + required_calls
            > limits.max_calls
        ):
            raise BudgetStop(self.scope, "call")
        if not self.needs_usage:
            return
        usage = totals(self.calls)
        for resource, limit, value in (
            ("token", limits.max_tokens, usage.tokens),
            ("estimated USD", limits.max_cost_usd, usage.estimated_cost_usd),
        ):
            if limit is None:
                continue
            if value is None:
                raise BudgetStop(self.scope, resource, missing=True)
            if value > limit or (before and value == limit):
                raise BudgetStop(self.scope, resource)


class Recorder:
    """Hold the short reservation lock through disk commit, never through inference."""

    def __init__(
        self,
        meters: list[Meter],
        persist: Callable[[], None],
        providers: dict[Role, ProviderName],
        prices: list[Price],
        ticket: str | None,
        cycle: int | None,
        check_dispatch: Callable[[], None] = lambda: None,
    ):
        self.meters = meters
        self.persist = persist
        self.providers = providers
        self.prices = prices
        self.ticket = ticket
        self.cycle = cycle
        self.check_dispatch = check_dispatch
        self.quotas: list[QuotaNotice] = []
        self.interrupted = False
        self.lock = Lock()
        # With post-call limits another worker must wait for the missing counters.
        self.serial = Lock() if any(m.needs_usage for m in meters) else None

    def reserve(
        self, role: Role, call: AgentCall | None, request: RequestProfile
    ) -> AgentCall:
        with self.lock:
            if self.interrupted:
                raise KeyboardInterrupt
            for meter in self.meters:
                meter.check(before=True)
            self.check_dispatch()
            if self.quotas:
                # Do not start a queued inspector or retry after a confirmed stop.
                if call is not None:
                    if call.attempts[-1] == CallResult.TIMEOUT:
                        raise ProviderTimeout("Provider timed out")
                    raise ProviderError("Provider execution failed")
                raise ProviderQuota(self.quotas[0])
            if call is None:
                call = AgentCall(
                    role=role,
                    ticket=self.ticket,
                    cycle=self.cycle,
                    duration_seconds=None,
                    attempts=[CallResult.PENDING],
                    usage=[None],
                    request=request,
                    traces=[None],
                )
                for meter in self.meters:
                    meter.calls.append(call)
            else:
                call.attempts.append(CallResult.PENDING)
                call.usage.append(None)
                call.traces.append(None)
            self.persist()
            return call

    def finish(
        self,
        call: AgentCall,
        result: CallResult,
        usage: Usage | None,
        trace: AttemptTrace,
    ) -> None:
        with self.lock:
            if result == CallResult.INTERRUPTED:
                self.interrupted = True
            if trace.quota:
                self.quotas.append(trace.quota)
            call.attempts[-1] = result
            call.traces[-1] = trace
            if usage is None and call.role in self.providers:
                usage = Usage(provider=self.providers[call.role], source="unavailable")
            if usage is not None:
                call.usage[-1] = estimate(usage, self.prices)
            self.persist()
            if result != CallResult.INTERRUPTED:
                for meter in self.meters:
                    meter.check(before=False)

    def complete(self, call: AgentCall, duration: float) -> None:
        with self.lock:
            call.duration_seconds = duration
