import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from devsquad.config.settings import ProviderName
from devsquad.models.usage import Cost, ProviderResponse, Usage

from .process import CLIProvider, invoke, require, supports
from .structured import count, decode, model_id


def _tokens(result: dict[str, Any]) -> dict[str, int | None]:
    # modelUsage covers the whole fresh process. Never add the turn's usage to it.
    by_model = result.get("modelUsage")
    if (
        isinstance(by_model, dict)
        and by_model
        and all(isinstance(v, dict) and v for v in by_model.values())
    ):
        rows = list(by_model.values())
        base = count(rows, "inputTokens")
        cached = count(rows, "cacheReadInputTokens")
        created = count(rows, "cacheCreationInputTokens")
        output = count(rows, "outputTokens")
    else:
        usage = result.get("usage")
        if not isinstance(usage, dict) or result.get("subtype") != "success":
            return {}
        base = count([usage], "input_tokens")
        cached = count([usage], "cache_read_input_tokens")
        created = count([usage], "cache_creation_input_tokens")
        output = count([usage], "output_tokens")
    return {
        "input_tokens": base + cached + created
        if base is not None and cached is not None and created is not None
        else None,
        "cached_input_tokens": cached,
        "cache_creation_tokens": created,
        "output_tokens": output,
    }


class ClaudeCode(CLIProvider):
    name = "claude"

    def command(self, binary: str, cwd: Path) -> list[str]:
        flags = [
            "--restricted",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
        ]
        help_text = invoke([binary, "--help"], cwd, 10)
        require(
            help_text,
            *flags,
            "--tools",
            "--disallowedTools",
            "--permission-mode",
            "--output-format",
        )
        option = re.search(r"--output-format\b.*?(?=\s--[a-z]|$)", help_text, re.DOTALL)
        self.structured = bool(option and supports(option.group(), "json"))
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
            "json" if self.structured else "text",
        ]

    def parse(self, raw: str) -> ProviderResponse:
        usage = Usage(
            provider=ProviderName.CLAUDE, source="claude_json", cli_version=self.version
        )
        try:
            data = decode(raw)
            if data.get("type") != "result":
                raise ValueError
            if data.get("subtype") == "error_during_execution":
                return ProviderResponse(content="", usage=usage, status="failed")
            by_model = data.get("modelUsage")
            names = (
                list(by_model)
                if isinstance(by_model, dict) and by_model
                else [data.get("model")]
            )
            models = [m for name in names if (m := model_id(name, "claude-"))]
            if len(models) == len(names):
                usage.models = models
            cost = data.get("total_cost_usd")
            if type(cost) in (int, Decimal):
                try:
                    usage.reported_cost_usd = TypeAdapter(Cost).validate_python(cost)
                except ValueError:
                    pass
            usage = Usage.model_validate(usage.model_dump() | _tokens(data))
            if data.get("subtype") != "success" or data.get("is_error") is not False:
                return ProviderResponse(content="", usage=usage, status="failed")
            content = data.get("result")
            if not isinstance(content, str) or not content.strip():
                raise ValueError
            return ProviderResponse(content=content, usage=usage)
        except (TypeError, ValueError, RecursionError, ArithmeticError):
            return ProviderResponse(content="", usage=usage, status="invalid")
