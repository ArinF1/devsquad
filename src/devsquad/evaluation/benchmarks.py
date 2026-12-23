"""Versioned contracts. Only the request and initial source go to a workflow."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from devsquad.config.settings import Workflow
from devsquad.models.base import Model, Text
from devsquad.tools.workspace import check_text

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]


class Case(Model):
    function: Identifier
    args: list[JsonValue]
    expected: JsonValue


class Criterion(Model):
    description: Text
    cases: list[Case] = Field(min_length=1, max_length=20)


class Benchmark(Model):
    id: Identifier
    version: int = Field(ge=1)
    description: Text
    difficulty: Literal["easy", "medium"]
    request: Text
    module: Identifier
    initial_source: str = Field(default="", max_length=60000)
    criteria: list[Criterion] = Field(min_length=1, max_length=10)
    workflow: Workflow = Field(
        default_factory=lambda: Workflow(
            max_revision_cycles=1, timeout_seconds=60, retries=1
        )
    )
    case_timeout_seconds: int = Field(default=5, ge=1, le=60)

    @property
    def filename(self) -> str:
        return self.module + ".py"

    @property
    def feature(self) -> str:
        return f"{self.request} Implement everything in {self.filename} using only the standard library."

    @model_validator(mode="after")
    def check_contract(self) -> "Benchmark":
        check_text(self.request)
        check_text(self.initial_source)
        if len({c.description for c in self.criteria}) != len(self.criteria):
            raise ValueError("Duplicate criterion")
        return self


def catalog(tasks: list[Benchmark]) -> dict[str, Benchmark]:
    by_id = {task.id: task for task in tasks}
    if not tasks or len(tasks) != len(by_id):
        raise ValueError("Expected unique benchmarks")
    return by_id


def criterion(
    description: str, function: str, *examples: tuple[list[JsonValue], JsonValue]
) -> Criterion:
    return Criterion(
        description=description,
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
