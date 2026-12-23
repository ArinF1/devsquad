import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from pydantic_settings import SettingsError
from rich.console import Console

from devsquad.errors import SquadError

console = Console(markup=False, highlight=False)
Project = Annotated[
    Path,
    typer.Option(
        "--workspace", "-w", file_okay=False, help="Existing target directory."
    ),
]
JsonOutput = Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")]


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
