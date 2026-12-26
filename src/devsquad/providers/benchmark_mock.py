"""Scripted proposals and deliberately shallow smoke tests for offline exercises."""

from dataclasses import dataclass, field

from devsquad.config.settings import Role
from devsquad.models.architecture import Architecture
from devsquad.models.implementation import FileChange, Implementation
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan

from .base import Request
from .mock import Mock, design_response


@dataclass(frozen=True)
class Script:
    source: str
    smoke: str
    correct: str
    incorrect: str
    additional: dict[str, str] = field(default_factory=dict)


SCRIPTS = {
    "calculator": Script(
        """def calculate(a, op, b):
    if op == '+':
        return a + b
    if op == '-':
        return a - b
    if op == '*':
        return a * b
    if op == '/' and b:
        return a / b
    return None
""",
        "self.assertEqual(subject.calculate(1, '+', 2), 3)",
        "a / b",
        "a // b",
    ),
    "validation": Script(
        """def valid_age(value):
    return type(value) is int and 0 <= value <= 120
""",
        "self.assertTrue(subject.valid_age(32))",
        "type(value) is int",
        "isinstance(value, int)",
    ),
    "tasks": Script(
        """def pending(actions):
    active = {}
    for action, title in actions:
        if action == 'add':
            active[title] = None
        else:
            active.pop(title, None)
    return list(active)
""",
        "self.assertEqual(subject.pending([('add', 'buy')]), ['buy'])",
        "list(active)",
        "sorted(active)",
    ),
    "median": Script(
        """def median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2
""",
        "self.assertEqual(subject.median([2, 1, 3]), 2)",
        "return None",
        "return 0",
    ),
    "refactor": Script(
        """def normalize(name):
    return name.strip().title()


def label(first, last):
    return normalize(last) + ', ' + normalize(first)
""",
        "self.assertEqual(subject.label('bob', 'smith'), 'Smith, Bob')",
        ".title()",
        ".capitalize()",
    ),
}


MULTI_SCRIPTS = {
    "shipping": Script(
        """from delivery.fees import postage


def total(subtotal, grams, express=False):
    return subtotal + postage(grams, express)
""",
        "self.assertEqual(subject.total(100, 300, True), 750)",
        "if grams and express",
        "if express",
        {
            "delivery/fees.py": """def postage(grams, express=False):
    base = 250 * ((grams + 499) // 500)
    return base + (400 if grams and express else 0)
"""
        },
    ),
    "picking": Script(
        """from .levels import available


def ready(rows):
    items = [sku for sku, *counts in rows if available(*counts)]
    return items
""",
        "self.assertEqual(subject.ready([['C', 2, 1]]), ['C'])",
        "return items",
        "return sorted(items)",
        {
            "stock/levels.py": """def available(on_hand, reserved=0):
    return max(0, on_hand - reserved)
"""
        },
    ),
}


LARGE_SCRIPTS = {
    "renewal": Script(
        """from .policy import deadline


def active(end, today, grace=0):
    return today <= deadline(end, grace)
""",
        "self.assertTrue(subject.active(20, 21, 3))",
        "today <=",
        "today <",
    ),
    "recipients": Script(
        """from .keys import identity


def unique(names):
    seen = set()
    result = []
    for name in names:
        key = identity(name)
        if key and key not in seen:
            result.append(name.strip())
            seen.add(key)
    return result
""",
        "self.assertEqual(subject.unique([' Ann ', 'ANN']), ['Ann'])",
        "key = identity(name)",
        "key = name.strip().lower()",
    ),
}


REGRESSION_SCRIPTS = {
    "refunds": Script(
        """def split(cents, count):
    base, extra = divmod(cents, count)
    return [base + (i < extra) for i in range(count)]
""",
        "self.assertEqual(subject.split(8, 2), [4, 4])",
        "i < extra",
        "i >= count - extra",
    ),
    "slots": Script(
        """def overlaps(a, b, c, d):
    return a < d and c < b
""",
        "self.assertTrue(subject.overlaps(2, 6, 3, 5))",
        "c < b",
        "c <= b",
    ),
}


class BenchmarkMock(Mock):
    def __init__(self, task_id: str, module: str, feature: str, incorrect: bool):
        self.script = (SCRIPTS | MULTI_SCRIPTS | LARGE_SCRIPTS | REGRESSION_SCRIPTS)[
            task_id
        ]
        self.module = module
        self.feature = feature
        self.incorrect = incorrect

    def generate(self, request: Request) -> str:
        path = self.module.replace(".", "/") + ".py"
        sources = {path: self.script.source, **self.script.additional}
        match request.role:
            case Role.PRODUCT:
                return Backlog(
                    tickets=[
                        Ticket(
                            id="TASK-1",
                            title="Implement " + path,
                            description=self.feature,
                            user_story="As a user I want the requested module.",
                            priority="medium",
                            acceptance_criteria=[self.feature],
                        )
                    ]
                ).model_dump_json()
            case Role.ARCHITECT:
                return design_response(
                    request,
                    Architecture(
                        specification=self.feature,
                        system_architecture="Coordinated package changes"
                        if len(sources) > 1
                        else "One pure module",
                        api_contracts=[self.feature],
                        database_schema="No storage",
                        components=list(sources),
                        tradeoffs=["Standard library only"],
                        plan=["Implement the contract", "Run a smoke test"],
                    ),
                    sources,
                    "tests/test_smoke.py",
                )
            case Role.DEVELOPER:
                return Implementation(
                    files=[
                        FileChange(
                            path=name,
                            content=source.replace(
                                self.script.correct, self.script.incorrect
                            )
                            if self.incorrect
                            else source,
                        )
                        for name, source in sources.items()
                    ],
                    decisions=["Use a pure function"],
                ).model_dump_json()
            case Role.QA:
                test = f"""import unittest
import {self.module} as subject


class Smoke(unittest.TestCase):
    def test_example(self):
        {self.script.smoke}
"""
                return TestPlan(
                    files=[FileChange(path="tests/test_smoke.py", content=test)],
                    checks=["Smoke.test_example"],
                    bugs=[],
                ).model_dump_json()
            case Role.REVIEW:
                return super().generate(request)
