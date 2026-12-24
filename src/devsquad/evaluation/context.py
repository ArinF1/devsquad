"""Group prepared input and reported counters independently of budget accounting."""

from collections import Counter
from collections.abc import Iterable
from typing import Self

from devsquad.config.settings import Role
from devsquad.models.base import Model
from devsquad.models.telemetry import AgentCall, Component, Count, PromptSize, Seconds


class Timing(Model):
    measured: Count
    observed_seconds: Seconds | None

    @classmethod
    def collect(cls, values: Iterable[float | None]) -> Self:
        times = [value for value in values if value is not None]
        return cls(measured=len(times), observed_seconds=sum(times) if times else None)


class ContextTotals(Model):
    invocations: Count
    attempts: Count
    measured: Count
    observed_bytes: Count | None
    prompt: PromptSize | None
    input_tokens: Count | None
    output_tokens: Count | None
    cached_input_tokens: Count | None
    input_output_ratio: float | None
    cached_fraction: float | None
    construction: Timing
    serialization: Timing
    admission: Timing
    preparation: Timing
    subprocess: Timing
    parsing: Timing
    validation: Timing
    elapsed: Timing


class ContextReport(Model):
    total: ContextTotals
    retries: ContextTotals
    by_agent: dict[Role, ContextTotals]
    by_ticket: dict[str, ContextTotals]


def _combine(prompts: list[PromptSize]) -> PromptSize:
    counts: Counter[str] = Counter()
    fields: Counter[Component] = Counter()
    for prompt in prompts:
        counts.update(prompt.model_dump(exclude={"field_bytes"}))
        fields.update(prompt.field_bytes)
    return PromptSize.model_validate(dict(counts) | {"field_bytes": dict(fields)})


def _complete(values: Iterable[int | None], count: int) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if len(known) == count else None


def context_totals(calls: list[AgentCall], *, retries: bool = False) -> ContextTotals:
    start = int(retries)
    count = sum(len(c.attempts) - start for c in calls)
    # Retries reuse one immutable rendering. Count its size again, not its construction.
    profiles = [c.request for c in calls if c.request and not retries]
    prompts = [c.request.prompt for c in calls if c.request for _ in c.attempts[start:]]
    traces = [t for c in calls for t in c.traces[start:] if t is not None]
    usage = [u for c in calls for u in c.usage[start:] if u is not None]
    inputs = _complete((u.input_tokens for u in usage), count)
    outputs = _complete((u.output_tokens for u in usage), count)
    cached = _complete((u.cached_input_tokens for u in usage), count)
    return ContextTotals(
        invocations=0 if retries else len(calls),
        attempts=count,
        measured=len(prompts),
        observed_bytes=sum(p.utf8_bytes for p in prompts) if prompts else None,
        prompt=_combine(prompts) if prompts and len(prompts) == count else None,
        input_tokens=inputs,
        output_tokens=outputs,
        cached_input_tokens=cached,
        input_output_ratio=inputs / outputs if inputs is not None and outputs else None,
        cached_fraction=cached / inputs if cached is not None and inputs else None,
        construction=Timing.collect(p.construction_seconds for p in profiles),
        serialization=Timing.collect(p.serialization_seconds for p in profiles),
        admission=Timing.collect(t.admission_seconds for t in traces),
        preparation=Timing.collect(t.preparation_seconds for t in traces),
        subprocess=Timing.collect(t.subprocess_seconds for t in traces),
        parsing=Timing.collect(t.parsing_seconds for t in traces),
        validation=Timing.collect(t.validation_seconds for t in traces),
        elapsed=Timing.collect(t.elapsed_seconds for t in traces),
    )


def context_report(calls: list[AgentCall], *, suite: bool = False) -> ContextReport:
    # Ticket IDs are local to a single workflow, even in a multi-task suite.
    return ContextReport(
        total=context_totals(calls),
        retries=context_totals(calls, retries=True),
        by_agent={
            role: context_totals(group)
            for role in Role
            if (group := [c for c in calls if c.role == role])
        },
        by_ticket={}
        if suite
        else {
            ticket: context_totals([c for c in calls if c.ticket == ticket])
            for ticket in sorted({c.ticket for c in calls if c.ticket is not None})
        },
    )
