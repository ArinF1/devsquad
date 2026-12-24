"""Offline repository commands."""

from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Annotated

import typer
from rich.table import Table

from devsquad.cli_common import JsonOutput, Project, console, handle_errors
from devsquad.errors import WorkspaceError
from devsquad.models.telemetry import Seconds
from devsquad.orchestration.approval import pending_changes, proposal_id
from devsquad.orchestration.graph import manifest
from devsquad.orchestration.state import Step
from devsquad.orchestration.storage import Store
from devsquad.repository import analysis
from devsquad.repository.impact import Impact, ImpactReport, interface_risks, trace
from devsquad.repository.models import Summary
from devsquad.repository.storage import Lookup, knowledge
from devsquad.tools.workspace import Workspace, check_data, proposed_files


class Report(Lookup):
    elapsed_seconds: Seconds
    current: bool
    summary: Summary | None


def _display(result: Lookup, started: float, json_output: bool) -> None:
    profile = result.profile
    summary = analysis.summarize(profile) if profile else None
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


def _impact(target: Workspace, paths: list[str], run_id: str | None) -> ImpactReport:
    if bool(paths) == (run_id is not None):
        raise WorkspaceError("Specify visible Python paths or one pending --run-id")
    snapshot = target.scan()
    files = snapshot.files
    if any(p not in files or not p.endswith(".py") for p in paths):
        raise WorkspaceError("Expected visible workspace-relative Python paths")

    updated = None
    code = None
    if run_id is not None:
        # Loading the atomic checkpoint does not initialize storage or take a writer lock.
        state = Store(target).load(run_id)
        edits = pending_changes(state)
        if manifest(files) != state.manifest:
            raise WorkspaceError("Workspace changed since proposal")
        target.preflight(
            edits,
            files,
            set(state.owned),
            state.allow_edits,
            state.step == Step.EVALUATE,
        )
        updated = proposed_files(files, edits)
        paths = [p for p in updated if files.get(p) != updated[p]]
        if not paths:
            raise WorkspaceError("Proposal has no changes")
        code = proposal_id(state, edits)

    lookup = knowledge(target.storage, snapshot, inspect_only=True)
    current = lookup.profile or analysis.analyze(snapshot)
    report = ImpactReport(
        cache=lookup.previous,
        proposal_id=code,
        changes={
            p: "specified" if updated is None else "modified" if p in files else "added"
            for p in sorted(set(paths))
        },
        current=trace(current, set(paths)),
    )
    if updated is not None:
        proposed = analysis.analyze(replace(snapshot, files=updated))
        report.proposed = trace(proposed, set(paths))
        report.interface_risks = interface_risks(files, updated)
    check_data(report.model_dump(mode="json"))
    return report


def _show_impact(label: str, view: Impact) -> None:
    console.print(label, style="bold")
    console.print(
        f"{view.excluded} excluded, {view.pruned_directories} pruned directories, "
        f"{view.unresolved_imports} unresolved and {view.ambiguous_imports} ambiguous imports"
    )
    for warning in view.warnings:
        console.print(warning.path, warning.reason, style="yellow")
    for name, routes in (("Direct", view.direct), ("Transitive", view.transitive)):
        console.print(f"{name} importers ({len(routes)})")
        for chain in routes:
            console.print(" <- ".join(chain))
    console.print("Potentially affected tests", ", ".join(view.affected_tests) or "-")


def impact(
    paths: Annotated[
        list[str] | None, typer.Argument(help="Visible relative Python paths using /.")
    ] = None,
    run_id: Annotated[
        str | None, typer.Option(help="Inspect a pending batch instead of paths.")
    ] = None,
    workspace: Project = Path("."),
    json_output: JsonOutput = False,
) -> None:
    """Trace possible importers and tests without writing to the workspace."""
    with handle_errors(json_output):
        report = _impact(Workspace(workspace), paths or [], run_id)
        if json_output:
            typer.echo(report.model_dump_json(ensure_ascii=True))
            return
        source = "reused" if report.cache == "current" else "analyzed in memory"
        console.print(f"Cache {report.cache} ({source}) | Static import evidence only")
        if report.proposal_id:
            console.print("Proposal ID", report.proposal_id)
        for path, kind in report.changes.items():
            console.print(kind, path)
        _show_impact("Current", report.current)
        if report.proposed:
            _show_impact("Proposed", report.proposed)
            console.print("Potential public interface changes")
            for risk in report.interface_risks or []:
                console.print(risk.path, risk.symbol or "-", risk.reason)
            if not report.interface_risks:
                console.print("None flagged")
