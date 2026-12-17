from __future__ import annotations

import json
from collections.abc import Iterable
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


def _init(conversation_id: str, init: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"event": "init", "conversation_id": conversation_id}
    if init is not None:
        payload["init"] = init
    return payload


def _step(
    step_index: int,
    *,
    state: str | None = None,
    step_type: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {"step_index": step_index}
    if state is not None:
        body["state"] = state
    if step_type is not None:
        body["step_type"] = step_type
    body.update(fields)
    return {"event": "step_update", "step_update": body}


def _tool_step(
    step_index: int,
    tool_name: str,
    parameters: dict[str, Any] | None = None,
    *,
    state: str = "ACTIVE",
    step_type: str | None = "tool",
    output: Any = None,
    error: Any = None,
    **fields: Any,
) -> dict[str, Any]:
    tool_info: dict[str, Any] = {"name": tool_name}
    if parameters is not None:
        tool_info["parameters"] = parameters
    if output is not None:
        tool_info["output"] = output
    if error is not None:
        tool_info["error"] = error
    return _step(
        step_index,
        state=state,
        step_type=step_type,
        tool_name=tool_name,
        tool_info=tool_info,
        **fields,
    )


def _result(
    conversation_id: str, status: str | None = None, **fields: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {"conversation_id": conversation_id}
    if status is not None:
        body["status"] = status
    body.update(fields)
    return {"event": "result", "result": body}


def _tx(
    state: AgyStreamState,
    event: agy_schema.AgyEvent | dict[str, Any],
    *,
    title: str = "agy",
    resume: ResumeToken | None = None,
    found_session: ResumeToken | None = None,
) -> list[TakopiEvent]:
    if isinstance(
        event,
        (agy_schema.InitEvent, agy_schema.StepUpdateEvent, agy_schema.ResultEvent),
    ):
        decoded: agy_schema.AgyEvent = event
    else:
        decoded = _decode(event)
    return translate_agy_event(
        decoded,
        title=title,
        state=state,
        factory=state.factory,
        resume=resume,
        found_session=found_session,
    )


def _tx_all(
    state: AgyStreamState,
    events: Iterable[agy_schema.AgyEvent | dict[str, Any]],
    *,
    title: str = "agy",
    resume: ResumeToken | None = None,
    found_session: ResumeToken | None = None,
) -> list[TakopiEvent]:
    out: list[TakopiEvent] = []
    for event in events:
        out.extend(
            _tx(state, event, title=title, resume=resume, found_session=found_session)
        )
    return out


def _write_fake_agy(
    tmp_path: Path,
    name: str,
    events: list[dict[str, Any]],
    *,
    exit_code: int = 0,
) -> Path:
    path = tmp_path / name
    lines = [
        "#!/usr/bin/env python3",
        "import json, sys",
        "_ = sys.stdin.readline()",
        f"for item in {events!r}:",
        "    print(json.dumps(item), flush=True)",
    ]
    if exit_code:
        lines.append(f"sys.exit({exit_code})")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class _ObservedLock:
    def __init__(
        self,
        inner: anyio.Semaphore,
        waiting: anyio.Event,
        acquired: anyio.Event,
    ) -> None:
        self._inner = inner
        self._waiting = waiting
        self._acquired = acquired

    async def acquire(self) -> None:
        await self._inner.acquire()

    def release(self) -> None:
        self._inner.release()

    async def __aenter__(self) -> None:
        self._waiting.set()
        await self._inner.acquire()
        self._acquired.set()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._inner.release()


async def _run_gated_lock_race(
    runner: AgyRunner,
    monkeypatch: pytest.MonkeyPatch,
    *,
    gate_path: Path,
    expected_token: ResumeToken,
    first_prompt: str,
    second_prompt: str,
    resume_marker: Path | None = None,
) -> tuple[list[TakopiEvent], list[TakopiEvent]]:
    started_ev = anyio.Event()
    allow_advance = anyio.Event()
    resume_waiting = anyio.Event()
    resume_acquired = anyio.Event()
    first_done = anyio.Event()
    second_done = anyio.Event()
    first_events: list[TakopiEvent] = []
    second_events: list[TakopiEvent] = []

    orig_lock_for = runner.lock_for
    monkeypatch.setattr(
        runner,
        "lock_for",
        lambda tok: _ObservedLock(orig_lock_for(tok), resume_waiting, resume_acquired),
    )

    async def run_first() -> None:
        async for evt in runner.run(first_prompt, None):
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
            [evt async for evt in runner.run(second_prompt, expected_token)]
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
            if resume_marker is not None:
                assert not resume_marker.exists()

            allow_advance.set()
            await checkpoint()
            assert not resume_acquired.is_set()
            if resume_marker is not None:
                assert not resume_marker.exists()

            gate_path.write_text("go", encoding="utf-8")
            await first_done.wait()
            await resume_acquired.wait()
            await second_done.wait()

    return first_events, second_events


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

    for text in (
        "agy\n--resume A",
        "agy\r\n--resume A",
        "agy --resume\ncontinue",
        "agy --resume\n\nWhy?",
        "agy --conversation\nconv-1",
        "agy -r\r\nconv-1",
        "please run agy --resume conv-1 now",
        "agy --resume conv-1 extra",
    ):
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
    reply = "Earlier reply\n`codex resume thread-123`"
    codex_token = ResumeToken(engine="codex", value="thread-123")
    assert (
        router.resolve_resume(text="agy --resume\ncontinue", reply_text=reply)
        == codex_token
    )
    assert (
        router.resolve_resume(text="agy\n--resume A", reply_text=reply) == codex_token
    )
    assert router.resolve_resume(
        text="AGY --RESUME aBc-123", reply_text=None
    ) == ResumeToken(engine=ENGINE, value="aBc-123")


def test_build_runner_uses_shutil_which(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_build_runner_full_config_and_reasoning_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
            {"effort": "max", "reasoning": "low", "print_timeout": "2m"},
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

    assert runner.build_args("/model", token, state=state) == [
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

    for timeout_value in ("90s", "0s"):
        t_runner = AgyRunner(agy_cmd="agy", print_timeout=timeout_value)
        t_args = t_runner.build_args("hi", None, state=t_runner.new_state("hi", None))
        assert "--resume" not in t_args
        assert t_args[t_args.index("--print-timeout") + 1] == timeout_value

    slash_enabled = AgyRunner(agy_cmd="agy", disable_slash_commands=False)
    assert "--disable-slash-commands" not in slash_enabled.build_args(
        "hi", None, state=state
    )


def test_translate_success_fixture() -> None:
    state = AgyStreamState()
    base_token = set_run_base_dir(Path("/workspace/repo"))
    try:
        events = _tx_all(state, _load_fixture("agy_stream_success.jsonl"))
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
    events = _tx_all(state, _load_fixture("agy_stream_error.jsonl"))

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

    out_new = _tx_all(AgyStreamState(), fixture_events)
    assert len(out_new) == 1
    assert isinstance(out_new[0], CompletedEvent)
    assert out_new[0].ok is False
    assert out_new[0].resume is None
    assert out_new[0].error is not None
    assert "invalid model selection" in out_new[0].error

    prev_token = ResumeToken(engine=ENGINE, value="existing-conv")
    out_resumed = _tx_all(AgyStreamState(), fixture_events, resume=prev_token)
    assert len(out_resumed) == 1
    assert isinstance(out_resumed[0], CompletedEvent)
    assert out_resumed[0].ok is False
    assert out_resumed[0].resume == prev_token


def test_translate_text_delta_fallback_and_multi_step() -> None:
    state = AgyStreamState()
    translated = _tx_all(
        state,
        [
            _init("conv-1"),
            _step(
                1, state="ACTIVE", step_type="agent_response", text_delta="first draft"
            ),
            _step(2, state="ACTIVE", step_type="agent_response", text_delta="Hello "),
            _step(2, state="DONE", step_type="agent_response", text_delta="world!"),
            _step(3, state="DONE", step_type="agent_response"),
            _result("conv-1", "SUCCESS", response=""),
        ],
    )
    completed = next(evt for evt in translated if isinstance(evt, CompletedEvent))
    assert completed.ok is True
    assert completed.answer == "Hello world!"


def test_translate_tool_normalization_and_edge_cases() -> None:
    state = AgyStreamState()

    assert _tx(state, _init("")) == []

    tool_cases: list[tuple[dict[str, Any], str, str]] = [
        (_tool_step(1, "edit_file", {"Path": "a.py"}), "file_change", "a.py"),
        (_tool_step(2, "write_file", {}), "file_change", "write_file"),
        (_tool_step(3, "view_file", {}), "tool", "read"),
        (_tool_step(4, "find_by_name", {"Pattern": "*.py"}), "tool", "find: *.py"),
        (_tool_step(5, "find_by_name", {}), "tool", "find"),
        (
            _tool_step(6, "grep_search", {"Query": "AgyRunner"}),
            "tool",
            "grep: AgyRunner",
        ),
        (_tool_step(7, "grep_search", {}), "tool", "grep"),
        (_tool_step(8, "list_dir", {"DirectoryPath": "src"}), "tool", "ls: `src`"),
        (_tool_step(9, "list_dir", {}), "tool", "ls"),
        (
            _tool_step(10, "read_url_content", {"Url": "https://example.com"}),
            "web_search",
            "https://example.com",
        ),
        (_tool_step(11, "ask_question", {}), "note", "ask user"),
        (_tool_step(12, "custom_mcp_tool", {"x": 1}), "tool", "custom_mcp_tool"),
        (
            _step(
                13,
                state="ACTIVE",
                step_type="tool",
                tool_name="custom_worker",
                subagent_info={"role": "reviewer"},
            ),
            "subagent",
            "reviewer",
        ),
    ]

    for event_dict, expected_kind, expected_title in tool_cases:
        out = _tx(state, event_dict)
        assert len(out) == 1
        assert isinstance(out[0], ActionEvent)
        assert out[0].phase == "started"
        assert out[0].action.kind == expected_kind
        assert out[0].action.title == expected_title

    # Duplicate identical ACTIVE is deduplicated
    assert _tx(state, tool_cases[0][0]) == []

    # ACTIVE with new info emits updated
    upd = _tx(
        state,
        _step(
            13,
            state="ACTIVE",
            step_type="tool",
            tool_name="custom_worker",
            subagent_info={"role": "reviewer", "prompt": "check diff"},
        ),
    )
    assert len(upd) == 1
    assert isinstance(upd[0], ActionEvent)
    assert upd[0].phase == "updated"
    assert upd[0].action.title == "reviewer: check diff"

    # DONE without repeating parameters preserves pending title & catches subagent error
    done_sub = _tx(
        state,
        _step(
            13,
            state="DONE",
            step_type="tool",
            tool_name="custom_worker",
            subagent_info={"role": "reviewer", "error": "subagent failed"},
        ),
    )
    assert len(done_sub) == 1
    assert isinstance(done_sub[0], ActionEvent)
    assert done_sub[0].phase == "completed"
    assert done_sub[0].ok is False
    assert done_sub[0].action.title == "reviewer: check diff"
    assert done_sub[0].message == "subagent failed"

    # DONE without prior ACTIVE emits action_started followed immediately by action_completed
    orphan_done = _tx(
        state,
        _tool_step(
            99, "run_command", {"CommandLine": "echo hi"}, state="DONE", output="hi"
        ),
    )
    assert len(orphan_done) == 2
    assert isinstance(orphan_done[0], ActionEvent)
    assert isinstance(orphan_done[1], ActionEvent)
    assert orphan_done[0].phase == "started"
    assert orphan_done[1].phase == "completed"
    assert orphan_done[1].ok is True
    for evt in (orphan_done[0], orphan_done[1]):
        assert evt.action.id == "agy.step.99"
        assert evt.action.kind == "command"
        assert evt.action.title == "echo hi"

    # Non-SUCCESS status without explicit error string formats fallback message
    canceled = _tx(state, _result("c1", "CANCELED"))
    assert len(canceled) == 2
    assert isinstance(canceled[0], StartedEvent)
    assert canceled[0].resume == ResumeToken(engine=ENGINE, value="c1")
    assert isinstance(canceled[1], CompletedEvent)
    assert canceled[1].ok is False
    assert canceled[1].resume == canceled[0].resume
    assert canceled[1].error == "agy run failed (canceled)"

    # Result with missing status falls back to generic error
    unknown_status = _tx(state, _result("c1"))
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
    out = _tx(
        AgyStreamState(),
        _tool_step(
            5, "run_command", {"CommandLine": "false"}, state="DONE", error=raw_error
        ),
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
    ev1 = _tx(
        state,
        _step(
            1,
            state="ACTIVE",
            step_type="tool",
            tool_name="invoke_subagent",
            subagent_info={
                "subagents": [
                    {
                        "type_name": "explorer",
                        "role": "researcher",
                        "initial_prompt": "Map routes",
                    }
                ]
            },
        ),
    )
    assert len(ev1) == 1 and isinstance(ev1[0], ActionEvent)
    assert ev1[0].action.kind == "subagent"
    assert ev1[0].action.title == "researcher: Map routes"

    # parameters["Subagents"] only (no subagent_info)
    ev2 = _tx(
        state,
        _tool_step(
            2,
            "invoke_subagent",
            {"Subagents": [{"TypeName": "reviewer", "InitialPrompt": "Audit diff"}]},
        ),
    )
    assert len(ev2) == 1 and isinstance(ev2[0], ActionEvent)
    assert ev2[0].action.kind == "subagent"
    assert ev2[0].action.title == "reviewer: Audit diff"

    # Multiple nested subagents produce a concise summary
    ev3 = _tx(
        state,
        _step(
            3,
            state="ACTIVE",
            step_type="tool",
            tool_name="invoke_subagent",
            subagent_info={
                "subagents": [
                    {"type_name": "researcher", "initial_prompt": "Inspect schemas"},
                    {"type_name": "tester", "initial_prompt": "Run tests"},
                ]
            },
        ),
    )
    assert len(ev3) == 1 and isinstance(ev3[0], ActionEvent)
    assert ev3[0].action.kind == "subagent"
    assert ev3[0].action.title == "researcher: Inspect schemas (+1 more)"

    # Sparse DONE preserves nested subagent identity and captures nested error
    ev3_done = _tx(
        state,
        _step(
            3,
            state="DONE",
            step_type="tool",
            subagent_info={
                "subagents": [
                    {"status": "DONE"},
                    {
                        "status": "ERROR",
                        "error": {"type": "CRASH", "message": "subagent crashed"},
                    },
                ]
            },
        ),
    )
    assert len(ev3_done) == 1 and isinstance(ev3_done[0], ActionEvent)
    assert ev3_done[0].phase == "completed"
    assert ev3_done[0].action.title == "researcher: Inspect schemas (+1 more)"
    assert ev3_done[0].ok is False
    assert ev3_done[0].message == "subagent crashed"
    assert ev3_done[0].action.detail["error_type"] == "CRASH"

    # Output-only DONE omitting subagent_info preserves nested subagent title
    ev1_done = _tx(
        state,
        _step(1, state="DONE", step_type="tool", tool_info={"output": "routes mapped"}),
    )
    assert len(ev1_done) == 1 and isinstance(ev1_done[0], ActionEvent)
    assert ev1_done[0].phase == "completed"
    assert ev1_done[0].ok is True
    assert ev1_done[0].action.kind == "subagent"
    assert ev1_done[0].action.title == "researcher: Map routes"
    assert ev1_done[0].action.detail["output"] == "routes mapped"

    # Nested subagent DONE carrying a plain string error produces ok=False with error message
    ev4_start = _tx(
        state,
        _step(
            4,
            state="ACTIVE",
            step_type="tool",
            tool_name="invoke_subagent",
            subagent_info={
                "subagents": [{"role": "researcher", "initial_prompt": "Check logs"}]
            },
        ),
    )
    assert len(ev4_start) == 1
    ev4_done = _tx(
        state,
        _step(
            4,
            state="DONE",
            step_type="tool",
            subagent_info={"subagents": [{"error": "timeout"}]},
        ),
    )
    assert len(ev4_done) == 1 and isinstance(ev4_done[0], ActionEvent)
    assert ev4_done[0].phase == "completed"
    assert ev4_done[0].ok is False
    assert ev4_done[0].action.title == "researcher: Check logs"
    assert ev4_done[0].message == "timeout"
    assert ev4_done[0].action.detail["error"] == "timeout"
    assert ev4_done[0].action.detail.get("error_type") is None


def test_translate_sparse_tool_updates_preserve_identity() -> None:
    state = AgyStreamState()

    # ACTIVE(name+params) -> ACTIVE(no name/params) -> DONE(output only)
    started = _tx(state, _tool_step(1, "run_command", {"CommandLine": "ls -la"}))
    assert len(started) == 1 and isinstance(started[0], ActionEvent)
    assert started[0].action.kind == "command"
    assert started[0].action.title == "ls -la"

    assert _tx(state, _step(1, state="ACTIVE", step_type="tool")) == []
    assert state.pending_actions["agy.step.1"].kind == "command"
    assert state.pending_actions["agy.step.1"].title == "ls -la"

    sparse_done = _tx(
        state,
        _step(1, state="DONE", step_type="tool", tool_info={"output": "README.md\n"}),
    )
    assert len(sparse_done) == 1 and isinstance(sparse_done[0], ActionEvent)
    assert sparse_done[0].phase == "completed"
    assert sparse_done[0].ok is True
    assert sparse_done[0].action.kind == "command"
    assert sparse_done[0].action.title == "ls -la"
    assert sparse_done[0].action.detail["name"] == "run_command"
    assert sparse_done[0].action.detail["input"] == {"CommandLine": "ls -la"}
    assert sparse_done[0].action.detail["output"] == "README.md\n"

    # ACTIVE(name only) -> DONE(no name, params+output)
    started2 = _tx(
        state, _step(2, state="ACTIVE", step_type="tool", tool_name="run_command")
    )
    assert len(started2) == 1 and isinstance(started2[0], ActionEvent)
    assert started2[0].action.kind == "command"
    assert started2[0].action.title == "run_command"

    refined_done = _tx(
        state,
        _step(
            2,
            state="DONE",
            step_type="tool",
            tool_info={"parameters": {"CommandLine": "pwd"}, "output": "/workspace\n"},
        ),
    )
    assert len(refined_done) == 1 and isinstance(refined_done[0], ActionEvent)
    assert refined_done[0].phase == "completed"
    assert refined_done[0].ok is True
    assert refined_done[0].action.kind == "command"
    assert refined_done[0].action.title == "pwd"
    assert refined_done[0].action.detail["name"] == "run_command"
    assert refined_done[0].action.detail["output"] == "/workspace\n"


def test_translate_duplicate_done_metadata_sparse_pending_and_param_merging() -> None:
    state = AgyStreamState()

    # Failed DONE followed by sparse or full duplicate DONE emits nothing
    assert len(_tx(state, _tool_step(1, "run_command", {"CommandLine": "false"}))) == 1
    fail_done = _tx(
        state,
        _tool_step(
            1,
            "run_command",
            state="DONE",
            error={"type": "EXIT_ERROR", "message": "exit status 1"},
        ),
    )
    assert len(fail_done) == 1 and isinstance(fail_done[0], ActionEvent)
    assert fail_done[0].phase == "completed"
    assert fail_done[0].ok is False
    assert fail_done[0].message == "exit status 1"

    assert (
        _tx(state, _step(1, state="DONE", step_type="tool", duration_seconds=1.5)) == []
    )
    assert (
        _tx(state, _tool_step(1, "run_command", state="DONE", output="ignored")) == []
    )
    assert "agy.step.1" not in state.pending_actions

    # Metadata-sparse ACTIVE/DONE (omitting step_type/tool_info) updates & completes pending step
    start_sparse = _tx(
        state, _tool_step(2, "run_command", {"CommandLine": "git status"})
    )
    assert len(start_sparse) == 1 and isinstance(start_sparse[0], ActionEvent)
    assert start_sparse[0].action.title == "git status"

    assert _tx(state, _step(2, state="ACTIVE", tool_name="run_command")) == []
    assert state.pending_actions["agy.step.2"].title == "git status"

    sparse_done = _tx(
        state, _step(2, state="DONE", tool_name="run_command", duration_seconds=1.0)
    )
    assert len(sparse_done) == 1 and isinstance(sparse_done[0], ActionEvent)
    assert sparse_done[0].phase == "completed"
    assert sparse_done[0].ok is True
    assert sparse_done[0].action.kind == "command"
    assert sparse_done[0].action.title == "git status"
    assert sparse_done[0].action.detail["input"] == {"CommandLine": "git status"}
    assert sparse_done[0].action.detail["duration_seconds"] == 1.0
    assert "agy.step.2" not in state.pending_actions

    # Partial tool parameter merging across overlapping non-empty dicts
    merge_start = _tx(
        state,
        _tool_step(3, "run_command", {"CommandLine": "ls", "Cwd": "/workspace"}),
    )
    assert len(merge_start) == 1 and isinstance(merge_start[0], ActionEvent)
    assert merge_start[0].action.title == "ls"

    merge_add = _tx(
        state,
        _step(
            3,
            state="ACTIVE",
            step_type="tool",
            tool_info={"parameters": {"WaitMsBeforeAsync": 500}},
        ),
    )
    assert len(merge_add) == 1 and isinstance(merge_add[0], ActionEvent)
    assert merge_add[0].phase == "updated"
    assert merge_add[0].action.title == "ls"
    assert merge_add[0].action.detail["input"] == {
        "CommandLine": "ls",
        "Cwd": "/workspace",
        "WaitMsBeforeAsync": 500,
    }

    merge_replace = _tx(
        state,
        _step(
            3,
            state="ACTIVE",
            step_type="tool",
            tool_info={"parameters": {"CommandLine": "pwd"}},
        ),
    )
    assert len(merge_replace) == 1 and isinstance(merge_replace[0], ActionEvent)
    assert merge_replace[0].phase == "updated"
    assert merge_replace[0].action.title == "pwd"
    assert merge_replace[0].action.detail["input"] == {
        "CommandLine": "pwd",
        "Cwd": "/workspace",
        "WaitMsBeforeAsync": 500,
    }

    merge_done = _tx(
        state,
        _step(
            3,
            state="DONE",
            step_type="tool",
            tool_info={
                "parameters": {"WaitMsBeforeAsync": 1000},
                "output": "/workspace\n",
            },
        ),
    )
    assert len(merge_done) == 1 and isinstance(merge_done[0], ActionEvent)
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
    translated = _tx_all(
        AgyStreamState(),
        [
            _init("conv-err"),
            _step(
                1,
                state="ACTIVE",
                step_type="agent_response",
                conversation_id="conv-err",
                text_delta="Partial ",
            ),
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-err",
                text_delta="answer.",
            ),
            _result("conv-err", "ERROR", response="", error="rate limit exceeded"),
        ],
    )
    completed = next(evt for evt in translated if isinstance(evt, CompletedEvent))
    assert completed.ok is False
    assert completed.answer == "Partial answer."
    assert completed.error == "rate limit exceeded"

    # Non-empty error result.response takes precedence over streamed draft
    translated_both = _tx_all(
        AgyStreamState(),
        [
            _init("conv-err-2"),
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-err-2",
                text_delta="draft",
            ),
            _result(
                "conv-err-2",
                "ERROR",
                response="partial answer",
                error="upstream failure",
            ),
        ],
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
    ev_init = _tx(state_ok, _init("conv-A"))
    assert len(ev_init) == 1 and isinstance(ev_init[0], StartedEvent)
    token_a = ev_init[0].resume

    assert (
        _tx(
            state_ok,
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-A",
                text_delta="conv-A partial",
            ),
            found_session=token_a,
        )
        == []
    )

    ev_res_ok = _tx(
        state_ok,
        _result(
            "conv-B",
            "SUCCESS",
            response="PRIVATE B RESPONSE",
            duration_seconds=3.5,
            num_turns=2,
            usage={"input_tokens": 100, "total_tokens": 150},
        ),
        found_session=token_a,
    )
    assert len(ev_res_ok) == 1 and isinstance(ev_res_ok[0], CompletedEvent)
    assert ev_res_ok[0].resume == token_a
    assert ev_res_ok[0].ok is False
    assert ev_res_ok[0].answer == "conv-A partial"
    assert ev_res_ok[0].usage is None
    assert ev_res_ok[0].error is not None
    assert "conv-B" in ev_res_ok[0].error and "conv-A" in ev_res_ok[0].error

    # Conflicting ERROR result discards foreign response/usage & preserves error detail
    state_err = AgyStreamState()
    _tx(state_err, _init("conv-A"))
    ev_res_err = _tx(
        state_err,
        _result(
            "conv-B",
            "ERROR",
            response="FOREIGN ERROR TEXT",
            error="upstream timeout",
            duration_seconds=1.0,
            usage={"total_tokens": 50},
        ),
        found_session=token_a,
    )
    assert len(ev_res_err) == 1 and isinstance(ev_res_err[0], CompletedEvent)
    assert ev_res_err[0].resume == token_a
    assert ev_res_err[0].ok is False
    assert ev_res_err[0].answer == ""
    assert ev_res_err[0].usage is None
    assert ev_res_err[0].error is not None
    assert "conv-B" in ev_res_err[0].error
    assert "conv-A" in ev_res_err[0].error
    assert "upstream timeout" in ev_res_err[0].error

    # Standalone translate_agy_event relying purely on shared state & factory
    state_shared = AgyStreamState()
    shared_events = _tx_all(
        state_shared,
        [
            _init("conv-A"),
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-A",
                text_delta="local reply",
            ),
            _step(
                2,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-B",
                text_delta="foreign leak",
            ),
            _tool_step(
                3, "run_command", {"CommandLine": "whoami"}, conversation_id="conv-B"
            ),
            _result(
                "conv-B",
                "SUCCESS",
                response="FOREIGN SECRET",
                duration_seconds=2.0,
                num_turns=1,
                usage={"total_tokens": 999},
            ),
        ],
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
    assert "conv-B" in shared_events[1].error and "conv-A" in shared_events[1].error
    assert not state_shared.pending_actions


def test_translate_foreign_step_updates_ignored() -> None:
    state = AgyStreamState()
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    assert len(_tx(state, _init("conv-A"))) == 1

    # Foreign agent_response does not leak text_delta
    assert (
        _tx(
            state,
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-B",
                text_delta="foreign leak",
            ),
            found_session=token_a,
        )
        == []
    )
    assert state.last_assistant_text is None

    # Local tool step 2 started, then foreign tool step 2 ignored, then local step 2 DONE
    assert (
        len(
            _tx(
                state,
                _tool_step(
                    2, "run_command", {"CommandLine": "ls"}, conversation_id="conv-A"
                ),
                found_session=token_a,
            )
        )
        == 1
    )
    assert (
        _tx(
            state,
            _tool_step(
                2,
                "edit_file",
                {"Path": "hijack.py"},
                state="DONE",
                conversation_id="conv-B",
            ),
            found_session=token_a,
        )
        == []
    )
    assert state.pending_actions["agy.step.2"].kind == "command"
    assert state.pending_actions["agy.step.2"].title == "ls"

    local_done = _tx(
        state,
        _step(
            2,
            state="DONE",
            step_type="tool",
            conversation_id="conv-A",
            tool_info={"output": "ok"},
        ),
        found_session=token_a,
    )
    assert len(local_done) == 1 and isinstance(local_done[0], ActionEvent)
    assert local_done[0].action.kind == "command"
    assert local_done[0].action.title == "ls"

    res = _tx(state, _result("conv-A", "SUCCESS", response=""), found_session=token_a)
    assert len(res) == 1 and isinstance(res[0], CompletedEvent)
    assert res[0].answer == ""

    # Resumed session before init also ignores foreign step_update
    state_resumed = AgyStreamState()
    assert (
        _tx(
            state_resumed,
            _step(
                1,
                state="ACTIVE",
                step_type="tool",
                conversation_id="conv-B",
                tool_name="run_command",
            ),
            resume=token_a,
        )
        == []
    )
    assert state_resumed.found_session is None
    assert not state_resumed.pending_actions


def test_translate_late_session_id_emits_started_before_action_or_completed() -> None:
    state_step = AgyStreamState()
    assert _tx(state_step, _init("")) == []
    ev_step = _tx(
        state_step,
        _tool_step(
            1, "run_command", {"CommandLine": "echo hi"}, conversation_id="conv-late"
        ),
    )
    assert len(ev_step) == 2
    assert isinstance(ev_step[0], StartedEvent)
    assert ev_step[0].resume == ResumeToken(engine=ENGINE, value="conv-late")
    assert state_step.found_session == ev_step[0].resume
    assert isinstance(ev_step[1], ActionEvent)
    assert ev_step[1].phase == "started"

    # Subsequent init with same conversation_id does not emit a duplicate StartedEvent
    assert _tx(state_step, _init("conv-late"), found_session=ev_step[0].resume) == []

    # Missing init, result carries conversation_id
    ev_res = _tx(AgyStreamState(), _result("conv-res", "SUCCESS", response="done"))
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
            raw="{bad", line="{bad", error=msgspec.DecodeError("bad"), state=state
        )
        == []
    )
    non_decode_events = runner.decode_error_events(
        raw="x", line="x", error=ValueError("boom"), state=state
    )
    assert len(non_decode_events) == 1 and isinstance(non_decode_events[0], ActionEvent)
    assert runner.invalid_json_events(raw="x", line="x", state=state) == []

    for resume_arg, found_arg in ((None, token), (token, None)):
        proc_err = runner.process_error_events(
            2, resume=resume_arg, found_session=found_arg, state=state
        )
        assert len(proc_err) == 2
        assert isinstance(proc_err[0], ActionEvent)
        assert isinstance(proc_err[1], CompletedEvent)
        assert proc_err[1].ok is False
        assert proc_err[1].resume == token
        assert proc_err[1].answer == "partial"
        assert proc_err[1].error == "agy failed (rc=2)."

    end_no_session = runner.stream_end_events(
        resume=token, found_session=None, state=state
    )
    assert len(end_no_session) == 1 and isinstance(end_no_session[0], CompletedEvent)
    assert end_no_session[0].ok is False
    assert end_no_session[0].resume == token
    assert end_no_session[0].error == "agy finished but no conversation_id was captured"

    end_no_result = runner.stream_end_events(
        resume=None, found_session=token, state=state
    )
    assert len(end_no_result) == 1 and isinstance(end_no_result[0], CompletedEvent)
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
        "import json, os, sys, time\n"
        "gate, resume_marker, received_stdin, session_id = (\n"
        "    os.environ['AGY_TEST_GATE'],\n"
        "    os.environ['AGY_TEST_RESUME_MARKER'],\n"
        "    os.environ['AGY_TEST_STDIN'],\n"
        "    os.environ['AGY_TEST_SESSION_ID'],\n"
        ")\n"
        "with open(received_stdin, 'a', encoding='utf-8') as f:\n"
        "    f.write(sys.stdin.readline())\n"
        "    f.flush()\n"
        "init = {'event': 'init', 'conversation_id': session_id, 'init': {'cwd': '.', 'tools': [], 'permission_mode': 'auto'}}\n"
        "result = {'event': 'result', 'result': {'conversation_id': session_id, 'status': 'SUCCESS', 'response': 'ok', 'duration_seconds': 0.1, 'num_turns': 1}}\n"
        "print(json.dumps(init), flush=True)\n"
        "if '--resume' in sys.argv[1:]:\n"
        "    with open(resume_marker, 'w', encoding='utf-8') as f:\n"
        "        f.write('started')\n"
        "else:\n"
        "    while not os.path.exists(gate):\n"
        "        time.sleep(0.001)\n"
        "print(json.dumps(result), flush=True)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)

    monkeypatch.setenv("AGY_TEST_GATE", str(gate_path))
    monkeypatch.setenv("AGY_TEST_RESUME_MARKER", str(resume_marker))
    monkeypatch.setenv("AGY_TEST_STDIN", str(received_stdin))
    monkeypatch.setenv("AGY_TEST_SESSION_ID", session_id)

    expected_token = ResumeToken(engine=ENGINE, value=session_id)
    new_events, resume_events = await _run_gated_lock_race(
        AgyRunner(agy_cmd=str(agy_path)),
        monkeypatch,
        gate_path=gate_path,
        expected_token=expected_token,
        first_prompt="hello",
        second_prompt="resume",
        resume_marker=resume_marker,
    )
    assert resume_marker.exists()
    for evts in (new_events, resume_events):
        assert len(evts) == 2
        assert isinstance(evts[0], StartedEvent) and evts[0].resume == expected_token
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
    agy_path = _write_fake_agy(
        tmp_path,
        "agy",
        [
            _result(
                "",
                "ERROR",
                response="",
                error="unknown model",
                duration_seconds=0,
                num_turns=0,
            )
        ],
        exit_code=1,
    )
    runner = AgyRunner(agy_cmd=str(agy_path))

    fresh_events = [evt async for evt in runner.run("hi", None)]
    assert len(fresh_events) == 1 and isinstance(fresh_events[0], CompletedEvent)
    assert fresh_events[0].ok is False
    assert fresh_events[0].resume is None
    assert fresh_events[0].error == "unknown model"

    existing = ResumeToken(engine=ENGINE, value="existing-conv")
    resumed_events = [evt async for evt in runner.run("hi", existing)]
    assert len(resumed_events) == 1 and isinstance(resumed_events[0], CompletedEvent)
    assert resumed_events[0].ok is False
    assert resumed_events[0].resume == existing
    assert resumed_events[0].error == "unknown model"


@pytest.mark.anyio
async def test_run_resumed_process_error_before_init_preserves_resume(
    tmp_path: Path,
) -> None:
    agy_path = _write_fake_agy(tmp_path, "agy", [], exit_code=2)
    existing = ResumeToken(engine=ENGINE, value="existing-conv")
    events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", existing)]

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
    agy_path = _write_fake_agy(
        tmp_path,
        "agy",
        [
            _init("conv-A", {"cwd": "."}),
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-A",
                text_delta="conv-A partial",
            ),
            _step(
                2,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-B",
                text_delta="foreign",
            ),
            _tool_step(
                3, "run_command", {"CommandLine": "whoami"}, conversation_id="conv-B"
            ),
            _result(
                "conv-B",
                "SUCCESS",
                response="PRIVATE B RESPONSE",
                duration_seconds=2.5,
                num_turns=1,
                usage={"total_tokens": 999},
            ),
        ],
    )
    events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", None)]

    assert len(events) == 2
    assert isinstance(events[0], StartedEvent)
    assert events[0].resume == ResumeToken(engine=ENGINE, value="conv-A")
    assert isinstance(events[1], CompletedEvent)
    assert events[1].ok is False
    assert events[1].resume == events[0].resume
    assert events[1].answer == "conv-A partial"
    assert events[1].usage is None
    assert events[1].error is not None
    assert "conv-B" in events[1].error and "conv-A" in events[1].error


@pytest.mark.anyio
async def test_run_subprocess_late_session_id_captures_lock_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing init, session ID on step_update, then EOF without result -> preserves session ID
    eof_agy = _write_fake_agy(
        tmp_path,
        "agy_eof",
        [
            _init(""),
            _tool_step(
                1, "run_command", {"CommandLine": "ls"}, conversation_id="conv-eof"
            ),
        ],
    )
    eof_events = [evt async for evt in AgyRunner(agy_cmd=str(eof_agy)).run("hi", None)]
    assert len(eof_events) == 3
    assert isinstance(eof_events[0], StartedEvent)
    assert eof_events[0].resume == ResumeToken(engine=ENGINE, value="conv-eof")
    assert isinstance(eof_events[1], ActionEvent) and eof_events[1].phase == "started"
    assert isinstance(eof_events[2], CompletedEvent)
    assert eof_events[2].ok is False
    assert eof_events[2].resume == eof_events[0].resume
    assert eof_events[2].error == "agy finished without a result event"

    # 2. Missing init, session ID on step_update, then process error -> preserves session ID
    err_agy = _write_fake_agy(
        tmp_path,
        "agy_err",
        [
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-rc",
                text_delta="partial",
            )
        ],
        exit_code=3,
    )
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
        "import json, os, sys, time\n"
        "_ = sys.stdin.readline()\n"
        "if '--resume' in sys.argv[1:]:\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-late-lock', 'status': 'SUCCESS', 'response': 'resumed'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-late-lock', 'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': 'hi'}}), flush=True)\n"
        "while not os.path.exists(os.environ['AGY_LATE_GATE']):\n"
        "    time.sleep(0.001)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-late-lock', 'status': 'SUCCESS', 'response': 'first'}}), flush=True)\n",
        encoding="utf-8",
    )
    lock_agy.chmod(0o755)
    monkeypatch.setenv("AGY_LATE_GATE", str(gate_path))

    late_token = ResumeToken(engine=ENGINE, value="conv-late-lock")
    _first_events, second_events = await _run_gated_lock_race(
        AgyRunner(agy_cmd=str(lock_agy)),
        monkeypatch,
        gate_path=gate_path,
        expected_token=late_token,
        first_prompt="one",
        second_prompt="two",
    )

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

    # Conflicting first init(conv-B) on resumed conv-A emits terminal failure without raising
    conflict_init_agy = _write_fake_agy(
        tmp_path,
        "agy_conflict_init",
        [
            _init("conv-B", {"cwd": "."}),
            _result(
                "conv-B", "SUCCESS", response="foreign", usage={"total_tokens": 50}
            ),
        ],
    )
    init_events = [
        evt
        async for evt in AgyRunner(agy_cmd=str(conflict_init_agy)).run("hi", token_a)
    ]
    assert len(init_events) == 1 and isinstance(init_events[0], CompletedEvent)
    assert init_events[0].ok is False
    assert init_events[0].resume == token_a
    assert init_events[0].answer == ""
    assert init_events[0].usage is None
    assert init_events[0].error is not None
    assert "conv-B" in init_events[0].error and "conv-A" in init_events[0].error

    # Conflicting second init after local agent_response preserves local text
    state_second = AgyStreamState()
    assert len(_tx(state_second, _init("conv-A"))) == 1
    assert (
        _tx(
            state_second,
            _step(
                1,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-A",
                text_delta="conv-A partial",
            ),
        )
        == []
    )
    conflict_second = _tx(state_second, _init("conv-B"))
    assert len(conflict_second) == 1 and isinstance(conflict_second[0], CompletedEvent)
    assert conflict_second[0].ok is False
    assert conflict_second[0].resume == token_a
    assert conflict_second[0].answer == "conv-A partial"
    assert conflict_second[0].error is not None
    assert "conv-B" in conflict_second[0].error and "conv-A" in conflict_second[0].error

    # Resumed pre-init conflicting result discards foreign answer and usage
    conflict_res_agy = _write_fake_agy(
        tmp_path,
        "agy_conflict_res",
        [
            _result(
                "conv-B",
                "SUCCESS",
                response="foreign",
                duration_seconds=1.2,
                num_turns=1,
                usage={"total_tokens": 77},
            )
        ],
    )
    res_events = [
        evt async for evt in AgyRunner(agy_cmd=str(conflict_res_agy)).run("hi", token_a)
    ]
    assert len(res_events) == 1 and isinstance(res_events[0], CompletedEvent)
    assert res_events[0].ok is False
    assert res_events[0].resume == token_a
    assert res_events[0].answer == ""
    assert res_events[0].usage is None
    assert res_events[0].error is not None
    assert "conv-B" in res_events[0].error and "conv-A" in res_events[0].error


@pytest.mark.anyio
async def test_empty_id_success_resumed_emits_started_and_fresh_fails(
    tmp_path: Path,
) -> None:
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    # Unit: resumed empty-ID SUCCESS emits StartedEvent(conv-A) then CompletedEvent
    state_resumed = AgyStreamState()
    assert _tx(state_resumed, _init(""), resume=token_a) == []
    resumed_unit = _tx(
        state_resumed, _result("", "SUCCESS", response="done"), resume=token_a
    )
    assert len(resumed_unit) == 2
    assert isinstance(resumed_unit[0], StartedEvent)
    assert resumed_unit[0].resume == token_a
    assert state_resumed.found_session == token_a
    assert isinstance(resumed_unit[1], CompletedEvent)
    assert resumed_unit[1].ok is True
    assert resumed_unit[1].resume == token_a
    assert resumed_unit[1].answer == "done"

    # Unit: fresh empty-ID SUCCESS fails rather than succeeding with resume=None
    fresh_unit = _tx(AgyStreamState(), _result("", "SUCCESS", response="done"))
    assert len(fresh_unit) == 1 and isinstance(fresh_unit[0], CompletedEvent)
    assert fresh_unit[0].ok is False
    assert fresh_unit[0].resume is None
    assert fresh_unit[0].answer == "done"
    assert fresh_unit[0].error is not None
    assert "conversation_id" in fresh_unit[0].error

    # Subprocess verification for both resumed and fresh empty-ID SUCCESS
    empty_id_agy = _write_fake_agy(
        tmp_path,
        "agy_empty_id_success",
        [_init(""), _result("", "SUCCESS", response="done")],
    )
    runner = AgyRunner(agy_cmd=str(empty_id_agy))

    resumed_sub = [evt async for evt in runner.run("hi", token_a)]
    assert len(resumed_sub) == 2
    assert isinstance(resumed_sub[0], StartedEvent) and resumed_sub[0].resume == token_a
    assert isinstance(resumed_sub[1], CompletedEvent)
    assert resumed_sub[1].ok is True
    assert resumed_sub[1].resume == token_a
    assert resumed_sub[1].answer == "done"

    fresh_sub = [evt async for evt in runner.run("hi", None)]
    assert len(fresh_sub) == 1 and isinstance(fresh_sub[0], CompletedEvent)
    assert fresh_sub[0].ok is False
    assert fresh_sub[0].resume is None
    assert fresh_sub[0].answer == "done"
    assert fresh_sub[0].error is not None
    assert "conversation_id" in fresh_sub[0].error


@pytest.mark.anyio
async def test_run_resumed_matching_step_before_init_and_eof_recovery(
    tmp_path: Path,
) -> None:
    token_a = ResumeToken(engine=ENGINE, value="conv-A")
    step_eof_agy = _write_fake_agy(
        tmp_path,
        "agy_resumed_step_eof",
        [
            _tool_step(
                1, "run_command", {"CommandLine": "ls"}, conversation_id="conv-A"
            ),
            _step(
                2,
                state="DONE",
                step_type="agent_response",
                conversation_id="conv-A",
                text_delta="partial",
            ),
        ],
    )
    events = [
        evt async for evt in AgyRunner(agy_cmd=str(step_eof_agy)).run("hi", token_a)
    ]
    assert len(events) == 3
    assert isinstance(events[0], StartedEvent) and events[0].resume == token_a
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
    gate_path = tmp_path / "user_input_gate"
    agy_path = tmp_path / "agy_user_input_eof"
    agy_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "_ = sys.stdin.readline()\n"
        "if '--resume' in sys.argv[1:]:\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-user-input', 'status': 'SUCCESS', 'response': 'resumed'}}), flush=True)\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'event': 'init', 'conversation_id': ''}), flush=True)\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': 'conv-user-input', 'step_index': 0, 'state': 'DONE', 'step_type': 'user_input'}}), flush=True)\n"
        "while not os.path.exists(os.environ['AGY_USER_INPUT_GATE']):\n"
        "    time.sleep(0.001)\n",
        encoding="utf-8",
    )
    agy_path.chmod(0o755)
    monkeypatch.setenv("AGY_USER_INPUT_GATE", str(gate_path))

    expected_token = ResumeToken(engine=ENGINE, value="conv-user-input")
    first_events, second_events = await _run_gated_lock_race(
        AgyRunner(agy_cmd=str(agy_path)),
        monkeypatch,
        gate_path=gate_path,
        expected_token=expected_token,
        first_prompt="hello",
        second_prompt="follow up",
    )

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
    state = AgyStreamState()

    # 1. First-seen ACTIVE (tool_name only) -> DONE (tool_name + duration_seconds)
    active_1 = _tx(state, _step(2, state="ACTIVE", tool_name="run_command"))
    assert len(active_1) == 1 and isinstance(active_1[0], ActionEvent)
    assert active_1[0].phase == "started"
    assert active_1[0].action.id == "agy.step.2"
    assert active_1[0].action.kind == "command"
    assert active_1[0].action.title == "run_command"
    assert "agy.step.2" in state.pending_actions

    done_1 = _tx(
        state, _step(2, state="DONE", tool_name="run_command", duration_seconds=1.0)
    )
    assert len(done_1) == 1 and isinstance(done_1[0], ActionEvent)
    assert done_1[0].phase == "completed"
    assert done_1[0].ok is True
    assert done_1[0].action.id == "agy.step.2"
    assert done_1[0].action.kind == "command"
    assert done_1[0].action.title == "run_command"
    assert done_1[0].action.detail["duration_seconds"] == 1.0
    assert "agy.step.2" not in state.pending_actions
    assert "agy.step.2" in state.completed_actions

    # 2. First-seen DONE with only tool_name="run_command"
    orphan_done = _tx(state, _step(3, state="DONE", tool_name="run_command"))
    assert len(orphan_done) == 2
    assert isinstance(orphan_done[0], ActionEvent)
    assert isinstance(orphan_done[1], ActionEvent)
    assert orphan_done[0].phase == "started"
    assert orphan_done[1].phase == "completed"
    assert orphan_done[1].ok is True
    for evt in (orphan_done[0], orphan_done[1]):
        assert evt.action.id == "agy.step.3"
        assert evt.action.kind == "command"
        assert evt.action.title == "run_command"
    assert "agy.step.3" in state.completed_actions

    # 3. First-seen ACTIVE (tool_name only, empty step_type) -> DONE (output-only tool_info)
    active_3 = _tx(
        state, _step(4, state="ACTIVE", step_type="", tool_name="run_command")
    )
    assert len(active_3) == 1 and isinstance(active_3[0], ActionEvent)
    assert active_3[0].phase == "started"
    assert active_3[0].action.kind == "command"
    assert active_3[0].action.title == "run_command"

    done_3 = _tx(state, _step(4, state="DONE", tool_info={"output": "ok\n"}))
    assert len(done_3) == 1 and isinstance(done_3[0], ActionEvent)
    assert done_3[0].phase == "completed"
    assert done_3[0].ok is True
    assert done_3[0].action.kind == "command"
    assert done_3[0].action.title == "run_command"
    assert done_3[0].action.detail["name"] == "run_command"
    assert done_3[0].action.detail["output"] == "ok\n"

    # Guardrails: whitespace-only tool_name or explicit non-tool step_type are NOT tool steps
    for ignored_event in (
        _step(5, state="ACTIVE", tool_name="   "),
        _step(6, state="DONE", step_type="user_input", tool_name="run_command"),
        _step(7, state="DONE", step_type="checkpoint", tool_name="run_command"),
        _step(8, state="DONE", step_type="agent_response", tool_name="run_command"),
    ):
        assert _tx(state, ignored_event) == []

    # Trimmed non-empty tool_name is normalized cleanly
    trimmed = _tx(state, _step(9, state="ACTIVE", tool_name="  run_command  "))
    assert len(trimmed) == 1 and isinstance(trimmed[0], ActionEvent)
    assert trimmed[0].action.kind == "command"
    assert trimmed[0].action.title == "run_command"


@pytest.mark.anyio
async def test_run_subprocess_first_seen_sparse_tool_name_updates(
    tmp_path: Path,
) -> None:
    agy_path = _write_fake_agy(
        tmp_path,
        "agy_sparse_tool_name",
        [
            _init("conv-sparse", {"cwd": "."}),
            _step(2, state="ACTIVE", tool_name="run_command"),
            _step(2, state="DONE", tool_name="run_command", duration_seconds=1.0),
            _step(3, state="DONE", tool_name="run_command"),
            _step(4, state="ACTIVE", tool_name="run_command"),
            _step(4, state="DONE", tool_info={"output": "ok\n"}),
            _result("conv-sparse", "SUCCESS", response="all done"),
        ],
    )
    events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", None)]
    expected_token = ResumeToken(engine=ENGINE, value="conv-sparse")

    assert len(events) == 8
    assert isinstance(events[0], StartedEvent) and events[0].resume == expected_token

    action_events = [evt for evt in events if isinstance(evt, ActionEvent)]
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
    token_a = ResumeToken(engine=ENGINE, value="conv-A")

    unit_events = _tx_all(
        AgyStreamState(), [_init("conv-A"), _result("", "SUCCESS", response="done")]
    )
    agy_path = _write_fake_agy(
        tmp_path,
        "agy_init_then_empty_id_success",
        [_init("conv-A", {"cwd": "."}), _result("", "SUCCESS", response="done")],
    )
    sub_events = [evt async for evt in AgyRunner(agy_cmd=str(agy_path)).run("hi", None)]

    for evts in (unit_events, sub_events):
        assert len(evts) == 2
        assert isinstance(evts[0], StartedEvent) and evts[0].resume == token_a
        assert isinstance(evts[1], CompletedEvent)
        assert evts[1].ok is True
        assert evts[1].resume == token_a
        assert evts[1].answer == "done"
        assert evts[1].error is None


def test_translate_bare_done_and_duplicate_done_preserve_progress_tracker() -> None:
    state = AgyStreamState()
    tracker = ProgressTracker(engine=ENGINE)

    ev_start = _tx(state, _tool_step(7, "run_command", {"CommandLine": "ls -la"}))
    assert len(ev_start) == 1 and isinstance(ev_start[0], ActionEvent)
    assert ev_start[0].phase == "started"
    assert ev_start[0].action.kind == "command"
    assert ev_start[0].action.title == "ls -la"
    for evt in ev_start:
        tracker.note_event(evt)

    ev_bare_done = _tx(state, _step(7, state="DONE"))
    assert len(ev_bare_done) == 1 and isinstance(ev_bare_done[0], ActionEvent)
    assert ev_bare_done[0].phase == "completed"
    assert ev_bare_done[0].ok is True
    assert ev_bare_done[0].action.id == "agy.step.7"
    assert ev_bare_done[0].action.kind == "command"
    assert ev_bare_done[0].action.title == "ls -la"
    for evt in ev_bare_done:
        tracker.note_event(evt)

    assert _tx(state, _step(7, state="DONE", step_type="tool")) == []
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
