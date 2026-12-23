import json

from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import AgentConfig, ProviderName, Role, Settings
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status
from devsquad.providers import process
from devsquad.providers.codex import Codex
from devsquad.providers.mock import Mock


def test_doctor_only_checks_configured_tools(tmp_path, monkeypatch):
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
