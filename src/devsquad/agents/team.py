"""Each declaration binds a role to exactly one context and response type."""

from typing import Annotated

from pydantic import Field

from devsquad.config.settings import Role
from devsquad.models.architecture import Architecture, PlannedArchitecture, TicketPlan
from devsquad.models.base import Model, Text
from devsquad.models.implementation import Implementation
from devsquad.models.review import Review
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan, TestReport
from devsquad.repository.context import ImportMap

from .base import Agent


class Feature(Model):
    request: Text


ImportHint = Annotated[ImportMap | None, Field(exclude_if=lambda value: value is None)]


class SnapshotNotice(Model):
    omitted_files: int = Field(gt=0)
    scope: str = "Selected by task and imports. Unseen files may exist. Never replace unseen files."


Notice = Annotated[SnapshotNotice | None, Field(exclude_if=lambda value: value is None)]


class DesignInput(Model):
    tickets: list[Ticket]
    repository: dict[str, str]
    internal_imports: ImportHint = None
    snapshot_notice: Notice = None
    allow_edits: bool | None = Field(default=None, exclude_if=lambda v: v is None)


class Feedback(Model):
    report: TestReport
    review: Review
    actions: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    prior_files: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)


class Prerequisite(Model):
    ticket: str
    files: list[str]
    passed: int


class TicketDesign(Model):
    system_architecture: Text
    api_contracts: list[Text]
    database_schema: Text
    tradeoffs: list[Text]
    plan: TicketPlan


class BuildInput(Model):
    ticket: Ticket
    architecture: Architecture | TicketDesign
    prerequisites: list[Prerequisite] = Field(
        default_factory=list, exclude_if=lambda v: not v
    )
    repository: dict[str, str]
    feedback: list[Feedback]
    editable: list[str]
    internal_imports: ImportHint = None
    snapshot_notice: Notice = None


class Inspection(Model):
    ticket: Ticket
    architecture: Architecture
    repository: dict[str, str]
    implementation: Implementation
    revision: str
    internal_imports: ImportHint = None
    snapshot_notice: Notice = None


product_manager = Agent(Role.PRODUCT, Feature, Backlog, ())
legacy_architect = Agent(Role.ARCHITECT, DesignInput, Architecture, ("snapshot",))
architect = Agent(Role.ARCHITECT, DesignInput, PlannedArchitecture, ("snapshot",))
developer = Agent(
    Role.DEVELOPER, BuildInput, Implementation, ("snapshot", "source_proposal")
)
qa = Agent(Role.QA, Inspection, TestPlan, ("snapshot", "test_proposal", "unittest"))
reviewer = Agent(Role.REVIEW, Inspection, Review, ("snapshot",))
