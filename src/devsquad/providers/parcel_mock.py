"""Scripted team for the public parcel request, independent of the verifier."""

from devsquad.agents.team import BuildInput, DesignInput, Inspection
from devsquad.config.settings import Role
from devsquad.models.architecture import PlannedArchitecture, TicketPlan
from devsquad.models.implementation import FileChange, Implementation
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan

from .base import Request
from .mock import Mock


def _ticket(module: str, goal: str, *dependencies: str) -> Ticket:
    return Ticket(
        id=module,
        title="Update " + module + ".py",
        description=goal,
        user_story="As a customer I need predictable parcel prices.",
        priority="medium",
        dependencies=list(dependencies),
        acceptance_criteria=[goal],
    )


_TICKETS = [
    _ticket(
        "quote",
        "Add the remote fee once, only for nonempty orders. Default to local.",
        "transport",
        "zone",
    ),
    _ticket("transport", "Charge 8 per started box.", "packing"),
    _ticket("zone", "Charge 3 for remote addresses and zero locally."),
    _ticket(
        "packing", "Count started boxes of five units. Preserve single-unit orders."
    ),
]

_SOURCES = {
    "packing": "def boxes(units):\n    return (units + 4) // 5\n",
    "zone": "def extra(remote):\n    return 3 if remote else 0\n",
    "transport": "from packing import boxes\n\ndef base(units):\n    return 8 * boxes(units)\n",
    "quote": (
        "from transport import base\nfrom zone import extra\n\n"
        "def total(units, remote=False):\n    return base(units) + extra(remote) if units else 0\n"
    ),
}

_SMOKE = {
    "packing": "boxes(10), 2",
    "zone": "extra(remote=True), 3",
    "transport": "base(2), 8",
    "quote": "total(7, True), 19",
}


def _plan(ticket: Ticket) -> TicketPlan:
    module = ticket.id
    path = module + ".py"
    evidence = [path]
    if module == "packing":
        evidence.append("tests/test_existing.py")
    return TicketPlan(
        ticket=module,
        requires=ticket.dependencies,
        feasibility="provisional",
        constraints="Keep public names. Boundary behavior needs execution.",
        evidence=evidence,
        create=[],
        edit=[path],
        tests=[f"tests/test_{module}.py"],
        steps=[ticket.description],
        verify=[f"Exercise {module} with unittest and rerun existing tests."],
    )


class ParcelMock(Mock):
    def __init__(self, incorrect: bool):
        self.incorrect = incorrect

    def generate(self, request: Request) -> str:
        context = request.context
        if request.role == Role.PRODUCT:
            return Backlog(tickets=_TICKETS.copy()).model_dump_json()
        if isinstance(context, DesignInput):
            return PlannedArchitecture(
                specification="Compute parcel prices",
                system_architecture="Packing feeds transport. Quote combines transport and zone.",
                api_contracts=[
                    "boxes(units)",
                    "base(units)",
                    "extra(remote)",
                    "total(units, remote=False)",
                ],
                database_schema="No storage",
                components=list(_SOURCES),
                tradeoffs=["Integer prices only"],
                plan=["Implement independent rules before composition."],
                plans=[_plan(t) for t in context.tickets],
            ).model_dump_json()
        if isinstance(context, BuildInput):
            module = context.ticket.id
            source = _SOURCES[module]
            if module == "packing" and not any(
                "test_single" in failure
                for item in context.feedback
                for failure in item.report.failures
            ):
                source = source.replace("(units + 4)", "units")
            if module == "quote" and self.incorrect:
                source = source.replace(" if units else 0", "")
            return Implementation(
                files=[FileChange(path=module + ".py", content=source)],
                decisions=[
                    "Round up to keep the partly filled box."
                    if context.feedback
                    else "Use integer arithmetic."
                ],
            ).model_dump_json()
        if request.role == Role.QA and isinstance(context, Inspection):
            module = context.ticket.id
            test = (
                f"import unittest\nimport {module}\n\nclass Smoke(unittest.TestCase):\n"
                f"    def test_example(self): self.assertEqual({module}.{_SMOKE[module]})\n"
            )
            return TestPlan(
                files=[FileChange(path=f"tests/test_{module}.py", content=test)],
                checks=[f"{module} smoke example"],
                bugs=[],
            ).model_dump_json()
        return super().generate(request)
