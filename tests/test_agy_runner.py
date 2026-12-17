from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import anyio
import msgspec
import pytest

import takopi.runners.agy as agy_runner
from takopi.config import ConfigError
from takopi.model import ActionEvent, CompletedEvent, ResumeToken, StartedEvent
from takopi.runners.agy import (
    ENGINE,
    AgyRunner,
    AgyStreamState,
    translate_agy_event,
)
from takopi.schemas import agy as agy_schema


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

    with pytest.raises(RuntimeError, match="resume token is for engine"):
        runner.format_resume(ResumeToken(engine="claude", value="sid"))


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

    slash_enabled = AgyRunner(agy_cmd="agy", disable_slash_commands=False)
    assert "--disable-slash-commands" not in slash_enabled.build_args(
        "hi", None, state=state
    )


def test_translate_success_fixture() -> None:
    state = AgyStreamState()
    events = []
    for event in _load_fixture("agy_stream_success.jsonl"):
        events.extend(
            translate_agy_event(
                event,
                title="agy",
                state=state,
                factory=state.factory,
            )
        )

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
        {"path": "notes.md", "kind": "update"}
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
    assert completed.answer == "Updated notes.md successfully."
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
    assert failed_tool.action.detail["error"] == "permission denied in headless mode"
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

    # DONE without prior ACTIVE emits action_completed directly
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
    assert len(orphan_done) == 1
    assert isinstance(orphan_done[0], ActionEvent)
    assert orphan_done[0].phase == "completed"
    assert orphan_done[0].action.id == "agy.step.99"
    assert orphan_done[0].action.kind == "command"
    assert orphan_done[0].ok is True

    # Non-SUCCESS status without explicit error string formats fallback message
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
    assert len(canceled) == 1
    assert isinstance(canceled[0], CompletedEvent)
    assert canceled[0].ok is False
    assert canceled[0].error == "agy run failed (canceled)"

    # Result with missing status falls back to generic error
    unknown_status = translate_agy_event(
        _decode({"event": "result", "result": {"conversation_id": "c1"}}),
        title="agy",
        state=state,
        factory=state.factory,
    )
    assert isinstance(unknown_status[0], CompletedEvent)
    assert unknown_status[0].error == "agy run failed"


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
    gate = anyio.Event()
    in_flight = 0
    max_in_flight = 0

    async def run_stub(*_args, **_kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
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
    async with anyio.create_task_group() as tg:
        tg.start_soon(drain, "a", token)
        tg.start_soon(drain, "b", token)
        await anyio.sleep(0)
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
    resume_value: str | None = None
    new_done = anyio.Event()

    async def run_new() -> None:
        nonlocal resume_value
        async for event in runner.run("hello", None):
            if isinstance(event, StartedEvent):
                resume_value = event.resume.value
                session_started.set()
        new_done.set()

    async def run_resume() -> None:
        assert resume_value is not None
        async for _event in runner.run(
            "resume", ResumeToken(engine=ENGINE, value=resume_value)
        ):
            pass

    async with anyio.create_task_group() as tg:
        tg.start_soon(run_new)
        await session_started.wait()

        tg.start_soon(run_resume)
        await anyio.sleep(0.01)

        assert not resume_marker.exists()

        gate_path.write_text("go", encoding="utf-8")
        await new_done.wait()

        with anyio.fail_after(2):
            while not resume_marker.exists():
                await anyio.sleep(0.001)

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
    events = [evt async for evt in runner.run("hi", None)]

    assert len(events) == 1
    assert isinstance(events[0], CompletedEvent)
    assert events[0].ok is False
    assert events[0].resume is None
    assert events[0].error == "unknown model"
