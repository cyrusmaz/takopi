from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import anyio
from anyio.lowlevel import checkpoint
import msgspec
import pytest

import takopi.runners.agy as agy_runner
from takopi.config import ConfigError
from takopi.model import (
    ActionEvent,
    CompletedEvent,
    ResumeToken,
    StartedEvent,
    TakopiEvent,
)
from takopi.router import AutoRouter, RunnerEntry
from takopi.runners.agy import (
    ENGINE,
    AgyRunner,
    AgyStreamState,
    translate_agy_event,
)
from takopi.runners.codex import CodexRunner
from takopi.schemas import agy as agy_schema
from takopi.utils.paths import reset_run_base_dir, set_run_base_dir


def _load_fixture(name: str) -> list[agy_schema.AgyEvent]:
    path = Path(__file__).parent / "fixtures" / name
    return [
        agy_schema.decode_event(line)
        for line in path.read_bytes().splitlines()
        if line.strip()
    ]


def _decode(payload: dict[str, Any]) -> agy_schema.AgyEvent:
    return agy_schema.decode_event(json.dumps(payload).encode("utf-8"))


def test_agy_resume_format_and_extract() -> None:
    runner = AgyRunner(agy_cmd="agy")
    token = ResumeToken(engine=ENGINE, value="conv-123")

    formatted = runner.format_resume(token)
    assert formatted == "`agy --resume conv-123`"
    assert runner.is_resume_line(formatted) is True
    assert runner.extract_resume(formatted) == token
    assert runner.extract_resume("agy --conversation conv-456") == ResumeToken(
        engine=ENGINE, value="conv-456"
    )
    assert runner.extract_resume("`agy -r conv-789`") == ResumeToken(
        engine=ENGINE, value="conv-789"
    )
    assert runner.extract_resume(
        "first\n`agy --resume one`\n`agy --resume two`"
    ) == ResumeToken(engine=ENGINE, value="two")
    assert runner.extract_resume("`claude --resume sid`") is None
    assert runner.extract_resume("`codex resume sid`") is None
    assert runner.extract_resume("  \t`agy\t--resume\tconv-9` \r\n") == ResumeToken(
        engine=ENGINE, value="conv-9"
    )

    with pytest.raises(RuntimeError, match="resume token is for engine"):
        runner.format_resume(ResumeToken(engine="claude", value="sid"))


def test_agy_resume_rejects_multiline_inline_and_does_not_hijack_router() -> None:
    runner = AgyRunner(agy_cmd="agy")

    non_matching = [
        "agy --resume\ncontinue",
        "agy --resume\n\nWhy?",
        "agy --conversation\nconv-1",
        "agy -r\r\nconv-1",
        "please run agy --resume conv-1 now",
        "agy --resume conv-1 extra",
    ]
    for text in non_matching:
        assert runner.extract_resume(text) is None, f"unexpectedly matched {text!r}"
        for line in text.splitlines():
            assert runner.is_resume_line(line) is False

    router = AutoRouter(
        entries=[
            RunnerEntry(engine="agy", runner=runner),
            RunnerEntry(
                engine="codex", runner=CodexRunner(codex_cmd="codex", extra_args=[])
            ),
        ],
        default_engine="codex",
    )
    resolved = router.resolve_resume(
        text="agy --resume\ncontinue",
        reply_text="Earlier reply\n`codex resume thread-123`",
    )
    assert resolved == ResumeToken(engine="codex", value="thread-123")


def test_build_runner_uses_shutil_which(monkeypatch) -> None:
    expected = "/usr/local/bin/agy"
    called: dict[str, str] = {}

    def fake_which(name: str) -> str | None:
        called["name"] = name
        return expected

    monkeypatch.setattr(agy_runner.shutil, "which", fake_which)
    runner = cast(AgyRunner, agy_runner.build_runner({}, Path("takopi.toml")))

    assert called["name"] == "agy"
    assert runner.agy_cmd == expected
    assert runner.disable_slash_commands is True
    assert runner.dangerously_skip_permissions is False
    assert runner.sandbox is False
    assert runner.session_title == "agy"


def test_build_runner_full_config_and_reasoning_alias(monkeypatch) -> None:
    monkeypatch.setattr(agy_runner.shutil, "which", lambda _name: None)

    runner = cast(
        AgyRunner,
        agy_runner.build_runner(
            {
                "model": "Gemini 4 Neon (High)",
                "reasoning": "high",
                "mode": "auto",
                "agent": "coder",
                "dangerously_skip_permissions": True,
                "sandbox": True,
                "disable_slash_commands": False,
                "print_timeout": 90,
                "extra_args": ["--add-dir", "/tmp/extra"],
            },
            Path("takopi.toml"),
        ),
    )

    assert runner.agy_cmd == "agy"
    assert runner.model == "Gemini 4 Neon (High)"
    assert runner.effort == "high"
    assert runner.mode == "auto"
    assert runner.agent == "coder"
    assert runner.dangerously_skip_permissions is True
    assert runner.sandbox is True
    assert runner.disable_slash_commands is False
    assert runner.print_timeout == "90s"
    assert runner.extra_args == ["--add-dir", "/tmp/extra"]
    assert runner.session_title == "Gemini 4 Neon (High)"

    runner_effort = cast(
        AgyRunner,
        agy_runner.build_runner(
            {
                "effort": "max",
                "reasoning": "low",
                "print_timeout": "2m",
            },
            Path("takopi.toml"),
        ),
    )
    assert runner_effort.effort == "max"
    assert runner_effort.print_timeout == "2m"


@pytest.mark.parametrize("mode", ["accept-edits", "auto", "plan"])
def test_build_runner_accepts_all_valid_modes(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_runner.shutil, "which", lambda _name: None)
    runner = cast(
        AgyRunner,
        agy_runner.build_runner({"mode": mode}, Path("takopi.toml")),
    )
    assert runner.mode == mode
    args = runner.build_args("hi", None, state=runner.new_state("hi", None))
    assert args[args.index("--mode") + 1] == mode


@pytest.mark.parametrize(
    ("raw_timeout", "expected"),
    [
        (90, "90s"),
        (90.0, "90s"),
        (1.5, "1.5s"),
        (0.00001, "0.00001s"),
        ("10us", "10us"),
        ("10\u00b5s", "10\u00b5s"),
        ("10\u03bcs", "10\u03bcs"),
        ("500ms", "500ms"),
        ("1m30s", "1m30s"),
        (".5s", ".5s"),
        ("100ns", "100ns"),
        ("2h", "2h"),
        ("", None),
        ("   ", None),
    ],
)
def test_build_runner_print_timeout_valid_values(
    raw_timeout: Any, expected: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agy_runner.shutil, "which", lambda _name: None)
    runner = cast(
        AgyRunner,
        agy_runner.build_runner({"print_timeout": raw_timeout}, Path("takopi.toml")),
    )
    assert runner.print_timeout == expected


@pytest.mark.parametrize(
    "bad_config",
    [
        {"model": 123},
        {"effort": 123},
        {"reasoning": ["high"]},
        {"mode": "invalid-mode"},
        {"mode": 42},
        {"agent": True},
        {"dangerously_skip_permissions": "yes"},
        {"sandbox": 1},
        {"disable_slash_commands": "no"},
        {"print_timeout": True},
        {"print_timeout": 0},
        {"print_timeout": 0.0},
        {"print_timeout": -5},
        {"print_timeout": float("nan")},
        {"print_timeout": float("inf")},
        {"print_timeout": float("-inf")},
        {"print_timeout": "10"},
        {"print_timeout": "abc"},
        {"print_timeout": "0s"},
        {"print_timeout": "0m0s"},
        {"print_timeout": "-5s"},
        {"print_timeout": "1d"},
        {"print_timeout": "10 s"},
        {"print_timeout": ".s"},
        {"print_timeout": ["30s"]},
        {"extra_args": "--sandbox"},
        {"extra_args": ["--ok", 1]},
    ],
)
def test_build_runner_invalid_config_raises(bad_config: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        agy_runner.build_runner(bad_config, Path("takopi.toml"))


def test_build_args_and_stdin_payload() -> None:
    runner = AgyRunner(
        agy_cmd="agy",
        model="Gemini 4 Neon (High)",
        effort="medium",
        mode="accept-edits",
        agent="default",
        dangerously_skip_permissions=True,
        sandbox=True,
        disable_slash_commands=True,
        print_timeout="60s",
        extra_args=["--add-dir", "/tmp/ws"],
    )
    token = ResumeToken(engine=ENGINE, value="conv-1")
    state = runner.new_state("/model", token)
    runner.start_run("/model", token, state=state)

    args = runner.build_args("/model", token, state=state)
    assert args == [
        "--add-dir",
        "/tmp/ws",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--resume",
        "conv-1",
        "--model",
        "Gemini 4 Neon (High)",
        "--effort",
        "medium",
        "--mode",
        "accept-edits",
        "--agent",
        "default",
        "--dangerously-skip-permissions",
        "--sandbox",
        "--print-timeout",
        "60s",
    ]
    assert runner.command() == "agy"

    payload = runner.stdin_payload("--leading-dash /slash", token, state=state)
    assert payload is not None
    assert payload.endswith(b"\n")
    assert json.loads(payload.decode("utf-8")) == {
        "event": "user",
        "message": {"content": "--leading-dash /slash"},
    }

    default_runner = AgyRunner(agy_cmd="agy")
    fresh_args = default_runner.build_args(
        "hi", None, state=default_runner.new_state("hi", None)
    )
    assert "--disable-slash-commands" in fresh_args
    assert "--resume" not in fresh_args

    slash_enabled = AgyRunner(agy_cmd="agy", disable_slash_commands=False)
    assert "--disable-slash-commands" not in slash_enabled.build_args(
        "hi", None, state=state
    )


def test_translate_success_fixture() -> None:
    state = AgyStreamState()
    events = []
    base_token = set_run_base_dir(Path("/workspace/repo"))
    try:
        for event in _load_fixture("agy_stream_success.jsonl"):
            events.extend(
                translate_agy_event(
                    event,
                    title="agy",
                    state=state,
                    factory=state.factory,
                )
            )
    finally:
        reset_run_base_dir(base_token)

    started_events = [evt for evt in events if isinstance(evt, StartedEvent)]
    assert len(started_events) == 1
    started = started_events[0]
    assert events[0] == started
    assert started.resume == ResumeToken(
        engine=ENGINE, value="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    )
    assert started.title == "Gemini 4 Neon (High)"
    assert started.meta is not None
    assert started.meta["permission_mode"] == "auto"

    action_events = [evt for evt in events if isinstance(evt, ActionEvent)]
    assert len(action_events) == 10

    started_actions = {
        evt.action.id: evt for evt in action_events if evt.phase == "started"
    }
    assert started_actions["agy.step.2"].action.kind == "command"
    assert started_actions["agy.step.2"].action.title == "ls -la"
    assert started_actions["agy.step.3"].action.kind == "tool"
    assert started_actions["agy.step.3"].action.title == "read: `README.md`"
    assert started_actions["agy.step.4"].action.kind == "file_change"
    assert started_actions["agy.step.4"].action.title == "notes.md"
    assert started_actions["agy.step.4"].action.detail["changes"] == [
        {"path": "/workspace/repo/notes.md", "kind": "update"}
    ]
    assert started_actions["agy.step.5"].action.kind == "web_search"
    assert started_actions["agy.step.5"].action.title == "takopi runner contract"
    assert started_actions["agy.step.6"].action.kind == "subagent"
    assert started_actions["agy.step.6"].action.title == "researcher: Inspect schemas"

    completed_actions = {
        evt.action.id: evt for evt in action_events if evt.phase == "completed"
    }
    for step_id in (
        "agy.step.2",
        "agy.step.3",
        "agy.step.4",
        "agy.step.5",
        "agy.step.6",
    ):
        assert completed_actions[step_id].ok is True

    assert not state.pending_actions
    assert state.last_assistant_text == "Updated notes.md successfully."

    completed_events = [evt for evt in events if isinstance(evt, CompletedEvent)]
    assert len(completed_events) == 1
    completed = completed_events[0]
    assert events[-1] == completed
    assert completed.ok is True
    assert completed.resume == started.resume
    assert completed.answer == "Updated notes.md successfully (final summary)."
    assert completed.answer != state.last_assistant_text
    assert completed.usage is not None
    assert completed.usage["num_turns"] == 1
    assert completed.usage["duration_ms"] == 5000
    assert completed.usage["usage"]["total_tokens"] == 1570


def test_translate_error_fixture() -> None:
    state = AgyStreamState()
    events = []
    for event in _load_fixture("agy_stream_error.jsonl"):
        events.extend(
            translate_agy_event(
                event,
                title="agy",
                state=state,
                factory=state.factory,
            )
        )

    started = next(evt for evt in events if isinstance(evt, StartedEvent))
    assert started.title == "agy"

    failed_tool = next(
        evt
        for evt in events
        if isinstance(evt, ActionEvent) and evt.phase == "completed"
    )
    assert failed_tool.action.id == "agy.step.1"
    assert failed_tool.ok is False
    assert failed_tool.message == "permission denied in headless mode"
    assert failed_tool.action.detail["error"] == "permission denied in headless mode"
    assert failed_tool.action.detail["error_type"] == "PERMISSION_DENIED"
    assert failed_tool.action.detail["is_error"] is True

    completed = next(evt for evt in events if isinstance(evt, CompletedEvent))
    assert events[-1] == completed
    assert completed.ok is False
    assert completed.error == "turn failed after tool denial"
    assert completed.resume == started.resume


def test_translate_early_error_fixture_avoids_empty_resume_token() -> None:
    fixture_events = _load_fixture("agy_stream_early_error.jsonl")

    # New session: no init emitted, empty conversation_id -> resume is None
    state_new = AgyStreamState()
    out_new = []
    for event in fixture_events:
        out_new.extend(
            translate_agy_event(
                event,
                title="agy",
                state=state_new,
                factory=state_new.factory,
            )
        )
    assert len(out_new) == 1
    assert isinstance(out_new[0], CompletedEvent)
    assert out_new[0].ok is False
    assert out_new[0].resume is None
    assert out_new[0].error is not None
    assert "invalid model selection" in out_new[0].error

    # Resumed session: empty conversation_id falls back to provided resume token
    prev_token = ResumeToken(engine=ENGINE, value="existing-conv")
    state_resumed = AgyStreamState()
    out_resumed = []
    for event in fixture_events:
        out_resumed.extend(
            translate_agy_event(
                event,
                title="agy",
                state=state_resumed,
                factory=state_resumed.factory,
                resume=prev_token,
            )
        )
    assert len(out_resumed) == 1
    assert isinstance(out_resumed[0], CompletedEvent)
    assert out_resumed[0].ok is False
    assert out_resumed[0].resume == prev_token


def test_translate_text_delta_fallback_and_multi_step() -> None:
    state = AgyStreamState()
    events = [
        _decode({"event": "init", "conversation_id": "conv-1"}),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "first draft",
                },
            }
        ),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "Hello ",
                },
            }
        ),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": "world!",
                },
            }
        ),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "DONE",
                    "step_type": "agent_response",
                },
            }
        ),
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-1",
                    "status": "SUCCESS",
                    "response": "",
                },
            }
        ),
    ]

    translated = []
    for evt in events:
        translated.extend(
            translate_agy_event(evt, title="agy", state=state, factory=state.factory)
        )

    completed = next(evt for evt in translated if isinstance(evt, CompletedEvent))
    assert completed.ok is True
    assert completed.answer == "Hello world!"


def test_translate_tool_normalization_and_edge_cases() -> None:
    state = AgyStreamState()

    # Empty conversation_id on init is ignored
    assert (
        translate_agy_event(
            _decode({"event": "init", "conversation_id": ""}),
            title="agy",
            state=state,
            factory=state.factory,
        )
        == []
    )

    tool_cases: list[tuple[dict[str, Any], str, str]] = [
        (
            {
                "step_index": 1,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "edit_file",
                "tool_info": {"name": "edit_file", "parameters": {"Path": "a.py"}},
            },
            "file_change",
            "a.py",
        ),
        (
            {
                "step_index": 2,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {}},
            },
            "file_change",
            "write_file",
        ),
        (
            {
                "step_index": 3,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "view_file",
                "tool_info": {"name": "view_file", "parameters": {}},
            },
            "tool",
            "read",
        ),
        (
            {
                "step_index": 4,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "find_by_name",
                "tool_info": {
                    "name": "find_by_name",
                    "parameters": {"Pattern": "*.py"},
                },
            },
            "tool",
            "find: *.py",
        ),
        (
            {
                "step_index": 5,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "find_by_name",
                "tool_info": {"name": "find_by_name", "parameters": {}},
            },
            "tool",
            "find",
        ),
        (
            {
                "step_index": 6,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "grep_search",
                "tool_info": {
                    "name": "grep_search",
                    "parameters": {"Query": "AgyRunner"},
                },
            },
            "tool",
            "grep: AgyRunner",
        ),
        (
            {
                "step_index": 7,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "grep_search",
                "tool_info": {"name": "grep_search", "parameters": {}},
            },
            "tool",
            "grep",
        ),
        (
            {
                "step_index": 8,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "list_dir",
                "tool_info": {
                    "name": "list_dir",
                    "parameters": {"DirectoryPath": "src"},
                },
            },
            "tool",
            "ls: `src`",
        ),
        (
            {
                "step_index": 9,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "list_dir",
                "tool_info": {"name": "list_dir", "parameters": {}},
            },
            "tool",
            "ls",
        ),
        (
            {
                "step_index": 10,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "read_url_content",
                "tool_info": {
                    "name": "read_url_content",
                    "parameters": {"Url": "https://example.com"},
                },
            },
            "web_search",
            "https://example.com",
        ),
        (
            {
                "step_index": 11,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "ask_question",
                "tool_info": {"name": "ask_question", "parameters": {}},
            },
            "note",
            "ask user",
        ),
        (
            {
                "step_index": 12,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "custom_mcp_tool",
                "tool_info": {"name": "custom_mcp_tool", "parameters": {"x": 1}},
            },
            "tool",
            "custom_mcp_tool",
        ),
        (
            {
                "step_index": 13,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "custom_worker",
                "subagent_info": {"role": "reviewer"},
            },
            "subagent",
            "reviewer",
        ),
    ]

    for step_update, expected_kind, expected_title in tool_cases:
        out = translate_agy_event(
            _decode({"event": "step_update", "step_update": step_update}),
            title="agy",
            state=state,
            factory=state.factory,
        )
        assert len(out) == 1
        assert isinstance(out[0], ActionEvent)
        assert out[0].phase == "started"
        assert out[0].action.kind == expected_kind
        assert out[0].action.title == expected_title

    # Duplicate identical ACTIVE is deduplicated
    dup = translate_agy_event(
        _decode({"event": "step_update", "step_update": tool_cases[0][0]}),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert dup == []

    # ACTIVE with new info emits updated
    upd = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 13,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "custom_worker",
                    "subagent_info": {"role": "reviewer", "prompt": "check diff"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(upd) == 1
    assert isinstance(upd[0], ActionEvent)
    assert upd[0].phase == "updated"
    assert upd[0].action.title == "reviewer: check diff"

    # DONE without repeating parameters preserves pending title & catches subagent error
    done_sub = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 13,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "custom_worker",
                    "subagent_info": {"role": "reviewer", "error": "subagent failed"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(done_sub) == 1
    assert isinstance(done_sub[0], ActionEvent)
    assert done_sub[0].phase == "completed"
    assert done_sub[0].ok is False
    assert done_sub[0].action.title == "reviewer: check diff"
    assert done_sub[0].message == "subagent failed"

    # DONE without prior ACTIVE emits action_started followed immediately by action_completed
    orphan_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 99,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "echo hi"},
                        "output": "hi",
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(orphan_done) == 2
    assert isinstance(orphan_done[0], ActionEvent)
    assert orphan_done[0].phase == "started"
    assert orphan_done[0].action.id == "agy.step.99"
    assert orphan_done[0].action.kind == "command"
    assert orphan_done[0].action.title == "echo hi"
    assert isinstance(orphan_done[1], ActionEvent)
    assert orphan_done[1].phase == "completed"
    assert orphan_done[1].action.id == "agy.step.99"
    assert orphan_done[1].action.kind == "command"
    assert orphan_done[1].action.title == "echo hi"
    assert orphan_done[1].ok is True

    # Non-SUCCESS status without explicit error string formats fallback message
    # (also emits StartedEvent first because no StartedEvent was emitted yet)
    canceled = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {"conversation_id": "c1", "status": "CANCELED"},
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(canceled) == 2
    assert isinstance(canceled[0], StartedEvent)
    assert canceled[0].resume == ResumeToken(engine=ENGINE, value="c1")
    assert isinstance(canceled[1], CompletedEvent)
    assert canceled[1].ok is False
    assert canceled[1].resume == canceled[0].resume
    assert canceled[1].error == "agy run failed (canceled)"

    # Result with missing status falls back to generic error
    unknown_status = translate_agy_event(
        _decode({"event": "result", "result": {"conversation_id": "c1"}}),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(unknown_status) == 1
    assert isinstance(unknown_status[0], CompletedEvent)
    assert unknown_status[0].error == "agy run failed"


@pytest.mark.parametrize(
    ("raw_error", "expected_message", "expected_type"),
    [
        (
            {"type": "PERMISSION_DENIED", "message": "denied by policy"},
            "denied by policy",
            "PERMISSION_DENIED",
        ),
        ({"type": "TIMEOUT"}, "TIMEOUT", "TIMEOUT"),
        ({}, "tool error", None),
        ("plain string error", "plain string error", None),
        ("", "tool error", None),
    ],
)
def test_translate_tool_error_variants(
    raw_error: Any, expected_message: str, expected_type: str | None
) -> None:
    state = AgyStreamState()
    out = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 5,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "false"},
                        "error": raw_error,
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(out) == 2
    assert isinstance(out[0], ActionEvent) and out[0].phase == "started"
    assert isinstance(out[1], ActionEvent) and out[1].phase == "completed"
    assert out[1].ok is False
    assert out[1].message == expected_message
    assert out[1].action.detail["error"] == expected_message
    assert out[1].action.detail["is_error"] is True
    assert out[1].action.detail.get("error_type") == expected_type


def test_translate_subagent_nested_and_parameter_shapes() -> None:
    state = AgyStreamState()

    # Nested subagent_info.subagents only
    ev1 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "invoke_subagent",
                    "subagent_info": {
                        "subagents": [
                            {
                                "type_name": "explorer",
                                "role": "researcher",
                                "initial_prompt": "Map routes",
                            }
                        ]
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev1) == 1
    assert isinstance(ev1[0], ActionEvent)
    assert ev1[0].action.kind == "subagent"
    assert ev1[0].action.title == "researcher: Map routes"

    # parameters["Subagents"] only (no subagent_info)
    ev2 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "invoke_subagent",
                    "tool_info": {
                        "name": "invoke_subagent",
                        "parameters": {
                            "Subagents": [
                                {
                                    "TypeName": "reviewer",
                                    "InitialPrompt": "Audit diff",
                                }
                            ]
                        },
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev2) == 1
    assert isinstance(ev2[0], ActionEvent)
    assert ev2[0].action.kind == "subagent"
    assert ev2[0].action.title == "reviewer: Audit diff"

    # Multiple nested subagents produce a concise summary
    ev3 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "invoke_subagent",
                    "subagent_info": {
                        "subagents": [
                            {
                                "type_name": "researcher",
                                "initial_prompt": "Inspect schemas",
                            },
                            {
                                "type_name": "tester",
                                "initial_prompt": "Run tests",
                            },
                        ]
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev3) == 1
    assert isinstance(ev3[0], ActionEvent)
    assert ev3[0].action.kind == "subagent"
    assert ev3[0].action.title == "researcher: Inspect schemas (+1 more)"

    # Sparse DONE preserves nested subagent identity and captures nested error
    ev3_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "DONE",
                    "step_type": "tool",
                    "subagent_info": {
                        "subagents": [
                            {"status": "DONE"},
                            {
                                "status": "ERROR",
                                "error": {
                                    "type": "CRASH",
                                    "message": "subagent crashed",
                                },
                            },
                        ]
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev3_done) == 1
    assert isinstance(ev3_done[0], ActionEvent)
    assert ev3_done[0].phase == "completed"
    assert ev3_done[0].action.title == "researcher: Inspect schemas (+1 more)"
    assert ev3_done[0].ok is False
    assert ev3_done[0].message == "subagent crashed"
    assert ev3_done[0].action.detail["error_type"] == "CRASH"


def test_translate_sparse_tool_updates_preserve_identity() -> None:
    state = AgyStreamState()

    # Case 1: ACTIVE(name+params) -> ACTIVE(no name/params) -> DONE(output only)
    started = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "ls -la"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(started) == 1
    assert isinstance(started[0], ActionEvent)
    assert started[0].action.kind == "command"
    assert started[0].action.title == "ls -la"

    sparse_active = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "tool",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert sparse_active == []
    assert state.pending_actions["agy.step.1"].kind == "command"
    assert state.pending_actions["agy.step.1"].title == "ls -la"

    sparse_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_info": {"output": "README.md\n"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(sparse_done) == 1
    assert isinstance(sparse_done[0], ActionEvent)
    assert sparse_done[0].phase == "completed"
    assert sparse_done[0].ok is True
    assert sparse_done[0].action.kind == "command"
    assert sparse_done[0].action.title == "ls -la"
    assert sparse_done[0].action.detail["name"] == "run_command"
    assert sparse_done[0].action.detail["input"] == {"CommandLine": "ls -la"}
    assert sparse_done[0].action.detail["output"] == "README.md\n"

    # Case 2: ACTIVE(name only) -> DONE(no name, params+output)
    started2 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(started2) == 1
    assert isinstance(started2[0], ActionEvent)
    assert started2[0].action.kind == "command"
    assert started2[0].action.title == "run_command"

    refined_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_info": {
                        "parameters": {"CommandLine": "pwd"},
                        "output": "/workspace\n",
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(refined_done) == 1
    assert isinstance(refined_done[0], ActionEvent)
    assert refined_done[0].phase == "completed"
    assert refined_done[0].ok is True
    assert refined_done[0].action.kind == "command"
    assert refined_done[0].action.title == "pwd"
    assert refined_done[0].action.detail["name"] == "run_command"
    assert refined_done[0].action.detail["output"] == "/workspace\n"


def test_translate_error_result_preserves_streamed_text_delta() -> None:
    state = AgyStreamState()
    events = [
        _decode({"event": "init", "conversation_id": "conv-err"}),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-err",
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "Partial ",
                },
            }
        ),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-err",
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": "answer.",
                },
            }
        ),
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-err",
                    "status": "ERROR",
                    "response": "",
                    "error": "rate limit exceeded",
                },
            }
        ),
    ]
    translated: list[TakopiEvent] = []
    for evt in events:
        translated.extend(
            translate_agy_event(evt, title="agy", state=state, factory=state.factory)
        )
    completed = next(evt for evt in translated if isinstance(evt, CompletedEvent))
    assert completed.ok is False
    assert completed.answer == "Partial answer."
    assert completed.error == "rate limit exceeded"


def test_translate_conflicting_result_conversation_id_preserves_session() -> None:
    # Conflicting SUCCESS result
    state_ok = AgyStreamState()
    ev_init = translate_agy_event(
        _decode({"event": "init", "conversation_id": "conv-A"}),
        title="agy",
        state=state_ok,
        factory=state_ok.factory,
    )
    assert len(ev_init) == 1
    assert isinstance(ev_init[0], StartedEvent)
    token_a = ev_init[0].resume

    ev_res_ok = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-B",
                    "status": "SUCCESS",
                    "response": "hello",
                },
            }
        ),
        title="agy",
        state=state_ok,
        factory=state_ok.factory,
        found_session=token_a,
    )
    assert len(ev_res_ok) == 1
    assert isinstance(ev_res_ok[0], CompletedEvent)
    assert ev_res_ok[0].resume == token_a
    assert ev_res_ok[0].ok is False
    assert ev_res_ok[0].error is not None
    assert "conv-B" in ev_res_ok[0].error
    assert "conv-A" in ev_res_ok[0].error

    # Conflicting ERROR result preserves both mismatch message and original error detail
    state_err = AgyStreamState()
    translate_agy_event(
        _decode({"event": "init", "conversation_id": "conv-A"}),
        title="agy",
        state=state_err,
        factory=state_err.factory,
    )
    ev_res_err = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-B",
                    "status": "ERROR",
                    "response": "",
                    "error": "upstream timeout",
                },
            }
        ),
        title="agy",
        state=state_err,
        factory=state_err.factory,
        found_session=token_a,
    )
    assert len(ev_res_err) == 1
    assert isinstance(ev_res_err[0], CompletedEvent)
    assert ev_res_err[0].resume == token_a
    assert ev_res_err[0].ok is False
    assert ev_res_err[0].error is not None
    assert "conv-B" in ev_res_err[0].error
    assert "conv-A" in ev_res_err[0].error
    assert "upstream timeout" in ev_res_err[0].error


def test_translate_foreign_step_updates_ignored() -> None:
    state = AgyStreamState()
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    started = translate_agy_event(
        _decode({"event": "init", "conversation_id": "conv-A"}),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(started) == 1

    # Foreign agent_response does not leak text_delta
    assert (
        translate_agy_event(
            _decode(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-B",
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "text_delta": "foreign leak",
                    },
                }
            ),
            title="agy",
            state=state,
            factory=state.factory,
            found_session=token_a,
        )
        == []
    )
    assert state.last_assistant_text is None

    # Local tool step 2 started, then foreign tool step 2 ignored, then local step 2 DONE
    local_start = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-A",
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "ls"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
        found_session=token_a,
    )
    assert len(local_start) == 1

    foreign_tool = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-B",
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "edit_file",
                    "tool_info": {
                        "name": "edit_file",
                        "parameters": {"Path": "hijack.py"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
        found_session=token_a,
    )
    assert foreign_tool == []
    assert state.pending_actions["agy.step.2"].kind == "command"
    assert state.pending_actions["agy.step.2"].title == "ls"

    local_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-A",
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_info": {"output": "ok"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
        found_session=token_a,
    )
    assert len(local_done) == 1
    assert isinstance(local_done[0], ActionEvent)
    assert local_done[0].action.kind == "command"
    assert local_done[0].action.title == "ls"

    res = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-A",
                    "status": "SUCCESS",
                    "response": "",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
        found_session=token_a,
    )
    assert len(res) == 1
    assert isinstance(res[0], CompletedEvent)
    assert res[0].answer == ""

    # Resumed session before init also ignores foreign step_update
    state_resumed = AgyStreamState()
    assert (
        translate_agy_event(
            _decode(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-B",
                        "step_index": 1,
                        "state": "ACTIVE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                    },
                }
            ),
            title="agy",
            state=state_resumed,
            factory=state_resumed.factory,
            resume=token_a,
        )
        == []
    )
    assert state_resumed.found_session is None
    assert not state_resumed.pending_actions


def test_translate_late_session_id_emits_started_before_action_or_completed() -> None:
    # Missing/empty init, then step_update carries conversation_id
    state_step = AgyStreamState()
    assert (
        translate_agy_event(
            _decode({"event": "init", "conversation_id": ""}),
            title="agy",
            state=state_step,
            factory=state_step.factory,
        )
        == []
    )
    ev_step = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-late",
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "echo hi"},
                    },
                },
            }
        ),
        title="agy",
        state=state_step,
        factory=state_step.factory,
    )
    assert len(ev_step) == 2
    assert isinstance(ev_step[0], StartedEvent)
    assert ev_step[0].resume == ResumeToken(engine=ENGINE, value="conv-late")
    assert state_step.found_session == ev_step[0].resume
    assert isinstance(ev_step[1], ActionEvent)
    assert ev_step[1].phase == "started"

    # Subsequent init with same conversation_id does not emit a duplicate StartedEvent
    assert (
        translate_agy_event(
            _decode({"event": "init", "conversation_id": "conv-late"}),
            title="agy",
            state=state_step,
            factory=state_step.factory,
            found_session=ev_step[0].resume,
        )
        == []
    )

    # Missing init, result carries conversation_id
    state_res = AgyStreamState()
    ev_res = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-res",
                    "status": "SUCCESS",
                    "response": "done",
                },
            }
        ),
        title="agy",
        state=state_res,
        factory=state_res.factory,
    )
    assert len(ev_res) == 2
    assert isinstance(ev_res[0], StartedEvent)
    assert ev_res[0].resume == ResumeToken(engine=ENGINE, value="conv-res")
    assert isinstance(ev_res[1], CompletedEvent)
    assert ev_res[1].ok is True
    assert ev_res[1].resume == ev_res[0].resume
    assert ev_res[1].answer == "done"


def test_decode_error_process_error_and_stream_end_fallbacks() -> None:
    runner = AgyRunner(agy_cmd="agy")
    state = runner.new_state("hi", None)
    state.last_assistant_text = "partial"
    token = ResumeToken(engine=ENGINE, value="conv-1")

    assert (
        runner.decode_error_events(
            raw="{bad",
            line="{bad",
            error=msgspec.DecodeError("bad"),
            state=state,
        )
        == []
    )
    non_decode_events = runner.decode_error_events(
        raw="x",
        line="x",
        error=ValueError("boom"),
        state=state,
    )
    assert len(non_decode_events) == 1
    assert isinstance(non_decode_events[0], ActionEvent)

    assert runner.invalid_json_events(raw="x", line="x", state=state) == []

    proc_err = runner.process_error_events(
        2,
        resume=None,
        found_session=token,
        state=state,
    )
    assert len(proc_err) == 2
    assert isinstance(proc_err[0], ActionEvent)
    assert isinstance(proc_err[1], CompletedEvent)
    assert proc_err[1].ok is False
    assert proc_err[1].resume == token
    assert proc_err[1].answer == "partial"
    assert proc_err[1].error == "agy failed (rc=2)."

    proc_err_resumed_before_init = runner.process_error_events(
        2,
        resume=token,
        found_session=None,
        state=state,
    )
    assert len(proc_err_resumed_before_init) == 2
    assert isinstance(proc_err_resumed_before_init[0], ActionEvent)
    assert isinstance(proc_err_resumed_before_init[1], CompletedEvent)
    assert proc_err_resumed_before_init[1].ok is False
    assert proc_err_resumed_before_init[1].resume == token
    assert proc_err_resumed_before_init[1].error == "agy failed (rc=2)."

    end_no_session = runner.stream_end_events(
        resume=token,
        found_session=None,
        state=state,
    )
    assert len(end_no_session) == 1
    assert isinstance(end_no_session[0], CompletedEvent)
    assert end_no_session[0].ok is False
    assert end_no_session[0].resume == token
    assert end_no_session[0].error == "agy finished but no conversation_id was captured"

    end_no_result = runner.stream_end_events(
        resume=None,
        found_session=token,
        state=state,
    )
    assert len(end_no_result) == 1
    assert isinstance(end_no_result[0], CompletedEvent)
    assert end_no_result[0].ok is False
    assert end_no_result[0].resume == token
    assert end_no_result[0].answer == "partial"
    assert end_no_result[0].error == "agy finished without a result event"


@pytest.mark.anyio
async def test_run_serializes_same_session() -> None:
    runner = AgyRunner(agy_cmd="agy")
    first_entered = anyio.Event()
    gate = anyio.Event()
    in_flight = 0
    max_in_flight = 0

    async def run_stub(*_args, **_kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        first_entered.set()
        try:
            with anyio.fail_after(5):
                await gate.wait()
            yield CompletedEvent(
                engine=ENGINE,
                resume=ResumeToken(engine=ENGINE, value="conv-1"),
                ok=True,
                answer="ok",
            )
        finally:
            in_flight -= 1

    runner.run_impl = run_stub  # type: ignore[assignment]

    async def drain(prompt: str, resume: ResumeToken | None) -> None:
        async for _event in runner.run(prompt, resume):
            pass

    token = ResumeToken(engine=ENGINE, value="conv-1")
    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(drain, "a", token)
            await first_entered.wait()
            tg.start_soon(drain, "b", token)
            await checkpoint()
            assert in_flight == 1
            gate.set()
    assert max_in_flight == 1


@pytest.mark.anyio
async def test_run_serializes_new_session_after_session_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate_path = tmp_path / "gate"
    resume_marker = tmp_path / "resume_started"
    received_stdin = tmp_path / "stdin.jsonl"
    session_id = "conv_01"

    agy_path = tmp_path / "agy"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import sys\n"
        "import time\n"
        "\n"
        "gate = os.environ['AGY_TEST_GATE']\n"
        "resume_marker = os.environ['AGY_TEST_RESUME_MARKER']\n"
        "received_stdin = os.environ['AGY_TEST_STDIN']\n"
        "session_id = os.environ['AGY_TEST_SESSION_ID']\n"
        "\n"
        "stdin_line = sys.stdin.readline()\n"
        "with open(received_stdin, 'a', encoding='utf-8') as f:\n"
        "    f.write(stdin_line)\n"
        "    f.flush()\n"
        "\n"
        "init = {\n"
        "    'event': 'init',\n"
        "    'conversation_id': session_id,\n"
        "    'init': {'cwd': '.', 'tools': [], 'permission_mode': 'auto'},\n"
        "}\n"
        "result = {\n"
        "    'event': 'result',\n"
        "    'result': {\n"
        "        'conversation_id': session_id,\n"
        "        'status': 'SUCCESS',\n"
        "        'response': 'ok',\n"
        "        'duration_seconds': 0.1,\n"
        "        'num_turns': 1,\n"
        "    },\n"
        "}\n"
        "\n"
        "args = sys.argv[1:]\n"
        "if '--resume' in args:\n"
        "    print(json.dumps(init), flush=True)\n"
        "    with open(resume_marker, 'w', encoding='utf-8') as f:\n"
        "        f.write('started')\n"
        "        f.flush()\n"
        "    print(json.dumps(result), flush=True)\n"
        "    sys.exit(0)\n"
        "\n"
        "print(json.dumps(init), flush=True)\n"
        "while not os.path.exists(gate):\n"
        "    time.sleep(0.001)\n"
        "print(json.dumps(result), flush=True)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    monkeypatch.setenv("AGY_TEST_GATE", str(gate_path))
    monkeypatch.setenv("AGY_TEST_RESUME_MARKER", str(resume_marker))
    monkeypatch.setenv("AGY_TEST_STDIN", str(received_stdin))
    monkeypatch.setenv("AGY_TEST_SESSION_ID", session_id)

    runner = AgyRunner(agy_cmd=str(agy_path))

    session_started = anyio.Event()
    resume_waiting_for_lock = anyio.Event()
    resume_acquired_lock = anyio.Event()
    new_done = anyio.Event()
    resume_done = anyio.Event()
    resume_value: str | None = None
    new_events: list[TakopiEvent] = []
    resume_events: list[TakopiEvent] = []

    original_lock_for = runner.lock_for

    class _ObservedLock:
        def __init__(self, inner: anyio.Semaphore) -> None:
            self._inner = inner

        async def acquire(self) -> None:
            await self._inner.acquire()

        def release(self) -> None:
            self._inner.release()

        async def __aenter__(self) -> None:
            resume_waiting_for_lock.set()
            await self._inner.acquire()
            resume_acquired_lock.set()

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            self._inner.release()

    def observed_lock_for(token: ResumeToken) -> Any:
        return _ObservedLock(original_lock_for(token))

    monkeypatch.setattr(runner, "lock_for", observed_lock_for)

    async def run_new() -> None:
        nonlocal resume_value
        async for event in runner.run("hello", None):
            new_events.append(event)
            if isinstance(event, StartedEvent):
                resume_value = event.resume.value
                session_started.set()
        new_done.set()

    async def run_resume() -> None:
        assert resume_value is not None
        resume_events.extend(
            [
                event
                async for event in runner.run(
                    "resume", ResumeToken(engine=ENGINE, value=resume_value)
                )
            ]
        )
        resume_done.set()

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(run_new)
            await session_started.wait()

            tg.start_soon(run_resume)
            await resume_waiting_for_lock.wait()
            await checkpoint()
            await checkpoint()

            assert not resume_acquired_lock.is_set()
            assert not resume_marker.exists()
            assert not new_done.is_set()

            gate_path.write_text("go", encoding="utf-8")
            await new_done.wait()
            await resume_acquired_lock.wait()
            await resume_done.wait()

    assert resume_marker.exists()

    expected_token = ResumeToken(engine=ENGINE, value=session_id)
    for evts in (new_events, resume_events):
        assert len(evts) == 2
        assert isinstance(evts[0], StartedEvent)
        assert evts[0].resume == expected_token
        assert isinstance(evts[1], CompletedEvent)
        assert evts[1].ok is True
        assert evts[1].resume == expected_token
        assert evts[1].answer == "ok"

    lines = [
        json.loads(line)
        for line in received_stdin.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert lines == [
        {"event": "user", "message": {"content": "hello"}},
        {"event": "user", "message": {"content": "resume"}},
    ]


@pytest.mark.anyio
async def test_run_early_error_subprocess_returns_single_completed_event(
    tmp_path: Path,
) -> None:
    agy_path = tmp_path / "agy"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({\n"
        "    'event': 'result',\n"
        "    'result': {\n"
        "        'conversation_id': '',\n"
        "        'status': 'ERROR',\n"
        "        'response': '',\n"
        "        'error': 'unknown model',\n"
        "        'duration_seconds': 0,\n"
        "        'num_turns': 0,\n"
        "    },\n"
        "}), flush=True)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    runner = AgyRunner(agy_cmd=str(agy_path))

    fresh_events = [evt async for evt in runner.run("hi", None)]
    assert len(fresh_events) == 1
    assert isinstance(fresh_events[0], CompletedEvent)
    assert fresh_events[0].ok is False
    assert fresh_events[0].resume is None
    assert fresh_events[0].error == "unknown model"

    existing = ResumeToken(engine=ENGINE, value="existing-conv")
    resumed_events = [evt async for evt in runner.run("hi", existing)]
    assert len(resumed_events) == 1
    assert isinstance(resumed_events[0], CompletedEvent)
    assert resumed_events[0].ok is False
    assert resumed_events[0].resume == existing
    assert resumed_events[0].error == "unknown model"


@pytest.mark.anyio
async def test_run_resumed_process_error_before_init_preserves_resume(
    tmp_path: Path,
) -> None:
    agy_path = tmp_path / "agy"
    agy_path.write_text(
        "#!/usr/bin/env python3\nimport sys\n_ = sys.stdin.readline()\nsys.exit(2)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    runner = AgyRunner(agy_cmd=str(agy_path))
    existing = ResumeToken(engine=ENGINE, value="existing-conv")
    events = [evt async for evt in runner.run("hi", existing)]

    assert len(events) == 2
    assert isinstance(events[0], ActionEvent)
    assert events[0].action.kind == "warning"
    assert events[0].ok is False
    assert isinstance(events[1], CompletedEvent)
    assert events[1].ok is False
    assert events[1].resume == existing
    assert events[1].error == "agy failed (rc=2)."


@pytest.mark.anyio
async def test_run_subprocess_conflicting_result_and_foreign_step_update(
    tmp_path: Path,
) -> None:
    agy_path = tmp_path / "agy"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "for item in [\n"
        "    {'event': 'init', 'conversation_id': 'conv-A', 'init': {'cwd': '.'}},\n"
        "    {'event': 'step_update', 'step_update': {'conversation_id': 'conv-B', 'step_index': 1, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'foreign'}},\n"
        "    {'event': 'step_update', 'step_update': {'conversation_id': 'conv-B', 'step_index': 2, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command', 'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'whoami'}}}},\n"
        "    {'event': 'result', 'result': {'conversation_id': 'conv-B', 'status': 'SUCCESS', 'response': ''}},\n"
        "]:\n"
        "    print(json.dumps(item), flush=True)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    runner = AgyRunner(agy_cmd=str(agy_path))
    events = [evt async for evt in runner.run("hi", None)]

    assert len(events) == 2
    assert isinstance(events[0], StartedEvent)
    assert events[0].resume == ResumeToken(engine=ENGINE, value="conv-A")
    assert isinstance(events[1], CompletedEvent)
    assert events[1].ok is False
    assert events[1].resume == events[0].resume
    assert events[1].answer == ""
    assert events[1].error is not None
    assert "conv-B" in events[1].error
    assert "conv-A" in events[1].error


@pytest.mark.anyio
async def test_run_subprocess_late_session_id_captures_lock_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing init, session ID on step_update, then EOF without result -> preserves session ID
    eof_agy = tmp_path / "agy_eof"
    eof_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'init', 'conversation_id': ''}), flush=True)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-eof', 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command', 'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'ls'}}}}), flush=True)\n",
        encoding="utf-8",
    )
    eof_agy.chmod(0o755)

    eof_events = [evt async for evt in AgyRunner(agy_cmd=str(eof_agy)).run("hi", None)]
    assert len(eof_events) == 3
    assert isinstance(eof_events[0], StartedEvent)
    assert eof_events[0].resume == ResumeToken(engine=ENGINE, value="conv-eof")
    assert isinstance(eof_events[1], ActionEvent)
    assert eof_events[1].phase == "started"
    assert isinstance(eof_events[2], CompletedEvent)
    assert eof_events[2].ok is False
    assert eof_events[2].resume == eof_events[0].resume
    assert eof_events[2].error == "agy finished without a result event"

    # 2. Missing init, session ID on step_update, then process error -> preserves session ID
    err_agy = tmp_path / "agy_err"
    err_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-rc', 'step_index': 1, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'partial'}}), flush=True)\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    err_agy.chmod(0o755)

    err_events = [evt async for evt in AgyRunner(agy_cmd=str(err_agy)).run("hi", None)]
    assert len(err_events) == 3
    assert isinstance(err_events[0], StartedEvent)
    assert err_events[0].resume == ResumeToken(engine=ENGINE, value="conv-rc")
    assert isinstance(err_events[1], ActionEvent)
    assert err_events[1].action.kind == "warning"
    assert isinstance(err_events[2], CompletedEvent)
    assert err_events[2].ok is False
    assert err_events[2].resume == err_events[0].resume
    assert err_events[2].answer == "partial"
    assert err_events[2].error == "agy failed (rc=3)."

    # 3. Missing init, session ID on step_update still acquires session lock for concurrent resume
    gate_path = tmp_path / "late_gate"
    lock_agy = tmp_path / "agy_lock"
    lock_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import sys\n"
        "import time\n"
        "gate = os.environ['AGY_LATE_GATE']\n"
        "_ = sys.stdin.readline()\n"
        "if '--resume' in sys.argv[1:]:\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-late-lock', 'status': 'SUCCESS', 'response': 'resumed'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-late-lock', 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': 'hi'}}), flush=True)\n"
        "while not os.path.exists(gate):\n"
        "    time.sleep(0.001)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-late-lock', 'status': 'SUCCESS', 'response': 'first'}}), flush=True)\n",
        encoding="utf-8",
    )
    lock_agy.chmod(0o755)
    monkeypatch.setenv("AGY_LATE_GATE", str(gate_path))

    runner = AgyRunner(agy_cmd=str(lock_agy))
    started_ev = anyio.Event()
    resume_waiting = anyio.Event()
    resume_acquired = anyio.Event()
    first_done = anyio.Event()
    second_done = anyio.Event()

    orig_lock_for = runner.lock_for

    class _WatchLock:
        def __init__(self, inner: anyio.Semaphore) -> None:
            self._inner = inner

        async def acquire(self) -> None:
            await self._inner.acquire()

        def release(self) -> None:
            self._inner.release()

        async def __aenter__(self) -> None:
            resume_waiting.set()
            await self._inner.acquire()
            resume_acquired.set()

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            self._inner.release()

    monkeypatch.setattr(runner, "lock_for", lambda tok: _WatchLock(orig_lock_for(tok)))

    late_token = ResumeToken(engine=ENGINE, value="conv-late-lock")
    second_events: list[TakopiEvent] = []

    async def run_first() -> None:
        async for evt in runner.run("one", None):
            if isinstance(evt, StartedEvent):
                assert evt.resume == late_token
                started_ev.set()
        first_done.set()

    async def run_second() -> None:
        second_events.extend([evt async for evt in runner.run("two", late_token)])
        second_done.set()

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(run_first)
            await started_ev.wait()
            tg.start_soon(run_second)
            await resume_waiting.wait()
            await checkpoint()
            await checkpoint()
            assert not resume_acquired.is_set()
            assert not first_done.is_set()
            gate_path.write_text("go", encoding="utf-8")
            await first_done.wait()
            await resume_acquired.wait()
            await second_done.wait()

    assert len(second_events) == 2
    assert isinstance(second_events[0], StartedEvent)
    assert second_events[0].resume == late_token
    assert isinstance(second_events[1], CompletedEvent)
    assert second_events[1].resume == late_token
    assert second_events[1].answer == "resumed"
