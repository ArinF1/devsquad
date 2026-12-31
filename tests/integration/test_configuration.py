"""Configuration boundaries shared by new workflows, diagnostics and previews."""

import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Settings
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.providers.process import CLIProvider


@pytest.fixture(autouse=True)
def no_external_tools(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected provider access")

    monkeypatch.setattr(CLIProvider, "probe", forbidden)
    monkeypatch.setattr(CLIProvider, "generate", forbidden)


def test_toml_cannot_select_another_settings_source(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected settings construction or provider setup")

    monkeypatch.setattr(Settings, "__init__", unexpected)
    monkeypatch.setattr("devsquad.cli.check_providers", unexpected)
    monkeypatch.setattr(WorkflowRunner, "start", unexpected)
    config = tmp_path / "private.toml"
    extra = tmp_path / "synthetic.env"
    extra.write_text("DEVSQUAD_BUDGET__MAX_CALLS=19")
    config.write_text(f'_env_file = "{extra.as_posix()}"', encoding="utf-8")
    workspace = ["-w", str(tmp_path)]
    for command in (
        ["doctor", "--provider", "mock"],
        ["run", "demo", "--mock", *workspace],
        ["benchmark", "run", "calculator", "--mock", "--dry-run", *workspace],
    ):
        result = CliRunner().invoke(app, [*command, "--config", str(config), "--json"])
        assert result.exit_code == 1
        assert json.loads(result.output) == {
            "error": "Invalid settings. Check --config and DEVSQUAD_ environment variables."
        }
    assert not (tmp_path / ".devsquad").exists()


def test_preview_combines_nested_values_and_keeps_budgets_separate(
    tmp_path, monkeypatch
):
    config = tmp_path / "config.toml"
    config.write_text("""
[budget]
max_calls = 5
[evaluation_budget]
max_calls = 10
[agents.architect]
provider = "codex"
""")
    monkeypatch.setenv("DEVSQUAD_BUDGET__MAX_CALLS", "1")
    monkeypatch.setenv("DEVSQUAD_BUDGET__MAX_SECONDS", "30")
    monkeypatch.setenv("DEVSQUAD_EVALUATION_BUDGET__MAX_CALLS", "2")
    result = CliRunner().invoke(
        app,
        [
            "benchmark",
            "run",
            "calculator",
            "--dry-run",
            "--json",
            "--config",
            str(config),
            "--max-calls",
            "9",
            "-w",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert set(data["trials"]["providers"].values()) == {"mock"}
    assert data["evaluation_budget"]["max_calls"] == 9
    workflow = data["trials"]["workflow_budget"]
    assert workflow["max_calls"] == 5 and workflow["max_seconds"] == 30
    assert not (tmp_path / ".devsquad").exists()


def test_mock_override_and_approval_keep_saved_settings(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('[agents.architect]\nprovider="codex"\n[workflow]\nretries=0')
    monkeypatch.setenv("DEVSQUAD_AGENTS__CODE_REVIEWER__PROVIDER", "claude_code")
    monkeypatch.setenv("DEVSQUAD_WORKFLOW__RETRIES", "2")
    monkeypatch.setenv("DEVSQUAD_BUDGET__MAX_CALLS", "5")

    def invoke(*args, code=0):
        result = CliRunner().invoke(app, [*args, "-w", str(tmp_path)])
        assert result.exit_code == code, result.output
        return result.output

    pending = invoke(
        "run",
        "demo",
        "--config",
        str(config),
        "--mock",
        "--review-changes",
        "--json",
        code=3,
    )
    run_id = json.loads(pending)["run_id"]
    store = WorkflowRunner(tmp_path).store
    saved = store.load(run_id)
    assert set(saved.providers.values()) == {"mock"}
    assert saved.workflow.retries == 0 and saved.budget.max_calls == 5

    config.write_text("[invalid")
    monkeypatch.setenv("DEVSQUAD_BUDGET__MAX_CALLS", "0")
    monkeypatch.setenv("DEVSQUAD_WORKFLOW__RETRIES", "invalid")
    first = invoke("diff", run_id).split()[-1]
    invoke("resume", run_id, "--json", code=3)
    invoke("approve", run_id, first, code=3)
    second = invoke("diff", run_id).split()[-1]
    assert first != second
    invoke("approve", run_id, second)
    done = store.load(run_id)
    assert done.status == "COMPLETED"
    assert done.providers == saved.providers
    assert done.budget == saved.budget and done.workflow == saved.workflow
