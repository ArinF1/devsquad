# Evaluating DevSquad

A team can agree on the wrong answer. For example, a calculator might implement floor division, test only addition and receive an approving review. The workflow would finish successfully. A separate check that expects `7 / 2` to return `3.5` exposes the defect.

Use **workflow metrics** to understand how the team worked. Use **benchmarks** to measure whether its final code satisfied independently specified examples.

## Run an offline experiment

From the repository root in PowerShell, install the QA extra and run the same tasks twice. Both runs use scripted agents and real sandbox execution. The second command that runs the suite deliberately introduces a defect in every task and exits with code 1.

```powershell
uv sync --extra qa
uv run --extra qa devsquad benchmark list
$good = uv run --extra qa devsquad benchmark run --mock --json | ConvertFrom-Json
$bad = uv run --extra qa devsquad benchmark run --mock --scenario incorrect --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark history
uv run --extra qa devsquad benchmark report $bad.id
uv run --extra qa devsquad benchmark compare $good.id $bad.id
$bad.results[0].metrics.agent_calls
$bad.results[0].checks
```

For a single task, use `uv run --extra qa devsquad benchmark run calculator --mock`. Omit `--json` for progress, summary tables and failed case names. A run exits with 0 only if **every selected task** succeeds. Report, history and comparison read saved data without running providers. All benchmark commands and `metrics` accept `--json`.

By default the benchmark provider is mock, even if ordinary workflow settings select live agents. `--workspace` or `-w` chooses an existing **report directory** for run, history, report and compare. Its project files never become the benchmark workspace.

Use [controlled trials](trials.md) to repeat one task or a full suite with a shared budget. `--repeat` or `--mixed` selects evaluation schema 4. Each result carries a one-based repetition, and `summary.by_task` groups observations across rounds. Ordinary evaluations still write schema 3.

## What is measured

Each [benchmark contract](../src/devsquad/evaluation/benchmarks.py) defines an ID, version, difficulty, description, request, target module, optional initial sources, workflow limits and acceptance criteria. Each criterion has one or more independent test cases. A case specifies a function, JSON arguments and an expected JSON result.

| ID | Starting point | Behavior checked | Deliberate defect |
| --- | --- | --- | --- |
| `calculator` | Empty | Signed arithmetic, true division, invalid operations | Floor division |
| `validation` | Empty | Integer bounds and strict types | Booleans accepted as integers |
| `tasks` | Empty | Insertion order, completion and reopening | Alphabetical ordering |
| `median` | Faulty `stats.py` | Odd, even and empty lists | Zero for empty input |
| `refactor` | Existing `labels.py` | New helper and preserved label formatting | Capitalize only the first word |

The initial suite has 15 criteria and 30 cases. Each task allows one revision per ticket and one retry per agent invocation. The deadline is 60 seconds per inference or QA run and 5 seconds per independent case. The existing backlog bound is 25 tickets. These are individual limits. Total elapsed time includes setup and can be longer.

## Multi-module benchmarks

`benchmark list` and `benchmark run` default to the five original tasks. Use `--suite multi` to select the two [package fixtures](../src/devsquad/evaluation/multi_module.py) together. A single ID selects a task from any suite. Each suite run shares one evaluation budget.

```powershell
uv run --extra qa devsquad benchmark list --suite multi
uv run --extra qa devsquad benchmark run --mock --suite multi
uv run --extra qa devsquad benchmark run --mock --suite multi --scenario incorrect
uv run --extra qa devsquad benchmark run picking --mock --json
```

The third command exits with 1. Check for `incorrect` and specific mismatches. An infrastructure failure also exits with 1.

| Version 1 fixture | Standard | Faulty | What the smoke test missed |
| --- | ---: | ---: | --- |
| `shipping` | 8/8 | 6/8 | One positive-weight example passes. The faulty tariff adds an express surcharge at zero grams. Both the tariff and the checkout in a different package return the wrong amount. |
| `picking` | 8/8 | 5/8 | A one-item order hides a sort in the picking module. The stock arithmetic stays correct. The caller changes the order of ready items, which also changes the dispatch manifest. |

Both scenarios completed each workflow with a passing smoke test. The standard implementations met 6/6 criteria. The faulty ones met 2/6. Checking individual modules as well as an unchanged caller helps localize a regression. The [prompt measurements](context-efficiency.md#package-fixture-measurements) keep the two suites separate.

## Large workspace benchmarks

The [large suite](../src/devsquad/evaluation/large_workspace.py) exercises file selection on two separate workspaces. Each has a nested package, a helper, two downstream callers, a test three imports away, two competing callers in a cycle, one malformed file and an archive of unrelated tables. The same 51 starter files enter both modes. Keep the environment free of context overrides when collecting the full baseline.

```powershell
uv run --extra qa devsquad benchmark list --suite large
$full = uv run --extra qa devsquad benchmark run --mock --suite large --json | ConvertFrom-Json
$limited = uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 3200 --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark compare $full.id $limited.id
$limited.results[0].metrics.agent_calls[2].request.selection
uv run --extra qa devsquad benchmark run --mock --suite large --scenario incorrect
uv run --extra qa devsquad benchmark run --mock --suite large --max-context-bytes 3200 --scenario incorrect
```

Expect exit 1 for both faulty runs. Compare the same scenario and task definitions. Repeat with 4096 to see how competing files change [evidence coverage and prompt sizes](context-efficiency.md#large-workspace-measurements).

| Version 1 fixture | Standard | Faulty | Regression after green QA |
| --- | ---: | ---: | --- |
| `renewal` | 8/8 | 5/8 | An exclusive comparison revokes access on the final allowed day. The existing expiry test and the smoke test inside the grace period miss the boundary. |
| `recipients` | 8/8 | 5/8 | Lowercasing instead of Unicode case folding keeps duplicate international names. Empty and ASCII-only examples pass. |

Both tasks check the changed module and an unchanged caller two imports away. In both scenarios each QA run discovers one prior test and one proposed smoke test. Inspect `results[].metrics.inspections` alongside `results[].checks`. The real sandbox tests separately observe which files were visible at dispatch. The scripts use fixed proposals, so the results cannot establish whether a live agent would solve these tasks with a given subset.

## Coordinated tickets

The [parcel workflow](planning.md) adds one task in `--suite chain`. It makes 17 mock calls across four ordered tickets, including a correction after a real test failure. Both scenarios finish with five passing QA tests. The standard version meets all five criteria and passes 11 cases. The incorrect one meets four criteria and passes ten cases. An independent empty remote order exposes an unwanted surcharge. Use `benchmark run parcels --mock` for the individual task. A disposable benchmark retains its measured outcomes in the report. Use `plan` on an ordinary workflow for the actual design.

## Regression benchmarks

Use `--suite regression` or name `refunds` or `slots`. The [test evidence guide](testing.md) walks through the original case outcomes, generated checks and two targeted source variants per mock task. Each fixture adds three independent criteria and eight cases across a helper and its caller. The incorrect scenario passes two final QA cases per project, then fails four refund examples and two calendar examples. Only the original final source enters independent scoring.

## How independent checks work

```mermaid
flowchart TD
    B[Versioned task] -->|Request and initial source| W[Disposable workspace]
    W --> G[Five-agent workflow]
    G --> Q[Agent-written QA in WASI and review]
    Q -->|Feedback within budget| G
    Q -->|Completed| S[Confirm final manifest]
    S -->|Declared files for this criterion| V[Fresh read-only WASI guest per case]
    B -->|Function and arguments| V
    V -->|Untrusted JSON value| H[Host comparison]
    B -->|Expected answers| H
    Q -->|Stopped| F[Classify workflow outcome]
    H --> R[Local evaluation report]
    F --> R
```

The graph runs under the existing workspace checks. Editing is allowed inside the disposable project so the bug fix and refactor can replace starter files. Even mock benchmarks run QA in WASI. The ordinary doubling demo remains usable without WASI.

[Static analysis](repository-intelligence.md) runs only on the filtered disposable workspace during benchmarks. Its profile stays there. The five original tasks have no cross-module relationships at the agent input stages. Both new tasks exercise internal import hints. The verifier uses an explicit file list for each criterion so an import in generated code cannot expand guest access.

Agents receive the feature and ordinary role inputs. The verifier runs **after** the last agent call. Case definitions stay out of prompts, snapshots, developer feedback and the guest filesystem. Each guest sees read-only project files for its criterion, the bundled runtime and one call's module, function and arguments over stdin. The host compares a single returned JSON value with the expected value, preserving distinctions such as `true`, `1` and `1.0`. Extra stdout, malformed output, a missing module or a guest exception cannot certify a task. A guest cannot grant itself points by printing a verdict. No generated Python runs on the host.

For example, the standalone postage checks mount only `delivery/__init__.py` and `delivery/fees.py`. Checkout checks also mount `store/__init__.py` and `store/checkout.py`. Generated tests, undeclared helper files, scoring logic and expected answers stay out. A missing required file yields `missing_module` without launching that case. Generated QA separately sees the eligible Python snapshot and its proposed tests.

Fixtures use regular packages rooted in the disposable workspace. Dotted module names map to relative Python paths. Every parent package needs an explicit initializer. The `fixture` mapping must exactly match the union of the declared modules and initializers. A separate `background` mapping can supply additional Python sources and existing tests for the workspace. Its contents enter the definition digest and QA environment and stay outside independent guest mounts. Keep all required dependencies in the contract, including indirect imports. Path permissions, secret checks and workspace limits apply to the combined project. The framework cannot infer undeclared runtime dependencies.

## Interpret the results

A task receives one success only when the workflow completes and every expected case is present in order and passes. No partial credit or timing weights enter the completion rate. A criterion counts as met only if all its cases pass. In the faulty calculator example, five of six cases pass and two of three criteria are met. The task earns zero successes.

| Outcome | Meaning |
| --- | --- |
| `success` | Complete independent evidence for every criterion |
| `incorrect` | Completed workflow with at least one failing independent case |
| `infrastructure_failure` | Unavailable runner, workspace or execution failure, or incomplete verification evidence |
| `provider_failure` | Failed provider check or call, including exhausted invalid responses and explicit quota refusals |
| `timeout` | Provider, QA or verification deadline reached without recovery |
| `budget_exhausted` | A workflow or evaluation limit stopped work, including tasks denied before setup |
| `measurement_unavailable` | A limit required unavailable telemetry or pricing |
| `context_limit` | A technical role's mandatory input exceeded the saved byte limit before dispatch. The summary includes this outcome key only when observed. |
| `human_intervention` | Blocked plan, repeated failure, exhausted revisions or human decision |
| `skipped` | Interrupted task or remaining work after interruption, explicit quota exhaustion or a trial stop |

The summary retains counts by outcome. Task completion is successes divided by all non-skipped tasks, including failures and human escalations. First-attempt success uses the same denominator and requires a verified task whose tickets passed their first assessment without revisions. Human intervention rate counts escalations over that same denominator. Coverage pools criteria for fully checked tasks only. Inspect the outcome counts alongside coverage, since a provider that fails before verification has no measured coverage. Undefined rates are `null` in JSON and `n/a` in tables.

### Inspect an ordinary workflow

Use the workspace and run ID from the [demo](../README.md#quick-start).

```powershell
uv run --extra qa devsquad history -w $demo
$run = Read-Host "Workflow run ID"
uv run --extra qa devsquad metrics $run -w $demo
uv run --extra qa devsquad metrics $run -w $demo --json
```

[Metrics](../src/devsquad/evaluation/metrics.py) come from typed state and recorded decisions. An ordinary run has no independent acceptance cases, so its coverage is unavailable. The same metrics are embedded in each benchmark result when a workflow state exists.

| Measurement | Definition |
| --- | --- |
| Ticket completion | Done tickets divided by planned tickets, including blocked dependents |
| First inspection success | Tickets that passed QA and review on their first available assessment at cycle zero divided by assessed tickets |
| Revisions | Distinct inspected ticket and cycle pairs above cycle zero. Reinspection after runner failure cannot double-count a revision. |
| QA failure | Non-passing QA outcomes including errors and skips divided by available QA reports. Execution failures have unavailable test counts. |
| Review rejection | Requests for changes divided by recorded inspections |
| Test results | Per-inspection pass, failure, error and skip counts from the workflow report. Independent case outcomes are separate. |
| Test evidence | Optional `baseline_seconds`, initial case and diagnostic counts, and `inspections[].evidence` counts by origin, comparison, discovery and weakness. An absent observation remains unavailable. |
| Active workflow time | Monotonic seconds in graph execution including preflight and QA, accumulated over resumes. Excludes waiting for a human and subsequent independent verification. |
| Agent time | Monotonic seconds per invocation, including validation and retries. QA and review may overlap, so their times do not add up to wall time. |
| Provider errors and invalid responses | Failed generation attempts including timeouts, and separately responses that fail structured validation. Preflight can fail before any generation. |
| Retries | Additional generation attempts within one agent invocation. A revision starts a new invocation. |
| Human decisions | Recorded approvals and rejections. A pending decision or exhausted revision budget also sets `intervention_required`. |

Calls record roles, ticket and revision context, outcome sequences and optional usage without provider transcripts. Old checkpoints retain their available inspection data. Missing historical timings and retry information stay unavailable even after a resume.

## Read resource efficiency

[Provider telemetry](provider-telemetry.md) defines token normalization, Decimal estimates, coverage counts and limits. `benchmark run --max-calls 6 --mock` shares six calls across the entire suite. Use `[budget]` in a trusted TOML file for per-workflow limits and `[evaluation_budget]` for the whole evaluation. The benchmark consumes those settings and optional pricing from `--config`. Selecting live agents requires `--provider` for one provider or `--mixed` with a complete role assignment for both.

Reports from version 2 onward include evaluation duration, balance and optional `summary.efficiency`. Provider success is the fraction of attempts with valid accepted responses. Retry overhead counts attempts after the first within each invocation. Budget exhaustion frequency counts tasks stopped by a limit over non-skipped tasks, including tasks blocked before setup. Unavailable measurements have their own outcome. All of these measures are secondary to independent verification.

The per-success numerator includes work on failed and incorrect tasks. Divide each complete total by verified successes. Incomplete counters or zero successes give a null ratio. For a partially observed total, inspect `observed_tokens`, `observed_cost_usd` and their measurement counts. Reports lacking workflow records may omit efficiency entirely. Version 1 reports retain their original summaries. Compare the same task set, limits, mode and pricing assumptions. A simulated result provides no evidence of live token consumption, reliability or expenditure.

## Reproduce and compare

Version 3 adds [context measurements](context-efficiency.md) to each workflow's `metrics.context` and the suite's `summary.efficiency.context`. Inspect the requested options in `agent_calls[].traces` separately from provider-reported models in `usage`. Read `qa_seconds` on each inspection and `verification_seconds` on each benchmark. Timing subtotals can overlap. Use `bytes_per_task`, `bytes_per_success` and `seconds_per_success` alongside independent outcomes.

`benchmark compare` includes each task's complete prompt bytes and B minus A. The JSON fraction `relative_byte_change` divides by A. Changes are unavailable with missing sizes, different definitions or mixed live and simulation modes. A zero baseline has no relative change. Check scenario, failures and retries before attributing a difference to serialization. Version 1 and 2 reports retain their original evidence without reconstructed prompts or stage timings.

Each evaluation writes `.devsquad/evaluations/<evaluation-id>.json` atomically. This Git-ignored report contains UTC timestamps, provider, simulation flag, scenario, task versions and definition digests, workflow and case limits, target source digests when verified, raw measurements, case outcomes and summary. The source revision identifies the DevSquad checkout when available. A `-dirty` suffix flags uncommitted changes to the package or dependency files. Disposable workflow directories are removed. Their run IDs are for correlation within the report. Use `benchmark report` to inspect them.

The definition digest includes fixture contents and per-criterion modules and dependencies. Unused extension fields are omitted to preserve all seven control digests. The source digest covers all available declared final files, including dependencies and initializers. Selection records an optional versioned `context_policy` separately from the benchmark definition. The report reader checks agreement between evaluation, workflow and technical request policies. Historical reports remain readable without inventing selection evidence.

Compare matching task IDs with the same definition digest, source revision, runtime and settings. The comparison shows missing tasks and changed definitions. Read both success rates and durations. A fast provider failure is still a failure. Compare repeated trials before drawing conclusions about reliability. Treat simulation and live runs as separate populations.

**Live calls require explicit selection and may cost money.** The following commands illustrate a future authorized trial. Run the offline provider checks first. Authentication, model choice and availability depend on the installed CLIs.

```powershell
uv run --extra qa devsquad doctor --provider codex
uv run --extra qa devsquad doctor --provider claude_code
$a = uv run --extra qa devsquad benchmark run calculator --provider codex --json | ConvertFrom-Json
$b = uv run --extra qa devsquad benchmark run calculator --provider claude_code --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark compare $a.id $b.id
```

## Add a benchmark

1. Add a `Benchmark` with a unique lowercase ID, explicit version and public behavior including edge cases and return types. Use `initial_source` for one module or `fixture` for a mapping of multiple paths to starter contents.
2. Group independent examples by behavior. For a function that doubles integers, `criterion("Signed inputs", "double", ([-3], -6), ([0], 0))` checks two cases. For package fixtures, override the default target with `module=` and list other required dotted modules in `dependencies=`. Keep expected results independent of the scripted solution.
3. Add a matching `Script` to [benchmark_mock.py](../src/devsquad/providers/benchmark_mock.py). Provide a working source, any `additional` edits, a smoke assertion and a deliberate substitution that the smoke test misses.
4. Run both scenarios, inspect failing cases, and run the [development checks](development.md). Increment the version when changing an existing contract, inputs, expectations or limits.

## Current limits

The suite samples small Python functions with JSON-compatible inputs and outputs. Passing examples cannot establish correctness for all inputs, internal helper reuse, maintainability or security. Definitions are public in this repository. Hiding them from workflow inputs prevents direct grading feedback but cannot rule out memorization. A local installation and its saved reports must be trusted. The framework cannot reproduce the exact model behind a changing CLI default. Cold WASI startup and machine load affect timings. One live Codex calculator evaluation passed all six cases. That experiment cannot establish reliability across tasks, models or providers.
