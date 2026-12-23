from pydantic import Field

from .base import Model, Text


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
        for key, value in self.model_dump(exclude_none=True).items():
            body = (
                "\n".join(f"- {item}" for item in value)
                if isinstance(value, list)
                else value
            )
            if key == "mermaid":
                body = f"```mermaid\n{body}\n```"
            sections.append(f"## {key.replace('_', ' ').title()}\n\n{body}")
        return "\n\n".join(sections) + "\n"
