"""Versioned contracts. Only the request and initial source go to a workflow."""

import keyword
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from devsquad.config.settings import Workflow
from devsquad.models.base import Model, Text
from devsquad.tools.workspace import check_limits, check_python, check_text, is_test

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
ModuleName = Annotated[
    str,
    Field(pattern=r"^[a-z][a-z0-9_]{0,47}(\.[a-z][a-z0-9_]{0,47})*$", max_length=512),
]


class Case(Model):
    function: Identifier
    args: list[JsonValue]
    expected: JsonValue


class Criterion(Model):
    description: Text
    cases: list[Case] = Field(min_length=1, max_length=20)
    # Omit unused extensions from the original versioned definition digests.
    module: ModuleName | None = Field(default=None, exclude_if=lambda v: v is None)
    dependencies: list[ModuleName] = Field(
        default_factory=list, max_length=20, exclude_if=lambda v: not v
    )


def check_sources(files: dict[str, str]) -> None:
    check_limits(files)
    for path, content in files.items():
        check_python(path, content, qa=False)


class Benchmark(Model):
    id: Identifier
    version: int = Field(ge=1)
    description: Text
    difficulty: Literal["easy", "medium"]
    request: Text
    module: ModuleName
    initial_source: str = Field(default="", max_length=60000)
    fixture: dict[str, str] | None = Field(
        default=None, min_length=2, max_length=300, exclude_if=lambda v: v is None
    )
    # Additional visible workspace files are never verification dependencies.
    background: dict[str, str] = Field(
        default_factory=dict, max_length=300, exclude_if=lambda v: not v
    )
    criteria: list[Criterion] = Field(min_length=1, max_length=10)
    workflow: Workflow = Field(
        default_factory=lambda: Workflow(
            max_revision_cycles=1, timeout_seconds=60, retries=1
        )
    )
    case_timeout_seconds: int = Field(default=5, ge=1, le=60)

    @property
    def filename(self) -> str:
        return self.module.replace(".", "/") + ".py"

    @property
    def starters(self) -> dict[str, str]:
        if self.fixture is not None:
            return self.fixture | self.background
        return {self.filename: self.initial_source} if self.initial_source else {}

    def required(self, group: Criterion) -> set[str]:
        """Only explicit modules and their package initializers enter this guest."""
        paths = set()
        for module in [group.module or self.module, *group.dependencies]:
            parts = module.split(".")
            if any(keyword.iskeyword(p) for p in parts):
                raise ValueError("Invalid Python module")
            paths.add("/".join(parts) + ".py")
            for index in range(1, len(parts)):
                paths.add("/".join(parts[:index]) + "/__init__.py")
        return paths

    @property
    def targets(self) -> set[str]:
        return {p for group in self.criteria for p in self.required(group)}

    @property
    def feature(self) -> str:
        if self.fixture is not None:
            return f"{self.request} Update the existing modules using only the standard library."
        return f"{self.request} Implement everything in {self.filename} using only the standard library."

    @model_validator(mode="after")
    def check_contract(self) -> "Benchmark":
        check_text(self.request)
        targets = self.targets
        if self.fixture is None:
            if "." in self.module or any(
                c.module or c.dependencies for c in self.criteria
            ):
                raise ValueError("Package or dependency requires a fixture")
        elif (
            self.initial_source
            or self.fixture.keys() != targets
            or self.filename not in self.fixture
        ):
            raise ValueError(
                "Fixture must match exactly the required modules and initializers"
            )
        if any(path[:-3] + "/__init__.py" in targets for path in targets):
            raise ValueError("Ambiguous module and package")
        check_sources(self.fixture or {self.filename: self.initial_source})
        if self.background:
            if not self.fixture or targets.intersection(self.background):
                raise ValueError("Background requires a separate package fixture")
            check_limits(self.starters)
            for path, content in self.background.items():
                check_python(path, content, qa=is_test(path))
            names = {path.lower() for path in self.starters}
            if len(names) != len(self.starters) or any(
                path[:-3] + "/__init__.py" in names for path in names
            ):
                raise ValueError("Conflicting workspace files")
        if len({c.description for c in self.criteria}) != len(self.criteria):
            raise ValueError("Duplicate criterion")
        return self


def catalog(tasks: list[Benchmark]) -> dict[str, Benchmark]:
    by_id = {task.id: task for task in tasks}
    if not tasks or len(tasks) != len(by_id):
        raise ValueError("Expected unique benchmarks")
    return by_id


def criterion(
    description: str,
    function: str,
    *examples: tuple[list[JsonValue], JsonValue],
    module: str | None = None,
    dependencies: tuple[str, ...] = (),
) -> Criterion:
    return Criterion(
        description=description,
        module=module,
        dependencies=list(dependencies),
        cases=[
            Case(function=function, args=args, expected=expected)
            for args, expected in examples
        ],
    )


BENCHMARKS = catalog(
    [
        Benchmark(
            id="calculator",
            version=1,
            difficulty="easy",
            module="calculator",
            description="Implement four arithmetic operations.",
            request="Create calculator.py with calculate(a, op, b) for integers and operators +, -, *, /. Use true division. Return None for division by zero or unsupported operators.",
            criteria=[
                criterion(
                    "Signed addition and subtraction",
                    "calculate",
                    ([-6, "+", 8], 2),
                    ([2, "-", 7], -5),
                ),
                criterion(
                    "Multiplication and true division",
                    "calculate",
                    ([4, "*", -3], -12),
                    ([7, "/", 2], 3.5),
                ),
                criterion(
                    "Invalid operations",
                    "calculate",
                    ([9, "/", 0], None),
                    ([3, "^", 2], None),
                ),
            ],
        ),
        Benchmark(
            id="validation",
            version=1,
            difficulty="easy",
            module="validation",
            description="Validate an age without type coercion.",
            request="Create validation.py with valid_age(value) returning a bool. Accept only integers from 0 through 120 inclusive. Reject booleans and all other types.",
            criteria=[
                criterion(
                    "Inclusive bounds",
                    "valid_age",
                    ([0], True),
                    ([120], True),
                    ([59], True),
                ),
                criterion("Out of range", "valid_age", ([-1], False), ([121], False)),
                criterion(
                    "Strict input types",
                    "valid_age",
                    ([True], False),
                    (["5"], False),
                    ([8.0], False),
                    ([None], False),
                ),
            ],
        ),
        Benchmark(
            id="tasks",
            version=1,
            difficulty="medium",
            module="tasks",
            description="Apply ordered task list operations.",
            request='Create tasks.py with pending(actions). Each action is a pair ["add", title] or ["done", title]. Return pending titles in insertion order. Ignore duplicate adds and unknown completions. A completed title may be added again at the end.',
            criteria=[
                criterion(
                    "Add in order, ignore duplicates",
                    "pending",
                    ([[]], []),
                    ([[["add", "B"], ["add", "A"], ["add", "B"]]], ["B", "A"]),
                ),
                criterion(
                    "Complete known and unknown tasks",
                    "pending",
                    ([[["add", "A"], ["done", "X"], ["done", "A"]]], []),
                ),
                criterion(
                    "Reopen at the end",
                    "pending",
                    (
                        [[["add", "a"], ["add", "b"], ["done", "a"], ["add", "a"]]],
                        ["b", "a"],
                    ),
                ),
            ],
        ),
        Benchmark(
            id="median",
            version=1,
            difficulty="medium",
            module="stats",
            description="Fix incorrect medians for even and empty inputs.",
            request="Fix stats.py median(values) for unsorted lists of integers. Return the middle integer for odd lengths, the float mean of the middle two for even lengths and None for an empty list.",
            initial_source="def median(values):\n    return sorted(values)[len(values) // 2]\n",
            criteria=[
                criterion("Odd lengths", "median", ([[5, -1, 3]], 3), ([[0]], 0)),
                criterion(
                    "Even lengths", "median", ([[4, 1]], 2.5), ([[-2, 8, 3, 1]], 2.0)
                ),
                criterion("Empty input", "median", ([[]], None)),
            ],
        ),
        Benchmark(
            id="refactor",
            version=1,
            difficulty="easy",
            module="labels",
            description="Extract name normalization and preserve labels.",
            request="Refactor labels.py to extract a public normalize(name) helper that strips outer whitespace and title-cases a string. Reuse it in label(first, last), preserving the existing output including empty names.",
            initial_source='def label(first, last):\n    return last.strip().title() + ", " + first.strip().title()\n',
            criteria=[
                criterion(
                    "Normalize standalone names",
                    "normalize",
                    (["  mARY-jANE "], "Mary-Jane"),
                    (["   "], ""),
                ),
                criterion(
                    "Preserve formatted labels",
                    "label",
                    ([" ADA ", "loVELACE"], "Lovelace, Ada"),
                    (["Jo", " van der meer "], "Van Der Meer, Jo"),
                ),
                criterion(
                    "Preserve empty fields",
                    "label",
                    (["", "Li"], "Li, "),
                    (["", ""], ", "),
                ),
            ],
        ),
    ]
)
