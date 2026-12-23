import pytest

from devsquad.errors import WorkspaceError
from devsquad.models.implementation import FileChange
from devsquad.orchestration.storage import Store
from devsquad.tools.workspace import Workspace


@pytest.mark.parametrize(
    "name",
    [
        "../other.py",
        "C:/other.py",
        "/tmp/x.py",
        r"..\x.py",
        "key:evil.py",
        "NUL.py",
        "secrets.py",
        ".git/hooks/a.py",
        "x.txt",
        "test_app.py",
        "tests/x.py",
        ".venv/v.py",
    ],
)
def test_paths(tmp_path, name):
    with pytest.raises(WorkspaceError):
        Workspace(tmp_path).validate([FileChange(path=name, content="x")], False)


def test_workspace_filter_and_nested_repo(tmp_path):
    (tmp_path / "normal.py").write_text("v=42")
    (tmp_path / ".env").write_text("example")
    (tmp_path / "a.py").write_text("password='example'")
    (tmp_path / "other" / ".git").mkdir(parents=True)
    (tmp_path / "other" / "a.py").write_text("x")
    ws = Workspace(tmp_path)
    assert ws.snapshot() == {"normal.py": "v=42"}
    with pytest.raises(WorkspaceError):
        ws.validate([FileChange(path="other/foo.py", content="v=1")], False)
    with pytest.raises(WorkspaceError):
        ws.validate([FileChange(path="normal.py", content="v=1")], True)


def test_hardlink_and_lock(tmp_path):
    original = tmp_path / "source.py"
    original.write_text("user")
    (tmp_path / "other.py").hardlink_to(original)
    ws = Workspace(tmp_path)
    with pytest.raises(WorkspaceError):
        ws.validate([FileChange(path="other.py", content="v=1")], False)
    with Store(ws).lock(), pytest.raises(WorkspaceError), Store(ws).lock():
        pytest.fail("Second run acquired lock")


def test_all_edits_checked_before_writes(tmp_path):
    ws = Workspace(tmp_path)
    (tmp_path / "main.py").write_text("old")
    edits = [FileChange(path=name, content="new") for name in ("new.py", "main.py")]
    with pytest.raises(WorkspaceError):
        ws.apply(edits, ws.snapshot(), set(), False, tmp_path / "backup", False)
    assert not (tmp_path / "new.py").exists()
    assert (tmp_path / "main.py").read_text() == "old"
    ws.apply(edits, ws.snapshot(), set(), True, tmp_path / "backup", False)
    assert (tmp_path / "backup" / "main.py.bak").read_text() == "old"


def test_qa_can_replay_but_cannot_replace_its_own_tests(tmp_path):
    ws = Workspace(tmp_path)
    path = "tests/test_demo_1_boundary.py"
    original = FileChange(path=path, content="assert 1 + 1 == 2\n")
    ws.apply([original], {}, set(), False, tmp_path / "backup", True)
    ws.apply([original], ws.snapshot(), {path}, True, tmp_path / "backup", True)
    with pytest.raises(WorkspaceError, match="QA cannot replace"):
        ws.apply(
            [FileChange(path=path, content="pass")],
            ws.snapshot(),
            {path},
            True,
            tmp_path / "backup",
            True,
        )
    assert (tmp_path / path).read_text() == original.content
