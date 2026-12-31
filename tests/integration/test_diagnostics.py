import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import AgentConfig, ProviderName, Role, Settings
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status
from devsquad.providers import process
from devsquad.providers.codex import Codex
from devsquad.providers.mock import Mock


def test_doctor_only_checks_configured_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSQUAD_AGENTS__ARCHITECT__PROVIDER", "mock")
    config = tmp_path / "agents.toml"
    config.write_text(
        '[agents.architect]\nprovider="codex"\n[agents.code_reviewer]\nprovider="codex"'
    )
    calls = []

    def offline(self):
        calls.append(self.name)
        return "1.2.3"

    monkeypatch.setattr(Codex, "probe", offline)
    runner = CliRunner()
    result = runner.invoke(app, ["doctor", "--config", str(config), "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["mode"] == "offline"
    assert [c["name"] for c in data["checks"]] == ["codex", "mock"]
    assert data["checks"][0]["version"] == "1.2.3"
    assert calls == ["codex"]
    override = runner.invoke(
        app, ["doctor", "--config", str(config), "--provider", "mock"]
    )
    assert override.exit_code == 0 and calls == ["codex"]


def test_missing_selected_provider_fails_before_first_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    result = CliRunner().invoke(app, ["doctor", "--provider", "claude_code", "--json"])
    assert result.exit_code == 1
    assert any(not item["available"] for item in json.loads(result.output)["checks"])
    settings = Settings(agents={Role.REVIEW: AgentConfig(provider=ProviderName.CLAUDE)})

    class Unexpected(Mock):
        def generate(self, _request):
            raise AssertionError("Preflight should stop before any inference")

    state = WorkflowRunner(tmp_path, {Role.PRODUCT: Unexpected()}).start(
        "example", settings
    )
    assert state.status == Status.FAILED
    assert "claude executable missing" in state.error
    assert not state.tickets


def test_probe_never_prompts_or_exposes_version_diagnostics(monkeypatch):
    monkeypatch.setattr(process, "executable", lambda _: "fake")
    monkeypatch.setattr(Codex, "command", lambda *_: ["fake", "exec", "-"])

    def version(args, cwd, timeout):
        assert args == ["fake", "--version"]
        assert cwd.is_dir() and not list(cwd.iterdir())
        assert timeout == 10
        return "codex-cli 0.179.0-alpha.5.1 private information"

    monkeypatch.setattr(process, "invoke", version)
    assert Codex(10).probe() == "0.179.0-alpha.5.1"


def assert_error(args, message):
    for flags in ([], ["--json"]):
        result = CliRunner().invoke(app, [*args, *flags])
        assert result.exit_code == 1, result.exception
        if flags:
            assert json.loads(result.output) == {"error": message}
        else:
            assert " ".join(result.output.split()) == message


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "Cannot read --config. Check the file path and permissions."),
        (b"[private", "Invalid --config. Use UTF-8 TOML and check the syntax."),
        pytest.param(
            b"budget=" + b"[" * 2000,
            "Invalid --config. Use UTF-8 TOML and check the syntax.",
            id="deep-array",
        ),
        (
            b"budget.max_cost_usd=1e9999999999999999999999999",
            "Invalid --config. Check numeric ranges.",
        ),
        (
            b'_env_prefix="PRIVATE_"',
            "Invalid settings. Check --config and DEVSQUAD_ environment variables.",
        ),
        (
            b'workflow=["private"]',
            "Invalid settings. Check --config and DEVSQUAD_ environment variables.",
        ),
        (b"private=\xff", "Invalid --config. Use UTF-8 TOML and check the syntax."),
        (
            b'private="hidden"',
            "Invalid settings. Check --config and DEVSQUAD_ environment variables.",
        ),
    ],
)
def test_config_errors_are_actionable_and_redacted(tmp_path, content, message):
    config = tmp_path / "private.toml"
    if content is not None:
        config.write_bytes(content)
    assert_error(["doctor", "--provider", "mock", "--config", str(config)], message)


def test_run_lookup_errors_preserve_checkpoint(tmp_path):
    run_id = "a" * 32
    path = tmp_path / ".devsquad" / "runs" / run_id / "state.json"
    assert_error(
        ["metrics", "private", "-w", str(tmp_path)],
        "Invalid run ID. Use devsquad history in the same workspace.",
    )
    args = ["metrics", run_id, "-w", str(tmp_path)]
    assert_error(args, "Run not found. Check the workspace (-w) and devsquad history.")
    assert not path.parent.exists()
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"private":')
    assert_error(
        args,
        "Invalid checkpoint data. Preserve the run and check for a matching backup.",
    )
    assert path.read_bytes() == b'{"private":'


def test_missing_qa_stops_before_workflow(tmp_path, monkeypatch):
    monkeypatch.setattr("devsquad.evaluation.runner.find_spec", lambda _: None)
    args = ["benchmark", "run", "calculator", "--mock", "-w", str(tmp_path)]
    runner = CliRunner()
    human = runner.invoke(app, args)
    machine = runner.invoke(app, [*args, "--json"])
    assert human.exit_code == machine.exit_code == 1
    row = json.loads(machine.output)["results"][0]
    assert row["outcome"] == "infrastructure_failure"
    assert row["metrics"] is None and not row["checks"]
    assert "WASI unavailable" in row["reason"]
    assert row["reason"] in " ".join(human.output.split())
