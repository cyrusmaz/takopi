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
from takopi.progress import ProgressTracker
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
    assert runner.is_resume_line("AGY --RESUME aBc-123") is True
    assert runner.extract_resume("AGY --RESUME aBc-123") == ResumeToken(
        engine=ENGINE, value="aBc-123"
    )

    with pytest.raises(RuntimeError, match="resume token is for engine"):
        runner.format_resume(ResumeToken(engine="claude", value="sid"))


def test_agy_resume_rejects_multiline_inline_and_does_not_hijack_router() -> None:
    runner = AgyRunner(agy_cmd="agy")

    non_matching = [
        "agy\n--resume A",
        "agy\r\n--resume A",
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

    resolved_split_before_flag = router.resolve_resume(
        text="agy\n--resume A",
        reply_text="Earlier reply\n`codex resume thread-123`",
    )
    assert resolved_split_before_flag == ResumeToken(engine="codex", value="thread-123")

    resolved_upper = router.resolve_resume(
        text="AGY --RESUME aBc-123",
        reply_text=None,
    )
    assert resolved_upper == ResumeToken(engine=ENGINE, value="aBc-123")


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
        (0, "0s"),
        (0.0, "0s"),
        (90, "90s"),
        (90.0, "90s"),
        (1.5, "1.5s"),
        (0.00001, "0.00001s"),
        (1e-7, "0.0000001s"),
        (9223372036, "9223372036s"),
        ("0", "0"),
        ("+0", "+0"),
        ("0s", "0s"),
        ("0m0s", "0m0s"),
        ("1m0s", "1m0s"),
        ("10us", "10us"),
        ("10\u00b5s", "10\u00b5s"),
        ("10\u03bcs", "10\u03bcs"),
        ("500ms", "500ms"),
        ("1m30s", "1m30s"),
        (".5s", ".5s"),
        ("100ns", "100ns"),
        ("2h", "2h"),
        ("9223372036854775807ns", "9223372036854775807ns"),
        ("2562047h47m16.854775807s", "2562047h47m16.854775807s"),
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
        {"print_timeout": -5},
        {"print_timeout": float("nan")},
        {"print_timeout": float("inf")},
        {"print_timeout": float("-inf")},
        {"print_timeout": 9223372037},
        {"print_timeout": 9223372036.854776},
        {"print_timeout": "10"},
        {"print_timeout": "00"},
        {"print_timeout": "0."},
        {"print_timeout": "-0"},
        {"print_timeout": "abc"},
        {"print_timeout": "-1s"},
        {"print_timeout": "-5s"},
        {"print_timeout": "\uff13\uff10s"},
        {"print_timeout": "9223372036854775808ns"},
        {"print_timeout": "2562047h47m16.854775808s"},
        {"print_timeout": "1h9223372036854775807ns"},
        {"print_timeout": "99999999999999999999ns"},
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
    assert "--print-timeout" not in fresh_args

    fresh_timeout_runner = AgyRunner(agy_cmd="agy", print_timeout="90s")
    fresh_timeout_args = fresh_timeout_runner.build_args(
        "hi", None, state=fresh_timeout_runner.new_state("hi", None)
    )
    assert "--resume" not in fresh_timeout_args
    assert "--print-timeout" in fresh_timeout_args
    assert fresh_timeout_args[fresh_timeout_args.index("--print-timeout") + 1] == "90s"

    zero_timeout_runner = AgyRunner(agy_cmd="agy", print_timeout="0s")
    zero_timeout_args = zero_timeout_runner.build_args(
        "hi", None, state=zero_timeout_runner.new_state("hi", None)
    )
    assert zero_timeout_args[zero_timeout_args.index("--print-timeout") + 1] == "0s"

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
        ({"message": "disk full"}, "disk full", None),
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

    # Output-only DONE omitting subagent_info preserves nested subagent title
    ev1_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_info": {"output": "routes mapped"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev1_done) == 1
    assert isinstance(ev1_done[0], ActionEvent)
    assert ev1_done[0].phase == "completed"
    assert ev1_done[0].ok is True
    assert ev1_done[0].action.kind == "subagent"
    assert ev1_done[0].action.title == "researcher: Map routes"
    assert ev1_done[0].action.detail["output"] == "routes mapped"

    # Nested subagent DONE carrying a plain string error produces ok=False with error message
    ev4_start = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 4,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "invoke_subagent",
                    "subagent_info": {
                        "subagents": [
                            {
                                "role": "researcher",
                                "initial_prompt": "Check logs",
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
    assert len(ev4_start) == 1
    ev4_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 4,
                    "state": "DONE",
                    "step_type": "tool",
                    "subagent_info": {"subagents": [{"error": "timeout"}]},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev4_done) == 1
    assert isinstance(ev4_done[0], ActionEvent)
    assert ev4_done[0].phase == "completed"
    assert ev4_done[0].ok is False
    assert ev4_done[0].action.title == "researcher: Check logs"
    assert ev4_done[0].message == "timeout"
    assert ev4_done[0].action.detail["error"] == "timeout"
    assert ev4_done[0].action.detail.get("error_type") is None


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


def test_translate_duplicate_done_metadata_sparse_pending_and_param_merging() -> None:
    state = AgyStreamState()

    # R2-F5: Failed DONE followed by sparse or full duplicate DONE emits nothing
    start_fail = translate_agy_event(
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
                        "parameters": {"CommandLine": "false"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(start_fail) == 1

    fail_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "error": {"type": "EXIT_ERROR", "message": "exit status 1"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(fail_done) == 1
    assert isinstance(fail_done[0], ActionEvent)
    assert fail_done[0].phase == "completed"
    assert fail_done[0].ok is False
    assert fail_done[0].message == "exit status 1"

    dup_sparse_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "duration_seconds": 1.5,
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert dup_sparse_done == []

    dup_full_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"name": "run_command", "output": "ignored"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert dup_full_done == []
    assert "agy.step.1" not in state.pending_actions

    # R2-F6: Metadata-sparse DONE (omitting step_type, tool_info, subagent_info) completes pending step
    start_sparse = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "git status"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(start_sparse) == 1
    assert isinstance(start_sparse[0], ActionEvent)
    assert start_sparse[0].action.title == "git status"

    # Metadata-sparse ACTIVE on pending step does not drop or corrupt it
    sparse_active_no_meta = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "tool_name": "run_command",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert sparse_active_no_meta == []
    assert state.pending_actions["agy.step.2"].title == "git status"

    sparse_done_no_meta = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "tool_name": "run_command",
                    "duration_seconds": 1.0,
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(sparse_done_no_meta) == 1
    assert isinstance(sparse_done_no_meta[0], ActionEvent)
    assert sparse_done_no_meta[0].phase == "completed"
    assert sparse_done_no_meta[0].ok is True
    assert sparse_done_no_meta[0].action.kind == "command"
    assert sparse_done_no_meta[0].action.title == "git status"
    assert sparse_done_no_meta[0].action.detail["input"] == {
        "CommandLine": "git status"
    }
    assert sparse_done_no_meta[0].action.detail["duration_seconds"] == 1.0
    assert "agy.step.2" not in state.pending_actions

    # R2-T7: Partial tool parameter merging across overlapping non-empty dicts
    merge_start = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "ls", "Cwd": "/workspace"},
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(merge_start) == 1
    assert isinstance(merge_start[0], ActionEvent)
    assert merge_start[0].action.title == "ls"

    merge_add = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_info": {"parameters": {"WaitMsBeforeAsync": 500}},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(merge_add) == 1
    assert isinstance(merge_add[0], ActionEvent)
    assert merge_add[0].phase == "updated"
    assert merge_add[0].action.title == "ls"
    assert merge_add[0].action.detail["input"] == {
        "CommandLine": "ls",
        "Cwd": "/workspace",
        "WaitMsBeforeAsync": 500,
    }

    merge_replace = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_info": {"parameters": {"CommandLine": "pwd"}},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(merge_replace) == 1
    assert isinstance(merge_replace[0], ActionEvent)
    assert merge_replace[0].phase == "updated"
    assert merge_replace[0].action.title == "pwd"
    assert merge_replace[0].action.detail["input"] == {
        "CommandLine": "pwd",
        "Cwd": "/workspace",
        "WaitMsBeforeAsync": 500,
    }

    merge_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_info": {
                        "parameters": {"WaitMsBeforeAsync": 1000},
                        "output": "/workspace\n",
                    },
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(merge_done) == 1
    assert isinstance(merge_done[0], ActionEvent)
    assert merge_done[0].phase == "completed"
    assert merge_done[0].ok is True
    assert merge_done[0].action.title == "pwd"
    assert merge_done[0].action.detail["input"] == {
        "CommandLine": "pwd",
        "Cwd": "/workspace",
        "WaitMsBeforeAsync": 1000,
    }
    assert merge_done[0].action.detail["output"] == "/workspace\n"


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

    # When error result carries non-empty response alongside streamed text_delta,
    # result.response takes precedence over streamed draft
    state_both = AgyStreamState()
    events_both = [
        _decode({"event": "init", "conversation_id": "conv-err-2"}),
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-err-2",
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": "draft",
                },
            }
        ),
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-err-2",
                    "status": "ERROR",
                    "response": "partial answer",
                    "error": "upstream failure",
                },
            }
        ),
    ]
    translated_both: list[TakopiEvent] = []
    for evt in events_both:
        translated_both.extend(
            translate_agy_event(
                evt, title="agy", state=state_both, factory=state_both.factory
            )
        )
    completed_both = next(
        evt for evt in translated_both if isinstance(evt, CompletedEvent)
    )
    assert completed_both.ok is False
    assert completed_both.answer == "partial answer"
    assert completed_both.error == "upstream failure"


def test_translate_conflicting_result_conversation_id_preserves_session() -> None:
    # Conflicting SUCCESS result discards foreign response & usage, preserves local text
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

    assert (
        translate_agy_event(
            _decode(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-A",
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "text_delta": "conv-A partial",
                    },
                }
            ),
            title="agy",
            state=state_ok,
            factory=state_ok.factory,
            found_session=token_a,
        )
        == []
    )

    ev_res_ok = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-B",
                    "status": "SUCCESS",
                    "response": "PRIVATE B RESPONSE",
                    "duration_seconds": 3.5,
                    "num_turns": 2,
                    "usage": {"input_tokens": 100, "total_tokens": 150},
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
    assert ev_res_ok[0].answer == "conv-A partial"
    assert ev_res_ok[0].usage is None
    assert ev_res_ok[0].error is not None
    assert "conv-B" in ev_res_ok[0].error
    assert "conv-A" in ev_res_ok[0].error

    # Conflicting ERROR result discards foreign response/usage & preserves error detail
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
                    "response": "FOREIGN ERROR TEXT",
                    "error": "upstream timeout",
                    "duration_seconds": 1.0,
                    "usage": {"total_tokens": 50},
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
    assert ev_res_err[0].answer == ""
    assert ev_res_err[0].usage is None
    assert ev_res_err[0].error is not None
    assert "conv-B" in ev_res_err[0].error
    assert "conv-A" in ev_res_err[0].error
    assert "upstream timeout" in ev_res_err[0].error

    # R2-T4: Standalone translate_agy_event relying purely on shared state & factory
    # (no explicit found_session passed), matching the fixture loop calling convention
    state_shared = AgyStreamState()
    shared_events: list[TakopiEvent] = []
    for raw in [
        {"event": "init", "conversation_id": "conv-A"},
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-A",
                "step_index": 1,
                "state": "DONE",
                "step_type": "agent_response",
                "text_delta": "local reply",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-B",
                "step_index": 2,
                "state": "DONE",
                "step_type": "agent_response",
                "text_delta": "foreign leak",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-B",
                "step_index": 3,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "run_command",
                "tool_info": {
                    "name": "run_command",
                    "parameters": {"CommandLine": "whoami"},
                },
            },
        },
        {
            "event": "result",
            "result": {
                "conversation_id": "conv-B",
                "status": "SUCCESS",
                "response": "FOREIGN SECRET",
                "duration_seconds": 2.0,
                "num_turns": 1,
                "usage": {"total_tokens": 999},
            },
        },
    ]:
        shared_events.extend(
            translate_agy_event(
                _decode(raw),
                title="agy",
                state=state_shared,
                factory=state_shared.factory,
            )
        )
    assert len(shared_events) == 2
    assert isinstance(shared_events[0], StartedEvent)
    assert shared_events[0].resume == token_a
    assert isinstance(shared_events[1], CompletedEvent)
    assert shared_events[1].ok is False
    assert shared_events[1].resume == token_a
    assert shared_events[1].answer == "local reply"
    assert shared_events[1].usage is None
    assert shared_events[1].error is not None
    assert "conv-B" in shared_events[1].error
    assert "conv-A" in shared_events[1].error
    assert not state_shared.pending_actions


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
    allow_advance = anyio.Event()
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
                # R2-T1: Lock must ALREADY be held before the consumer advances past StartedEvent
                raw_lock = original_lock_for(event.resume)
                assert raw_lock.value == 0
                with pytest.raises(anyio.WouldBlock):
                    raw_lock.acquire_nowait()
                session_started.set()
                await allow_advance.wait()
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

            # Competing resume is blocked while run_new is still paused on StartedEvent
            tg.start_soon(run_resume)
            await resume_waiting_for_lock.wait()
            await checkpoint()
            await checkpoint()

            assert not resume_acquired_lock.is_set()
            assert not resume_marker.exists()
            assert not new_done.is_set()

            allow_advance.set()
            await checkpoint()
            assert not resume_acquired_lock.is_set()
            assert not resume_marker.exists()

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
        "    {'event': 'step_update', 'step_update': {'conversation_id': 'conv-A', 'step_index': 1, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'conv-A partial'}},\n"
        "    {'event': 'step_update', 'step_update': {'conversation_id': 'conv-B', 'step_index': 2, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'foreign'}},\n"
        "    {'event': 'step_update', 'step_update': {'conversation_id': 'conv-B', 'step_index': 3, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command', 'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'whoami'}}}},\n"
        "    {'event': 'result', 'result': {'conversation_id': 'conv-B', 'status': 'SUCCESS', 'response': 'PRIVATE B RESPONSE', 'duration_seconds': 2.5, 'num_turns': 1, 'usage': {'total_tokens': 999}}},\n"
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
    assert events[1].answer == "conv-A partial"
    assert events[1].usage is None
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
    allow_advance = anyio.Event()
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
                raw_lock = orig_lock_for(evt.resume)
                assert raw_lock.value == 0
                with pytest.raises(anyio.WouldBlock):
                    raw_lock.acquire_nowait()
                started_ev.set()
                await allow_advance.wait()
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
            allow_advance.set()
            gate_path.write_text("go", encoding="utf-8")
            await first_done.wait()
            await resume_acquired.wait()
            await second_done.wait()

    assert len(second_events) == 2
    assert isinstance(second_events[0], StartedEvent)
    assert second_events[0].resume == late_token
    assert isinstance(second_events[1], CompletedEvent)
    assert second_events[1].ok is True
    assert second_events[1].resume == late_token
    assert second_events[1].answer == "resumed"


@pytest.mark.anyio
async def test_run_resumed_conflicting_init_and_pre_init_conflicting_result(
    tmp_path: Path,
) -> None:
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    # R2-F3: Conflicting first init(conv-B) on resumed conv-A emits terminal failure CompletedEvent without raising
    conflict_init_agy = tmp_path / "agy_conflict_init"
    conflict_init_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "for item in [\n"
        "    {'event': 'init', 'conversation_id': 'conv-B', 'init': {'cwd': '.'}},\n"
        "    {'event': 'result', 'result': {'conversation_id': 'conv-B', 'status': 'SUCCESS', 'response': 'foreign', 'usage': {'total_tokens': 50}}},\n"
        "]:\n"
        "    print(json.dumps(item), flush=True)\n",
        encoding="utf-8",
    )
    conflict_init_agy.chmod(0o755)

    init_events = [
        evt
        async for evt in AgyRunner(agy_cmd=str(conflict_init_agy)).run("hi", token_a)
    ]
    assert len(init_events) == 1
    assert isinstance(init_events[0], CompletedEvent)
    assert init_events[0].ok is False
    assert init_events[0].resume == token_a
    assert init_events[0].answer == ""
    assert init_events[0].usage is None
    assert init_events[0].error is not None
    assert "conv-B" in init_events[0].error
    assert "conv-A" in init_events[0].error

    # R2-F3 unit: Conflicting second init after local agent_response preserves local text
    state_second_init = AgyStreamState()
    assert (
        len(
            translate_agy_event(
                _decode({"event": "init", "conversation_id": "conv-A"}),
                title="agy",
                state=state_second_init,
                factory=state_second_init.factory,
            )
        )
        == 1
    )
    assert (
        translate_agy_event(
            _decode(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-A",
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "text_delta": "conv-A partial",
                    },
                }
            ),
            title="agy",
            state=state_second_init,
            factory=state_second_init.factory,
        )
        == []
    )
    conflict_second = translate_agy_event(
        _decode({"event": "init", "conversation_id": "conv-B"}),
        title="agy",
        state=state_second_init,
        factory=state_second_init.factory,
    )
    assert len(conflict_second) == 1
    assert isinstance(conflict_second[0], CompletedEvent)
    assert conflict_second[0].ok is False
    assert conflict_second[0].resume == token_a
    assert conflict_second[0].answer == "conv-A partial"
    assert conflict_second[0].error is not None
    assert "conv-B" in conflict_second[0].error
    assert "conv-A" in conflict_second[0].error

    # R2-T2: Resumed pre-init conflicting result discards foreign answer and usage
    conflict_res_agy = tmp_path / "agy_conflict_res"
    conflict_res_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-B', 'status': 'SUCCESS', 'response': 'foreign', 'duration_seconds': 1.2, 'num_turns': 1, 'usage': {'total_tokens': 77}}}), flush=True)\n",
        encoding="utf-8",
    )
    conflict_res_agy.chmod(0o755)

    res_events = [
        evt async for evt in AgyRunner(agy_cmd=str(conflict_res_agy)).run("hi", token_a)
    ]
    assert len(res_events) == 1
    assert isinstance(res_events[0], CompletedEvent)
    assert res_events[0].ok is False
    assert res_events[0].resume == token_a
    assert res_events[0].answer == ""
    assert res_events[0].usage is None
    assert res_events[0].error is not None
    assert "conv-B" in res_events[0].error
    assert "conv-A" in res_events[0].error


@pytest.mark.anyio
async def test_empty_id_success_resumed_emits_started_and_fresh_fails(
    tmp_path: Path,
) -> None:
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    # Unit: Resumed empty-ID SUCCESS emits StartedEvent(conv-A) then CompletedEvent(ok=True, resume=conv-A)
    state_resumed = AgyStreamState()
    assert (
        translate_agy_event(
            _decode({"event": "init", "conversation_id": ""}),
            title="agy",
            state=state_resumed,
            factory=state_resumed.factory,
            resume=token_a,
        )
        == []
    )
    resumed_unit = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "",
                    "status": "SUCCESS",
                    "response": "done",
                },
            }
        ),
        title="agy",
        state=state_resumed,
        factory=state_resumed.factory,
        resume=token_a,
    )
    assert len(resumed_unit) == 2
    assert isinstance(resumed_unit[0], StartedEvent)
    assert resumed_unit[0].resume == token_a
    assert state_resumed.found_session == token_a
    assert isinstance(resumed_unit[1], CompletedEvent)
    assert resumed_unit[1].ok is True
    assert resumed_unit[1].resume == token_a
    assert resumed_unit[1].answer == "done"

    # Unit: Fresh empty-ID SUCCESS fails rather than succeeding with resume=None
    state_fresh = AgyStreamState()
    fresh_unit = translate_agy_event(
        _decode(
            {
                "event": "result",
                "result": {
                    "conversation_id": "",
                    "status": "SUCCESS",
                    "response": "done",
                },
            }
        ),
        title="agy",
        state=state_fresh,
        factory=state_fresh.factory,
    )
    assert len(fresh_unit) == 1
    assert isinstance(fresh_unit[0], CompletedEvent)
    assert fresh_unit[0].ok is False
    assert fresh_unit[0].resume is None
    assert fresh_unit[0].answer == "done"
    assert fresh_unit[0].error is not None
    assert "conversation_id" in fresh_unit[0].error

    # Subprocess verification for both resumed and fresh empty-ID SUCCESS
    empty_id_agy = tmp_path / "agy_empty_id_success"
    empty_id_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'init', 'conversation_id': ''}), flush=True)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': '', 'status': 'SUCCESS', 'response': 'done'}}), flush=True)\n",
        encoding="utf-8",
    )
    empty_id_agy.chmod(0o755)
    runner = AgyRunner(agy_cmd=str(empty_id_agy))

    resumed_sub = [evt async for evt in runner.run("hi", token_a)]
    assert len(resumed_sub) == 2
    assert isinstance(resumed_sub[0], StartedEvent)
    assert resumed_sub[0].resume == token_a
    assert isinstance(resumed_sub[1], CompletedEvent)
    assert resumed_sub[1].ok is True
    assert resumed_sub[1].resume == token_a
    assert resumed_sub[1].answer == "done"

    fresh_sub = [evt async for evt in runner.run("hi", None)]
    assert len(fresh_sub) == 1
    assert isinstance(fresh_sub[0], CompletedEvent)
    assert fresh_sub[0].ok is False
    assert fresh_sub[0].resume is None
    assert fresh_sub[0].answer == "done"
    assert fresh_sub[0].error is not None
    assert "conversation_id" in fresh_sub[0].error


@pytest.mark.anyio
async def test_run_resumed_matching_step_before_init_and_eof_recovery(
    tmp_path: Path,
) -> None:
    # R2-T3: Resumed run receiving matching step_update before init, then EOF
    token_a = ResumeToken(engine=ENGINE, value="conv-A")
    step_eof_agy = tmp_path / "agy_resumed_step_eof"
    step_eof_agy.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-A', 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'tool', 'tool_name': 'run_command', 'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'ls'}}}}), flush=True)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-A', 'step_index': 2, 'state': 'DONE', 'step_type': 'agent_response', 'text_delta': 'partial'}}), flush=True)\n",
        encoding="utf-8",
    )
    step_eof_agy.chmod(0o755)

    events = [
        evt async for evt in AgyRunner(agy_cmd=str(step_eof_agy)).run("hi", token_a)
    ]
    assert len(events) == 3
    assert isinstance(events[0], StartedEvent)
    assert events[0].resume == token_a
    assert isinstance(events[1], ActionEvent)
    assert events[1].phase == "started"
    assert events[1].action.title == "ls"
    assert isinstance(events[2], CompletedEvent)
    assert events[2].ok is False
    assert events[2].resume == token_a
    assert events[2].answer == "partial"
    assert events[2].error == "agy finished without a result event"


@pytest.mark.anyio
async def test_run_subprocess_user_input_late_session_discovery_and_lock_eof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # R2-T12: user_input step_update carries first non-empty conversation_id, followed by EOF
    gate_path = tmp_path / "user_input_gate"
    agy_path = tmp_path / "agy_user_input_eof"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import sys\n"
        "import time\n"
        "gate = os.environ['AGY_USER_INPUT_GATE']\n"
        "_ = sys.stdin.readline()\n"
        "if '--resume' in sys.argv[1:]:\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-user-input', 'status': 'SUCCESS', 'response': 'resumed'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'event': 'init', 'conversation_id': ''}), flush=True)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-user-input', 'step_index': 0, 'state': 'DONE', 'step_type': 'user_input'}}), flush=True)\n"
        "while not os.path.exists(gate):\n"
        "    time.sleep(0.001)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)
    monkeypatch.setenv("AGY_USER_INPUT_GATE", str(gate_path))

    runner = AgyRunner(agy_cmd=str(agy_path))
    expected_token = ResumeToken(engine=ENGINE, value="conv-user-input")

    started_ev = anyio.Event()
    allow_advance = anyio.Event()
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

    first_events: list[TakopiEvent] = []
    second_events: list[TakopiEvent] = []

    async def run_first() -> None:
        async for evt in runner.run("hello", None):
            first_events.append(evt)
            if isinstance(evt, StartedEvent):
                assert evt.resume == expected_token
                raw_lock = orig_lock_for(evt.resume)
                assert raw_lock.value == 0
                with pytest.raises(anyio.WouldBlock):
                    raw_lock.acquire_nowait()
                started_ev.set()
                await allow_advance.wait()
        first_done.set()

    async def run_second() -> None:
        second_events.extend(
            [evt async for evt in runner.run("follow up", expected_token)]
        )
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
            allow_advance.set()
            gate_path.write_text("go", encoding="utf-8")
            await first_done.wait()
            await resume_acquired.wait()
            await second_done.wait()

    assert len(first_events) == 2
    assert isinstance(first_events[0], StartedEvent)
    assert first_events[0].resume == expected_token
    assert isinstance(first_events[1], CompletedEvent)
    assert first_events[1].ok is False
    assert first_events[1].resume == expected_token
    assert first_events[1].error == "agy finished without a result event"

    assert len(second_events) == 2
    assert isinstance(second_events[0], StartedEvent)
    assert second_events[0].resume == expected_token
    assert isinstance(second_events[1], CompletedEvent)
    assert second_events[1].ok is True
    assert second_events[1].resume == expected_token
    assert second_events[1].answer == "resumed"


def test_translate_first_seen_sparse_tool_name_updates() -> None:
    # R3-F1 unit: first-seen sparse step_update with non-empty tool_name and absent step_type
    state = AgyStreamState()

    # 1. First-seen ACTIVE (tool_name only) -> DONE (tool_name + duration_seconds)
    active_1 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "tool_name": "run_command",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(active_1) == 1
    assert isinstance(active_1[0], ActionEvent)
    assert active_1[0].phase == "started"
    assert active_1[0].action.id == "agy.step.2"
    assert active_1[0].action.kind == "command"
    assert active_1[0].action.title == "run_command"
    assert "agy.step.2" in state.pending_actions

    done_1 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "tool_name": "run_command",
                    "duration_seconds": 1.0,
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(done_1) == 1
    assert isinstance(done_1[0], ActionEvent)
    assert done_1[0].phase == "completed"
    assert done_1[0].ok is True
    assert done_1[0].action.id == "agy.step.2"
    assert done_1[0].action.kind == "command"
    assert done_1[0].action.title == "run_command"
    assert done_1[0].action.detail["duration_seconds"] == 1.0
    assert "agy.step.2" not in state.pending_actions
    assert "agy.step.2" in state.completed_actions

    # 2. First-seen DONE with only tool_name="run_command"
    orphan_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "DONE",
                    "tool_name": "run_command",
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
    assert orphan_done[0].action.id == "agy.step.3"
    assert orphan_done[0].action.kind == "command"
    assert orphan_done[0].action.title == "run_command"
    assert isinstance(orphan_done[1], ActionEvent)
    assert orphan_done[1].phase == "completed"
    assert orphan_done[1].ok is True
    assert orphan_done[1].action.id == "agy.step.3"
    assert orphan_done[1].action.kind == "command"
    assert orphan_done[1].action.title == "run_command"
    assert "agy.step.3" in state.completed_actions

    # 3. First-seen ACTIVE (tool_name only, empty step_type) -> DONE (output-only tool_info)
    active_3 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 4,
                    "state": "ACTIVE",
                    "step_type": "",
                    "tool_name": "run_command",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(active_3) == 1
    assert isinstance(active_3[0], ActionEvent)
    assert active_3[0].phase == "started"
    assert active_3[0].action.kind == "command"
    assert active_3[0].action.title == "run_command"

    done_3 = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 4,
                    "state": "DONE",
                    "tool_info": {"output": "ok\n"},
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(done_3) == 1
    assert isinstance(done_3[0], ActionEvent)
    assert done_3[0].phase == "completed"
    assert done_3[0].ok is True
    assert done_3[0].action.kind == "command"
    assert done_3[0].action.title == "run_command"
    assert done_3[0].action.detail["name"] == "run_command"
    assert done_3[0].action.detail["output"] == "ok\n"

    # Guardrails: whitespace-only tool_name or explicit non-tool step_type are NOT tool steps
    for ignored_update in (
        {"step_index": 5, "state": "ACTIVE", "tool_name": "   "},
        {
            "step_index": 6,
            "state": "DONE",
            "step_type": "user_input",
            "tool_name": "run_command",
        },
        {
            "step_index": 7,
            "state": "DONE",
            "step_type": "checkpoint",
            "tool_name": "run_command",
        },
        {
            "step_index": 8,
            "state": "DONE",
            "step_type": "agent_response",
            "tool_name": "run_command",
        },
    ):
        assert (
            translate_agy_event(
                _decode({"event": "step_update", "step_update": ignored_update}),
                title="agy",
                state=state,
                factory=state.factory,
            )
            == []
        )

    # Trimmed non-empty tool_name is normalized cleanly
    trimmed = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 9,
                    "state": "ACTIVE",
                    "tool_name": "  run_command  ",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(trimmed) == 1
    assert isinstance(trimmed[0], ActionEvent)
    assert trimmed[0].action.kind == "command"
    assert trimmed[0].action.title == "run_command"


@pytest.mark.anyio
async def test_run_subprocess_first_seen_sparse_tool_name_updates(
    tmp_path: Path,
) -> None:
    # R3-F1 subprocess: verify all three sparse tool_name patterns end-to-end via AgyRunner.run()
    agy_path = tmp_path / "agy_sparse_tool_name"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "for item in [\n"
        "    {'event': 'init', 'conversation_id': 'conv-sparse', 'init': {'cwd': '.'}},\n"
        "    {'event': 'step_update', 'step_update': {'step_index': 2, 'state': 'ACTIVE', 'tool_name': 'run_command'}},\n"
        "    {'event': 'step_update', 'step_update': {'step_index': 2, 'state': 'DONE', 'tool_name': 'run_command', 'duration_seconds': 1.0}},\n"
        "    {'event': 'step_update', 'step_update': {'step_index': 3, 'state': 'DONE', 'tool_name': 'run_command'}},\n"
        "    {'event': 'step_update', 'step_update': {'step_index': 4, 'state': 'ACTIVE', 'tool_name': 'run_command'}},\n"
        "    {'event': 'step_update', 'step_update': {'step_index': 4, 'state': 'DONE', 'tool_info': {'output': 'ok\\n'}}},\n"
        "    {'event': 'result', 'result': {'conversation_id': 'conv-sparse', 'status': 'SUCCESS', 'response': 'all done'}},\n"
        "]:\n"
        "    print(json.dumps(item), flush=True)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", None)]
    expected_token = ResumeToken(engine=ENGINE, value="conv-sparse")

    assert len(events) == 8
    assert isinstance(events[0], StartedEvent)
    assert events[0].resume == expected_token

    action_events = [evt for evt in events if isinstance(evt, ActionEvent)]
    assert len(action_events) == 6
    assert [
        (evt.action.id, evt.phase, evt.action.kind, evt.action.title)
        for evt in action_events
    ] == [
        ("agy.step.2", "started", "command", "run_command"),
        ("agy.step.2", "completed", "command", "run_command"),
        ("agy.step.3", "started", "command", "run_command"),
        ("agy.step.3", "completed", "command", "run_command"),
        ("agy.step.4", "started", "command", "run_command"),
        ("agy.step.4", "completed", "command", "run_command"),
    ]
    assert action_events[1].ok is True
    assert action_events[1].action.detail["duration_seconds"] == 1.0
    assert action_events[3].ok is True
    assert action_events[5].ok is True
    assert action_events[5].action.detail["output"] == "ok\n"

    completed = events[-1]
    assert isinstance(completed, CompletedEvent)
    assert completed.ok is True
    assert completed.resume == expected_token
    assert completed.answer == "all done"


@pytest.mark.anyio
async def test_empty_id_success_after_init_on_fresh_run(tmp_path: Path) -> None:
    # R3-T1: init("conv-A") -> result(conversation_id="", status="SUCCESS", response="done") on a fresh run
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    state = AgyStreamState()
    unit_events: list[TakopiEvent] = []
    for raw in (
        {"event": "init", "conversation_id": "conv-A"},
        {
            "event": "result",
            "result": {
                "conversation_id": "",
                "status": "SUCCESS",
                "response": "done",
            },
        },
    ):
        unit_events.extend(
            translate_agy_event(
                _decode(raw),
                title="agy",
                state=state,
                factory=state.factory,
            )
        )

    assert len(unit_events) == 2
    assert isinstance(unit_events[0], StartedEvent)
    assert unit_events[0].resume == token_a
    assert isinstance(unit_events[1], CompletedEvent)
    assert unit_events[1].ok is True
    assert unit_events[1].resume == token_a
    assert unit_events[1].answer == "done"
    assert unit_events[1].error is None

    agy_path = tmp_path / "agy_init_then_empty_id_success"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "_ = sys.stdin.readline()\n"
        "print(json.dumps({'event': 'init', 'conversation_id': 'conv-A', 'init': {'cwd': '.'}}), flush=True)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': '', 'status': 'SUCCESS', 'response': 'done'}}), flush=True)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    sub_events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", None)]
    assert len(sub_events) == 2
    assert isinstance(sub_events[0], StartedEvent)
    assert sub_events[0].resume == token_a
    assert isinstance(sub_events[1], CompletedEvent)
    assert sub_events[1].ok is True
    assert sub_events[1].resume == token_a
    assert sub_events[1].answer == "done"
    assert sub_events[1].error is None


def test_translate_bare_done_and_duplicate_done_preserve_progress_tracker() -> None:
    # R3-T2: ACTIVE(run_command, ls -la) -> bare DONE(step_index, state only) -> duplicate DONE(step_type="tool")
    state = AgyStreamState()
    tracker = ProgressTracker(engine=ENGINE)

    ev_start = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 7,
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
    assert len(ev_start) == 1
    assert isinstance(ev_start[0], ActionEvent)
    assert ev_start[0].phase == "started"
    assert ev_start[0].action.kind == "command"
    assert ev_start[0].action.title == "ls -la"
    for evt in ev_start:
        tracker.note_event(evt)

    ev_bare_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 7,
                    "state": "DONE",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert len(ev_bare_done) == 1
    assert isinstance(ev_bare_done[0], ActionEvent)
    assert ev_bare_done[0].phase == "completed"
    assert ev_bare_done[0].ok is True
    assert ev_bare_done[0].action.id == "agy.step.7"
    assert ev_bare_done[0].action.kind == "command"
    assert ev_bare_done[0].action.title == "ls -la"
    for evt in ev_bare_done:
        tracker.note_event(evt)

    ev_dup_done = translate_agy_event(
        _decode(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 7,
                    "state": "DONE",
                    "step_type": "tool",
                },
            }
        ),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert ev_dup_done == []
    for evt in ev_dup_done:
        tracker.note_event(evt)

    assert "agy.step.7" not in state.pending_actions
    assert "agy.step.7" in state.completed_actions

    snap = tracker.snapshot()
    assert snap.action_count == 1
    assert len(snap.actions) == 1
    assert snap.actions[0].action.id == "agy.step.7"
    assert snap.actions[0].action.kind == "command"
    assert snap.actions[0].action.title == "ls -la"
    assert snap.actions[0].phase == "completed"
    assert snap.actions[0].completed is True
    assert snap.actions[0].ok is True
