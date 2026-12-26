"""Fixed responses for the offline doubling demonstration."""

from devsquad.agents.team import DesignInput
from devsquad.config.settings import Role
from devsquad.models.architecture import Architecture, PlannedArchitecture, TicketPlan
from devsquad.models.implementation import FileChange, Implementation
from devsquad.models.review import Review
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan

from .base import Request

SOURCE = FileChange(
    path="squad_demo.py",
    content="""def double(value: int) -> int:
    return value * 2
""",
)
TEST = FileChange(
    path="tests/test_squad_demo.py",
    content="""import unittest

from squad_demo import double


class DoubleTests(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(double(4), 8)

    def test_boundary(self):
        self.assertEqual(double(0), 0)
        self.assertEqual(double(-1), -2)
""",
)


def design_response(
    request: Request,
    architecture: Architecture,
    sources: dict[str, str],
    test: str,
) -> str:
    context = request.context
    if not isinstance(context, DesignInput) or context.allow_edits is None:
        return architecture.model_dump_json()
    plans = []
    for index, ticket in enumerate(context.tickets):
        create, edit, reuse = [], [], []
        for path, content in sources.items():
            if index or context.repository.get(path) == content:
                reuse.append(path)
            elif path in context.repository:
                edit.append(path)
            else:
                create.append(path)
        if index or test in context.repository:
            reuse.append(test)
        plans.append(
            TicketPlan(
                ticket=ticket.id,
                requires=ticket.dependencies,
                feasibility="provisional",
                constraints="Standard library. Runtime behavior unverified.",
                evidence=[path for path in sources if path in context.repository],
                create=create,
                edit=edit,
                tests=[] if test in reuse else [test],
                reuse=reuse,
                steps=architecture.plan,
                verify=[
                    "Check signed inputs with unittest."
                    if test == TEST.path
                    else "Exercise the public API in a smoke test."
                    for _ in ticket.acceptance_criteria
                ],
            )
        )
    return PlannedArchitecture(
        **architecture.model_dump(), plans=plans
    ).model_dump_json()


class Mock:
    def generate(self, request: Request) -> str:
        match request.role:
            case Role.PRODUCT:
                return Backlog(
                    tickets=[
                        Ticket(
                            id="DEMO-1",
                            title="Double an integer (simulation)",
                            description="Offline demonstration with a fixed feature.",
                            user_story="As a caller I can double an integer.",
                            priority="medium",
                            acceptance_criteria=[
                                "Double positive, zero and negative inputs."
                            ],
                        )
                    ]
                ).model_dump_json()
            case Role.ARCHITECT:
                return design_response(
                    request,
                    Architecture(
                        specification="Double an integer",
                        system_architecture="One pure module",
                        api_contracts=["double(value: int) -> int"],
                        database_schema="No storage",
                        components=["squad_demo.py handles arithmetic"],
                        tradeoffs=["No input coercion"],
                        plan=["Multiply by two", "Exercise signed inputs"],
                    ),
                    {SOURCE.path: SOURCE.content},
                    TEST.path,
                )
            case Role.DEVELOPER:
                return Implementation(
                    files=[SOURCE], decisions=["Use integer arithmetic"]
                ).model_dump_json()
            case Role.QA:
                return TestPlan(
                    files=[TEST],
                    checks=["DoubleTests covers positive, zero and negative inputs"],
                    bugs=[],
                ).model_dump_json()
            case Role.REVIEW:
                return Review(verdict="APPROVED", findings=[]).model_dump_json()
