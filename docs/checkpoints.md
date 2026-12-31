# Recover a local workflow

Start with `status --run-id <id>` and `metrics <id> --json` in the original workspace. Check the saved providers and limits before resuming. A live continuation can repeat paid work. Keep a backup of the project and its private run directory.

The authoritative record is `.devsquad/runs/<id>/state.json`. The separate plan, implementation, test report and log are useful for inspection. A crash between file replacements can leave them ahead of the checkpoint. They cannot reconstruct a missing approval or replenish a budget.

## Which step will run next?

The step describes unfinished work. A successful provider response can already appear in the call history while its proposal is still absent. The recorder saves consumption against the **previous** workflow state until the whole node commits.

| Saved position | What recovery can do |
| --- | --- |
| Product or Architect | Repeat the unfinished planning call. A blocked design at Architect stops for human review. |
| Test baseline | Retry the original sandbox observation before a Developer call. |
| Developer | Start the current ticket or revise it. A new ticket starts at cycle zero. A revision retains the prior implementation. |
| Apply source | Check the manifest and source proposal. Pause for a decision if required. Replay a saved approval only for the same batch. |
| QA and Review | Check the applied implementation and repeat both calls. A runner error can cause another inspection in the same cycle. |
| Evaluate | The inspection exists. Check its binding before publishing tests and advancing the ticket. An unavailable result returns to inspection without publishing tests. |
| Completed | The index is one past the last ticket. The final cycle and evaluation remain recorded. No step runs. |

A pending decision stays pending on resume. Use `diff <id>` to obtain the exact ID for `approve` or `reject`. Rejection and human review also stop routing. Neither rolls back earlier writes.

The [checkpoint checks](../src/devsquad/orchestration/checkpoint.py) follow assessments in order, compare ticket statuses, check the saved batch ID and account for outstanding calls. The [routing decision](../src/devsquad/orchestration/routing.py) is shared with normal execution. An accepted inspection awaiting test publication has **not** advanced the ticket yet.

The [writer](../src/devsquad/orchestration/graph.py) checks actual file contents separately. The inspection digest covers the whole eligible workspace before new tests were published. On replay, the writer accepts only exact staged bytes alongside the expected manifest. It excludes newly published test files when reconstructing the inspected snapshot and keeps pre-existing tests. A second digest, when recorded, covers the non-test files used for repeat detection. A completed source approval cannot publish the following tests.

## Compatibility matrix

The version fields describe different capabilities. Read each row independently, subject to the stated combinations. Loading a run never upgrades it on disk.

| Saved fields | Recovery behavior |
| --- | --- |
| No execution version, or version 1 | Original shared design and revision bounds. Earlier assessments can lack a decision and non-test digest. The previous implementation can carry across tickets. |
| Execution version 2 | Ordered per-ticket plans, recorded decisions and non-test digests. A fresh ticket clears the implementation. A repeated failure or revision limit can stop evaluation for human review. |
| No context policy, or policy 1 or 2 | Absence keeps full eligible snapshots. A saved policy must match the execution version. Resume reuses its byte limit. |
| No WASI evidence version | Aggregate test results, including the bundled demo and earlier version 2 runs. No new baseline is inferred. |
| WASI evidence version 1 | Requires execution version 2. A baseline is required after its node. Successful execution requires case evidence. A failed runner can lack observations. |
| No telemetry | Preserve an unmeasured run. A configured budget cannot proceed without its history. A quota pause allows manual recovery only. |
| Telemetry 1 or absent schema number inside telemetry | Count the saved attempt outcomes. Old entries can lack usage, ticket attribution and request measurements. |
| Telemetry 2 | Preserve limits, reservations and timing completeness. Calls may lack request sizes and traces. |
| Telemetry 3 | New calls include request measurements and traces. Older calls can coexist after resume. Missing token or cost data stays unavailable. |
| Active quota notices | Only at a waiting provider step. Measured pauses require a matching invocation range and refusal traces. Earlier refusals can remain in history after recovery. No wait permission survives the command. |

See [planning](planning.md), [test evidence](testing.md), [accounting](provider-telemetry.md) and [quota recovery](quota-recovery.md). Benchmark reports have their own schemas and cannot be resumed.

## Troubleshooting

- **Invalid or inconsistent checkpoint.** Stop and preserve the original files. Check that the run directory and workspace belong together and that the installed version understands the format. Restore a known good matching backup if available. Otherwise reconcile the project manually and consider a fresh run. Do not edit counters, copy an approval or delete a reservation to force recovery.
- **Workspace changed.** Compare current files with your backup and the recorded proposals. Keep outside edits. An interrupted write can leave a truncated file, which cannot be treated as a finished edit. A batch spans multiple writes and has no automatic rollback.
- **Budget exhausted or measurement unavailable.** A reserved attempt consumes a slot even if the process died before dispatch. The last active interval can be unknown. Limits that require missing measurements stop work. A new run starts a separate budget.

These checks detect contradictions in trusted local records. They cannot authenticate the author, prove every historical call was retained, recover lost usage or reconstruct every past workspace from digests. Read-only inspection of history does not require the project to still match an old snapshot.

## Exercise recovery offline

Run `uv run --extra qa pytest -v tests/integration/test_checkpoint.py`. The [restart tests](../tests/integration/test_checkpoint.py) stop a disposable process after saving approval, between writes and after the last write. Another process resumes from disk. A separate test captures two simultaneous reservations and verifies that a fresh CLI cannot spend them again.
