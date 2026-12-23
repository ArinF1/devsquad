from pydantic import Field

from .base import Model, Text


class FileChange(Model):
    path: Text
    content: str = Field(min_length=1, max_length=60000, pattern=r"\S")


class Implementation(Model):
    files: list[FileChange] = Field(min_length=1, max_length=20)
    decisions: list[Text] = Field(min_length=1)
