# Development guide

Use Python 3.12 or later and uv. All commands below run from the project root in PowerShell.

```powershell
uv sync
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv build --wheel
```

The default suite uses deterministic mock providers. It exercises subprocess handling with local Python programs. It does not need authenticated AI tools. The optional sandbox integration checks verify a mixed suite with one pass, one failure, one error and one skip. They also run an intentionally broken implementation, deliver its failures to a scripted developer, then verify the correction against the same tests.

```powershell
uv run --extra qa pytest -v tests/sandbox_check.py
uv run --extra qa pytest -q tests/unit tests/integration tests/sandbox_check.py
```

The first WASI invocation can take over a minute while Wasmtime compiles the guest runtime. The optional dependency downloads about 123 MB alongside Wasmtime and needs additional cache space. The host can run Python 3.12 while the guest runs its packaged Python version. Check compatibility before relying on its results for your own project.

## Trace the demo

```powershell
$demo = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
uv run devsquad init -w $demo
uv run devsquad run "Double an integer" --mock -w $demo
uv run devsquad history -w $demo
Get-Content "$demo\.devsquad\runs\*\execution.log"
Get-Content "$demo\.devsquad\runs\*\test_report.json"
```

Start with `tests/integration/test_workflow.py`. The scripted provider changes just one mock response so you can see exactly which event causes a revision. Follow the ticket from `models/task.py` to `agents/team.py`, then through `orchestration/state.py`, `routing.py` and `graph.py`. Read the provider code last.

## Check provider selection and approvals

Run `uv run devsquad doctor --provider mock --json` for a deterministic check that needs no external provider. To check a live configuration without sending prompts, use `uv run --extra qa devsquad doctor --config examples/providers.toml --json`. The latter requires both provider CLIs and WASI to exit successfully. In PowerShell, check `$LASTEXITCODE` immediately after either command.

Follow the [approval walkthrough](../README.md#review-file-changes-before-writing) in a fresh directory. Reusing the completed demo produces identical files and skips approval. Inspect `tests/integration/test_approval.py` for interrupted writes and stale decisions, and `tests/integration/test_diagnostics.py` for offline checks and missing tools.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Missing CLI or unsupported flags | Run `uv run devsquad doctor`. Install a current native executable on PATH. Windows shell wrappers are excluded. |
| Authentication failed | Sign in with the vendor CLI outside DevSquad. Doctor checks capabilities only. |
| Invalid structured output | Inspect the role prompt and Pydantic schema. The program discards raw provider output to avoid retaining sensitive details. |
| Workspace changed | Compare the files with the saved manifest and backups. Preserve manual changes. Start a new run if the original snapshot cannot be restored safely. |
| QA unavailable | Set `$run` and `$project` to the trusted run ID and workspace path. Run `uv run --extra qa devsquad resume $run -w $project`. |
| Awaiting approval | Use `diff` to get the current proposal ID. Each changed batch has its own ID. Resuming leaves the decision pending. |
| Human review required | The revision budget is exhausted. Inspect the attempts in `state.json` before starting a new run. |
| Test import errors | Use standard-library unittest tests named `tests/test_*.py`. The sandbox sees project root and src, with no host virtual environment. |

## Contributing

Create a branch, include focused regression tests, run the checks above and explain any changes to the permission boundary or saved state. Keep generated run data out of commits. Never put real credentials in fixtures. For API behavior, consult the [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api), [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/), [Typer commands](https://typer.tiangolo.com/tutorial/commands/), [Rich console](https://rich.readthedocs.io/en/stable/console.html), [Codex configuration](https://developers.openai.com/codex/config-reference/), [Claude Code CLI](https://code.claude.com/docs/en/cli-reference) and [wasi-python](https://pypi.org/project/wasi-python/).
