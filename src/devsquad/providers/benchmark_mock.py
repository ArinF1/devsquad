"""Scripted proposals and deliberately shallow smoke tests for offline exercises."""

from dataclasses import dataclass

from devsquad.config.settings import Role
from devsquad.models.architecture import Architecture
from devsquad.models.implementation import FileChange, Implementation
from devsquad.models.task import Backlog, Ticket
from devsquad.models.testing import TestPlan

from .base import Request
from .mock import Mock


@dataclass(frozen=True)
class Script:
    source: str
    smoke: str
    correct: str
    incorrect: str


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


class BenchmarkMock(Mock):
    def __init__(self, task_id: str, module: str, feature: str, incorrect: bool):
        self.script = SCRIPTS[task_id]
        self.module = module
        self.feature = feature
        self.incorrect = incorrect

    def generate(self, request: Request) -> str:
        path = self.module + ".py"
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
                return Architecture(
                    specification=self.feature,
                    system_architecture="One pure module",
                    api_contracts=[self.feature],
                    database_schema="No storage",
                    components=[path],
                    tradeoffs=["Standard library only"],
                    plan=["Implement the contract", "Run a smoke test"],
                ).model_dump_json()
            case Role.DEVELOPER:
                source = self.script.source
                if self.incorrect:
                    source = source.replace(self.script.correct, self.script.incorrect)
                return Implementation(
                    files=[FileChange(path=path, content=source)],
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
