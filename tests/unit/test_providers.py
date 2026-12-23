import sys

import pytest

from devsquad.errors import ProviderError, RetryableError
from devsquad.providers import claude_code, codex, process


def test_missing(monkeypatch):
    monkeypatch.setattr(process.shutil, "which", lambda *_args, **_kwargs: None)
    with pytest.raises(ProviderError, match="missing"):
        codex.Codex(10).probe()


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("print('401 veryprivate');exit(1)", "authentication"),
        ("exit(4)", "code 4"),
        ("exit(130)", "cancelled"),
    ],
)
def test_nonzero_and_hidden_stderr(tmp_path, code, message):
    with pytest.raises(ProviderError, match=message) as exc:
        process.invoke([sys.executable, "-I", "-c", code], tmp_path, 10)
    assert "veryprivate" not in str(exc.value)


def test_timeout_and_stdin(tmp_path):
    with pytest.raises(RetryableError):
        process.invoke(
            [sys.executable, "-I", "-c", "import time;time.sleep(5)"], tmp_path, 1
        )
    prompt = "a & echo something"
    assert (
        process.invoke(
            [sys.executable, "-I", "-c", "print(input())"], tmp_path, 5, prompt
        )
        == prompt
    )


def test_no_unsafe_fallback(tmp_path, monkeypatch):
    for module, cli in [
        (codex, codex.Codex(1)),
        (claude_code, claude_code.ClaudeCode(1)),
    ]:
        monkeypatch.setattr(module, "invoke", lambda *_: "--help")
        with pytest.raises(ProviderError, match="restrictions"):
            cli.command("fake", tmp_path)


def test_tool_restrictions(tmp_path, monkeypatch):
    def help_text(args, *_):
        if "features" in args:
            return "shell_tool\nunified_exec\nmulti_agent\napps\nplugins\nhooks\nimage_generation"
        return "--ephemeral --ignore-user-config --skip-git-repo-check --sandbox read-only --disable --no-daemon --ask-for-approval"

    monkeypatch.setattr(codex, "invoke", help_text)
    args = codex.Codex(5).command("codex", tmp_path)
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert args[args.index("shell_tool") - 1] == "--disable"
    monkeypatch.setattr(
        claude_code,
        "invoke",
        lambda *_: (
            "--restricted --strict-mcp-config --no-session-persistence --disable-slash-commands --tools --disallowedTools --permission-mode --output-format"
        ),
    )
    args = claude_code.ClaudeCode(5).command("claude", tmp_path)
    assert args[args.index("--tools") + 1] == ""
    assert "mcp__*" in args
