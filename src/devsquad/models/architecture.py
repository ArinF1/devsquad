from typing import Literal

from pydantic import Field

from .base import Model, Text
from .task import TicketId


class TicketPlan(Model):
    """Expected work, never an authorization to write."""

    ticket: TicketId
    requires: list[TicketId] = Field(max_length=24)
    feasibility: Literal["provisional", "blocked"]
    constraints: Text
    evidence: list[Text] = Field(max_length=30)
    create: list[Text] = Field(max_length=20)
    edit: list[Text] = Field(max_length=20)
    tests: list[Text] = Field(max_length=10)
    reuse: list[Text] = Field(
        default_factory=list, max_length=30, exclude_if=lambda v: not v
    )
    steps: list[Text] = Field(max_length=30)
    verify: list[Text] = Field(max_length=30)

    def markdown(self) -> str:
        lines = [f"### {self.ticket} ({self.feasibility})", "", self.constraints]
        for label, paths in (
            ("Prerequisites", self.requires),
            ("Evidence", self.evidence),
            ("Create", self.create),
            ("Edit", self.edit),
            ("New tests", self.tests),
            ("Reuse unchanged", self.reuse),
        ):
            lines.append(f"- **{label}** " + (", ".join(paths) or "None"))
        for label, items in (
            ("Implementation", self.steps),
            ("Verify by criterion", self.verify),
        ):
            if items:
                lines.extend(["", f"**{label}**", ""])
                lines.extend(f"{i}. {item}" for i, item in enumerate(items, 1))
        return "\n".join(lines)


class Architecture(Model):
    specification: Text
    system_architecture: Text
    api_contracts: list[Text]
    database_schema: Text
    components: list[Text] = Field(min_length=1)
    tradeoffs: list[Text] = Field(min_length=1)
    plan: list[Text] = Field(min_length=1)
    mermaid: Text | None = None

    def markdown(self) -> str:
        sections = []
        for key, value in self.model_dump(exclude_none=True, exclude={"plans"}).items():
            body = (
                "\n".join(f"- {item}" for item in value)
                if isinstance(value, list)
                else value
            )
            if key == "mermaid":
                body = f"```mermaid\n{body}\n```"
            sections.append(f"## {key.replace('_', ' ').title()}\n\n{body}")
        return "\n\n".join(sections) + "\n"


class PlannedArchitecture(Architecture):
    plans: list[TicketPlan] = Field(min_length=1, max_length=25)

    @property
    def blocked(self) -> bool:
        return any(p.feasibility == "blocked" for p in self.plans)

    def markdown(self) -> str:
        return (
            super().markdown()
            + "\n## Ticket plans\n\n"
            + "\n\n".join(plan.markdown() for plan in self.plans)
            + "\n"
        )
