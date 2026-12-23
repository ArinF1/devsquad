import json

import pytest
from pydantic import ValidationError

from devsquad.agents import team
from devsquad.config.settings import ProviderName, Role, Settings, Workflow
from devsquad.errors import RetryableError, WorkspaceError
from devsquad.models.implementation import FileChange
from devsquad.models.review import Review
from devsquad.models.task import Backlog
from devsquad.providers.mock import Mock


@pytest.mark.parametrize("dependency", ["missing", "DEMO-1"])
def test_backlog_rejects_bad_dependency(dependency):
    backlog = team.product_manager.run(team.Feature(request="build"), Mock(), 0)
    ticket = backlog.tickets[0]
    ticket.dependencies = [dependency]
    with pytest.raises(ValidationError):
        Backlog(tickets=[ticket])


def test_no_duplicate_ids():
    ticket = team.product_manager.run(team.Feature(request="x"), Mock(), 0).tickets[0]
    with pytest.raises(ValidationError):
        Backlog(tickets=[ticket, ticket])


def test_reviewer_read_only_contract():
    assert team.reviewer.permissions == ("snapshot",)
    with pytest.raises(WorkspaceError):
        team.reviewer.require("source_proposal")
    with pytest.raises(ValidationError):
        Review.model_validate({"verdict": "APPROVED", "findings": [], "files": ["bad"]})
    with pytest.raises(ValidationError):
        Review(verdict="CHANGES_REQUESTED", findings=[])


def test_source_proposals_must_contain_non_whitespace():
    with pytest.raises(ValidationError):
        FileChange(path="module.py", content="  \n\t")
    assert FileChange(path="module.py", content="a = 1\n").content == "a = 1\n"


def test_config(monkeypatch):
    monkeypatch.setenv("DEVSQUAD_WORKFLOW__MAX_REVISION_CYCLES", "0")
    monkeypatch.setenv("DEVSQUAD_AGENTS__ARCHITECT__PROVIDER", "codex")
    settings = Settings()
    assert settings.workflow.max_revision_cycles == 0
    assert settings.providers()[Role.ARCHITECT] == ProviderName.CODEX
    assert set(settings.providers(ProviderName.CLAUDE).values()) == {
        ProviderName.CLAUDE
    }
    for bad in (
        {"max_revision_cycles": -1},
        {"timeout_seconds": 0},
        {"require_human_merge_approval": False},
    ):
        with pytest.raises(ValidationError):
            Workflow.model_validate(bad)


def test_retry_limit_and_invalid_response():
    calls = []

    class Invalid:
        def generate(self, request):
            calls.append(request)
            return "invalid"

    with pytest.raises(RetryableError):
        team.product_manager.run(team.Feature(request="build"), Invalid(), 2)
    assert len(calls) == 3
    assert "Product Manager" in calls[0].render()


def test_no_secret_in_output():
    class Leaky(Mock):
        def generate(self, request):
            data = json.loads(super().generate(request))
            data["tickets"][0]["title"] = "sk-" + "a" * 30
            return json.dumps(data)

    with pytest.raises(WorkspaceError):
        team.product_manager.run(team.Feature(request="build"), Leaky(), 1)
