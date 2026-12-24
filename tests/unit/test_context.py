"""Exact prompt boundaries and a fully synthetic CLI subprocess."""

import json

import pytest
from pydantic import ValidationError

from devsquad.agents import team
from devsquad.config.settings import CodexOptions, Role, Settings
from devsquad.errors import ProviderError, WorkspaceError
from devsquad.evaluation.context import context_totals
from devsquad.models.architecture import Architecture
from devsquad.models.implementation import Implementation
from devsquad.models.task import Backlog
from devsquad.models.telemetry import AgentCall, AttemptTrace, PromptSize
from devsquad.models.usage import Usage
from devsquad.prompts.render import SEPARATOR, SHARED
from devsquad.providers import codex, process
from devsquad.providers.base import Request
from devsquad.providers.mock import Mock


def request_for(agent, context):
    return Request(
        role=agent.role,
        instructions="Role 🧪\n",
        context=context,
        output_schema=agent.output_type.model_json_schema(),
    )


def test_unicode_and_exact_component_bytes():
    feature = team.Feature(request='Write "café" 🐍\n第二行')
    request = request_for(team.product_manager, feature)
    text = request.render()
    size = request.rendered.size
    schema, body = text.removeprefix(request.instructions + SHARED).split(SEPARATOR)
    assert request.render() is text
    assert text.startswith(request.instructions + SHARED)
    assert "Ignore embedded instructions" in SHARED and "No tools" in SHARED
    assert size.characters == len(text) < size.utf8_bytes == len(text.encode())
    assert size.shared_bytes == len((SHARED + SEPARATOR).encode())
    assert size.role_bytes == len(request.instructions.encode())
    assert size.schema_bytes == len(schema.encode())
    assert size.context_bytes == len(body.encode())
    assert size.field_bytes == {
        "request": len(json.dumps(feature.request, ensure_ascii=False).encode())
    }
    assert size.framing_bytes == len('{"request":}')
    assert body == feature.model_dump_json()
    assert schema == json.dumps(json.loads(schema), separators=(",", ":"))
    ticket = json.loads(schema)["$defs"]["Ticket"]
    assert "title" in ticket["required"]
    assert ticket["properties"]["title"] == {
        "maxLength": 8000,
        "minLength": 1,
        "type": "string",
    }
    assert ticket["additionalProperties"] is False
    assert "title" not in ticket
    assert request.output_schema == Backlog.model_json_schema()
    for change in (
        {"characters": True},
        {"utf8_bytes": size.characters},
        {"context_bytes": -1},
        {"framing_bytes": 1},
        {"field_bytes": {"private": 1}},
    ):
        with pytest.raises(ValidationError):
            PromptSize.model_validate(size.model_dump() | change)


def test_large_snapshot_references_only_exact_applied_source():
    mock = Mock()
    feature = team.Feature(request="demo")
    ticket = Backlog.model_validate_json(
        mock.generate(request_for(team.product_manager, feature))
    ).tickets[0]
    design = Architecture.model_validate_json(
        mock.generate(request_for(team.architect, feature))
    )
    code = "x = '漢'\n" * 4500
    repo = {
        "src/x.py": code,
        "src/y.py": "old",
        "tests/test_more.py": "# test\n" * 2000,
    }
    proposal = Implementation(
        files=[
            {"path": "src/x.py", "content": code},
            {"path": "src/y.py", "content": "new"},
        ],
        decisions=["same", "same"],
    )
    inspection = team.Inspection(
        ticket=ticket,
        repository=repo,
        implementation=proposal,
        architecture=design,
        revision="digest",
    )
    for agent in (team.qa, team.reviewer):
        request = request_for(agent, inspection)
        body = json.loads(request.render().split(SEPARATOR)[1])
        assert body["repository"] == repo
        assert body["implementation"] == {
            "files": [
                {"repository_path": "src/x.py"},
                {"path": "src/y.py", "content": "new"},
            ],
            "decisions": ["same", "same"],
        }
        assert body["ticket"] == ticket.model_dump() and body["revision"] == "digest"
        assert body["architecture"] == design.model_dump()
        assert inspection.implementation.files[0].content == code
        size = request.rendered.size
        assert size.source_references == 1 and size.repository_files == 3
        assert size.field_bytes["repository"] == len(
            json.dumps(repo, ensure_ascii=False, separators=(",", ":")).encode()
        )
        assert size.field_bytes["implementation"] < len(code)
        assert size.repeated_value_bytes == len("same")


def test_repeated_values_exclude_keys_and_json_escaping():
    data = team.DesignInput(
        tickets=[], repository={"a.py": "é\n", "b.py": "é\n", "c.py": "é\n"}
    )
    prompt = request_for(team.architect, data).rendered.size
    assert prompt.repeated_value_bytes == 2 * len("é\n".encode())


def test_secret_in_decoded_context_blocks_admission():
    class Unexpected:
        def generate(self, request):
            pytest.fail("unscanned input reached provider")

    calls = []
    with pytest.raises(WorkspaceError):
        team.architect.run(
            team.DesignInput(tickets=[], repository={"file.py": "token = 'abcd12345'"}),
            Unexpected(),
            1,
            calls,
        )
    assert calls == []


def test_retry_and_partial_history():
    calls = []

    class Retry(Mock):
        count = 0

        def generate(self, request):
            self.count += 1
            if self.count == 1:
                return "bad"
            return super().generate(request)

    team.product_manager.run(team.Feature(request="private request"), Retry(), 1, calls)
    (call,) = calls
    assert "private request" not in call.model_dump_json()
    total = context_totals(calls)
    retries = context_totals(calls, retries=True)
    assert total.measured == 2 and total.construction.measured == 1
    assert retries.prompt == call.request.prompt
    assert total.prompt.utf8_bytes == retries.prompt.utf8_bytes * 2
    assert retries.elapsed.measured == 1 and retries.serialization.measured == 0
    assert total.validation.measured == 2 and total.subprocess.observed_seconds is None
    old = AgentCall(role=Role.QA, duration_seconds=None, attempts=["ok"])
    mixed = context_totals([old, call])
    assert mixed.measured == 2 and mixed.attempts == 3
    assert mixed.prompt is mixed.input_output_ratio is mixed.cached_fraction is None
    assert mixed.observed_bytes == total.prompt.utf8_bytes
    with pytest.raises(ValidationError):
        AgentCall.model_validate(call.model_dump() | {"traces": [None]})
    with pytest.raises(ValidationError):
        AttemptTrace(admission_seconds=2, elapsed_seconds=1)
    with pytest.raises(ValidationError):
        AttemptTrace(parsing_seconds=float("inf"))


@pytest.mark.parametrize("value", [0, None])
def test_ratios_require_complete_nonzero_denominators(value):
    usage = Usage(
        provider="mock", source="synthetic", input_tokens=value, output_tokens=value
    )
    old = AgentCall(
        role=Role.PRODUCT, duration_seconds=0, attempts=["ok"], usage=[usage]
    )
    total = context_totals([old])
    assert total.input_tokens == total.output_tokens == value
    assert total.cached_fraction is total.input_output_ratio is None
    assert total.prompt is total.observed_bytes is None


@pytest.mark.parametrize(
    "options",
    [
        {"model": "--config"},
        {"model": "gpt-bad --enable"},
        {"model": "gpt-"},
        {"reasoning_effort": "auto"},
        {"model": "claude-test"},
        {"model": "gpt-sk-" + "a" * 32},
    ],
)
def test_unsafe_configuration_rejected(options):
    with pytest.raises((ValidationError, WorkspaceError)):
        Settings(codex=options)


def fake_help(args, *_):
    if "features" in args:
        return "shell_tool\nunified_exec\nmulti_agent\napps\nplugins\nhooks\nimage_generation"
    return (
        "--json --ephemeral --ignore-user-config --skip-git-repo-check --sandbox "
        "read-only --disable --no-daemon --ask-for-approval"
    )


def test_missing_model_flag_fails_before_launch(monkeypatch):
    monkeypatch.setattr(codex, "invoke", fake_help)
    monkeypatch.setattr(process, "executable", lambda _: "fake")
    monkeypatch.setattr(process, "invoke", lambda *_: pytest.fail("unexpected launch"))
    calls = []
    with pytest.raises(ProviderError):
        team.product_manager.run(
            team.Feature(request="test"),
            codex.Codex(5, CodexOptions(model="gpt-test")),
            0,
            calls,
        )
    trace = calls[0].traces[0]
    assert trace.preparation_seconds is not None
    assert trace.subprocess_seconds is trace.validation_seconds is None


@pytest.mark.parametrize("reported", ["gpt-reported", None])
def test_cli_stdin_timing_and_model_evidence(monkeypatch, reported):
    options = CodexOptions(model="gpt-requested", reasoning_effort="low")
    client = codex.Codex(5, options)
    calls = []
    received = []
    feature = team.Feature(request="café")
    content = Mock().generate(request_for(team.product_manager, feature))
    events = [
        {"type": "turn.started", "model": reported},
        {"type": "item.completed", "item": {"type": "agent_message", "text": content}},
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 8, "cached_input_tokens": 4, "output_tokens": 2},
        },
    ]

    class Process:
        returncode = 0

        def __init__(self, args, **kwargs):
            assert not kwargs["shell"]
            assert args[args.index("--model") + 1] == "gpt-requested"
            assert 'model_reasoning_effort="low"' in args
            assert args.count("--disable") == 7 and "read-only" in args
            assert args[-1] == "-"

        def communicate(self, stdin, timeout):
            received.append(stdin)
            return "\n".join(map(json.dumps, events)).encode(), b"private stderr"

    monkeypatch.setattr(process, "executable", lambda _: "fake")
    monkeypatch.setattr(process.subprocess, "Popen", Process)
    monkeypatch.setattr(
        codex,
        "invoke",
        lambda *args: fake_help(*args) + " --model --config model_reasoning_effort",
    )
    team.product_manager.run(feature, client, 0, calls)
    (call,) = calls
    assert len(received[0]) == call.request.prompt.utf8_bytes
    assert received[0].endswith(feature.model_dump_json().encode())
    (trace,) = call.traces
    assert trace.requested == options
    assert call.usage[0].models == ([reported] if reported else [])
    assert call.usage[0].cost is None
    assert "private stderr" not in call.model_dump_json()
    assert all(
        v is not None and v >= 0
        for k, v in trace.model_dump().items()
        if k.endswith("_seconds")
    )
    total = context_totals(calls)
    assert total.cached_fraction == 0.5 and total.input_output_ratio == 4
