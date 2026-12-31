"""Run explicitly with Python and a trusted, freshly built wheel. Requires cached uv packages."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def install(wheel: Path, env: Path, qa: bool) -> Path:
    # Resolve exact artifacts from the lock without installing the checkout.
    subprocess.run(
        [
            "uv",
            "sync",
            "--quiet",
            "--offline",
            "--locked",
            "--no-dev",
            "--no-install-project",
            "--python",
            sys.executable,
            *(["--extra", "qa"] if qa else []),
        ],
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)},
        cwd=ROOT,
        check=True,
    )
    scripts = env / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--python",
            python,
            str(wheel) + ("[qa]" if qa else ""),
        ],
        cwd=env,
        check=True,
    )
    subprocess.run(
        ["uv", "pip", "check", "--offline", "--python", python], cwd=env, check=True
    )
    subprocess.run(
        [
            python,
            "-I",
            "-c",
            """
from importlib.util import find_spec
from pathlib import Path
import devsquad, sys

package = Path(devsquad.__file__).resolve().parent
print(package, flush=True)
assert package.is_relative_to(Path(sys.prefix).resolve())
assert (find_spec("wasi_python") is not None) == (sys.argv[1] == "qa")
for role in ("product_manager", "architect", "backend_developer", "qa_engineer", "code_reviewer"):
    assert (package / "prompts" / f"{role}.md").read_text(encoding="utf-8").strip()
""",
            "qa" if qa else "base",
        ],
        cwd=env,
        check=True,
    )
    return scripts / ("devsquad.exe" if os.name == "nt" else "devsquad")


def exercise(cli: Path, project: Path, qa: bool) -> None:
    project.mkdir()

    def run(*args: str, expected: int = 0) -> str:
        result = subprocess.run(
            [cli, *args],
            cwd=project,
            capture_output=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
        assert result.returncode == expected, (
            args,
            result.returncode,
            result.stdout,
            result.stderr,
        )
        return result.stdout

    assert "doctor" in run("--help")
    (project / "demo.toml").write_text("[budget]\nmax_calls = 5\n", encoding="utf-8")
    doctor = json.loads(
        run("doctor", "--provider", "mock", "--config", "demo.toml", "--json")
    )
    assert [c["name"] for c in doctor["checks"] if c["available"]] == ["mock"]
    run("init")
    pending = json.loads(
        run(
            "run",
            "Double an integer",
            "--mock",
            "--config",
            "demo.toml",
            "--review-changes",
            "--json",
            expected=3,
        )
    )
    run_id = pending["run_id"]
    assert pending["budget"]["limits"]["max_calls"] == 5
    source = project / "squad_demo.py"
    tests = project / "tests/test_squad_demo.py"
    assert not source.exists() and not tests.exists()
    first = run("diff", run_id).split()[-1]
    run("approve", run_id, first, expected=3)
    assert source.is_file() and not tests.exists()
    second = run("diff", run_id).split()[-1]
    assert first != second
    run("approve", run_id, second)
    metrics = json.loads(run("metrics", run_id, "--json"))
    assert tests.is_file() and metrics["status"] == "COMPLETED"
    assert metrics["human_decisions"] == 2 and metrics["usage"]["total"]["calls"] == 5

    assert run_id in run("history")
    assert "COMPLETED" in run("status", "--run-id", run_id)
    assert json.loads(run("plan", run_id, "--json"))
    assert "calculator" in run("benchmark", "list")

    benchmark = ("benchmark", "run", "calculator", "--mock", "--json")
    if not qa:
        report = json.loads(run(*benchmark, expected=1))
        row = report["results"][0]
        assert row["outcome"] == "infrastructure_failure" and "WASI" in row["reason"]
        assert row["metrics"] is None and not row["checks"]
        return

    ids = []
    for scenario, code, outcome in [
        ("standard", 0, "success"),
        ("incorrect", 1, "incorrect"),
    ]:
        report = json.loads(run(*benchmark, "--scenario", scenario, expected=code))
        ids.append(report["id"])
        row = report["results"][0]
        assert row["metrics"]["inspections"][-1]["qa"] == "PASSED"
        assert row["outcome"] == outcome and len(row["checks"]) == 6
        assert sum(c["outcome"] == "mismatch" for c in row["checks"]) == code
    assert json.loads(run("benchmark", "report", ids[0], "--json"))["id"] == ids[0]
    comparison = json.loads(run("benchmark", "compare", *ids, "--json"))
    assert comparison["benchmarks"][0]["same_definition"]


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        sys.exit("Run python tests/check_install.py <wheel> with assertions enabled")
    wheel = Path(sys.argv[1]).resolve(strict=True)
    if not wheel.is_file() or wheel.suffix != ".whl":
        sys.exit("Expected a local wheel file")
    for key in ("VIRTUAL_ENV", "UV_TARGET", "UV_PREFIX", "UV_PROJECT_ENVIRONMENT"):
        os.environ.pop(key, None)
    for key in list(os.environ):
        if key.upper().startswith(("DEVSQUAD_", "PYTHON", "LANGCHAIN_", "LANGSMITH_")):
            del os.environ[key]
    os.environ.update(UV_OFFLINE="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    with TemporaryDirectory(prefix="devsquad install ") as directory:
        root = Path(directory)
        for variant in ("base", "qa"):
            qa = variant == "qa"
            cli = install(wheel, root / variant, qa)
            exercise(cli, root / f"{variant} project", qa)
            print(f"{variant} installation passed", flush=True)
