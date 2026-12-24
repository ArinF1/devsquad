"""Offline repository commands."""

from pathlib import Path
from time import perf_counter

import typer
from rich.table import Table

from devsquad.cli_common import JsonOutput, Project, console, handle_errors
from devsquad.models.telemetry import Seconds
from devsquad.orchestration.storage import Store
from devsquad.repository.analysis import summarize
from devsquad.repository.models import Summary
from devsquad.repository.storage import Lookup, knowledge
from devsquad.tools.workspace import Workspace


class Report(Lookup):
    elapsed_seconds: Seconds
    current: bool
    summary: Summary | None


def _display(result: Lookup, started: float, json_output: bool) -> None:
    profile = result.profile
    summary = summarize(profile) if profile else None
    report = Report(
        previous=result.previous,
        rebuilt=result.rebuilt,
        profile=profile,
        current=profile is not None,
        summary=summary,
        elapsed_seconds=perf_counter() - started,
    )
    if json_output:
        # Preserve Unicode symbols through redirected Windows code pages.
        typer.echo(report.model_dump_json(ensure_ascii=True))
    elif not profile or not summary:
        console.print(f"Project analysis {report.previous}. Run devsquad analyze.")
    else:
        status = f"rebuilt from {report.previous}" if report.rebuilt else "reused"
        console.print(
            f"{profile.project.name or 'Unnamed project'} | current ({status}) | "
            f"{'complete' if summary.complete else 'partial'}",
            style="bold",
        )
        console.print(
            f"{summary.examined} examined, {summary.analyzed} analyzed, "
            f"{summary.excluded} excluded, {summary.parsing_failures} parse failures"
        )
        console.print(
            f"{summary.profile_bytes} profile bytes | analysis {profile.analysis_seconds:.3f}s | "
            f"command {report.elapsed_seconds:.3f}s"
        )
        console.print(
            f"Python {summary.languages.get('Python', 0)} files, "
            f"{summary.source_lines} lines, {summary.source_bytes} bytes"
        )
        if profile.other_languages:
            console.print("Unsupported by extension", profile.other_languages)
        for label, items in (
            ("Source directories", summary.source_directories),
            ("Test directories", summary.test_directories),
            ("Test imports", profile.test_framework_imports),
            ("Documentation", summary.documentation),
            ("Configuration", summary.configuration),
            ("Dependencies", profile.project.dependencies),
            ("Entry points", summary.entry_points),
        ):
            console.print(label, ", ".join(items) or "-")
        for group, deps in profile.project.optional_dependencies.items():
            console.print(f"Optional ({group})", ", ".join(deps))
        table = Table("Module", "Public by name", "Internal imports")
        for module in profile.modules:
            table.add_row(
                module.name or module.path,
                ", ".join(s.name for s in module.symbols if s.public_by_name),
                ", ".join(sorted({i.target for i in module.imports if i.target})),
            )
        console.print(table)
        console.print(
            f"{summary.symbols} symbols | {summary.internal_edges} internal imports"
        )
        for cycle in profile.cycles:
            console.print("Circular group", ", ".join(cycle))
        console.print(
            "Excluded",
            dict(profile.excluded),
            "Pruned directories",
            profile.pruned_directories,
        )
        for warning in profile.warnings:
            console.print(warning.path, warning.reason, style="yellow")
    if not report.current:
        raise typer.Exit(1)


def analyze(
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
    refresh: bool = False,
) -> None:
    """Build or refresh static project knowledge offline."""
    with handle_errors(json_output):
        started = perf_counter()
        target = Workspace(workspace)
        with Store(target).lock():
            report = knowledge(target.storage, target.scan(), refresh=refresh)
        _display(report, started, json_output)


def project(workspace: Project = Path("."), json_output: JsonOutput = False) -> None:
    """Inspect saved knowledge and check freshness without writing."""
    with handle_errors(json_output):
        started = perf_counter()
        target = Workspace(workspace)
        report = knowledge(target.storage, target.scan(), inspect_only=True)
        _display(report, started, json_output)
