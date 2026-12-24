from pathlib import Path
from typing import Any

from devsquad.config.settings import CodexOptions, ProviderName
from devsquad.models.usage import ProviderResponse, Usage

from .base import Request
from .process import CLIProvider, invoke, require, supports
from .structured import count, decode, model_id


class Codex(CLIProvider):
    name = "codex"

    def __init__(self, timeout: int, options: CodexOptions | None = None):
        super().__init__(timeout)
        self.options = options or CodexOptions()

    def generate(self, request: Request) -> str | ProviderResponse:
        request.trace.requested = self.options
        return super().generate(request)

    def command(self, binary: str, cwd: Path) -> list[str]:
        flags = ["--ephemeral", "--ignore-user-config", "--skip-git-repo-check"]
        help_text = invoke([binary, "exec", "--help"], cwd, 10)
        require(
            help_text,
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
        if self.options.model:
            require(help_text, "--model")
            args.extend(["--model", self.options.model])
        if effort := self.options.reasoning_effort:
            require(help_text, "--config", "model_reasoning_effort")
            args.extend(["-c", f'model_reasoning_effort="{effort}"'])
        self.structured = supports(help_text, "--json")
        if self.structured:
            args.append("--json")
        return [*args, "-"]

    def parse(self, raw: str) -> ProviderResponse:
        usage = Usage(
            provider=ProviderName.CODEX, source="codex_jsonl", cli_version=self.version
        )
        turns: list[dict[str, Any]] = []
        final = None
        active = False
        models: list[str] = []
        try:
            for line in raw.split("\n"):
                if not line.strip():
                    continue
                event = decode(line)
                kind = event.get("type")
                if not isinstance(kind, str):
                    raise TypeError
                if turns and not active and kind != "turn.started":
                    raise ValueError
                if kind in (
                    "error",
                    "turn.failed",
                    "turn.interrupted",
                    "turn.cancelled",
                ):
                    return ProviderResponse(content="", usage=usage, status="failed")
                if kind in ("thread.started", "turn.started", "turn.completed"):
                    model = model_id(event.get("model"), r"(?:gpt-|o(?=[1-9])|codex-)")
                    if model and model not in models:
                        models.append(model)
                if kind == "turn.started":
                    if active:
                        raise ValueError
                    active, final = True, None
                elif kind == "item.completed":
                    item = event.get("item")
                    if not active or not isinstance(item, dict):
                        raise ValueError
                    if item.get("type") == "agent_message" and item.get("phase") in (
                        None,
                        "final_answer",
                    ):
                        final = item.get("text")
                elif kind == "turn.completed":
                    if not active:
                        raise ValueError
                    counters = event.get("usage")
                    turns.append(counters if isinstance(counters, dict) else {})
                    active = False
            if active or not turns:
                raise ValueError
            usage = Usage(
                provider=ProviderName.CODEX,
                source="codex_jsonl",
                cli_version=self.version,
                models=models,
                input_tokens=count(turns, "input_tokens"),
                output_tokens=count(turns, "output_tokens"),
                cached_input_tokens=count(turns, "cached_input_tokens"),
                cache_creation_tokens=count(turns, "cache_write_input_tokens"),
                reasoning_tokens=count(turns, "reasoning_output_tokens"),
            )
            if not isinstance(final, str) or not final.strip():
                raise ValueError
            return ProviderResponse(content=final, usage=usage)
        except (TypeError, ValueError, RecursionError, ArithmeticError):
            return ProviderResponse(content="", usage=usage, status="invalid")
