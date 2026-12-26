"""Selection changes agent visibility only. The workflow retains every eligible file."""

import json

import pytest
from typer.testing import CliRunner

from devsquad.cli import app
from devsquad.config.settings import ContextPolicy, Role, Settings
from devsquad.errors import ProviderError, WorkspaceError
from devsquad.evaluation.metrics import measure
from devsquad.orchestration import graph
from devsquad.orchestration.graph import WorkflowRunner
from devsquad.orchestration.state import Status, Step
from devsquad.prompts.render import SEPARATOR
from devsquad.providers.mock import SOURCE, TEST, Mock
from devsquad.tools.workspace import digest


class Capture(Mock):
    def __init__(self):
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return super().generate(request)

    def inputs(self, role):
        return [r.context for r in self.requests if r.role == role]


def run_with(root, client):
    return WorkflowRunner(root, {r: client for r in Role})


def limited(cap=2400):
    return Settings(context_policy=ContextPolicy(max_bytes=cap))


def test_full_authority_partial_views_and_stale_cache(tmp_path, monkeypatch):
    (tmp_path / "archive.py").write_text("# never disclose me\n" + "#" * 5000)
    (tmp_path / "credentials.py").write_text("import squad_demo")
    (tmp_path / "exclude.py").write_text("password='example'")
    (tmp_path / "dashboard.py").write_text("import unrelated")
    cli = CliRunner()
    assert cli.invoke(app, ["analyze", "-w", str(tmp_path)]).exit_code == 0
    (tmp_path / "dashboard.py").write_text("import squad_demo")
    seen = []
    original = graph.execute

    def execute(files, *args):
        seen.append(files)
        return original(files, *args)

    monkeypatch.setattr(graph, "execute", execute)
    client = Capture()
    runner = run_with(tmp_path, client)
    before = runner.workspace.snapshot()
    state = runner.start("demo", limited(), allow_edits=True)
    assert state.status == Status.COMPLETED
    assert state.manifest.keys() == seen[0].keys() == {*before, SOURCE.path, TEST.path}
    assert seen[0]["archive.py"] == before["archive.py"]
    assert state.attempts[0].revision == digest(before | {SOURCE.path: SOURCE.content})
    assert client.inputs(Role.PRODUCT)[0].model_dump() == {"request": "demo"}
    assert client.inputs(Role.DEVELOPER)[0].editable == ["dashboard.py"]
    assert client.inputs(Role.REVIEW)[0].internal_imports == {
        "dashboard": ["squad_demo"]
    }
    for request in client.requests:
        text = request.render()
        for private in (
            "archive.py",
            "never disclose",
            "credentials",
            "exclude.py",
            "password",
        ):
            assert private not in text
        if request.role == Role.PRODUCT:
            continue
        data = json.loads(text.split(SEPARATOR)[1])
        assert data["snapshot_notice"]["omitted_files"] == 1
        assert request.rendered.size.context_bytes <= 2400
        if request.role in (Role.QA, Role.REVIEW):
            assert data["implementation"]["files"] == [{"repository_path": SOURCE.path}]
            assert data["repository"][SOURCE.path] == SOURCE.content
            assert data["revision"] == state.attempts[0].revision
    metrics = measure(runner.store.load(state.id))
    assert metrics.context_policy == limited().context_policy
    assert all(p not in metrics.model_dump_json() for p in state.manifest)
    assert metrics.agent_calls[0].request.selection is None
    review = next(c for c in metrics.agent_calls if c.role == Role.REVIEW)
    assert review.request.selection.included == {"caller": 1, "implementation": 1}
    assert review.request.selection.omitted == {"fallback": 1}


@pytest.mark.parametrize(
    "role,path", [(Role.DEVELOPER, SOURCE.path), (Role.QA, TEST.path)]
)
def test_omitted_file_cannot_be_replaced_even_with_edits(tmp_path, role, path):
    target = tmp_path / path
    target.parent.mkdir(exist_ok=True)
    target.write_text("#" * 5000)
    client = Capture()
    state = run_with(tmp_path, client).start("demo", limited(), allow_edits=True)
    assert state.step == Step.ARCHITECT and state.failure == "provider_failure"
    assert "omitted" in state.error and not client.inputs(role)
    assert target.read_text() == "#" * 5000

    # A provider can deviate from a valid plan. Exercise the later write guards too.
    class Deviate(Capture):
        def generate(self, request):
            answer = super().generate(request)
            if request.role == Role.ARCHITECT:
                data = json.loads(answer)
                plan = data["plans"][0]
                if role == Role.DEVELOPER:
                    plan["create"] = ["other.py"]
                else:
                    plan["tests"] = ["tests/test_other.py"]
                return json.dumps(data)
            return answer

    client = Deviate()
    state = run_with(tmp_path, client).start("demo", limited(), allow_edits=True)
    assert state.status == Status.FAILED
    assert path not in client.inputs(role)[0].repository
    assert (
        "omitted" in state.error
        if role == Role.DEVELOPER
        else "existing test" in state.error
    )
    assert target.read_text() == "#" * 5000


def test_included_files_still_need_edit_permission(tmp_path):
    target = tmp_path / SOURCE.path
    target.write_text("# mine")
    state = WorkflowRunner(tmp_path).start("demo", limited(), review_changes=True)
    assert state.status == Status.FAILED and "--allow-edits" in state.error
    assert target.read_text() == "# mine"


def test_omitted_drift_blocks_approval_and_policy_survives_restart(
    tmp_path, monkeypatch
):
    archive = tmp_path / "archive.py"
    archive.write_text("#" * 5000)
    runner = WorkflowRunner(tmp_path)
    pending = runner.start("demo", limited(), review_changes=True)
    code, _ = runner.diff(pending.id)
    archive.write_text("#" * 5001)
    with pytest.raises(WorkspaceError, match="changed"):
        runner.decide(pending.id, code, approve=True)
    assert not (tmp_path / SOURCE.path).exists()
    archive.write_text("#" * 5000)
    monkeypatch.setenv("DEVSQUAD_CONTEXT_POLICY__MAX_BYTES", "1")
    second = WorkflowRunner(tmp_path).decide(pending.id, code, approve=True)
    assert second.status == Status.PENDING and second.step == Step.EVALUATE
    assert all(
        c.request.selection.policy.max_bytes == 2400 for c in second.telemetry.calls[1:]
    )
    code, _ = runner.diff(second.id)
    assert runner.decide(second.id, code, approve=True).status == Status.COMPLETED


@pytest.mark.parametrize(
    "cap,step,reserved",
    [
        (100, Step.ARCHITECT, 1),
        (600, Step.BUILD, 2),
        (900, Step.BUILD, 2),
        (1000, Step.INSPECT, 3),
    ],
)
def test_pre_dispatch_failure_never_charges_blocked_role_or_peer(
    tmp_path, cap, step, reserved
):
    (tmp_path / "extra.py").write_text("#" * 5000)
    runner = WorkflowRunner(tmp_path)
    first = runner.start("double", limited(cap))
    for state in (first, runner.resume(first.id)):
        assert state.status == Status.FAILED and state.step == step
        assert state.failure == "context_limit" and "--max-context-bytes" in state.error
        assert measure(state).usage.total.calls == reserved
        assert state.context_policy.max_bytes == cap


def test_resume_identical_input_and_legacy_absence(tmp_path, monkeypatch):
    class Broken(Capture):
        def generate(self, request):
            result = super().generate(request)
            if request.role == Role.DEVELOPER:
                raise ProviderError("failed")
            return result

    (tmp_path / "archive.py").write_text("#" * 5000)
    for policy in (limited(), Settings()):
        broken = Broken()
        state = run_with(tmp_path, broken).start("demo", policy)
        assert state.status == Status.FAILED and state.step == Step.BUILD
        if not policy.context_policy:
            assert "context_policy" not in state.model_dump()
        client = Capture()
        monkeypatch.setenv("DEVSQUAD_CONTEXT_POLICY__MAX_BYTES", "1")
        resumed = run_with(tmp_path, client).resume(state.id)
        assert resumed.status == Status.COMPLETED
        assert state.context_policy == resumed.context_policy
        assert broken.requests[-1].render() == client.requests[0].render()
        assert ("archive.py" in client.requests[0].context.repository) == (
            policy.context_policy is None
        )


@pytest.mark.parametrize("cap,complete", [(3200, True), (1200, False)])
def test_revision_retains_feedback_editable_source_and_tests(tmp_path, cap, complete):
    class Revise(Capture):
        def generate(self, request):
            result = super().generate(request)
            if request.role == Role.REVIEW and len(self.inputs(Role.REVIEW)) == 1:
                return json.dumps(
                    {
                        "verdict": "CHANGES_REQUESTED",
                        "findings": [
                            {
                                "file": "adapter.py",
                                "severity": "high",
                                "explanation": "Check boundary",
                                "suggestion": "Check the caller",
                            }
                        ],
                    }
                )
            return result

    (tmp_path / "archive.py").write_text("#" * 5000)
    (tmp_path / "adapter.py").write_text("import squad_demo")
    client = Revise()
    state = run_with(tmp_path, client).start("demo", limited(cap))
    builds = client.inputs(Role.DEVELOPER)
    if not complete:
        assert len(builds) == 1 and state.step == Step.BUILD
        assert state.failure == "context_limit" and len(state.telemetry.calls) == 5
        return
    assert state.status == Status.COMPLETED
    second = builds[1]
    assert second.editable == [SOURCE.path]
    assert second.repository == {
        "adapter.py": "import squad_demo",
        SOURCE.path: SOURCE.content,
        TEST.path: TEST.content,
    }
    assert second.feedback[0].review == state.attempts[0].review
    assert second.feedback[0].report == state.attempts[0].report
    call = next(
        c for c in state.telemetry.calls if c.role == Role.DEVELOPER and c.cycle == 1
    )
    assert call.request.selection.included == {"revision": 2, "feedback": 1}
    assert call.request.selection.required_files == 3


def test_cli_policy_precedence_metrics_and_actionable_stop(tmp_path, monkeypatch):
    cli = CliRunner()
    (tmp_path / "extra.py").write_text("#" * 5000)
    config = tmp_path / "policy.toml"
    config.write_text("[context_policy]\nmax_bytes=100\n")
    monkeypatch.setenv("DEVSQUAD_CONTEXT_POLICY__MAX_BYTES", "5")
    args = [
        "run",
        "demo",
        "--mock",
        "--json",
        "-w",
        str(tmp_path),
        "--config",
        str(config),
    ]
    failed = cli.invoke(app, args)
    data = json.loads(failed.output)
    assert failed.exit_code == 1 and data["failure"] == "context_limit"
    assert "architect" in data["context_error"] and "limit 100" in data["context_error"]
    assert data["usage"]["total"]["calls"] == 1
    assert cli.invoke(app, [*args, "--max-context-bytes", "0"]).exit_code == 1
    ok = cli.invoke(app, [*args, "--max-context-bytes", "2048"])
    assert ok.exit_code == 0, ok.output
    report = json.loads(ok.output)
    assert report["context_policy"] == {"version": 2, "max_bytes": 2048}
    assert report["agent_calls"][1]["request"]["selection"]["omitted"] == {
        "fallback": 1
    }
    text = cli.invoke(app, ["metrics", report["run_id"], "-w", str(tmp_path)])
    assert (
        text.exit_code == 0 and "Omitted 1" in text.output and "fallback" in text.output
    )
    assert "extra.py" not in text.output
