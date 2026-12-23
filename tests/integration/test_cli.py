from typer.testing import CliRunner

from devsquad.cli import app


def test_cli(tmp_path):
    def invoke(*args):
        result = CliRunner().invoke(app, [*args, "--workspace", str(tmp_path)])
        assert result.exit_code == 0, (result.exception, result.output)
        return result.output

    assert "No runs" in invoke("status")
    invoke("init")
    invoke("init")
    config = tmp_path / "demo.toml"
    config.write_text(
        '[agents.architect]\nprovider="codex"\n[workflow]\nparallel_reviews=false'
    )
    output = invoke("run", "example", "--mock", "--config", str(config))
    assert "SIMULATION" in output and "2 passed" in output
    run_id = next((tmp_path / ".devsquad" / "runs").iterdir()).name
    assert run_id in invoke("history")
    assert "COMPLETED" in invoke("status")
    assert "COMPLETED" in invoke("resume", run_id)
    assert (
        CliRunner().invoke(app, ["resume", "../bad", "-w", str(tmp_path)]).exit_code
        == 1
    )


def test_doctor(monkeypatch):
    monkeypatch.setenv("PATH", "")
    result = CliRunner().invoke(app, ["doctor"])
    assert "mock available" in result.output and "missing" in result.output
