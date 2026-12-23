"""Synthetic CLI output only. No provider subprocesses or accounts."""

import json
import sys
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from devsquad.accounting import estimate, totals
from devsquad.config.settings import Budget, Price
from devsquad.errors import ProviderError
from devsquad.models.telemetry import AgentCall
from devsquad.models.usage import Usage
from devsquad.providers import claude_code, codex
from devsquad.providers.process import invoke

START = {"type": "turn.started", "model": "gpt-test"}
MESSAGE = {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}
DONE = {
    "type": "turn.completed",
    "usage": {
        "input_tokens": 100,
        "cached_input_tokens": 40,
        "cache_write_input_tokens": 10,
        "output_tokens": 30,
        "reasoning_output_tokens": 18,
    },
}
CLAUDE = {
    "type": "result",
    "subtype": "success",
    "result": "{}",
    "is_error": False,
    "model": "claude-test",
    "usage": {
        "input_tokens": 4,
        "cache_read_input_tokens": 8,
        "cache_creation_input_tokens": 10,
        "output_tokens": 6,
    },
    "total_cost_usd": 0.000123,
}


def stream(*events):
    return "\n".join(json.dumps(e) for e in events)


def test_codex_two_complete_turns_and_final_message():
    client = codex.Codex(10)
    client.version = "1.2.3"
    raw = stream(
        {"type": "thread.started"},
        START,
        MESSAGE,
        DONE,
        START,
        {"type": "item.completed", "item": {"type": "reasoning", "text": "private"}},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "earlier"},
        },
        MESSAGE,
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": "commentary", "text": "private"},
        },
        DONE,
    )
    response = client.parse(raw)
    assert response.status == "completed" and response.content == "{}"
    usage = response.usage
    assert usage.tokens == 260 and usage.cached_input_tokens == 80
    assert usage.reasoning_tokens == 36 and usage.cache_creation_tokens == 20
    assert usage.cli_version == "1.2.3" and usage.models == ["gpt-test"]
    assert usage.cost is None and "private" not in response.model_dump_json()


@pytest.mark.parametrize(
    "raw",
    [
        "bad",
        "null",
        stream(START, MESSAGE),
        stream(START, DONE),
        stream(START, MESSAGE, DONE, DONE),
        stream(START, MESSAGE, DONE, START),
        stream(START, MESSAGE, DONE) + "\n{",
        stream(START, MESSAGE, {"type": "turn.failed"}),
        stream(START, MESSAGE, {"type": "turn.interrupted"}),
        stream(START, {"type": "error", "message": "private"}),
        '{"type":"turn.started","type":"turn.completed"}',
    ],
)
def test_codex_fails_closed(raw):
    response = codex.Codex(1).parse(raw)
    assert response.status != "completed" and not response.content
    assert "private" not in response.model_dump_json()


def test_codex_missing_or_partial_counters():
    other = {
        "type": "turn.completed",
        "usage": {"input_tokens": False, "output_tokens": 0},
    }
    response = codex.Codex(1).parse(stream(START, MESSAGE, DONE, START, MESSAGE, other))
    assert response.status == "completed"
    assert response.usage.tokens is None and response.usage.output_tokens == 30
    assert response.usage.cached_input_tokens is None


def test_claude_cache_semantics_and_decimal_cost():
    client = claude_code.ClaudeCode(10)
    response = client.parse(json.dumps(CLAUDE))
    usage = response.usage
    assert response.content == "{}" and response.status == "completed"
    assert usage.input_tokens == 22 and usage.tokens == 28
    assert usage.reported_cost_usd == Decimal("0.000123")
    assert usage.models == ["claude-test"]
    missing = client.parse(
        json.dumps(
            CLAUDE
            | {"usage": {"input_tokens": 4, "output_tokens": 5}, "total_cost_usd": -1}
        )
    )
    assert missing.usage.tokens is missing.usage.cost is None


@pytest.mark.parametrize("failed", [True, False])
def test_claude_model_totals_override_turn_data_even_on_error(failed):
    row = {
        "inputTokens": 2,
        "outputTokens": 3,
        "cacheReadInputTokens": 5,
        "cacheCreationInputTokens": 1,
    }
    data = CLAUDE | {
        "is_error": failed,
        "result": "private" if failed else "{}",
        "modelUsage": {"claude-one": row, "claude-two": row},
    }
    response = claude_code.ClaudeCode(10).parse(json.dumps(data))
    assert response.usage.tokens == 22
    assert response.usage.models == ["claude-one", "claude-two"]
    assert response.usage.cost == Decimal("0.000123")
    assert (response.status == "failed") == failed
    assert "private" not in response.model_dump_json()


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        CLAUDE | {"result": None},
        CLAUDE | {"is_error": 0},
        CLAUDE | {"subtype": "error_during_execution", "total_cost_usd": 0},
    ],
)
def test_bad_claude_envelope(data):
    response = claude_code.ClaudeCode(10).parse(json.dumps(data))
    assert response.status != "completed" and not response.content
    if isinstance(data, dict) and data.get("subtype") == "error_during_execution":
        assert response.usage.cost is None


def test_capability_detection_preserves_restrictions(tmp_path, monkeypatch):
    def help_text(args, *_):
        if "features" in args:
            return "shell_tool\nunified_exec\nmulti_agent\napps\nplugins\nhooks\nimage_generation"
        return "--json --ephemeral --ignore-user-config --skip-git-repo-check --sandbox read-only --disable --no-daemon --ask-for-approval"

    monkeypatch.setattr(codex, "invoke", help_text)
    args = codex.Codex(10).command("codex", tmp_path)
    assert args[-2:] == ["--json", "-"] and args.count("--disable") == 7
    flags = "--restricted --strict-mcp-config --no-session-persistence --disable-slash-commands --tools --disallowedTools --permission-mode --output-format text"
    monkeypatch.setattr(claude_code, "invoke", lambda *_: flags + " --json-schema")
    client = claude_code.ClaudeCode(10)
    assert client.command("claude", tmp_path)[-1] == "text"
    monkeypatch.setattr(claude_code, "invoke", lambda *_: flags + ", json, stream-json")
    args = client.command("claude", tmp_path)
    assert args[-1] == "json" and "dontAsk" in args and "mcp__*" in args


def test_versioned_flat_rates_exact_match_and_expiry():
    usage = codex.Codex(10).parse(stream(START, MESSAGE, DONE)).usage
    card = Price(
        provider="codex",
        model="gpt-test",
        version=1,
        source="https://example.org/synthetic",
        effective=date(2000, 1, 1),
        expires=date(2100, 1, 1),
        input="1.25",
        cached="0.125",
        creation="2.5",
        output="4",
    )
    priced = estimate(usage, [card])
    assert priced.calculated_cost_usd == Decimal("0.0002125")
    assert priced.price == card and priced.reported_cost_usd is None
    assert estimate(usage, []).cost is None
    assert estimate(usage, [card, card]).cost is None
    for changes in (
        {"model": "unknown"},
        {"expires": date(2001, 1, 1)},
        {"provider": "claude_code"},
    ):
        assert estimate(usage, [card.model_copy(update=changes)]).cost is None
    usage.cached_input_tokens = None
    assert estimate(usage, [card]).cost is None


@pytest.mark.parametrize(
    "changes",
    [
        {"input_tokens": True},
        {"output_tokens": -1},
        {"input_tokens": "2"},
        {"reported_cost_usd": "NaN"},
        {"reported_cost_usd": "-0.1"},
        {"reasoning_tokens": 2, "output_tokens": 1},
        {"cached_input_tokens": 3, "input_tokens": 1},
    ],
)
def test_numeric_validation(changes):
    with pytest.raises(ValidationError):
        Usage(provider="mock", source="synthetic", **changes)
    with pytest.raises(ValidationError):
        Budget(max_seconds=float("inf"))


def test_partial_is_distinct_from_zero():
    usage = Usage(
        provider="mock",
        source="synthetic",
        input_tokens=0,
        output_tokens=0,
        reported_cost_usd=Decimal(0),
    )
    call = AgentCall(
        role="architect",
        duration_seconds=1,
        attempts=["invalid_response", "ok"],
        usage=[None, usage],
    )
    data = totals([call])
    assert data.tokens is data.estimated_cost_usd is None
    assert data.observed_tokens == data.observed_cost_usd == 0
    assert data.cost_measurements == data.token_measurements == 1
    assert totals([call], retries=True).estimated_cost_usd == 0


def test_nonzero_process_preserves_only_usage(tmp_path):
    data = json.dumps(CLAUDE | {"result": "private diagnostic", "is_error": True})
    with pytest.raises(ProviderError) as caught:
        invoke(
            [sys.executable, "-I", "-c", "print(input());exit(1)"],
            tmp_path,
            10,
            data,
            claude_code.ClaudeCode(10).parse,
        )
    assert caught.value.usage.tokens == 28
    assert caught.value.usage.cost == Decimal("0.000123")
    assert "private diagnostic" not in str(caught.value)
