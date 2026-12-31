# DevSquad

DevSquad is a local, model-agnostic development team for small Python projects. Describe a feature and five agents turn it into ordered tickets, a design, source changes, automated tests and a review. You can inspect each decision in local files and resume interrupted work.

The standalone CLI includes an offline demo, independent benchmarks, workflow metrics, provider diagnostics, optional approval before file writes, and adapters for Codex CLI and Claude Code. Live providers can send the selected source snapshot to their services and may incur charges. DevSquad never pushes, merges or deploys.

## Quick start

Install Python 3.12+ and [uv](https://docs.astral.sh/uv/). In PowerShell, run the following from the repository root. The example creates a fresh disposable project.

```powershell
uv sync
uv run devsquad doctor --provider mock
$demo = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
uv run devsquad init --workspace $demo
uv run devsquad analyze -w $demo
uv run devsquad run "Double an integer" --mock --workspace $demo
uv run devsquad status -w $demo
uv run devsquad history -w $demo
```

Mock mode needs no AI tools, keys or paid services. The ordinary `run --mock` command always implements the same doubling example, regardless of the request. It writes `squad_demo.py` and `tests/test_squad_demo.py` in the copy. QA checks their contents against the bundled demo and runs two real unit tests. Planning, implementation choices and review are simulated.

The explicit mock check avoids probing installed provider tools. It does not check the optional WASI runtime. Even mock benchmarks require the `qa` extra. For a cached, offline setup, set `$env:UV_OFFLINE = "1"` before running uv. See [Verify a local wheel offline](docs/development.md#verify-a-local-wheel-offline) to test both installations outside the checkout.

Example output, abbreviated

```text
SIMULATION | mock roles use the fixed double() demo
product_manager | ticket 1 | revision 0
architect | ticket 1 | revision 0
backend_developer | ticket 1 | revision 0
apply_source | ticket 1 | revision 0
qa_and_review | ticket 1 | revision 0
evaluate | ticket 1 | revision 0
COMPLETED
DEMO-1  DONE  Double an integer (simulation)
DEMO-1 revision 0 | QA PASSED | 2 passed, 0 failed, 0 errors, 0 skipped | Code review APPROVED
```

## Understand an existing project offline

[Repository intelligence](docs/repository-intelligence.md) inventories the filtered workspace, parses Python definitions and imports, and reads selected project metadata without running project code or calling a provider. Run from the trusted DevSquad checkout. Use a small target you are authorized to inspect.

```powershell
uv run devsquad analyze -w $demo
uv run devsquad project -w $demo --json
uv run devsquad impact squad_demo.py -w $demo --json
uv run devsquad analyze -w $demo --refresh
```

`analyze` refreshes missing, invalid or stale knowledge automatically. `project` checks the saved profile without writing and exits with 1 if it cannot return current knowledge. Inspect warnings and exclusions even on success. A workflow checks the same profile automatically before technical calls. Optional import maps identify related modules while preserving the full eligible snapshot.

After the quick start, `impact` traces the demo module to its test. Supply one or more visible Python paths using forward slashes. For a pending change, use `impact --run-id` to compare current and proposed callers and flag possible interface changes. Both modes are read-only. See the [package walkthrough](docs/repository-intelligence.md#trace-change-impact).

## Evaluate the team offline

The [original five benchmarks](docs/evaluation.md) exercise arithmetic, validation, task management, bug fixing and refactoring. A separate [multi-module suite](docs/evaluation.md#multi-module-benchmarks) checks shipping charges across packages and a dispatch order regression. Each runs the full graph in a fresh directory. An independent verifier checks the resulting code against hidden cases in WASI. The QA extra is required even for simulated benchmarks.

```powershell
uv sync --extra qa
uv run --extra qa devsquad benchmark list
uv run --extra qa devsquad benchmark run --mock
uv run --extra qa devsquad benchmark run --mock --suite multi
uv run --extra qa devsquad benchmark run calculator --mock --scenario incorrect
uv run --extra qa devsquad benchmark history
```

The deliberately incorrect calculator passes its own smoke test and fails independent verification. Expect exit code 1. Use `benchmark report <evaluation-id>` and `benchmark compare <first-id> <second-id>` to inspect saved results. For an ordinary workflow use `metrics <run-id> -w $demo`. All these commands support `--json`. One live Codex calculator experiment passed six independent cases. Broader reliability and Claude Code inference remain unverified.

### Repeat a task offline

Run two fresh calculator workflows under one ten-call limit. [Controlled trials](docs/trials.md) explains how to compare independent results, inspect missing measurements and preview a provider assignment without contacting it.

```powershell
uv run --extra qa devsquad benchmark run calculator --mock --repeat 2 --max-calls 10
uv run devsquad benchmark run calculator --mixed --config examples/providers.toml --dry-run
```

Keep `--dry-run` on the second command for offline use. Executing a mixed trial sends data to both providers and may incur charges.

## Inspect request sizes

[Context efficiency](docs/context-efficiency.md) explains how to distinguish application prompt bytes from provider token usage. [Per-ticket planning](docs/context-efficiency.md#ticket-planning-measurements) increased the five standard mock tasks from 66,886 to 80,882 bytes across the same 25 calls. Live quality and cost effects are unknown.

```powershell
$e = uv run --extra qa devsquad benchmark run --mock --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark report $e.id
$e.summary.efficiency.context.by_agent.qa_engineer.prompt
$e.results[0].metrics.agent_calls[0].traces
```

### Select files within a byte limit

Technical roles receive the full eligible snapshot by default. Pass `--max-context-bytes` to `run` or `benchmark run` to select whole files using tickets, feedback and static imports. The limit covers each technical role's complete JSON input, including the omission notice. Role instructions and the output schema add prompt bytes. The Product Manager receives only the feature. Provider token and spending limits are separate.

```powershell
uv run --extra qa devsquad benchmark list --suite large
$selected = uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 3200 --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark report $selected.id
```

Each starter workspace has 51 files. In this example the technical roles received 9 or 10 files each, including the implementation target, helper, callers and existing test. See [selection rules and measurements](docs/context-efficiency.md#selecting-whole-files) before choosing a limit. A different limit can change which callers fit. Omitted files stay protected even with `--allow-edits`.

## Inspect a ticket plan

After the quick start, read the saved design offline. The Architect lists expected files, prerequisites, constraints and one check per acceptance criterion. A provisional plan can still fail in execution. A blocked plan stops the run before implementation.

```powershell
$run = Read-Host "Run ID from history"
uv run devsquad plan $run -w $demo
$design = uv run devsquad plan $run -w $demo --json | ConvertFrom-Json
$design.plans[0]
```

The [planning walkthrough](docs/planning.md) follows four tickets, a failing regression test and a correction. Run `uv run --extra qa devsquad benchmark run --mock --suite chain` to try it in a disposable project.

## Did the tests catch the change?

New WASI workflows record individual cases before the first source change and at each inspection. Use `metrics` for counts and `test_report.json` for local case details. A passing test that never called the project deserves a closer look. See [test evidence](docs/testing.md) for the limits of that signal.

```powershell
uv run --extra qa devsquad benchmark run --mock --suite regression
uv run --extra qa devsquad benchmark run --mock --suite regression --scenario incorrect
```

In the second command both faulty projects pass QA. Independent cases expose misplaced refund cents and a calendar conflict at a shared endpoint. Expect exit 1. The reports also show which small source changes the QA tests detected.

## Limit and measure a run

[Provider telemetry](docs/provider-telemetry.md) tracks each attempt, including retries, rejected responses and failed work. Try the following in a fresh copy. The demo needs five calls. The four-call limit stops it during inspection with exit code 1 and stays exhausted on resume.

```powershell
$limited = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $limited
$r = uv run --extra qa devsquad run "Double an integer" --mock --max-calls 4 -w $limited --json | ConvertFrom-Json
uv run --extra qa devsquad metrics $r.run_id -w $limited
uv run --extra qa devsquad benchmark run --mock --max-calls 25
```

`--max-calls` applies to one workflow or the whole selected benchmark suite. `--max-seconds` checks active time between operations. `--max-tokens` and `--max-cost-usd` require measured usage and can overshoot by the crossing call. Missing required measurements block further calls. Estimates cannot guarantee a spending ceiling. Mock tokens and costs are unavailable. All limits default to unset.

## How the team works

```mermaid
flowchart TD
    A[Feature request] --> B{Required tools available?}
    B -->|Yes| P[Product Manager]
    B -->|No| F[FAILED]
    P --> S[Software Architect]
    S -->|Blocked| H[HUMAN_REVIEW_REQUIRED]
    S --> D[Backend Developer]
    D --> V[Validate source and check optional approval]
    V -->|Rejected| X[REJECTED]
    V --> Q[QA Engineer]
    V --> R[Read-only Code Reviewer]
    Q --> T[Check results and optional test approval]
    R --> T
    T -->|Rejected| X
    T -->|Execution unavailable| F
    T --> E{Evaluate}
    E -->|Accepted, more tickets| D
    E -->|Feedback, budget left| D
    E -->|All accepted| C[COMPLETED]
    E -->|Repeated failure or revisions exhausted| H
```

| Role | Responsibility |
| --- | --- |
| Product Manager | Define user stories, priorities, acceptance criteria and dependencies. |
| Software Architect | Design components, APIs and storage. Assess feasibility and plan each ticket against visible files. |
| Backend Developer | Inspect the supplied snapshot, propose Python files and address consolidated feedback. |
| QA Engineer | Write unittest cases, identify bugs and map tests to criteria. DevSquad executes them. |
| Code Reviewer | Inspect the same revision independently and report actionable findings by severity and location. |

LangGraph routes the workflow. Pydantic validates the data exchanged between agents. Inspect [.devsquad artifacts](docs/architecture.md#checkpoints-and-recovery) for ticket JSON, architecture Markdown, file proposals, reports, prior attempts and the execution log.

## Check providers offline

```powershell
uv run devsquad doctor --json
uv run --extra qa devsquad doctor --provider codex
uv run --extra qa devsquad doctor --config examples/providers.toml --json
```

With no selection, `doctor` inventories optional tools and exits successfully even when a tool is missing. Supply a provider or TOML file to check the tools required by that selection and return exit code 1 if any are unavailable. A live QA role also requires the WASI runtime. The workflow performs these checks before calling agents. The checks inspect CLI versions, flags and features without sending prompts or checking authentication.

## Review file changes before writing

Use a **fresh** copy of the demo so there are changes to review.

```powershell
$review = Join-Path $env:TEMP ("devsquad-review-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $review
uv run devsquad run "Double an integer" --mock --review-changes -w $review
$run = Read-Host "Run ID from the summary"
uv run devsquad diff $run -w $review
uv run devsquad impact --run-id $run -w $review
$proposal = Read-Host "Proposal ID from the diff"
uv run devsquad approve $run $proposal -w $review
```

For each new proposal, repeat from `diff` onward. To decline a batch, run `uv run devsquad reject $run $proposal -w $review` instead of approving. Rejection stops this run and keeps earlier approved files. A proposal covers one source or test batch. No files in the batch are written until approved. Tests can run in isolation before their files are published. Runtime artifacts are saved throughout.

`AWAITING_APPROVAL` has exit code 3. `resume` cannot bypass a pending decision. Approval continues the workflow and may make paid calls if you selected live providers. Existing source still requires `--allow-edits`.

## Use live providers

For an existing project, run DevSquad from this checkout and pass the project directory with `-w`. The optional `init` command creates local storage. Use `analyze` to review the project offline. Give `run` a concrete feature request with constraints and acceptance criteria. The Product Manager plans from that request. The Architect and subsequent roles also receive the filtered project snapshot and applicable internal import hints.

Start with a clean working tree on a separate project branch. Add `--review-changes` to inspect each batch and `--allow-edits` only if you intend to change existing source. Approval controls file writes. Provider calls can already have consumed usage before you see a diff.

Choose a small, clean, secret-free workspace you are authorized to share. Install and authenticate your chosen CLI using its normal sign-in flow. The adapters reuse CLI authentication. Run `doctor` to check availability and required flags. It performs no inference and does not test authentication.

Replace the workspace path with an existing directory. The diagnostic command is offline. Choose one of the three `run` commands to make live calls.

```powershell
$project = "C:\projects\example-project"
uv run --extra qa devsquad doctor
uv run --extra qa devsquad run "Build a task list module" --provider codex -w $project
uv run --extra qa devsquad run "Build a task list module" --provider claude_code -w $project
uv run --extra qa devsquad run "Build a task list module" --config examples/providers.toml -w $project
```

Source creation is enabled by default. DevSquad saves originals of replaced files under the run's `backups/` directory. QA cannot replace existing tests. Review every diff before running generated code on your host.

### Configuration

Pass a trusted TOML file explicitly with `--config`. [The example](examples/providers.toml) assigns all five roles.

```toml
[agents.product_manager]
provider = "claude_code"
[agents.architect]
provider = "claude_code"
[agents.backend_developer]
provider = "codex"
[agents.qa_engineer]
provider = "codex"
[agents.code_reviewer]
provider = "claude_code"

[workflow]
max_revision_cycles = 3
parallel_reviews = true
require_human_merge_approval = true
timeout_seconds = 180
retries = 1
```

`--mock` or `--provider` overrides every role. Explicit TOML values take precedence over environment settings such as `DEVSQUAD_WORKFLOW__MAX_REVISION_CYCLES`. Unspecified providers default to `mock`. Use a real provider for every role in live runs. A run containing a mock is labeled as a simulation.

`require_human_merge_approval` accepts only `true`. DevSquad has no merge command. Use `--review-changes` to control local writes independently.

### Which settings apply?

Use only the declared top-level TOML keys `agents`, `codex`, `workflow`, `context_policy`, `budget`, `evaluation_budget` and `pricing`. Unknown keys, including settings-library controls such as `_env_file`, are rejected before provider setup. A TOML file cannot redirect settings to another file.

For new runs, an explicit TOML value wins over the corresponding `DEVSQUAD_` environment value. Other nested fields can still come from the environment, then defaults. CLI options can override the resulting limits. Supply valid settings even when overriding a value.

| Command | Provider selection and limits |
| --- | --- |
| `doctor` | With no options, inventories tools and can probe installed CLIs. Use `--provider mock` to check only mocks. Add `--config` to validate a file too. |
| `run` | Uses configured roles unless overridden. Limit flags apply to the workflow budget. |
| `benchmark run` | Defaults to mock even with configured roles. Limit flags apply to the shared evaluation budget. Each task also has a workflow budget. A [mixed trial](docs/trials.md) requires all five providers in TOML. |
| `resume` and `approve` | Reuse the saved providers and limits. Changing TOML or the environment cannot replenish the budget. |

Try a mock preview in PowerShell. The workflow gets five calls and the evaluation gets nine. No workflow starts or report is saved.

```powershell
$config = New-TemporaryFile
try {
    Set-Content -LiteralPath $config -Encoding ascii -Value @('[budget]', 'max_calls = 5', '[evaluation_budget]', 'max_calls = 10')
    $preview = uv run devsquad benchmark run calculator --mock --config $config.FullName --max-calls 9 --dry-run --json | ConvertFrom-Json
    $preview.trials.workflow_budget.max_calls
    $preview.evaluation_budget.max_calls
} finally {
    Remove-Item -LiteralPath $config.FullName
}
```

### Inspect or resume

Check [checkpoint recovery](docs/checkpoints.md) for the next step, supported older formats and how to handle a partial write or inconsistent saved state.

If a trusted adapter reports exhausted quota, the run pauses at the unfinished step. Inspect the affected roles, reset time if known and consumption before choosing to resume. QA and Review repeat together. [Try quota recovery offline](docs/quota-recovery.md) with a synthetic adapter. The bundled Codex and Claude Code adapters currently have no verified quota mapping.

```powershell
uv run devsquad history -w $project
$run = Read-Host "Run ID from history"
uv run devsquad status --run-id $run -w $project
uv run devsquad metrics $run -w $project --json
uv run --extra qa devsquad resume $run -w $project
```

Only resume trusted local runs. They reuse their stored providers and edit permissions. A repeated live call may cost money. For live QA, keep `--extra qa` on `approve` and `resume` as well as `run`.

| Workflow result | Exit code | Next action |
| --- | --- | --- |
| `COMPLETED` | 0 | Review the generated files and reports. |
| `FAILED` with `budget_exhausted` or `measurement_unavailable` | 1 | Inspect metrics and saved limits. Resume retains consumption. |
| `WAITING_FOR_QUOTA` | 1 | Check provider availability and remaining budget. Use manual resume by default. |
| `FAILED` with `context_limit` | 1 | Review any earlier writes. Start a new run with more input bytes or disable selection. Resume keeps the same policy. |
| `FAILED` or `INTERRUPTED` | 1 | Resolve the cause and resume the saved run. |
| `HUMAN_REVIEW_REQUIRED` | 2 | Inspect the blocked plan, repeated failure or exhausted revision budget before starting a new run. |
| `AWAITING_APPROVAL` | 3 | Inspect the diff, then approve or reject the batch. |

A successful `reject` command exits with 0 and marks the run `REJECTED`. Resuming a rejected run leaves it stopped and exits with 1.

## Scope and limitations

- The snapshot includes eligible UTF-8 Python files, README.md and pyproject.toml. It omits hidden folders, common dependency directories, linked files, nested repositories, sensitive names and apparent secrets. Limits are 300 files, 200,000 total characters and 60,000 bytes per file. Secret detection is heuristic. Keep credentials and confidential data outside the workspace and request.
- Providers receive filtered data over stdin. DevSquad requires restricted CLI modes and applies validated proposals itself. A current native executable is required on Windows. CLI flags vary by release. Optional [Codex model and reasoning settings](docs/context-efficiency.md#optional-model-settings) express requests. Pricing still requires reported model evidence.
- Live QA uses the optional [WASI Python runtime](https://pypi.org/project/wasi-python/) with a read-only project copy. It discovers `tests/test_*.py` with unittest. Host dependencies, external services and custom shell commands are unavailable. Skips and empty suites cannot certify a feature. Generated tests can still be incomplete or misleading.
- Use one writer per workspace. Checkpoints detect changes in visible files. Keep normal backups or source control. The local tool assumes a trusted installation, local user and saved state. It cannot protect against a hostile process racing filesystem operations.
- DevSquad stores project metadata in `.devsquad/project.json`, workflow artifacts in `.devsquad/runs/<run-id>/` and benchmark reports in `.devsquad/evaluations/<evaluation-id>.json`. Metadata may identify private interfaces. Workflow artifacts may contain proprietary source. Git ignores local storage. There is no remote integration or automatic merge.

## Learn and contribute

Read the [architecture walkthrough](docs/architecture.md) and [development guide](docs/development.md). For a contribution, reproduce the issue with a deterministic test, implement the smallest change that solves it, run pytest, Ruff and mypy, and include the results in your pull request.

**Roadmap** includes broader opt-in provider validation and stronger test evidence. MCP access, Jira and GitHub integrations are future work.

[MIT license](LICENSE)
