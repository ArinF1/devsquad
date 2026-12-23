"""One source of truth for budgets and reports. Never impute missing measurements."""

from decimal import Decimal, localcontext

from devsquad.config.settings import Price
from devsquad.models.base import Model
from devsquad.models.telemetry import AgentCall, CallResult
from devsquad.models.usage import Usage


def estimate(usage: Usage, prices: list[Price]) -> Usage:
    if usage.cost is not None or len(usage.models) != 1:
        return usage
    matches = [
        p
        for p in prices
        if p.model == usage.models[0] and p.provider == usage.provider and p.active
    ]
    if len(matches) != 1:
        return usage
    price = matches[0]
    inputs, outputs = usage.input_tokens, usage.output_tokens
    reads, writes = usage.cached_input_tokens, usage.cache_creation_tokens
    if inputs is None or outputs is None or reads is None or writes is None:
        return usage
    with localcontext() as ctx:
        ctx.prec = 50
        amount = (
            (inputs - reads - writes) * price.input
            + reads * price.cached
            + writes * price.creation
            + outputs * price.output
        ) / 1_000_000
    return Usage.model_validate(
        usage.model_dump() | {"price": price, "calculated_cost_usd": amount}
    )


class Totals(Model):
    calls: int = 0
    successful: int = 0
    invalid: int = 0
    token_measurements: int = 0
    cost_measurements: int = 0
    synthetic: int = 0
    observed_tokens: int | None = None
    observed_cost_usd: Decimal | None = None
    reported_cost_usd: Decimal | None = None
    calculated_cost_usd: Decimal | None = None
    tokens: int | None = None
    estimated_cost_usd: Decimal | None = None


def totals(
    calls: list[AgentCall], *, retries: bool = False, failed: bool = False
) -> Totals:
    amounts: list[Decimal] = []
    reported: list[Decimal] = []
    calculated: list[Decimal] = []
    tokens: list[int] = []
    count = successful = invalid = synthetic = 0
    for call in calls:
        for i, outcome in enumerate(call.attempts):
            if (retries and i == 0) or (failed and outcome == CallResult.OK):
                continue
            count += 1
            successful += outcome == CallResult.OK
            invalid += outcome == CallResult.INVALID
            usage = call.usage[i] if i < len(call.usage) else None
            if usage is None:
                continue
            synthetic += usage.source == "synthetic"
            if usage.tokens is not None:
                tokens.append(usage.tokens)
            if usage.cost is not None:
                amounts.append(usage.cost)
                if usage.reported_cost_usd is not None:
                    reported.append(usage.cost)
                else:
                    calculated.append(usage.cost)
    with localcontext() as ctx:
        ctx.prec = 50
        return Totals(
            calls=count,
            successful=successful,
            invalid=invalid,
            synthetic=synthetic,
            token_measurements=len(tokens),
            cost_measurements=len(amounts),
            observed_tokens=sum(tokens) if tokens else None,
            observed_cost_usd=sum(amounts, Decimal(0)) if amounts else None,
            reported_cost_usd=sum(reported, Decimal(0)) if reported else None,
            calculated_cost_usd=sum(calculated, Decimal(0)) if calculated else None,
            tokens=sum(tokens) if len(tokens) == count else None,
            estimated_cost_usd=sum(amounts, Decimal(0))
            if len(amounts) == count
            else None,
        )
