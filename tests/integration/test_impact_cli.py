import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import Settings
from devsquad.models.implementation import FileChange
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status
from devsquad.repository import analysis


def impact(root, *args, error=False):
    result = CliRunner().invoke(app, ["impact", *args, "-w", str(root), "--json"])
    assert result.exit_code == int(error), result.output
    return json.loads(result.output)


def contents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_read_only_cache_miss_stale_invalid_and_reuse(tmp_path, monkeypatch):
    (tmp_path / "lib.py").write_text("raise RuntimeError('never run')")
    before = contents(tmp_path)
    assert impact(tmp_path, "lib.py")["cache"] == "missing"
    assert contents(tmp_path) == before
    assert CliRunner().invoke(app, ["analyze", "-w", str(tmp_path)]).exit_code == 0
    with monkeypatch.context() as patch:
        patch.setattr(analysis, "parse", lambda *_: pytest.fail("unexpected parse"))
        assert impact(tmp_path, "lib.py")["cache"] == "current"
    (tmp_path / "test_api.py").write_text("import lib")
    for status in ("stale", "invalid"):
        if status == "invalid":
            (tmp_path / ".devsquad/project.json").write_text("invalid")
        before = contents(tmp_path)
        data = impact(tmp_path, "lib.py", "lib.py")
        assert data["cache"] == status and data["changes"] == {"lib.py": "specified"}
        assert data["interface_risks"] is data["proposed"] is None
        assert data["current"]["direct"] == [["lib.py", "test_api.py"]]
        assert contents(tmp_path) == before
    result = CliRunner().invoke(app, ["impact", "lib.py", "-w", str(tmp_path)])
    assert result.exit_code == 0 and "lib.py <- test_api.py" in result.output


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["../x.py"],
        ["/x.py"],
        ["missing.py"],
        ["README.md"],
        ["secret.py"],
        ["x.py", "hidden.py"],
        ["x.py", "--run-id", "0" * 32],
        ["--run-id", "../escape"],
    ],
)
def test_rejects_non_visible_inputs_without_disclosure(tmp_path, args):
    (tmp_path / "secret.py").write_text("sensitive")
    (tmp_path / "hidden.py").write_text("password='example'")
    (tmp_path / "x.py").write_text("pass")
    (tmp_path / "README.md").write_text("readme")
    data = impact(tmp_path, *args, error=True)
    assert (
        "error" in data and "secret.py" not in str(data) and "example" not in str(data)
    )
    assert not (tmp_path / ".devsquad").exists()


@pytest.mark.parametrize("existing", [True, False])
def test_proposal_uses_exact_manifest_and_keeps_approval_pending(tmp_path, existing):
    if existing:
        (tmp_path / "squad_demo.py").write_text(
            "def double(x, scale=12345): pass\ndef old(): pass"
        )
    (tmp_path / "client.py").write_text("from squad_demo import double")
    (tmp_path / "test_client.py").write_text("import client")
    workflow = WorkflowRunner(tmp_path)
    state = workflow.start("double", Settings(), allow_edits=True, review_changes=True)
    code, _ = workflow.diff(state.id)
    before = contents(tmp_path)
    data = impact(tmp_path, "--run-id", state.id)
    assert contents(tmp_path) == before
    assert data["proposal_id"] == code
    assert data["changes"] == {"squad_demo.py": "modified" if existing else "added"}
    assert bool(data["current"]["direct"]) == existing
    assert data["proposed"]["transitive"] == [
        ["squad_demo.py", "client.py", "test_client.py"]
    ]
    if existing:
        assert [r["reason"] for r in data["interface_risks"]] == [
            "parameters_changed",
            "removed",
        ]
        assert "12345" not in str(data["interface_risks"])
    assert workflow.store.load(state.id).status == Status.PENDING
    pending = workflow.decide(state.id, code, approve=True)
    assert pending.status == Status.PENDING
    tests = impact(tmp_path, "--run-id", state.id)
    assert tests["proposal_id"] != code
    assert tests["proposed"]["affected_tests"] == ["tests/test_squad_demo.py"]
    (tmp_path / "client.py").write_text("pass")
    assert (
        "Workspace changed"
        in impact(tmp_path, "--run-id", state.id, error=True)["error"]
    )
    assert not (tmp_path / "tests").exists()


def test_batch_omits_unchanged_files_and_retains_prior_edges_on_parse_failure(tmp_path):
    (tmp_path / "a.py").write_text("def f(): pass")
    (tmp_path / "b.py").write_text("import a")
    (tmp_path / "c.py").write_text("import squad_demo")
    workflow = WorkflowRunner(tmp_path)
    state = workflow.start("double", Settings(), allow_edits=True, review_changes=True)
    state.implementation.files.extend(
        [
            FileChange(path="a.py", content="def f(:"),
            FileChange(path="b.py", content="import a"),
        ]
    )
    workflow.store.save(state)
    before = contents(tmp_path)
    report = impact(tmp_path, "--run-id", state.id)
    assert report["changes"] == {"a.py": "modified", "squad_demo.py": "added"}
    assert report["current"]["direct"] == [["a.py", "b.py"]]
    assert report["proposed"]["direct"] == [["squad_demo.py", "c.py"]]
    assert report["proposed"]["warnings"] == [
        {"path": "a.py", "reason": "python_parse"}
    ]
    assert report["interface_risks"] == [
        {"path": "a.py", "symbol": None, "reason": "unavailable"}
    ]
    assert contents(tmp_path) == before


def test_preview_rechecks_saved_permissions_and_aggregate_limits(tmp_path):
    (tmp_path / "mine.py").write_text("pass")
    workflow = WorkflowRunner(tmp_path)
    state = workflow.start("double", Settings(), review_changes=True)
    state.implementation.files = [FileChange(path="mine.py", content="changed")]
    workflow.store.save(state)
    assert "protected" in impact(tmp_path, "--run-id", state.id, error=True)["error"]
    state.implementation.files = [
        FileChange(path=f"new{i}.py", content="x" * 50000) for i in range(4)
    ]
    workflow.store.save(state)
    assert "limit" in impact(tmp_path, "--run-id", state.id, error=True)["error"]
    assert (tmp_path / "mine.py").read_text() == "pass"
    assert not list(tmp_path.glob("new*.py"))
