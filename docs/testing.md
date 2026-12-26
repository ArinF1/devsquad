# What the tests actually checked

A refund of eight cents to two people divides evenly. A passing assertion for that example says little about who receives the extra cent when the amount is odd. DevSquad records three kinds of evidence separately.

1. **Execution** identifies cases, their outcomes and changes from earlier runs.
2. **Sensitivity** asks whether the same tests react when a particular line changes.
3. **Independent acceptance** compares returned values with host-side answers for versioned examples. Only this evidence contributes to benchmark coverage.

## Reproduce the comparison offline

Run from the trusted checkout with the QA extra. These commands use scripted providers and disposable projects.

```powershell
$good = uv run --extra qa devsquad benchmark run --mock --suite regression --json | ConvertFrom-Json
$bad = uv run --extra qa devsquad benchmark run --mock --suite regression --scenario incorrect --json | ConvertFrom-Json
$LASTEXITCODE
$bad.results[0].metrics | Select-Object baseline_cases, baseline_failures, baseline_seconds
$bad.results[0].metrics.inspections[0].evidence
$bad.results[0].probes
$bad.results[0].checks | Where-Object outcome -eq mismatch
uv run --extra qa devsquad benchmark report $good.id
```

Expect exit 1 for the second run. Each version-one project has a helper and unchanged caller. Each final inspection passes an existing test and a new test, both before and after deliberately introducing the hidden defect.

| Task | What QA observes | What independent verification adds | Standard / incorrect |
| --- | --- | --- | --- |
| `refunds` | Initially the caller receives a float. Both implementations fix the type and handle an even split. | The faulty version gives leftover cents to the last recipients. Cases 4–7 catch it in the shares and first payout. | 8/8 and 4/8 cases, 3/3 and 1/3 criteria |
| `slots` | Separated bookings remain separate. A contained interval overlaps. | A faulty inclusive comparison rejects an adjacent booking. Cases 4 and 7 exercise the helper and calendar. | 8/8 and 6/8 cases, 3/3 and 1/3 criteria |

The numbers above count cases across each task in order. The JSON `case` index restarts at one within each criterion. The public request and starter files go to the team. The verifier still sends just one call and its arguments to each fresh guest with the [declared sources](evaluation.md#how-independent-checks-work). It retains answers and scoring on the host.

## Follow an ordinary workflow

For a trusted saved run, inspect `status --run-id <id>` and `metrics <id> --json` with the same `-w` workspace. Under `.devsquad/runs/<id>/`, compare `test_baseline.json` with the latest `test_report.json`. Read `state.json` for all attempts. Test sources, names and diagnostics can be sensitive. The metrics contain counts and times.

- New WASI runs save `wasi_evidence_version: 1` alongside execution version 2. At `test_baseline` the graph checks the original manifest after planning and before any Developer work. It records the snapshot digest and runs unittest once if there are matching test files. The read-only copy includes every eligible Python file even when an agent saw only a subset. Plans and approvals grant no extra file access.
- If there are no matching files the baseline suite is null and there are no case counts. A discoverable file with zero cases gives a measured zero. Inspect fixture and import diagnostics even with zero cases. A timeout, malformed output or unavailable runner stops the baseline before source writes. Fix the environment and resume. Later runner failures repeat inspection on the same revision and consume new provider reservations. Check for workspace drift before resuming.
- Each observation uses the defining module, class and method. `origin` is `existing` for an original file, `earlier` for one already published by this run or `proposed` for a new file in the current batch. Resubmitting identical contents preserves the original origin. QA still cannot replace earlier tests. The saved report binds the proposal to the inspected revision. Test approval can still be pending.
- `before` is the outcome on the original snapshot when available. A case first observed later uses that first result for subsequent comparisons. A new case has no earlier observation. In the [parcel chain](planning.md#follow-a-revision), the original single-unit case passes, fails on packing cycle zero and passes after correction. The failed attempt stays visible. A new failure can reflect nondeterminism, environment or interaction with proposed tests. Inspect the diff before assigning cause.
- `introduced` counts failing or errored cases that originally passed. `preexisting` means the same identity previously failed or errored, even if the cause changed. `uncompared` means absent or skipped at first comparison. `recovered` identifies now-passing cases that originally failed or errored. These are case counts. Subtests can yield several diagnostics per method. Import and class fixture errors can occur outside any method.
- Current failures, errors, expected failures, unexpected successes, skips, empty runs, an undiscovered proposed module or a disappeared case prevent acceptance. Inspect `missing`, `undiscovered` and diagnostics before revising. No prior failure is waived. Repeated failures and approval handling use the [existing routing rules](planning.md#follow-a-revision).
- Older checkpoints keep aggregate execution and their original prompts. Report schemas 1–3 remain readable without reconstructed observations. Ordinary `run --mock` still checks and runs only bundled constants. It cannot measure project tests.

## Decide whether to strengthen a test

`evidence.linked_checks` maps one-based QA claim positions to unique non-skipped cases from proposed modules. Matching accepts exact `Class.test_method` or `module.Class.test_method` names in the first 500 claims. Prose and ambiguous names stay unlinked. Multiple claims may point to one case. A match can identify a failure. No claim establishes criterion coverage. Ordinary workflow coverage remains unavailable.

During each case the WASI guest observes calls to unittest assertion methods and Python code under `/project/` outside `/project/tests/`, excluding module startup frames. For passing generated cases, a missing signal contributes to `weak`. Inspect the two booleans and check whether an assertion would fail for a plausible wrong result. Plain Python assertions, constants and custom helpers can yield false alarms. Setup calls or irrelevant assertions can hide a weak test. This warning alone never rejects work.

The harness supports standard unittest discovery under `tests/` with `test_*.py`. It expects unique, ordinary dotted Python identities in mounted test modules. Duplicate or unsupported case identities, more than 500 cases, oversized fields or output beyond the 64,000-byte guest limit make execution unavailable. The guest shares an interpreter with its tests and candidate code. Host validation checks structure and consistency, but hostile code could manipulate discovery, profiling or unittest. Treat QA as evidence of observed behavior. Keep the installation and saved state trusted.

## Read the mutation probes

Only the two new scripted fixtures run extra QA variants. Each starts from the same manifest-checked final files. One unique text substitution changes the helper in memory. Each variant gets its own fresh read-only WASI copy, a five-second guest deadline and the same QA suite. There are at most two probes per task. The evaluation clock is checked before each. They consume no provider calls, write no project files and change no approvals or independent grades.

| Task | Variant 1, killed | Variant 2, survived |
| --- | --- | --- |
| Refunds | Increase every base share by one cent | Drop the remainder |
| Slots | Reverse the first comparison | Include the other endpoint |

A **kill** requires the original passing case identities and a test failure. A **survivor** passes the same cases. Ask which input could distinguish the variant. Some variants can be equivalent for the allowed inputs. Missing or ambiguous targets, changed case sets, skip, error, timeout and runner failure are **inconclusive**. Check `probes[].reason` and `seconds`. These measurements describe the combined suite, with no attribution to a specific test author.

## Source reading order

1. Read [observation models](../src/devsquad/models/testing.py) and [the guest and host comparison](../src/devsquad/tools/evidence.py). Trace the read-only mount in [testing.py](../src/devsquad/tools/testing.py).
2. Follow [the baseline and inspection steps](../src/devsquad/orchestration/graph.py), [case history](../src/devsquad/orchestration/state.py) and [checkpoint checks](../src/devsquad/orchestration/storage.py). Read [recovery tests](../tests/integration/test_evidence_workflow.py).
3. Compare [fixture contracts](../src/devsquad/evaluation/regression.py), [scripted proposals](../src/devsquad/providers/benchmark_mock.py) and [mutation probes](../src/devsquad/evaluation/mutation.py). Check [the real guest tests](../tests/sandbox_check.py) and [measurement tables](context-efficiency.md#verification-measurements).
