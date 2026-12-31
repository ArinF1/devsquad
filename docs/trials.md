# Controlled benchmark trials

One calculator success leaves two questions open. Can the team repeat the result in fresh workspaces? How much work did it spend on failed attempts? Each trial runs the same versioned task under one provider assignment. The independent verifier still decides correctness.

## Compare two simulations

Run from the trusted checkout in PowerShell with the QA extra installed. Each command that executes a trial uses ten mock calls and real WASI guests under normal conditions.

```powershell
$env:UV_OFFLINE = "1"
$a = uv run --extra qa devsquad benchmark run calculator --mock --repeat 2 --max-calls 10 --json | ConvertFrom-Json
$b = uv run --extra qa devsquad benchmark run calculator --mock --repeat 2 --max-calls 10 --scenario incorrect --json | ConvertFrom-Json
$LASTEXITCODE
$b.summary.by_task.calculator
$b.results | ForEach-Object { $_.checks | Where-Object outcome -eq mismatch }
uv run --extra qa devsquad benchmark compare $a.id $b.id
uv run --extra qa devsquad benchmark report $a.id
```

Expect exit 0 then 1. Both versions pass their smoke test twice. The standard implementation passes 12/12 independent cases and 6/6 criteria across two rounds. Floor division fails the same case twice, leaving 10/12 cases and 4/6 criteria. There are still only six distinct examples. Repeating deterministic scripts tests the harness and gives no evidence about live provider quality.

Try a shorter budget with a suite.

```powershell
$c = uv run --extra qa devsquad benchmark run --suite multi --mock --repeat 2 --max-calls 9 --json | ConvertFrom-Json
$c.results | Format-Table benchmark, repetition, outcome, reason
$c.summary.efficiency.total
```

Shipping uses five calls. Picking has four left. Only one inspector can reserve the last call. Picking stops with `budget_exhausted`, both second-round tasks are `skipped` and the command exits with 1. The particular inspector can vary.

## Preview a provider assignment offline

```powershell
$p = uv run --extra qa devsquad benchmark run calculator --mixed --config examples/providers.toml --repeat 1 --dry-run --json | ConvertFrom-Json
$p.trials.providers
$p.tasks[0].workflow
$p.missing_trial_limits
$p.active_codex_prices
```

**Keep `--dry-run` for offline planning.** It reads configuration and local revision metadata without probing a provider, creating a benchmark workspace or saving a report. A successful preview means the plan could be described. Review missing limits, model requests, active pricing and the full effective settings before considering execution. Environment settings can supply model options, limits, context and pricing. A missing model request leaves the CLI default in effect.

- Without a provider choice, benchmarks use mocks even with a live TOML file. `--mock` explicitly requests simulation. Only simulations accept `--scenario incorrect`.
- `--provider` overrides all five roles. `--mixed` requires both Codex and Claude Code, with a provider explicitly assigned to every role in the TOML file. Environment defaults cannot complete the assignment. Choose only one selection flag. The example uses Codex for development and QA. Only Codex roles receive the shared optional `[codex]` settings. There is no Claude model override in this adapter.
- Live execution with `--repeat` or `--mixed` requires evaluation limits for calls, seconds and estimated USD. The original single-provider command without these flags retains its earlier behavior. One CLI invocation can involve several upstream requests. Estimates and cooperative time limits can overshoot. DevSquad cannot enforce a hard spending ceiling or detect remaining subscription allowance.
- Obtain authorization for the exact public fixture, providers, roles, models and settings, retries, deadlines, number of attempts and total spend. Confirm that data can be shared across providers, including earlier outputs. Resolve pricing gaps and arrange any necessary external spending controls before making calls. Start with one authorized repetition. Inspect the saved evidence, failure categories and actual consumption before authorizing more.

## What offline checks establish

| Check | Evidence | Still unknown |
| --- | --- | --- |
| Preview | Role selection, requested Codex options, fixture version and digest, retry and time limits, configured budgets and pricing fingerprint | Installed tools, authentication, upstream defaults and availability |
| [Doctor](../README.md#check-providers-offline) | Local version, required help flags and features, structured output capability and applicable WASI installation | Account access, effective tool restrictions, model response and quota |
| [Synthetic adapter tests](../tests/unit/test_telemetry.py) | Codex turn boundaries, Claude result envelopes, malformed data, cache arithmetic, measured zeroes and partial usage | Actual stream formats and counter completeness for a particular installed version |
| [Synthetic workflow tests](../tests/integration/test_trials.py) | Role dispatch, timeout retries, missing costs, stale prices, interruptions and shared reservations | Real latency, billed cost, availability and quality |

`active_codex_prices` counts currently active entries matching the requested model, or all active Codex entries if unspecified. Pricing still depends on the **reported** model, usable counters and a unique active rate. A cost limit requires structured output and an active Codex rate when using Codex. Missing required measurements can stop work after a call. See [accounting](provider-telemetry.md#costs-and-completeness) for cache handling and reported versus calculated estimates. No synthetic price is a vendor quote.

## Read the report

A confirmed [quota refusal](quota-recovery.md) ends a batch, including a single-round suite. Inspect the `quota_exhausted` attempt in the task metrics. A simultaneous cancellation, budget stop or other failure may determine the overall outcome. Benchmark workspaces are disposable and cannot enter automatic or manual recovery.

`--repeat` accepts 1–10 rounds. Each round visits the selected tasks in catalog order. Each task gets a fresh workspace, graph, workflow budget and verifier. A single evaluation meter spans every round, including retries, corrections and both inspectors. Token or estimated-cost limits serialize admission while awaiting measurements. Independent checks and probes spend time but no calls.

Version 4 adds `trials` and one-based `results[].repetition`. Match the role map, model requests, scenario, task version and definition digest, source revision, context policy, limits and pricing assumptions. The optional pricing digest covers the selected providers' configured entries in order. A dirty or absent revision weakens reproducibility. Compare CLI versions and reported models in usage separately. The [comparison](evaluation.md#reproduce-and-compare) pairs matching task IDs and repetition numbers, treating schemas 1–3 as round one and keeping unmatched rows. It displays each population separately. Different modes or definitions suppress byte deltas. Check other differences yourself before interpreting a change.

Read `summary.by_task` alongside the individual results.

- `attempted` excludes skipped rows. `success.mean` counts independently successful outcomes over attempted rows. First-attempt success also requires every ticket to pass its initial assessment without revisions. A retry of an invalid response still costs a call. Only fully verified rows contribute to case and criterion denominators.
- `final_qa_passes` counts the last recorded inspection per workflow when it passed. Weak passes and introduced failures count observations across all available evidence reports, so a case can count more than once. Read [test evidence](testing.md) before interpreting them.
- Sample fields report the measured count, mean and sample variance using the observed values and divisor *n − 1*. Zero observations give no mean. Fewer than two give no variance. Workflow seconds cover graph time, including failed workflows with timing evidence. Evaluation duration also includes independent grading. Startup and machine load affect both. Small samples and repeated examples cannot establish reliability.
- Usage includes unsuccessful and interrupted calls. The token sample uses workflows with calls and complete token totals. Compare measurement counts and observed subtotals before using aggregate tokens or estimated USD. A missing value differs from a measured zero.

Trials continue after a fully graded success or incorrect answer. Other outcomes stop the batch. Inspect earlier completed results and skipped rows. A handled interruption retains available measurements. Benchmark reports are written at the end, so a process kill can lose the report. There is no benchmark resume or automatic repeat. Reading a report spends nothing. Starting another evaluation creates a fresh budget.
