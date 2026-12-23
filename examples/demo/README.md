# Disposable example

Copy this directory into a fresh scratch directory. From the DevSquad repository root, run the following PowerShell commands.

```powershell
$demo = Join-Path $env:TEMP ("devsquad-" + [guid]::NewGuid())
Copy-Item -Recurse examples/demo $demo
uv run devsquad run "Double an integer" --mock -w $demo
uv run devsquad status -w $demo
```

The fixed simulation adds `squad_demo.py` and `tests/test_squad_demo.py` and runs two standard-library tests. The mock provider needs no external CLI or credentials. To try the approval workflow, start with a new copy and add `--review-changes` to the run command. DevSquad pauses separately for source and test files.
