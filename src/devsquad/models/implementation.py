from pydantic import Field, field_validator

from .base import Model, Text


class FileChange(Model):
    path: Text
    content: str = Field(min_length=1, max_length=60000)

    @field_validator("content")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Empty file")
        return value


class Implementation(Model):
    files: list[FileChange] = Field(min_length=1, max_length=20)
    decisions: list[Text] = Field(min_length=1)
