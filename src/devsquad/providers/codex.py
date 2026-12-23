from pathlib import Path

from .process import CLIProvider, invoke, require


class Codex(CLIProvider):
    name = "codex"

    def command(self, binary: str, cwd: Path) -> list[str]:
        flags = ["--ephemeral", "--ignore-user-config", "--skip-git-repo-check"]
        require(
            invoke([binary, "exec", "--help"], cwd, 10),
            *flags,
            "--sandbox",
            "read-only",
            "--disable",
        )
        require(
            invoke([binary, "--help"], cwd, 10), "--no-daemon", "--ask-for-approval"
        )
        features = invoke([binary, "features", "list"], cwd, 10)
        disabled = [
            "shell_tool",
            "unified_exec",
            "multi_agent",
            "apps",
            "plugins",
            "hooks",
            "image_generation",
        ]
        require(
            "\n".join(
                line.split()[0] for line in features.splitlines() if line.strip()
            ),
            *disabled,
        )
        args = [
            binary,
            "--no-daemon",
            "--ask-for-approval",
            "never",
            "exec",
            *flags,
            "--sandbox",
            "read-only",
            "-c",
            'web_search="disabled"',
        ]
        for feature in disabled:
            args.extend(["--disable", feature])
        return [*args, "-"]
