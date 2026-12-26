# Measuring context efficiency

A model has a finite context window. Instructions, the task, tool definitions and other conversation state compete for space with the answer. A repeated file can crowd out useful detail. A small prompt can also omit an important requirement. Start with independent correctness, then ask what the successful and unsuccessful work consumed.

## Follow one request

```mermaid
flowchart LR
    G[Graph and filtered snapshot] --> A[Typed role input]
    A --> S[Deep copy and secret scan]
    S --> R[Render once and count UTF-8 bytes]
    R --> B[Reserve attempt and save counts]
    B --> P[CLI stdin or scripted provider]
    P --> V[Parse envelope and validate role output]
    V --> D[Save outcome, counters and timing]
    D -->|Retry| B
    D -->|Feedback on an inspected revision| G
    P -.-> C[Provider conversation and upstream calls]
```

[The graph](../src/devsquad/orchestration/graph.py) builds the role-specific inputs in [team.py](../src/devsquad/agents/team.py). Each invocation starts a fresh conversation. The Product Manager receives the feature alone. The Architect gets every ordered ticket, the edit setting and the filtered snapshot. The Developer gets the current ticket, [focused plan](planning.md), shared design constraints, direct prerequisite evidence, snapshot, editable paths and earlier assessments for this ticket. QA and Review independently get the current ticket, shared architecture, post-write snapshot, implementation and revision digest. The new QA tests are unavailable to the simultaneous reviewer.

[Agent.run](../src/devsquad/agents/base.py) checks permissions, copies and validates the input, loads the role Markdown, builds the Pydantic output schema and scans the decoded context. [Request.render()](../src/devsquad/providers/base.py) returns the same in-memory string [the renderer](../src/devsquad/prompts/render.py) measured. Its order is role Markdown, shared untrusted-input and JSON-only instructions, output schema, the newline-delimited `INPUT` marker and a JSON object. The CLI passes exactly its UTF-8 encoding through stdin with no extra newline. Process arguments and the provider's own messages are outside this boundary.

Scripted providers can still inspect the full typed input. Their measured prompt is the application representation they *could* send. A reservation records a prepared request even if preparation later fails or the process stops. Counts describe logical demand, never proof of delivery. The regular checkpoint still contains domain artifacts. Only counts, timings, configuration, approved usage metadata and outcomes enter telemetry. Treat the run folder as sensitive.

## Read the numbers

```powershell
$good = uv run --extra qa devsquad benchmark run --mock --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark report $good.id
$good.summary.efficiency.context.total
$good.results[0].metrics.context.by_agent.qa_engineer.prompt
$good.results[0].metrics.agent_calls[0].traces
$bad = uv run --extra qa devsquad benchmark run --mock --scenario incorrect --json | ConvertFrom-Json
uv run --extra qa devsquad benchmark compare $good.id $bad.id --json
```

The deliberately faulty run exits with 1. It illustrates how a one-character operator change in the calculator adds two bytes across QA and review. For an optimization experiment, compare the **same** scenario, definitions, provider, settings and starting files across revisions. Use `metrics <run-id> -w <workspace>` or its `--json` form for a resumable run. Benchmark workspace IDs are temporary.

| Observation | Meaning |
| --- | --- |
| `agent_calls[i].request.prompt` | One rendering shared by every attempt of invocation i. Characters count Python Unicode code points. Bytes count UTF-8. For example, `é` is one code point and two bytes. Escaped quotes and newlines count as serialized. |
| `utf8_bytes` | Exact sum of `role_bytes`, `shared_bytes` (including both separators), `schema_bytes` and `context_bytes`. |
| `context_bytes` | Sum of `field_bytes` and `framing_bytes`. Each top-level value includes its nested syntax. Framing covers outer braces, keys, colons and commas. Unknown field names are grouped as `other`. |
| `field_bytes.repository` | Encoded path-to-content object including paths and escaping. An empty object uses two bytes. An absent repository has no entry. Never add this subset to context again. |
| `repository_files`, `source_references` | File appearances and exact applied-file references. Totals include each recipient and retry. |
| `repeated_value_bytes` | Within each rendered context, count the raw UTF-8 length of each string value after its first exact occurrence. Excludes keys, quotes and escaping. Includes intentional repetition. No cross-request matching, stored hashes or claim that all these bytes are removable. |
| `context.total`, `by_agent`, `by_ticket`, `retries` | Attempts contribute their prompt size once each. Planning is shared, so the ticket rows exclude it. Ticket IDs are scoped to one workflow. Retry counts overlap other groups. Inspect individual calls for the largest single prompt. |
| `measured`, `observed_bytes`, `prompt` | Coverage count, known subtotal and complete breakdown. A missing historical prompt leaves the complete breakdown null. Empty groups have no prompt. A measured zero is valid. |
| `input_tokens`, `output_tokens`, `cached_input_tokens` | Each counter requires complete provider coverage independently. Input includes cache reads. Synthetic counters are flagged in usage. The mock supplies no real tokens. |
| `input_output_ratio`, `cached_fraction` | Total input divided by output, and cached input divided by input. Missing counters or a zero denominator give null. |

`summary.efficiency` pools all recorded work, including failures and retries. Divide complete prompt bytes by attempted tasks for `bytes_per_task`. Divide complete prompt bytes, measured provider tokens or evaluation wall seconds by verified successes for `bytes_per_success`, `tokens_per_success` and `seconds_per_success`. No wins means no per-success result. These are resource measurements. They do not affect scoring or admission.

## What changed and why

At revision `bbf0f6c`, the schema used default `json.dumps` spacing. The Pydantic context already used compact JSON. The shared instructions appeared once per request. There was no second schema argument. The same source appeared in both the applied repository and the complete implementation sent to **each** inspector.

1. Compact schema JSON saved 2,305 bytes over 25 requests. Removing generated display titles saved another 4,075. Property names (including the ticket's `title`), required lists, references, defaults and validation constraints remain. The original schema and strict Pydantic response validation are unchanged.
2. When path and contents match the applied snapshot, the serialized implementation includes `{"repository_path":"example.py"}` in place of that file's path and contents. Inspectors still see every source, every affected path and all decisions. A differing or missing file keeps the complete proposal. Ten references saved 1,756 bytes. This saving scales with the duplicated source.
3. Reuse the rendering on a retry. This avoids rebuilding it locally. A retry still sends the whole input, consumes a reservation and can consume provider tokens.

The standard mocks copy the same feature into the description, acceptance criteria, specification and API contract. Even after optimization the detector counts 12,779 repeated value bytes across these small contexts. Removing fields on that basis would optimize the scripted example at the expense of distinct real requirements. All four technical roles keep the full eligible repository by default.

## Selecting whole files

Run the following offline from a trusted checkout. The extra source is too large for any of the four technical inputs. The mock still proposes the fixed demo.

```powershell
$small = Join-Path $env:TEMP ("selection-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $small
Set-Content "$small/archive.py" ("#" * 5000) -Encoding ascii
$r = uv run --extra qa devsquad run "Double an integer" --mock -w $small --max-context-bytes 2400 --json | ConvertFrom-Json
uv run --extra qa devsquad metrics $r.run_id -w $small
$r.agent_calls[1].request.selection
$r.agent_calls[1].request.prompt.context_bytes
```

`--max-context-bytes` accepts a positive integer on both `run` and `benchmark run`. The same option is available through a trusted TOML file passed with `--config`. CLI values take precedence over TOML, then `DEVSQUAD_CONTEXT_POLICY__MAX_BYTES`. Leave all three unset for full snapshots. Resume and approval always reuse the saved policy. Older checkpoints without one keep the default.

```toml
[context_policy]
max_bytes = 3200
```

### What fits

The hard limit is **per technical invocation**. Measure the complete compact JSON object following the `INPUT` marker, from opening brace through closing brace, encoded in UTF-8. Include every field, path, escaped character, separator, ticket, design, revision digest, implementation, feedback item, editable path, hint and omission notice present in that role's input. References replace only exact copies of applied files. Role instructions, shared text, the marker and output schema contribute additional prompt bytes. The Product Manager receives the feature alone and is outside this limit. Calls, retries, provider tokens, time and costs have [separate accounting](provider-telemetry.md).

1. Start with the same filtered snapshot and current profile as a full run. Scan decoded inputs for secrets. A full input that fits goes through unchanged. If removing just the optional import map is enough, keep every file.
2. Keep the required files below and all non-file evidence. Restrict `editable` to selected source paths already permitted by the run. A partial input carries `snapshot_notice` with the omitted count and a warning that unseen files may exist. It never contains an omitted-path list.
3. Measure that minimum with the renderer's applied-file references. If it exceeds the limit, return `FAILED` with `context_limit`, the affected role, required bytes and limit. Neither inspector starts until both inputs fit. Earlier calls and source writes may have completed. Review the workspace and start a fresh run with a larger limit or full context. A later role or revision may need still more space.
4. Try each remaining file once in priority order. Charge its encoded entry and any editable entry, including commas and the change in digits of the omitted count. Skip a file that cannot fit and try the next one. Files always stay whole. Recompute hints over selected endpoints and include the complete map only if it fits both its 512-byte allowance and the input limit. The final request profile checks the actual rendering again before reservation.

### Which files win

[Ranking](../src/devsquad/repository/ranking.py) uses the Architect's full backlog or the other role's current ticket. It matches title, description, user story and acceptance criteria. The Developer also uses earlier QA failures, errors, skips and bug reports and review findings for the same ticket. The selector reads no instructions from project prose. It uses only eligible paths and static relationships. Agent instructions continue to treat all input as untrusted.

Required files receive one reason each, in the following precedence order.

| Reason | Evidence |
| --- | --- |
| `implementation` | All current implementation paths present at inspection. Missing or differing proposals still retain complete serialized contents. |
| `revision` | At the next build, previous source and test proposals for this ticket, in their current on-disk versions. |
| `feedback` | Exact references in prior diagnostics or findings. All original reports and reviews remain in the Developer input. |
| `ticket_path`, `ticket_module` | A visible relative path with forward slashes or a unique, case-sensitive dotted module name, including the longest matching prefix of a qualified name such as `shop.cart.total`. |
| `plan` | With policy 2, the Developer keeps plan evidence, existing edit and reuse targets and any already-created source. |
| `prerequisite` | With policy 2, the Developer keeps actual source and test paths from completed direct prerequisites, including earlier corrections. |

A bare word can also match a top-level module. For example, “as a caller” can require `caller.py`. Use specific path names when writing tasks. Ambiguous module names supply no exact module match. File paths and unique names still work for unparseable sources, whose missing edges can reduce relevance. The profile must match the filtered snapshot. The workflow rebuilds stale, invalid or missing knowledge before use.

The [impact traversal](repository-intelligence.md#trace-change-impact) follows importers from all required paths. A visited set stops cycles. A case-insensitive match on the last segment of a module name is weaker evidence. Without required paths, those matches come first and seed the traversal. Without either kind of match, try eligible paths in lexical order.

| Role | First three optional groups in order |
| --- | --- |
| Architect, Developer | Direct dependencies, direct callers, affected tests |
| QA | Affected tests, direct callers, direct dependencies |
| Review | Direct callers, direct dependencies, affected tests |

Next come indirect callers, related package initializers, remaining weak name matches and unrelated files. The first matching group wins. Within affected tests and indirect callers prefer the fewest import hops. Break ties by case-sensitive relative path. A test location suggests impact without proving coverage. Dynamic imports and missing or ambiguous edges can hide callers.

Inspect `metrics` or `benchmark report` offline. In JSON, `context_policy` records the version and limit. Under each technical `agent_calls[].request`, compare `selection.full_context_bytes` with `prompt.context_bytes`. The former measures the complete input at that step including any original hint. `selection.required_files` counts mandatory paths. Sum `selection.included` or `selection.omitted` by reason to reconcile file counts. The counts apply once per invocation. A retry sends the same prepared input. No filenames or excerpts are recorded in these counts.

The graph blocks edits to omitted files before a developer proposal can become pending. Workspace permissions, whole-snapshot limits, manifests, revision digests, approval checks, sandbox test execution and verifier mounts remain independent of visibility. The [large-workspace comparison](#large-workspace-measurements) illustrates why the default remains unchanged.

## Offline baseline

The following baseline, import, package and large tables are historical measurements through `6bcb657`. See [ticket planning measurements](#ticket-planning-measurements) for the current inputs and limits.

Five version-1 tasks, standard scenario, default limits, Python 3.12.13, Pydantic 2.14.4 and the locked QA environment. The original and optimized runs each made 25 mock calls without retries or revisions. Both completed five workflows and passed 30/30 independent cases and 15/15 criteria. All rendered characters in this fixture were ASCII, so **each byte count below also equals the character count**. Percentage reductions use the original size as denominator.

| Five calls per role | Original | Optimized | Saved | Reduction | Schema before → after | Context before → after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Product Manager | 10,105 | 8,450 | 1,655 | 16.38% | 6,380 → 4,725 | 1,340 → 1,340 |
| Architect | 12,465 | 10,915 | 1,550 | 12.43% | 5,880 → 4,330 | 3,865 → 3,865 |
| Developer | 14,602 | 13,692 | 910 | 6.23% | 3,560 → 2,650 | 7,897 → 7,897 |
| QA | 18,885 | 17,002 | 1,883 | 9.97% | 4,065 → 3,060 | 10,255 → 9,377 |
| Review | 18,965 | 16,827 | 2,138 | 11.27% | 4,755 → 3,495 | 10,255 → 9,377 |
| **Total** | **75,022** | **66,886** | **8,136** | **10.84%** | **24,640 → 18,260** | **33,612 → 31,856** |

Originally context contributed 44.80%, schema 32.84%, role instructions 17.02% and shared text 5.33%. Role instructions (12,770 bytes) and shared text (4,000) stayed constant. Within context, ticket values totaled 14,239 bytes, architecture 11,313 and repository objects 2,296 across 14 file appearances. The implementation portion shrank from 2,558 to 802 bytes. Prompt bytes per success fell from 15,004.4 to 13,377.2.

| Task | Original | Optimized | Saved | Reduction |
| --- | ---: | ---: | ---: | ---: |
| calculator | 14,800 | 13,094 | 1,706 | 11.53% |
| validation | 14,042 | 12,610 | 1,432 | 10.20% |
| tasks | 15,803 | 14,093 | 1,710 | 10.82% |
| median | 15,160 | 13,428 | 1,732 | 11.42% |
| refactor | 15,217 | 13,661 | 1,556 | 10.23% |

To reproduce the original counts, run the following in a separate clean checkout of `bbf0f6c` with the locked QA extra. The original mock had no reason to call `render()`, so observe it at dispatch. The same script works on the optimized checkout. It prints only sizes and correctness.

```powershell
@'
from devsquad.evaluation.benchmarks import BENCHMARKS
from devsquad.evaluation.runner import evaluate
from devsquad.providers.benchmark_mock import BenchmarkMock

generate = BenchmarkMock.generate
def observe(self, request):
    text = request.render()
    head, body = text.split("\nINPUT\n", 1)
    schema = head.rsplit("\n", 1)[1]
    rows.append((request.role, len(text), len(text.encode()),
                 len(schema.encode()), len(body.encode())))
    return generate(self, request)

rows = []
BenchmarkMock.generate = observe
report = evaluate(list(BENCHMARKS.values()))
for role in sorted({row[0] for row in rows}):
    print(role, [sum(r[i] for r in rows if r[0] == role) for i in range(1, 5)])
print(report.summary.task_completion_rate, sum(len(r.checks) for r in report.results))
'@ | uv run --extra qa python -
```

## Repository import hints

The [repository analyzer](repository-intelligence.md) supplies optional `internal_imports` values to technical roles. Empty or oversized maps are absent from JSON. The shared untrusted-input instruction remains in force. A compact value can add up to 512 bytes and the key and separators add 20 framing bytes. Inspect `prompt.field_bytes.internal_imports` and the change in `framing_bytes` separately. No eligible source is removed.

The five standard mock tasks measured 66,886 bytes both before and after integration. Every role retained its optimized total above. The faulty scenario measured 66,904 bytes. Neither scenario had an applicable map. All 30 standard cases passed and every defective task failed independent verification.

The [multi-module approval test](../tests/integration/test_project.py) instead exercises each projection. For the same mock invocation, render with the map and again with just that optional field absent. The following measurements include framing.

| Role | Without hint | With hint | Added value | Added framing |
| --- | ---: | ---: | ---: | ---: |
| Product Manager | 1,442 | 1,442 | 0 | 0 |
| Architect | 1,900 | 1,945 | 25 | 20 |
| Developer | 2,002 | 2,047 | 25 | 20 |
| QA | 2,595 | 2,651 | 36 | 20 |
| Review | 2,560 | 2,640 | 60 | 20 |
| **Total** | **10,499** | **10,725** | **146** | **80** |

The additional 226 bytes identify a dependency of the ticket's `double` module, an existing test of the proposed module and two affected callers. No bytes were saved by this addition. Mocks verify the data path and cost in bytes. Whether a live agent makes better decisions remains unmeasured.

## Package fixture measurements

The read-only impact command adds no fields to agent prompts. Rerunning the original five tasks before and after the change gave identical per-role totals for each scenario. The two new [multi-module tasks](evaluation.md#multi-module-benchmarks) have different requests and starter files. Treat them as a separate baseline. All counts below are UTF-8 bytes with the locked QA environment.

| Role | Original standard | Original incorrect | Change in either original run | Multi standard | Multi incorrect | Existing import hints in each multi run |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Product Manager | 8,450 | 8,450 | 0 | 3,729 | 3,729 | 0 |
| Architect | 10,915 | 10,915 | 0 | 5,730 | 5,730 | 139 |
| Developer | 13,692 | 13,692 | 0 | 7,755 | 7,755 | 139 |
| QA | 17,002 | 17,011 | 0 | 8,733 | 8,731 | 0 |
| Review | 16,827 | 16,836 | 0 | 8,802 | 8,800 | 139 |
| **Total** | **66,886** | **66,904** | **0** | **34,749** | **34,745** | **417** |

The multi suite used ten calls per scenario. Shipping measured 17,027 standard and 17,007 faulty bytes. Picking measured 17,722 and 17,738. Only the inspectors saw the changed implementation text. The hint column sums `field_bytes.internal_imports` plus 20 bytes of framing per appearance. The two starter projects contain no test modules at inspection, so QA gets no hint. Every technical role still receives the full eligible snapshot. Standard runs passed 30/30 and 16/16 cases. Independent verification detected all five original and both package defects. These scripted trials measure prompt size and verification behavior. The effect on live model quality is unknown.

## Large workspace measurements

The [large suite](evaluation.md#large-workspace-benchmarks) uses two 51-file projects, ten calls, no retries and the locked QA environment. The table shows total **prompt** bytes per role across both projects. Each limit applies separately to the JSON input for one call.

| Role | Full standard | 3,200 standard | 4,096 standard | Full incorrect | 3,200 incorrect | 4,096 incorrect |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Product Manager | 3,472 | 3,472 | 3,472 | 3,472 | 3,472 | 3,472 |
| Architect | 60,782 | 9,005 | 10,929 | 60,782 | 9,005 | 10,929 |
| Developer | 64,292 | 8,484 | 10,485 | 64,292 | 8,484 | 10,485 |
| QA | 62,870 | 8,826 | 11,207 | 62,875 | 8,831 | 11,240 |
| Review | 63,168 | 8,986 | 11,137 | 63,173 | 8,991 | 11,170 |
| **Total** | **254,584** | **38,773** | **47,230** | **254,594** | **38,783** | **47,296** |

Each technical input had one mandatory target. The [sandbox comparison](../tests/sandbox_check.py) also checks a broader set after selection. Each target, helper, two downstream callers, two package initializers and existing test count once per recipient, giving 56 possible file appearances per scenario. The selector never receives this checklist.

| Mode | Mandatory present | Broader evidence, standard / incorrect | Standard cases | Defects caught after passing QA |
| --- | ---: | ---: | ---: | ---: |
| Full | 8/8 | 56/56 and 56/56 | 16/16 | 2/2 |
| 3,200 bytes | 8/8 | 56/56 and 56/56 | 16/16 | 2/2 |
| 4,096 bytes | 8/8 | 49/56 and 47/56 | 16/16 | 2/2 |

At 3,200 bytes the Architect saw ten files and the other technical roles saw nine each. Standard prompts shrank by 84.77%. At 4,096 a large direct caller fit earlier in the ordering and crowded out smaller files. A one-byte difference in an implementation can also change the next file that fits. This greedy policy prioritizes rank and cannot guarantee that increasing the limit retains every previously selected file. All three modes passed 6/6 standard criteria. Both faulty versions passed two QA tests per task and then failed three independent cases each. Scripted proposals do not depend on the selected evidence. These runs measure input size and verifier behavior. Live reasoning quality, latency, token usage and spending effects remain unknown.

With selection disabled, rerunning the original and multi-module suites preserved every per-role total in the preceding table of package measurements, all seven definition digests, all standard successes and every faulty mismatch.

## Ticket planning measurements

Compared with `6bcb657` on the same Windows Python 3.12.13 environment, using the locked QA dependencies. Values are total prompt bytes across a suite, standard / incorrect. The earlier tables give the per-role starting values. Both scenarios have the same per-role increases in each row. QA and Review stayed unchanged on the nine existing tasks. All nine definition digests, final source digests and case outcomes matched their respective controls in both scenarios and every selection mode.

| Suite | Calls | Product | Architect | Developer | QA | Review | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 25 | 9,820 | 21,940 | 15,293 | 17,002 / 17,011 | 16,827 / 16,836 | 80,882 / 80,900 |
| Multi | 10 | 4,277 | 10,140 | 8,112 | 8,733 / 8,731 | 8,802 / 8,800 | 40,064 / 40,060 |
| Large full | 10 | 4,020 | 65,192 | 64,885 | 62,870 / 62,875 | 63,168 / 63,173 | 260,135 / 260,145 |
| Large 3,200 | 10 | 4,020 | 13,415 | 9,386 | 8,826 / 8,831 | 8,986 / 8,991 | 44,633 / 44,643 |
| Large 4,096 | 10 | 4,020 | 15,306 | 11,186 | 11,207 / 11,240 | 11,137 / 11,170 | 52,856 / 52,922 |
| Chain | 17 | 2,062 | 5,410 | 17,882 | 16,300 / 16,284 | 16,290 / 16,274 | 57,944 / 57,912 |

Product instructions added 274 bytes per task. The Architect added 2,205 per task for plan guidance, the typed schema and edit setting. Developer totals increased by 1,601 original, 357 multi and 593, 902 and 701 for the three large modes respectively. The focused plan replaces the overall specification and backlog steps while retaining shared interfaces and trade-offs. Original schema bytes rose from 18,260 to 24,895. The standard per-task bounds in bytes are calculator 15,910, validation 15,440, tasks 16,839, median 16,241 and refactor 16,452.

Large mandatory targets appeared 8/8 times per scenario in all three modes. The broader seven-file checklist had 56/56 appearances in full and at 3,200 bytes. At 4,096 it had 50/56 standard and 48/56 incorrect, up one appearance each. Both modes still use greedy selection. Each 3,200-byte view contained nine or ten whole files. All 16 standard cases passed in each mode. Each faulty implementation passed both QA tests and failed three independent cases.

The [new parcel task](planning.md) has no historical baseline. The 17 calls include two shared planning calls and five rounds of development, QA and review. One round corrects a real regression. Independent results were 11/11 and 10/11 after five final QA passes in both scenarios. Across ten distinct tasks the standard versions passed 73 cases and 32 criteria. Independent mismatches caught all ten faulty versions. These are scripted proposals. The measurements cannot establish live reasoning quality, latency, usage or cost.

## Verification measurements

The [case evidence](testing.md) stays outside the role inputs. With the locked QA environment and Windows Python 3.12.13, both scenarios matched the ticket planning table above for every role, including the parcel correction. The ten original definition and final source digests, inspection outcomes and independent cases matched the controls at `262bfe2` in each scenario and mode. Large mandatory appearances stayed at 8/8 per scenario, broader appearances at 56/56 in full and at 3,200 and 50/56 standard or 48/56 incorrect at 4,096.

| Regression suite | Calls | Product | Architect | Developer | QA | Review | Prompt bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Standard | 10 | 4,138 | 9,996 | 7,689 | 8,162 | 8,166 | 38,151 |
| Incorrect | 10 | 4,138 | 9,996 | 7,689 | 8,172 | 8,176 | 38,171 |

Across all five suites, counting each large task once, the twelve standard projects passed 89/89 cases and 38/38 criteria. Independent mismatches caught all twelve faulty versions after passing final QA.

Each new fixture incurred one baseline and two mutation guests in addition to the usual QA guest. These are elapsed seconds from one run of each scenario with other checks running concurrently.

| Task | Baseline standard / incorrect | QA standard / incorrect | Both probes combined standard / incorrect |
| --- | ---: | ---: | ---: |
| Refunds | 3.519 / 3.217 | 0.351 / 0.235 | 0.721 / 0.710 |
| Slots | 0.207 / 0.344 | 0.241 / 0.361 | 0.549 / 0.581 |

The first guest in each command pays runtime startup costs. The baseline can move this cost out of QA. Compare whole runs as well as stage timings. Baseline time is part of workflow time. Probe time is part of evaluation duration, separate from independent verification. Each pair yielded one kill and one survivor. These scripted examples give no estimate of real provider quality or cost.

## Provider context, tokenization and caching

One earlier Codex CLI calculator experiment passed six independent cases. Of 55,280 reported tokens, 52,310 were input (94.6%), including 24,192 cached tokens. QA reported the largest input and output. Even the Product Manager used 9,712 input tokens. The saved version-2 report lacks local prompt measurements and a model identifier. No historical prompt sizes can be inferred from this run. The mock baseline does **not** demonstrate a live token, cost, latency or reliability improvement.

- [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive/) separates JSONL events from the final answer. The [event types](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs) can supply only a thread ID, an empty turn start and usage on completion. A missing model is consistent with that contract. Without the discarded stream, absence and an unrecognized identifier cannot be distinguished.
- [Configuration layers](https://developers.openai.com/codex/config-basic/), [instruction discovery](https://developers.openai.com/codex/guides/agents-md/) and [developer and model options](https://developers.openai.com/codex/config-reference/) describe possible additional instructions. DevSquad runs in an empty temporary directory with user configuration ignored, tools restricted and a read-only sandbox. This does not describe the entire upstream context. CLI defaults, system instructions, message formatting and multiple upstream turns are possible contributors. Their individual sizes are unknown.
- [Claude Code context](https://code.claude.com/docs/en/how-claude-code-works) can include system instructions, memory and skills. [Print mode](https://code.claude.com/docs/en/headless) can return a JSON envelope. The separate [schema flag](https://code.claude.com/docs/en/cli-reference) is unused. DevSquad keeps the portable in-prompt contract and validates locally. See [provider telemetry](provider-telemetry.md) for per-model totals and cache writes. No Claude executable was available for validation.
- [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching/) depends on matching rendered prefixes. Repeated application values anywhere in JSON are a different measurement. [Claude cache counts](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) separate uncached input, reads and writes. Neither backend's cache counters identify the cached application fields.
- [tiktoken](https://github.com/openai/tiktoken) can measure text under a specific model encoding. Some [encodings load external resources](https://github.com/openai/tiktoken/blob/main/tiktoken_ext/openai_public.py). Mocks have no tokenizer, the historical model is unknown and a CLI turn may span multiple requests. There is no tokenizer dependency, implicit download, characters-per-token conversion or estimated-versus-actual subtraction. A future estimator would need pinned local resources, model and encoding identification, a method version and comparable request boundaries. Even then a residual would not isolate hidden instructions.

## Optional model settings

The [Codex CLI reference](https://developers.openai.com/codex/cli/reference/) and installed native CLI 0.179.0-alpha.5.1 advertise `--model`. Its help describes `-c model_reasoning_effort` and marks generic overrides deprecated. Both settings default to unset. A trusted TOML file can include this illustrative block, replacing the example with an available model.

```toml
[codex]
model = "gpt-example"
reasoning_effort = "low"
```

These settings apply only to selected Codex roles. The model must match a supported identifier form and effort is limited to `low`, `medium`, `high` or `xhigh`. Run `uv run --extra qa devsquad doctor --provider codex --config path/to/config.toml` offline to check the required flags. Availability for the account and acceptance by the model remain unknown. No fallback or automatic routing occurs. The workflow saves the configuration for resume. `traces[i].requested` records the requested settings. Only `usage[i].models` provides reported identity for pricing. Neither independently confirms the actual model. Reported effort is unavailable. Reasoning-token counts do not identify effort.

## Timing and extension

Read stage sums in seconds from JSON. Rich shows observed milliseconds with an asterisk for partial coverage. Every stage has a measured count. Use a high-resolution monotonic clock for elapsed time. Machine load, cold starts, filesystem writes and the instrumentation itself can affect timings.

| Stage | Boundary |
| --- | --- |
| Build, JSON | Once per invocation. Load role text, validate, copy and generate the schema. Then serialize, scan the full decoded input, encode, attribute and count the rendering. Graph snapshot acquisition precedes both. |
| Admit | From before waiting on any counter lock through budget checks, reservation lock and checkpoint write. A rejected reservation creates no attempt. |
| Prep | CLI temporary directory, executable lookup and per-attempt restriction checks. Global preflight is part of workflow time. Help probes remain uncached to recheck the resolved executable. |
| CLI | Launch through communication, waiting and timeout cleanup. Includes startup, network and any inference. No separate inference measurement. |
| Parse, Check | Decode the vendor envelope, then validate role output and scan for secrets. Absent stages remain null. |
| Elapsed | Attempt from admission through validation or failure, before recording the result. Retry elapsed time is a subset of invocation time. |
| QA, Verify | Per-inspection `qa_seconds` wraps the test executor (fixed demo or WASI). Per-task `verification_seconds` wraps the independent checker, including guest setup and host comparisons. |

QA and review can overlap. Adding agent or stage totals does not reconstruct workflow wall time. Use the existing workflow or evaluation duration for that.

To add a field, update the typed role input and `Component`. Attribute only its top-level encoded value. Add a reconciliation test and rerun the standard and incorrect scenarios. [Regression tests](../tests/integration/test_benchmark.py) bound each fixed task and the pooled schemas using the table above. For an intentional increase, compare the same task and role breakdowns, explain the new required information, check both correctness scenarios, then update the affected bounds and this table together. Keep the originals for comparison. Add no raw prompt or CLI transcript to a fixture.
