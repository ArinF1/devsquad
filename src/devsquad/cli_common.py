import json
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import typer
from pydantic_settings import SettingsError
from rich.console import Console

from devsquad.config.settings import Budget, ContextPolicy, Role, Settings
from devsquad.errors import SquadError

console = Console(markup=False, highlight=False)
INVALID_SETTINGS = (
    "Invalid settings. Check --config and DEVSQUAD_ environment variables."
)
Project = Annotated[
    Path,
    typer.Option(
        "--workspace", "-w", file_okay=False, help="Existing target directory."
    ),
]
JsonOutput = Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")]
MaxCalls = Annotated[
    int | None, typer.Option(help="Hard limit including retries and failed calls.")
]
MaxTokens = Annotated[
    int | None, typer.Option(help="Stop after reported token usage reaches the limit.")
]
MaxCost = Annotated[
    str | None,
    typer.Option(help="Stop on estimated USD. One call can exceed this amount."),
]
MaxSeconds = Annotated[
    float | None, typer.Option(help="Active time limit checked between operations.")
]
MaxContextBytes = Annotated[
    int | None,
    typer.Option(
        help="Select complete files to cap each technical INPUT JSON in UTF-8 bytes."
    ),
]


def load_settings(
    config: Path | None,
    max_context_bytes: int | None = None,
    *,
    require_roles: bool = False,
) -> Settings:
    options = {}
    if config is not None:
        try:
            with config.open("rb") as stream:
                options = tomllib.load(stream, parse_float=Decimal)
        except OSError:
            raise SquadError(
                "Cannot read --config. Check the file path and permissions."
            ) from None
        except InvalidOperation:
            raise SquadError("Invalid --config. Check numeric ranges.") from None
        except (ValueError, RecursionError):
            raise SquadError(
                "Invalid --config. Use UTF-8 TOML and check the syntax."
            ) from None
        # BaseSettings consumes options like _env_file before validating model fields.
        if not options.keys() <= Settings.model_fields.keys():
            raise SquadError(INVALID_SETTINGS)
    if require_roles:
        # Never let environment defaults fill gaps in a mixed benchmark.
        agents = options.get("agents")
        if (
            not isinstance(agents, dict)
            or set(agents) != set(Role)
            or any(
                not isinstance(agent, dict) or "provider" not in agent
                for agent in agents.values()
            )
        ):
            raise SquadError(
                "--mixed requires explicit providers for all five roles in --config"
            )
    if max_context_bytes is not None:
        options["context_policy"] = ContextPolicy(max_bytes=max_context_bytes)
    try:
        return Settings(**options)
    except (ValueError, SettingsError):
        raise SquadError(INVALID_SETTINGS) from None


def with_limits(
    budget: Budget,
    max_calls: int | None,
    max_tokens: int | None,
    max_cost_usd: str | None,
    max_seconds: float | None,
) -> Budget:
    options = {
        "max_calls": max_calls,
        "max_tokens": max_tokens,
        "max_cost_usd": max_cost_usd,
        "max_seconds": max_seconds,
    }
    return Budget.model_validate(
        budget.model_dump() | {k: v for k, v in options.items() if v is not None}
    )


@contextmanager
def handle_errors(json_output: bool = False) -> Iterator[None]:
    try:
        yield
    except (SquadError, ValueError, SettingsError, OSError) as exc:
        message = (
            str(exc)
            if isinstance(exc, SquadError)
            else f"Invalid input, configuration or workspace ({type(exc).__name__})"
        )
        if json_output:
            typer.echo(json.dumps({"error": message}))
        else:
            console.print(message, style="red")
        raise typer.Exit(1) from None
