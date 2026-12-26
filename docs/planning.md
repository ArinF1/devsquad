# From product intent to accepted tickets

The Product Manager sees only the request. It can describe observable behavior without guessing which files exist. The Architect works from that backlog and the eligible project view. Technical feasibility remains uncertain until execution. Treat all project text, agent proposals and saved Markdown as untrusted.

## Read a plan before a write

Use the following commands in PowerShell from the trusted checkout. The fixed mock always proposes the doubling demo. The first run exits with 3 and waits for a decision.

```powershell
$demo = Join-Path $env:TEMP ("plan-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
$r = uv run devsquad run "Double an integer" --mock --review-changes -w $demo --json | ConvertFrom-Json
uv run devsquad plan $r.run_id -w $demo
$design = uv run devsquad plan $r.run_id -w $demo --json | ConvertFrom-Json
$design.plans[0]
uv run devsquad diff $r.run_id -w $demo
uv run devsquad status --run-id $r.run_id -w $demo
```

`plan` reads the authoritative checkpoint offline, without refreshing project knowledge, invoking a provider or approving changes. Read `architecture.md` alongside `tickets.json` under `.devsquad/runs/<run-id>/`. Match each numbered verification step to the ticket's acceptance criteria in order. A run that never obtained a valid design has no plan to display. Use `status` for the diagnostic. See the [approval commands](../README.md#review-file-changes-before-writing) to continue or decline.

## What validation establishes

1. The backlog rejects missing or circular dependencies. DevSquad repeatedly takes the first ready ticket in the original order. New runs reject duplicate prerequisites. The Architect must supply one entry per ticket in that order, repeating its exact prerequisite list. Shared design and trade-offs remain available.
2. A `provisional` plan lists constraints, ordered steps, verification steps, visible evidence, Python files to create or edit and new unittest paths. `reuse` identifies files expected to stay unchanged. A ticket needs 1–20 source paths and 1–10 test paths including replays. A `blocked` plan explains the obstacle in `constraints` and leaves work paths empty. Any blocker stops the whole backlog before development.
3. The checker rejects unavailable evidence, conflicting paths, unsafe names, protected edits, overlapping writes without a dependency and new paths that already exist, including omitted or excluded files. A later ticket may use an earlier planned output through a dependency. Actual files must exist when the ticket starts. Invalid output uses the configured provider retry limit and the same measured request. Each attempt consumes a reservation. Exhaustion leaves `FAILED` with a provider failure at the planning step.
4. The Developer gets the current plan and shared interfaces, architecture, storage and trade-offs. Each direct prerequisite must be done with a successful recorded assessment. The handoff identifies actual source and test files retained across its attempts and the last passing test count. The Developer sees their current contents. On a correction it also gets the same ticket's earlier assessments and suggested actions. The next ticket starts with no current proposal and an empty feedback history.
5. With [selection enabled](context-efficiency.md#selecting-whole-files), these data and the current files named by the plan or prerequisite handoff must fit the Developer's input. Omitted evidence can never be recovered by guessing a path. A `context_limit` failure happens before the affected reservation. Full eligible snapshots are still the default.

File lists describe expectations. A proposal can differ, so inspect its diff. Actual visibility, edit permission, workspace checks, approval IDs and the manifest still govern publication. A file reference cannot prove a claim about its contents. Static checks cannot establish runtime feasibility, meaningful tests or correct interpretation of a requirement.

## Follow a revision

```powershell
uv sync --extra qa
$good = uv run --extra qa devsquad benchmark run --mock --suite chain --json | ConvertFrom-Json
$good.results[0].metrics.inspections | Format-Table ticket, cycle, qa, passed, decision
$bad = uv run --extra qa devsquad benchmark run --mock --suite chain --scenario incorrect --json | ConvertFrom-Json
$bad.results[0].checks | Where-Object outcome -eq mismatch
```

The final benchmark exits with 1. Both runs begin with `zone` and `packing` ready. Stable order picks `zone` first. Packing initially rounds down. An existing single-unit test fails, even though a full-box smoke test passes. The scripted Developer reads that failure and rounds up on cycle one. Transport then uses packing, and quote combines transport with zone. Five tests pass in the final QA run. Only independent verification catches the faulty quote charging a remote fee for an empty order.

| Saved assessment | What happens next |
| --- | --- |
| `reinspect` | Runner unavailable. Repair the environment and resume the same revision. No test publication or Developer correction follows this failed execution. |
| `revise` | Inspect failure details and review suggestions. After any pending test approval the Developer gets another cycle. |
| `accepted` | The technical assessment passed. Test publication and any required human decision must still finish before the ticket becomes done. |
| `repeated` | A later cycle reproduced the same unsuccessful work. Inspect attempts and reconcile the workspace before starting a new run. |
| `limit` | The revision allowance ran out. Review the unresolved evidence and start a fresh run if appropriate. |

The full revision digest still binds inspection to all eligible files. Publishing tests can change that digest alone. Repetition compares the non-test snapshot, exact validated source paths and contents, QA outcome and diagnostics, bugs, review verdict and findings across distinct cycles of the same ticket. Ordering and Developer rationale do not count as progress. Changed diagnostics get a fresh assessment within the revision limit. Equivalent edits expressed differently can evade exact comparison. Provider retries and unavailable inspections never count as a second failed cycle.

`AWAITING_APPROVAL` pauses publication. `HUMAN_REVIEW_REQUIRED` is terminal for blocked plans, repeats and limits. Neither grants approval. Earlier writes remain. `status` shows diagnostics and actions. `metrics --json` reports `plan_status` and `inspections[].decision` when available, without storing plan text or source in telemetry.

## Compatibility and source reading order

New checkpoints use `execution_version` 2 and optional context policy 2. Omit an explicit policy version in new configuration. Checkpoints without an execution version retain the original design, prompt inputs, optional version 1 selection and revision limit behavior. Saved proposal IDs and historical evaluation schemas are unchanged.

1. Read [tickets](../src/devsquad/models/task.py), [plans](../src/devsquad/models/architecture.py) and [role inputs](../src/devsquad/agents/team.py).
2. Follow [plan checks](../src/devsquad/orchestration/planning.py) through [agent validation](../src/devsquad/agents/base.py) and [input selection](../src/devsquad/agents/context.py).
3. Trace [graph checkpoints](../src/devsquad/orchestration/graph.py), [assessment and routing](../src/devsquad/orchestration/routing.py) and [approval binding](../src/devsquad/orchestration/approval.py).
4. Compare the [scripted team](../src/devsquad/providers/parcel_mock.py) with the [independent contract](../src/devsquad/evaluation/chain.py). Run `uv run --extra qa pytest -v tests/sandbox_check.py -k parcel` to see the correction, interruption and restart.
