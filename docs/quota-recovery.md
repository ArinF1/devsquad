# Recover a workflow after provider quota exhaustion

`WAITING_FOR_QUOTA` means a trusted adapter explicitly reported a refusal. DevSquad has saved the unfinished step and stopped. Nothing runs in the background. The command exits with code 1.

**Adapter support is currently synthetic.** The bundled Codex and Claude Code adapters have no verified mapping for quota exhaustion or reset time. They retain their existing error handling. A generic 429, authentication error, cancellation, timeout, invalid answer or mention of a limit in model output cannot put a run into this state. DevSquad never sends a prompt to check availability.

## Try a restart offline

From the checkout in PowerShell with the QA extra cached, run the snippet below. It creates a disposable workspace. Only the Developer gets a synthetic refusal. The saved assignment uses the bundled mock for every role. The next process will use the normal mock.

```powershell
$env:UV_OFFLINE = "1"
$demo = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("quota-" + [guid]::NewGuid()))
@'
import sys
from pathlib import Path
from devsquad.config.settings import Budget, ProviderName, Role, Settings
from devsquad.errors import ProviderQuota
from devsquad.models.usage import QuotaNotice
from devsquad.orchestration.graph import WorkflowRunner

class Refusal:
    def generate(self, request):
        raise ProviderQuota(QuotaNotice(role=request.role, provider="mock"))

runner = WorkflowRunner(Path(sys.argv[1]), {Role.DEVELOPER: Refusal()})
settings = Settings(budget=Budget(max_calls=6))
print(runner.start("Double an integer", settings, ProviderName.MOCK).id)
'@ | uv run --extra qa python - $demo.FullName
uv run --extra qa devsquad history -w $demo.FullName
$id = (Get-ChildItem "$demo\.devsquad\runs" -Directory).Name
uv run --extra qa devsquad status --run-id $id -w $demo.FullName
$before = uv run --extra qa devsquad metrics $id --json -w $demo.FullName | ConvertFrom-Json
$before.quota
$before.usage.total
uv run --extra qa devsquad resume $id --wait-seconds 10 --max-resumes 1 -w $demo.FullName
$LASTEXITCODE
$after = uv run --extra qa devsquad resume $id --json -w $demo.FullName | ConvertFrom-Json
$after.status
$after.usage.total
$after.agent_calls[2].traces[0].quota
```

Expect three calls before recovery. The bounded command returns immediately with code 1 because the reset is unknown. Manual resume authorizes an immediate retry and finishes with six calls, including the refusal. Product and Architecture each ran once. The historical trace still shows the refusal. Tokens and dollars are unavailable for the demo.

## Decide whether to continue

1. Read `status`, `history` and `metrics <id> --json` in the same workspace. Check the provider and role in each active `quota` entry. A null `reset_at` means unknown. A UTC time is a provider indication, with no guarantee of future access. Confirm availability separately.
2. Check `budget`, `usage.total` and `usage.unsuccessful`. Failed calls count. Missing measurements differ from zero. A local `budget_exhausted` or `measurement_unavailable` failure can take precedence over a refusal. A provider reset never replenishes [workflow limits](provider-telemetry.md#configure-limits).
3. Review the saved providers, edit permissions, remaining work and any prior writes. Only resume a trusted checkpoint. For live providers, obtain authorization for any additional calls and costs first. The default `resume <id>` tries immediately, even before a reported reset. It stops on another refusal.
4. For a known future reset, `resume <id> --wait-seconds 600 --max-resumes 1` permits one foreground continuation within ten minutes. Supply both options. The allowed range is 1–86,400 seconds and 1–10 continuations. Each continuation can run multiple nodes and spend multiple calls, including ordinary retries. Use the original run's call limit to bound attempts.

The foreground command holds the workspace writer lock. It sleeps once per eligible pause until the latest reset. All resets must be known, in the future and strictly inside the window. An early wake, expired window, old checkpoint without telemetry or a different workflow status prevents automatic continuation. Ctrl+C during sleep leaves the wait intact. Closing the process ends permission. Another command requires fresh options.

The window includes sleep and active work. A monotonic deadline limits elapsed time even if the wall clock changes. The workflow's separate active-time meter excludes sleep. Dispatch checks run before reservation and again after saving it. Expiry during active recovery can leave an interrupted run with a consumed reservation. Admitted calls and local operations can finish after the deadline. The window cannot enforce a billing ceiling.

## What repeats and what stays saved

- The checkpoint retains the last complete step, manifest, approvals, planning and context versions, test evidence, pricing, elapsed time and attempt history. The runner checks the saved limits and workspace again. A changed snapshot blocks the next provider step. Preserve manual changes and inspect the differences before deciding whether to start a new run.
- QA and Review form one inspection. If either is refused, both repeat on resume, even when one already succeeded. Two new call slots are required. No partial test proposal is published. An approved source write remains in place and the later test batch still needs its own approval when review is enabled.
- Both workers finish recording admitted calls. A queued worker stops when a refusal has already been recorded. Cancellation, budget stops and other concurrent failures prevent automatic quota recovery. Inspect both traces. Unfinished approval decisions, rejection, completion and human review keep their existing behavior.
- The active notices are checked against the provider assignments and the affected calls starting at `quota_start`, a zero-based invocation index. Local validation cannot authenticate an edited checkpoint. A hard kill before the pause is saved can leave a running checkpoint. Use the [existing interruption rules](provider-telemetry.md#recovery-and-extension).
- [Benchmark trials](trials.md) stop and skip remaining rows. Their temporary workspaces cannot be resumed. A quota refusal alone is a provider failure in the report.

For the simulated clock and concurrent failures, run `uv run --extra qa pytest -v tests/integration/test_quota.py`. Follow [agent validation](../src/devsquad/agents/base.py), [reservations](../src/devsquad/budgets.py), [workflow recovery](../src/devsquad/orchestration/graph.py) and [time and checkpoint checks](../src/devsquad/orchestration/quota.py).
