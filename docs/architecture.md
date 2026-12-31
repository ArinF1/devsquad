# Architecture

## Follow one ticket

A run begins in `cli.run`. The user chooses a workspace and optionally a TOML file or one provider for every role. Pydantic Settings resolves provider names and workflow limits. The runner records that selection in a new `Run`. Resuming uses the saved selection.

Before entering the graph, the runner uses the same offline checks as `doctor`. It probes each selected CLI once per check and looks for the optional WASI package when QA uses a live provider. A missing dependency stops the workflow before inference. Each CLI adapter also verifies its restrictions when preparing an individual call.

1. The Product Manager receives only the feature. `Backlog` validates IDs, rejects missing dependencies and cycles, and puts prerequisites first. It chooses the first ready ticket in the original order to keep the result predictable.
2. The Architect sees all ordered tickets, the existing-source edit setting and a filtered repository snapshot. [Plan validation](planning.md) checks per-ticket work against that view before any development. A blocked design stops the backlog for human review.
3. The Developer sees one ticket and its plan, shared contracts and constraints, actual direct prerequisite files, the current snapshot, editable paths and previous assessed QA and review feedback for that ticket. The result is a list of complete file proposals with decisions.
4. DevSquad checks the proposed source paths, saves the proposal and checks the write policy. If human review is enabled, a changed batch waits for approval before writing. A SHA-256 manifest records the expected contents of each visible file.
5. QA and Review independently inspect the same implementation and whole-snapshot digest. Their files and import hints can differ by role. They run in a thread pool with one or two workers. Their only outputs are data. The reviewer can return findings and a verdict. QA can propose new tests.
6. The runner executes the approved test command against that revision plus the proposed tests. It saves the report, test sources, review, implementation and digest together as an `Attempt`. The evaluation step checks for outside changes before publishing tests and choosing the next step.

The reviewer sees previously saved tests. New tests from the concurrent QA call become visible on the next cycle. Each agent starts a fresh conversation. The developer never receives a provider's private reasoning or raw console transcript.

## Project knowledge and workflow state

[Repository intelligence](repository-intelligence.md) is a derived view of the workspace. The graph checks the per-file manifest before looking up that view. It uses the same in-memory files for the lookup and agent snapshot. The Architect and Developer can reuse one analysis. After an edit, inspection uses the new fingerprint, with separate hints for QA and Review over the same revision. A failed parse leaves the file in the snapshot. An unavailable parser stops the step without sending stale hints.

The CLI and workflow both call `repository/storage.py` under the existing writer lock when rebuilding. The separate `project` command can check an atomically published artifact without acquiring a write lock. The graph never restores a manifest, ticket, budget or permission from project knowledge.

The optional [selection policy](context-efficiency.md#selecting-whole-files) operates between that lookup and `Agent.run`. [prepare](../src/devsquad/agents/context.py) copies the technical input, selects complete files and filters editable paths and import hints. Both inspection views must fit before the graph submits either worker. The request profile checks the final rendering again before reservation. All retries share the same rendering.

The developer's view limits which existing paths a proposal may target. The graph rejects an unseen existing source before checkpointing a proposal, including files owned by the run. The writer still checks the entire workspace, permissions, approvals and limits. QA receives a selected input when designing tests. The executor still mounts all eligible Python files plus proposed tests in WASI. A digest or approval ID therefore still covers changes to omitted files.

The read-only [impact command](repository-intelligence.md#trace-change-impact) uses the current profile or analyzes a fresh snapshot in memory. For a pending run it reads the checkpoint, checks its manifest and write policy, then overlays the edits in memory. It computes a separate import graph for that version. It makes no decision, reserves no calls and adds nothing to agent inputs or checkpoints. Always review the diff before approving the exact proposal ID.

## Why LangGraph

A fixed sequence of functions works until an inspection can send work back to the developer. LangGraph makes the next step a function of validated state and applies a recursion bound. The graph registers each `Step` as a named node. A common wrapper records progress, copies the previous checkpoint, dispatches the step and persists its result. `route` is used at START and after each node. A restored checkpoint can therefore enter at the saved step.

```mermaid
stateDiagram-v2
    [*] --> Product
    Product --> Design
    Design --> Human: blocked
    Design --> Baseline: new WASI run
    Baseline --> Build
    Baseline --> Failed: runner unavailable
    Design --> Build: demo or legacy
    Build --> Apply
    Apply --> AwaitSource: review requested
    AwaitSource --> Apply: approved
    AwaitSource --> Rejected: declined
    Apply --> Inspect
    Inspect --> Evaluate
    Evaluate --> AwaitTests: review requested
    AwaitTests --> Evaluate: approved
    AwaitTests --> Rejected: declined
    Evaluate --> Build: feedback and budget left
    Evaluate --> Build: approved and another ticket
    Evaluate --> Human: repeated failure or revision limit
    Evaluate --> Completed: last ticket accepted
    Evaluate --> Failed: runner unavailable
```

The two waiting states represent `AWAITING_APPROVAL` at different write steps. Any step can also fail or be interrupted. A successful assessment requires a passing execution with no skipped cases or outstanding QA bugs and an approving review. The first attempt has cycle zero. With three revisions a ticket gets up to four assessed attempts. Resuming after a test runner error can repeat an inspection within the same cycle. The counter resets on the next ticket. A blocked prerequisite prevents dependent work from starting.

## Checkpoints and recovery

The [recovery guide](checkpoints.md) maps saved steps to permitted work and lists compatible formats. Loading checks the ticket and inspection history against the current position. Approval and publication also check the inspected revision against the workspace. An inconsistent checkpoint stops recovery before another decision can be recorded.

An explicit [provider quota notice](quota-recovery.md) stops routing at the unfinished provider node. The recorder saves attempt outcomes on the previous domain state. The graph joins both inspection workers before deciding whether the run can wait. A completed peer's observations remain chargeable even though neither proposal becomes a saved inspection. The foreground resume window belongs to a single command and is never part of the checkpoint.

The [test baseline](testing.md) runs once after a feasible design and before the first build for new WASI workflows. It uses the manifest-checked original snapshot, independent of agent file selection. The graph checkpoints this observation before reaching a write step. A blocked or interrupted baseline can resume at that node. Later inspections reuse it across approvals, retries and tickets. Case details stay in local state and test artifacts. Developer feedback retains the existing report diagnostics and excludes the new case records.

`state.json` is authoritative. It stores the request, provider choices, workflow, optional context policy, ordered tickets, ticket index, revision counter, next step, manifest, owned paths, previous attempts, events and any current error. Resume uses the stored policy version and limit. An absent policy retains full snapshots even if the current environment enables selection. Separate artifacts expose the latest outputs for inspection. Files use temporary writes and atomic replacement. A workspace lock prevents simultaneous DevSquad writers.

Proposals are checkpointed before applying them. On recovery an already-written file is accepted only if it matches the proposal exactly. Other snapshot drift stops the run. The whole batch is not one filesystem transaction. A crash may leave some files written, and an interrupted provider call may need to run again. Restore the expected working tree or start a fresh run after manually reconciling changes. Completed, rejected and human-review runs remain terminal. Pending decisions require `approve` or `reject`.

Only resume checkpoints you created and trust. Local validation checks structure and paths but does not authenticate the author of a checkpoint. Treat the saved request, proposals, test diagnostics and backups like source code.

## Human review of proposed files

With `--review-changes`, the source and test writers check workspace permissions and pause on a nonempty change. The graph exits with `AWAITING_APPROVAL` and keeps its current write step. A separate CLI process can read that checkpoint and generate a unified diff without contacting any provider.

The proposal ID depends on the run, ticket index, revision, step, expected workspace manifest and exact file proposals. The approval command checks the ID and workspace under the writer lock. It records the decision before continuing so interrupted writes can be replayed. A completed write clears that approval. A stale ID cannot approve a later batch. IDs detect accidental mismatches and provide no authentication against someone who controls local state.

Rejection ends the run without rolling back earlier batches. The human decision concerns publishing files to the workspace. The independent reviewer still evaluates technical quality. Neither approval authorizes a Git merge or deployment.

## Providers and boundaries

`Provider.generate(Request) -> str | ProviderResponse` is the integration point. The request contains a Markdown role prompt, typed input and a JSON Schema. Adapters decode vendor envelopes into content and normalized usage. Text-only providers remain supported. Each answer must pass strict Pydantic validation, including rejection of unknown fields. Only timeouts and invalid structured responses qualify for bounded retries. The CLI adapters start an ephemeral process in a temporary directory, pass input over stdin, and suppress raw provider diagnostics. Tool flags are checked before model calls.

DevSquad checks role permissions before supplying a repository snapshot, executing tests or applying proposals. The restricted provider process, response type and workspace rules enforce additional boundaries. Only a developer proposal reaches the source writer. QA can add new `tests/test_*.py` files. It cannot replace earlier tests, even ones created in this run. No agent chooses a shell command. The reviewer has no write path.

Live and benchmark QA mount a temporary copy of visible Python sources read-only at `/project` inside WASI. A fixed Python unittest harness collects assertions, errors, skipped tests and counts. The host computes the outcome. Missing infrastructure or malformed results fail closed. There is no host interpreter fallback for generated code. The ordinary mock demo verifies that the two demo files match bundled constants and runs only those constants with an isolated Python subprocess.

## Measurement and independent verification

The [renderer](../src/devsquad/prompts/render.py) builds one measured string per invocation. It compacts schema annotations and replaces exact copies of applied source in the serialized inspection proposal with repository paths. Scripted providers still receive the original typed objects. Nothing changes in the filtered snapshot, manifest, decisions or stored proposals. [Context efficiency](context-efficiency.md) traces this boundary and the attribution rules.

`Agent.run` records elapsed time per invocation and outcomes and available usage per attempt. [Provider telemetry](provider-telemetry.md) explains the normalized fields and failure modes. A recorder shared by QA and review locks admission across workflow and evaluation limits. It checkpoints a reservation before dispatch, then saves the result against the previous valid domain state. The graph commits domain changes only after the step succeeds. Active time and consumption carry across resumes. A hard crash can leave an interrupted reservation and an unknown timing interval.

Call-only budgets allow concurrent inference. Token or estimated-cost caps serialize attempts until counters arrive. A measurement gap blocks work that requires that measurement. The accounting functions supply both enforcement and reporting. `evaluation/metrics.py` groups observations by agent, provider, ticket and retry. Earlier checkpoints with outcome sequences or no telemetry remain readable.

Version 3 saves the request profile with the first reservation. Each worker records timings locally until the recorder attaches the finished trace under its lock. This keeps another worker's checkpoint free of partially updated timings. [Context aggregation](../src/devsquad/evaluation/context.py) counts the same input again on retries and counts construction once. Provider counters continue to drive limits. The graph records test execution with each inspection and the evaluation runner separately times independent verification.

`benchmark_cli.py` starts the [evaluation runner](evaluation.md), which supplies a disposable workspace and calls the same graph. The graph's `evaluate` node still decides whether a ticket moves forward. After the graph completes, the runner verifies the final manifest. For each case the independent verifier mounts only the declared modules and their package initializers in a fresh WASI guest and checks the returned value on the host. Expected values, scoring code and reports stay outside the workspace. The evaluation store retains results separately from resumable workflow state.

## Extending the team

**Add a role** by defining its input and result models, adding a value to `Role`, writing its Markdown prompt and declaring an `Agent` in `agents/team.py`. Add a step and routing rule, decide which data goes into the checkpoint and implement only the necessary host operation. Update the mock, configuration example and integration tests. Consider compatibility with old run files when changing required fields.

**Add a provider** by implementing `generate`, registering a `ProviderName` and extending the factory in `providers/diagnostics.py`. For another CLI, subclass `CLIProvider`, implement capability checks and construct a fixed argument list. Verify its tool restrictions before exposing it. Test invalid JSON, unavailable credentials, timeouts, cancellation and prohibited flags. Agents and stored domain models stay independent of the vendor.
