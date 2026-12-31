# Provider telemetry and execution budgets

A successful task can hide several failed generations. Count each call, keep its outcome and usage together, then ask what the whole experiment consumed per independently verified success. Call counts work offline. Reported tokens describe workload. An estimated dollar amount only describes the price assumptions used to produce it.

## Try it without inference

In PowerShell, create a disposable project. The doubling demo normally needs five calls. With four reservations the inspection cannot finish. Both the initial run and resume should exit with code 1.

```powershell
$demo = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
$r = uv run --extra qa devsquad run "Double an integer" --mock -w $demo --max-calls 4 --json | ConvertFrom-Json
$r.failure
$r.usage.total
uv run --extra qa devsquad metrics $r.run_id -w $demo
uv run --extra qa devsquad resume $r.run_id -w $demo --json
uv run --extra qa devsquad doctor --json
```

Try an evaluation with six calls. With WASI available, the calculator uses five and the second task gets one. Inspect the remaining allowance and outcomes even though the CLI exits with 1.

```powershell
$e = uv run --extra qa devsquad benchmark run --mock --max-calls 6 --json | ConvertFrom-Json
$e.budget
$e.summary.efficiency
uv run --extra qa devsquad benchmark report $e.id
```

The mock generates no real token or cost measurements. For reproducible examples with explicitly synthetic counters, run `uv run --extra qa pytest -v tests/integration/test_budgets.py tests/unit/test_telemetry.py`.

## Follow one attempt

```mermaid
sequenceDiagram
    participant A as Agent
    participant B as Budget recorder
    participant S as state.json
    participant P as Provider adapter
    A->>B: Reserve one attempt
    B->>B: Check workflow and evaluation limits
    B->>S: Atomically save reservation on previous domain state
    B-->>A: Admitted
    A->>P: Typed request
    P-->>A: Response and optional counters
    A->>A: Validate role output and scan for secrets
    A->>B: Outcome and usage, including failures
    B->>S: Save observations
    B->>B: Check observed totals
```

[Agent.run](../src/devsquad/agents/base.py) accepts text from existing providers or a [ProviderResponse](../src/devsquad/models/usage.py). The adapter handles the vendor envelope. Only a completed response proceeds to strict role validation. An invalid answer can still consume tokens. The recorder keeps measurements even if the answer is rejected or the graph rolls back that step.

`agent_calls` groups attempts by invocation. Entry `usage[i]` corresponds to `attempts[i]`. The outcome describes the complete attempt, including local validation. Time covers the invocation, including retries, waiting for admission and validation. Workflow time uses a monotonic clock and excludes pauses for approval. Two concurrent agents can together record more time than the workflow.

Reports contain only selected metadata, outcomes, timings, digests and evaluation evidence. No stream, prompt, raw answer, reasoning text or stderr is part of telemetry. The workflow checkpoint separately stores the original project request and validated domain artifacts. Treat the whole directory as sensitive.

## Normalize the provider data

Run `doctor --json` to see the CLI version and `structured_output` flag. The adapters check help and required restrictions locally. A restricted CLI without the structured flag can still use the text path for unmetered runs. A missing required restriction stops execution. These checks do not authenticate or test inference.

**Codex CLI** uses [non-interactive execution](https://developers.openai.com/codex/noninteractive/) with `exec --json` when advertised. The [event definitions](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs) and [JSONL processor](https://github.com/openai/codex/blob/main/codex-rs/exec/src/event_processor_with_jsonl_output.rs) describe turn-scoped counters. We take the last completed agent message with a final or unspecified phase in the last completed turn. Commentary and reasoning items are ignored. Each explicitly started turn contributes one completion. An orphan completion, truncated turn, malformed stream or failed turn cannot certify an answer. Missing counters in one turn make the corresponding aggregate unknown.

Codex input includes cached input. The [protocol implementation](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs) subtracts cache hits for its non-cached display count. DevSquad counts all processed input. [Reasoning tokens](https://developers.openai.com/api/docs/guides/reasoning/) are part of output. Cache and reasoning details are breakdowns. No model is inferred from a default or a diagnostic.

**Claude Code** uses a fresh [print-mode JSON result](https://code.claude.com/docs/en/headless) with session persistence and tools disabled. The result requires a success subtype, an explicit false error flag and text. [Cost tracking](https://code.claude.com/docs/en/agent-sdk/cost-tracking) describes cumulative `modelUsage` and `total_cost_usd`. Read each once. Prefer the per-model rows, summing across models. A single-turn success envelope can supply `usage` when the model breakdown is missing. Claude's [cache accounting](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) separates ordinary input, cache reads and cache creation. Add these three to obtain normalized input. Missing cache counts prevent a complete fallback total. A failed result can still supply cost and model counters. A process crash can leave spurious zeroes, so the execution-error envelope is discarded.

Both adapters use `tokens = input_tokens + output_tokens`. The counters describe a CLI invocation that can itself make multiple upstream requests. Local call limits count invocations. CLI counters, model IDs and field availability can vary by version. One Codex calculator experiment passed all six cases with complete input and output counters and no reported model or monetary cost. Broader performance and Claude Code inference remain unverified.

## Relate prepared requests to attempts

With [file selection](context-efficiency.md#selecting-whole-files), each technical `agent_calls[].request.selection` records the policy, original context size, required count and included and omitted counts by reason. The corresponding `request.prompt.context_bytes` is the actual selected size. Each retry reuses this input and adds its prompt size again to the totals. A `context_limit` failure happens before the affected reservation. It consumes no attempt for that role. Earlier attempts, writes and elapsed time remain recorded. Selection time contributes to workflow time before agent construction. The limit applies independently to each technical input and has no effect on provider accounting rules.

Repository analysis is local work. Standalone `analyze` and `project` consume no provider reservations. Inside a workflow, scanning and parsing count toward active time before agent input construction. The parser subprocess is outside the CLI provider timing. Optional `field_bytes.internal_imports` contributes to the existing version 3 prompt breakdown on each attempt. Only the numeric contribution enters telemetry. The separate [project profile](repository-intelligence.md) holds the observations.

See [context efficiency](context-efficiency.md) for the exact rendering, model options and stage boundaries. A version 3 `agent_calls` record stores one `request.prompt` size breakdown and per-attempt `traces[i]` aligned with `usage[i]` and `attempts[i]`. The reservation is durable before dispatch. A crash may leave a null trace even though the input was prepared. Only the CLI subprocess stage includes the full provider wait. Preparation includes local capability checks.

An optional `[codex]` configuration selects a requested model or reasoning effort for Codex roles. The installed CLI must advertise the corresponding options. Check `traces[i].requested` separately from `usage[i].models`. No pricing lookup uses a requested name. The program has no independent confirmation of the model or effective reasoning effort.

## Costs and completeness

[Accounting](../src/devsquad/accounting.py) uses Decimal and JSON decimal strings. Claude's reported estimate takes precedence. There is no built-in price table. [OpenAI pricing](https://developers.openai.com/api/docs/pricing/) and [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) can depend on tier, context length, cache duration and routing. A plan allowance, actual charges, credits and taxes are unavailable. These figures cannot reconcile an invoice.

Only configure local pricing when one flat schedule applies to the whole call. The following **synthetic** TOML illustrates the schema. It does not price an installed model.

```toml
[[pricing]]
version = 1
provider = "codex"
model = "gpt-test"
source = "https://example.org/synthetic"
effective = 2026-01-01
expires = 2027-01-01
input = "1.25"
cached = "0.125"
creation = "2.50"
output = "4"
```

Use a public source URL and USD rates per million tokens. Exactly one provider and model match must be active on the UTC date of measurement, including the effective date and excluding expiry. Multiple models, ambiguous prices, missing cache fields and unknown models leave the calculation unavailable. The chosen price record stays with the attempt, so reading history never reprices it.

For 100 input tokens including 40 reads and 10 writes, plus 30 output tokens including 18 reasoning tokens, this example yields 130 tokens. The estimate is `(50 × 1.25 + 40 × 0.125 + 10 × 2.50 + 30 × 4) / 1,000,000 = 0.0002125 USD`.

- `usage.total.calls` includes failed, interrupted and retried attempts. `token_measurements` and `cost_measurements` give separate coverage counts.
- `observed_tokens` and `observed_cost_usd` are subtotals from reporting attempts. `reported_cost_usd` and `calculated_cost_usd` split observed estimates by origin. `tokens` and `estimated_cost_usd` require every attempt to be measured. A recorded zero is valid. An empty set of attempts consumes zero. Missing values appear as `null` or `n/a`.
- Group by `by_agent`, `by_provider` or `by_ticket`. Planning and architecture are shared across tickets. Historical calls without a ticket also appear under `shared`. `agent_seconds` totals invocation times by role. Retry and unsuccessful-call groups overlap and must never be added to the total.
- For [evaluations](evaluation.md), divide all attempts' complete usage by independently successful tasks. This includes work on unsuccessful tasks. No successes means no per-success ratio. Simulation and live results remain separate.

## Configure limits

DevSquad cannot read a subscription balance or enforce a stop at the boundary between included usage and purchased credits. Check the provider's usage and payment settings before a live run. A call cap counts local attempts, and a single attempt can involve multiple upstream requests. A provider refusal can stop the workflow. A later `resume` can repeat work and consume more usage.

Pass a trusted TOML file with `--config`. All limits are optional and nonnegative. The example uses call and duration limits so it works with mocks.

```toml
[budget]
max_calls = 10
max_seconds = 180

[evaluation_budget]
max_calls = 25
max_seconds = 600
```

`[budget]` applies to each workflow, including each benchmark workflow. `[evaluation_budget]` spans all selected tasks and repetitions. Environment examples include `DEVSQUAD_BUDGET__MAX_TOKENS` and `DEVSQUAD_EVALUATION_BUDGET__MAX_CALLS`. Explicit TOML fields override environment settings. CLI flags override their respective scope, workflow for `run` and evaluation for `benchmark run`. The benchmark uses the task's fixed retry, revision and timeout settings. See [controlled trials](trials.md) for explicit provider selection and required limits on live trials.

| Flag | TOML key | Enforcement |
| --- | --- | --- |
| `--max-calls 20` | `max_calls` | Strict before dispatch. Failed calls and every retry consume one slot. Offline probes are excluded. |
| `--max-tokens 50000` | `max_tokens` | Check before admission and after reported usage. The crossing call can overshoot. |
| `--max-cost-usd 0.50` | `max_cost_usd` | Same rule for estimated USD. No hard spending guarantee. |
| `--max-seconds 120` | `max_seconds` | Cooperative checks around nodes and calls, across tasks and between verification cases. An operation already running can finish later. Individual process timeouts still apply. |

[The recorder](../src/devsquad/budgets.py) checks both scopes under a lock and reserves before dispatch. QA and review can overlap with a call cap. When either scope requires post-call counters, the next attempt waits for the previous measurement. Exactly consuming the final slot allows non-provider work to finish. Exceeding an observed cap stops the step. The [Claude CLI](https://code.claude.com/docs/en/cli-reference) also describes a per-process estimate cap. DevSquad enforces its own cross-process limits and does not rely on vendor budget flags.

`budget_exhausted` means a limit blocked work. `measurement_unavailable` means a required measurement could not be established. Known unsupported ordinary providers fail preflight. Unknown model, missing counters or provider failure can be discovered only after a call. Further calls requiring those counters are blocked. Inspect `budget.limits`, the remaining fields and the observed subtotals. Remaining values clamp at zero. A null balance indicates either an unset limit or an unavailable measurement.

## Recovery and extension

An adapter can raise `ProviderQuota` with a validated `QuotaNotice` and optional usage. Only use authoritative structured metadata outside agent content. The agent checks attribution against the selected role and provider. A `quota_exhausted` attempt ends its invocation, counts toward provider errors and keeps its notice in the corresponding trace. See [quota recovery](quota-recovery.md) for active notices, concurrent failures and the limits of the current adapters.

Version 3 telemetry lives inside `.devsquad/runs/<id>/state.json`. The workspace writer lock excludes another process. Atomic replacement saves the previous domain state with the latest reservations. A hard crash can consume a slot even if the provider never received the prompt. Recovery treats an outstanding reservation as interrupted. If elapsed time was lost, a configured duration limit fails closed. Resume and approval reuse the saved limits, prices, Codex options and consumption. A new run ID starts a new budget. There is no cross-run account limit.

Old checkpoints without telemetry remain unmeasured. Old outcome sequences still count attempts without backfilling tokens or costs. Version 1 evaluation reports retain their original summary and have no efficiency measurements. Version 2 keeps its original usage counters without inventing prompt sizes. Each evaluation creates a new report under `.devsquad/evaluations/`. Evaluations support interruption reporting, without an evaluation resume command.

To integrate another CLI, register its provider, check restrictive flags in `command`, implement `parse` with allowlisted fields and document the scope of every counter. Normalize inclusive input and output exactly once. Add synthetic success, malformed, missing-data and failed-result tests, including nonzero exits. Test that private text never reaches a report. Retain the graph's admission path and the role validator.
