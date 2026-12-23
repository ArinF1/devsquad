"""Each declaration binds a role to exactly one context and response type."""

from devsquad.config.settings import Role
from devsquad.models.architecture import Architecture
from devsquad.models.base import Model, Text
from devsquad.models.implementation import Implementation
from devsquad.models.review import Review
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan, TestReport

from .base import Agent


class Feature(Model):
    request: Text


class DesignInput(Model):
    tickets: list[Ticket]
    repository: dict[str, str]


class Feedback(Model):
    report: TestReport
    review: Review


class BuildInput(Model):
    ticket: Ticket
    architecture: Architecture
    repository: dict[str, str]
    feedback: list[Feedback]
    editable: list[str]


class Inspection(Model):
    ticket: Ticket
    architecture: Architecture
    repository: dict[str, str]
    implementation: Implementation
    revision: str


product_manager = Agent(Role.PRODUCT, Feature, Backlog, ())
architect = Agent(Role.ARCHITECT, DesignInput, Architecture, ("snapshot",))
developer = Agent(
    Role.DEVELOPER, BuildInput, Implementation, ("snapshot", "source_proposal")
)
qa = Agent(Role.QA, Inspection, TestPlan, ("snapshot", "test_proposal", "unittest"))
reviewer = Agent(Role.REVIEW, Inspection, Review, ("snapshot",))
