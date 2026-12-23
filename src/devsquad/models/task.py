from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .base import Model, Text

TicketId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")]


class Ticket(Model):
    id: TicketId
    title: Text
    description: Text
    user_story: Text
    acceptance_criteria: list[Text] = Field(min_length=1, max_length=30)
    priority: Literal["low", "medium", "high", "critical"]
    dependencies: list[TicketId] = Field(default_factory=list)
    status: Literal["TODO", "IN_PROGRESS", "DONE"] = "TODO"


class Backlog(Model):
    tickets: list[Ticket] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        pending = {t.id: t for t in self.tickets}
        if len(pending) != len(self.tickets) or any(
            t.status != "TODO" for t in self.tickets
        ):
            raise ValueError("Expected unique, new tickets")
        done: dict[str, Ticket] = {}
        while pending:
            ready = next(
                (t for t in pending.values() if set(t.dependencies) <= done.keys()),
                None,
            )
            if ready is None:
                raise ValueError("Missing or circular dependency")
            done[ready.id] = pending.pop(ready.id)
        self.tickets[:] = done.values()
        return self
