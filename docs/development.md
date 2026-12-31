# Development guide

Use Python 3.12 or later and uv. All commands below run from the project root in PowerShell.

```powershell
uv sync --extra qa
uv run --extra qa pytest -v
uv run --extra qa pytest -v tests/sandbox_check.py
uv run --extra qa ruff check .
uv run --extra qa ruff format --check .
uv run --extra qa mypy src
uv build --wheel
uv run --extra qa devsquad benchmark run --mock
uv run --extra qa devsquad benchmark run --mock --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite multi
uv run --extra qa devsquad benchmark run --mock --suite multi --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite large
uv run --extra qa devsquad benchmark run --mock --suite large --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 3200
uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 3200 --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 4096
uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 4096 --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite chain
uv run --extra qa devsquad benchmark run --mock --suite chain --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite regression
uv run --extra qa devsquad benchmark run --mock --suite regression --scenario incorrect
```

Each `--scenario incorrect` command should exit with code 1 and classify every selected task as `incorrect` (five original, two multi-module, two large, one chain or two regression). Check for actual mismatches after passing final QA. The [parcel chain](planning.md) deliberately fails an earlier inspection in both scenarios. For the [regression fixtures](testing.md), check the initial failure and both mutation results per task. All other commands should exit with 0. Check `$LASTEXITCODE` after each command. For large workspaces compare full and selected modes on matching definitions, scenarios, source digests and case outcomes.

The default suite (`uv run pytest -v`) uses deterministic mock providers, scripted guest responses and local subprocesses. It needs no authenticated AI tools. The separate sandbox checks exercise mixed unittest outcomes, a correction after real QA feedback, both benchmark scenarios and a candidate attempting to forge a passing verdict. Run both suites together with the command below.

```powershell
uv run --extra qa pytest -q tests/unit tests/integration tests/sandbox_check.py
```

The first WASI invocation can take over a minute while Wasmtime compiles the guest runtime. The optional dependency downloads about 123 MB alongside Wasmtime and needs additional cache space. The host can run Python 3.12 while the guest runs its packaged Python version. Check compatibility before relying on its results for your own project.

## Verify a local wheel offline

Run this separate [installation check](../tests/check_install.py) from a trusted checkout. Use a Python 3.12+ interpreter and a uv cache containing the build backend and locked dependencies for this platform, including QA. Stop if the build fails so you do not test a stale wheel.

```powershell
$env:UV_OFFLINE = "1"
uv build --wheel
if ($LASTEXITCODE -ne 0) { throw "Wheel build failed" }
uv run --no-sync python tests/check_install.py dist/devsquad-0.1.0-py3-none-any.whl
if ($LASTEXITCODE -ne 0) { throw "Installation check failed" }
```

The script uses uv to create two temporary environments. It installs dependencies from `uv.lock` with `--no-dev --no-install-project`, then installs the wheel with `uv pip install` and runs `uv pip check`. This checks the locked versions. Resolving dependencies independently from cached registry metadata can fail even when the exact locked files are available. If uv reports a required download, check the interpreter, platform and cache before diagnosing a packaging problem.

Look for the installed package path and a pass message for each environment. The script runs the installed console scripts in fresh project directories with spaces in their names. Both check help, prompts, mock diagnostics and a five-call demo. The script approves the two fixed demo batches in these disposable projects only.

- **Base** expects the calculator benchmark to exit 1 with `infrastructure_failure` and no workflow or case results. Project code never falls back to the host.
- **QA** runs both calculator scenarios in WASI and compares the saved reports. Both pass final QA. Independent verification catches the faulty division result, so that command must exit 1.

## Trace the demo

```powershell
$demo = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
uv run devsquad init -w $demo
uv run devsquad run "Double an integer" --mock -w $demo
uv run devsquad history -w $demo
Get-Content "$demo\.devsquad\runs\*\execution.log"
Get-Content "$demo\.devsquad\runs\*\test_report.json"
```

Start with `tests/integration/test_workflow.py`. The scripted provider changes just one mock response so you can see exactly which event causes a revision. Follow the ticket from `models/task.py` to `agents/team.py`, then through `orchestration/state.py`, `routing.py` and `graph.py`. Read the provider code last.

## Trace project analysis

Follow the [catalog walkthrough](repository-intelligence.md#try-it-in-a-disposable-project) to observe a stale read and refresh. Run the focused offline checks with the following command.

```powershell
uv run --extra qa pytest -v tests/unit/test_repository.py tests/integration/test_project.py
```

Follow a file from `tools/workspace.py` through `repository/parser.py`, `imports.py` and `analysis.py`. Inspect the versioned profile in `models.py` within that package. Trace validation and replacement in `storage.py`. Then follow `context.py` into the workflow. The approval recovery test verifies reuse and invalidation across separate runner instances. Keep the parser standard-library only so isolated startup works from a wheel.

## Read change impact and multi-module verification

1. Reproduce the [package example](repository-intelligence.md#trace-change-impact). Sketch the imports in `tests/unit/test_impact.py`. Follow the queue in `repository/impact.py` and the isolated interface comparison in `repository/parser.py`.
2. Read `tests/integration/test_impact_cli.py`, then `project_cli.py` and `orchestration/approval.py`. Compare the pending batch with the saved manifest and the same proposal ID shown by `diff`.
3. Start with `evaluation/multi_module.py` and trace one shipping criterion through `Benchmark.required` in `evaluation/benchmarks.py`. Compare the files allowed for postage and checkout. Follow `evaluation/runner.py` into `evaluation/verification.py`, `tools/testing.py` and `evaluation/scoring.py`.
4. Read `providers/benchmark_mock.py` and `tests/sandbox_check.py` last. Identify the deliberately wrong substitution and predict which cases it changes before running the suite.

```powershell
uv run --extra qa pytest -v tests/unit/test_impact.py tests/integration/test_impact_cli.py tests/unit/test_multi_module.py tests/integration/test_benchmark.py
uv run --extra qa pytest -v tests/sandbox_check.py -k package
```

## Trace a benchmark

Follow [the evaluation guide](evaluation.md) to compare a working and a faulty calculator. Start with `tests/integration/test_benchmark.py` for controlled failures, then `tests/sandbox_check.py` for real WASI execution. When changing a task contract, update its version, cases and mock examples together. Confirm that the deliberately faulty version still completes the graph and fails independent verification.

## Trace a repeated trial

Follow the [offline walkthrough](trials.md). Compare `benchmark run calculator --mock --repeat 2 --max-calls 10` with a nine-call limit. Inspect the final reservation and the missing inspection. Read [trial tests](../tests/integration/test_trials.py), [the runner](../src/devsquad/evaluation/runner.py), [grouped statistics](../src/devsquad/evaluation/trials.py) and [report checks](../src/devsquad/evaluation/storage.py). The mixed test replaces both CLI probes and generation with synthetic data before invoking the command.

## Trace a budget stop

For an abrupt process exit, follow the [checkpoint recovery tests](checkpoints.md#exercise-recovery-offline). Compare the saved proposal ID and manifest before and after the second process resumes.

For a provider refusal, follow [quota recovery](quota-recovery.md). Run `uv run --extra qa pytest -v tests/integration/test_quota.py` to exercise simulated clocks, restarts, competing inspection failures and the approval boundary.

Follow the [offline telemetry walkthrough](provider-telemetry.md#try-it-without-inference). Inspect `tests/unit/test_telemetry.py` for synthetic CLI envelopes and cache arithmetic. Follow one reservation in `tests/integration/test_budgets.py` through `agents/base.py`, `budgets.py` and the checkpoint callback in `orchestration/graph.py`. The hard-crash test restores the bytes represented by the in-flight checkpoint. A normal exception would run cleanup and save a different state. The benchmark integration tests cover a shared evaluation limit and legacy summaries.

When adding counters, use explicit missing values and test partially measured attempts. Keep real CLI streams, credentials and provider diagnostics out of fixtures. Confirm the adapter's numeric semantics with official documentation before changing any totals.

## Check a prompt change

Start with [the offline baseline](context-efficiency.md#offline-baseline). Inspect `prompts/render.py`, `providers/base.py` and `agents/base.py`, then follow the numeric observations through `models/telemetry.py`, `budgets.py` and `evaluation/context.py`.

```powershell
uv run --extra qa pytest -v tests/unit/test_context.py tests/integration/test_benchmark.py
$e = uv run --extra qa devsquad benchmark run --mock --json | ConvertFrom-Json
$e.summary.efficiency.context.total.prompt
$e.results | ForEach-Object { "$($_.benchmark) $($_.metrics.context.total.prompt.utf8_bytes)" }
```

For intentional growth, document the required behavior, inspect the affected fields, rerun both real WASI scenarios and update only the affected bounds in `test_standard_request_bounds` and the baseline tables. Pydantic schema generation and prompt text can change the measurements. Use the same lockfile and task versions for comparisons.

## Trace file selection

1. Run the [small offline example](context-efficiency.md#selecting-whole-files). Read `tests/unit/test_selection.py` first. Count the escaped bytes for a file and its editable path. Predict what happens when the omission count drops from 10 to 9.
2. Read `repository/ranking.py` alongside `repository/impact.py`. Identify the required paths and follow callers through a cycle. Then inspect `agents/context.py` and `prompts/render.py` to see why selecting a complete applied file can also keep a short implementation reference.
3. Follow `prepare` through `orchestration/graph.py`, `agents/base.py` and `models/telemetry.py`. Verify that a blocked inspector cannot leave its peer running. See `tests/integration/test_selection_workflow.py` for retries across a restart, protected edits and revision feedback.
4. Compare [large workspace results](evaluation.md#large-workspace-benchmarks). Trace `evaluation/large_workspace.py` through `evaluation/benchmarks.py`, `runner.py` and `verification.py`. Read `tests/sandbox_check.py` to distinguish evidence seen by agents from files used for QA and final grading.

```powershell
uv run --extra qa pytest -v tests/unit/test_selection.py tests/unit/test_large_workspace.py tests/integration/test_selection_workflow.py
uv run --extra qa pytest -v tests/sandbox_check.py -k "large_workspaces or omitted"
```

## Check provider selection and approvals

Run `uv run devsquad doctor --provider mock --json` for a deterministic check that needs no external provider. To check a live configuration without sending prompts, use `uv run --extra qa devsquad doctor --config examples/providers.toml --json`. The latter requires both provider CLIs and WASI to exit successfully. In PowerShell, check `$LASTEXITCODE` immediately after either command.

Follow the [approval walkthrough](../README.md#review-file-changes-before-writing) in a fresh directory. Reusing the completed demo produces identical files and skips approval. Inspect `tests/integration/test_approval.py` for interrupted writes and stale decisions, and `tests/integration/test_diagnostics.py` for offline checks and missing tools.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Cannot read or parse `--config` | Check the path relative to the shell's working directory, read permission, UTF-8 encoding and TOML syntax. Test with `devsquad doctor --provider mock --config file.toml --json`. |
| Invalid settings | Compare keys, types and allowed values with the [configuration example](../README.md#configuration). Check inherited `DEVSQUAD_` variables too. The CLI withholds raw values. |
| Invalid run ID or run not found | Run `devsquad history -w $project` in the original workspace. Use the run ID from that list. Proposals and benchmark reports have separate IDs. |
| WASI unavailable | In the checkout use `uv run --extra qa devsquad benchmark run calculator --mock`. For an installed wheel, install the same wheel with `[qa]` in the environment containing the console script. |
| Missing CLI or unsupported flags | Run `uv run devsquad doctor`. Install a current native executable on PATH. Windows shell wrappers are excluded. |
| Authentication failed | Sign in with the vendor CLI outside DevSquad. Doctor checks capabilities only. |
| Invalid structured output | Inspect the role prompt and Pydantic schema. The program discards raw provider output to avoid retaining sensitive details. |
| Budget exhausted | Inspect `metrics` or `benchmark report`. A resume cannot replenish spent calls. |
| Waiting for quota | Check `metrics` for reset times and call history. A partial inspection requires two fresh calls. See [recovery options](quota-recovery.md). |
| Context limit | Read the role and minimum input size in `context_error`. Review any earlier writes before starting a new run with more bytes. |
| Measurement unavailable | Check structured output in `doctor --json`, usage completeness and any pricing expiry. Mock calls do not report tokens or cost. |
| Inconsistent checkpoint | Preserve the run directory and project. Check the [compatibility matrix](checkpoints.md#compatibility-matrix) before attempting recovery. |
| Workspace changed | Compare the files with the saved manifest and backups. Preserve manual changes. Start a new run if the original snapshot cannot be restored safely. |
| QA unavailable | Set `$run` and `$project` to the trusted run ID and workspace path. Run `uv run --extra qa devsquad resume $run -w $project`. |
| Benchmark infrastructure failure | Use `uv run --extra qa devsquad benchmark report <evaluation-id> --json` to locate the failed stage. Verify WASI with the sandbox suite and start a fresh evaluation. |
| Awaiting approval | Use `diff` to get the current proposal ID. Each changed batch has its own ID. Resuming leaves the decision pending. |
| Human review required | Check `plan` for a blocker or `metrics` for a repeated failure or revision limit. Inspect the attempts in `state.json` before starting a new run. |
| Test import errors | Use standard-library unittest tests named `tests/test_*.py`. The sandbox sees project root and src, with no host virtual environment. |

## Contributing

Create a branch, include focused regression tests, run the checks above and explain any changes to the permission boundary or saved state. Keep generated run data out of commits. Never put real credentials in fixtures. For API behavior, consult the [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api), [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/), [Typer commands](https://typer.tiangolo.com/tutorial/commands/), [Rich console](https://rich.readthedocs.io/en/stable/console.html), [Codex configuration](https://developers.openai.com/codex/config-reference/), [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) and [wasi-python](https://pypi.org/project/wasi-python/).
