from pathlib import Path

from .process import CLIProvider, invoke, require


class ClaudeCode(CLIProvider):
    name = "claude"

    def command(self, binary: str, cwd: Path) -> list[str]:
        flags = [
            "--restricted",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
        ]
        require(
            invoke([binary, "--help"], cwd, 10),
            *flags,
            "--tools",
            "--disallowedTools",
            "--permission-mode",
            "--output-format",
        )
        return [
            binary,
            "-p",
            *flags,
            "--tools",
            "",
            "--disallowedTools",
            "mcp__*",
            "--permission-mode",
            "dontAsk",
            "--output-format",
            "text",
        ]
