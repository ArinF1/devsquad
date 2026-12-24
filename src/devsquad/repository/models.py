"""Versioned facts and explicitly inferred relationships."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from devsquad.models.base import Model
from devsquad.models.telemetry import Count, Seconds
from devsquad.tools.workspace import Exclusion

Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Name = Annotated[str, Field(min_length=1, max_length=512)]


class Symbol(Model):
    name: Name
    kind: Literal["class", "function", "async function", "method", "async method"]
    line: Annotated[int, Field(gt=0)]
    public_by_name: bool


class Import(Model):
    source: Name
    member: Name | None
    kind: Literal["internal", "stdlib", "declared", "unresolved", "ambiguous"]
    target: Name | None = None

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if (self.kind == "internal") != (self.target is not None):
            raise ValueError("Invalid internal import")
        return self


class Module(Model):
    path: str
    name: Name | None
    package: bool
    test: bool
    main_guard: bool
    symbols: list[Symbol]
    imports: list[Import]


class Project(Model):
    name: Name | None = None
    dependencies: list[Name] = Field(default_factory=list)
    optional_dependencies: dict[Name, list[Name]] = Field(default_factory=dict)
    scripts: dict[Name, Name] = Field(default_factory=dict)


Kind = Literal["python", "configuration", "documentation"]


class File(Model):
    path: str
    kind: Kind
    utf8_bytes: Count
    lines: Count


class Warning(Model):
    path: str
    reason: Literal[
        "python_parse",
        "configuration_parse",
        "module_name",
        "ambiguous_module",
    ]


class Profile(Model):
    schema_version: Literal[1]
    python_version: str
    fingerprint: Hash
    files: list[File] = Field(max_length=300)
    excluded: dict[Exclusion, Count]
    other_languages: dict[str, Count]
    pruned_directories: Count
    project: Project
    modules: list[Module] = Field(max_length=300)
    cycles: list[list[Name]]
    test_framework_imports: list[Literal["unittest", "pytest"]]
    warnings: list[Warning]
    analysis_seconds: Seconds

    @model_validator(mode="after")
    def check_inventory(self) -> Self:
        paths = {f.path for f in self.files}
        python = {f.path for f in self.files if f.kind == "python"}
        modules = {m.path for m in self.modules}
        failed = {w.path for w in self.warnings if w.reason == "python_parse"}
        if (
            len(paths) != len(self.files)
            or len(modules) != len(self.modules)
            or modules != python - failed
            or any(w.path not in paths for w in self.warnings)
        ):
            raise ValueError("Inconsistent analysis inventory")
        return self


class Summary(Model):
    profile_bytes: Count
    examined: Count
    analyzed: Count
    excluded: Count
    parsing_failures: Count
    complete: bool
    languages: dict[str, Count]
    source_bytes: Count
    source_lines: Count
    source_directories: list[str]
    test_directories: list[str]
    documentation: list[str]
    configuration: list[str]
    entry_points: list[str]
    internal_edges: Count
    symbols: Count
