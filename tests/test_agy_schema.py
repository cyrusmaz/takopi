from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from takopi.schemas import agy as agy_schema


def _fixture_path(name: str) -> Path:
    return Path(__file__).parent / "fixtures" / name


def _decode_fixture(name: str) -> list[str]:
    path = _fixture_path(name)
    errors: list[str] = []

    for lineno, line in enumerate(path.read_bytes().splitlines(), 1):
        if not line.strip():
            continue
        try:
            decoded = agy_schema.decode_event(line)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"line {lineno}: {exc.__class__.__name__}: {exc}")
            continue

        _ = decoded

    return errors


@pytest.mark.parametrize(
    "fixture",
    [
        "agy_stream_success.jsonl",
        "agy_stream_error.jsonl",
        "agy_stream_early_error.jsonl",
    ],
)
def test_agy_schema_parses_fixture(fixture: str) -> None:
    errors = _decode_fixture(fixture)

    assert not errors, f"{fixture} had {len(errors)} errors: " + "; ".join(errors[:5])


def test_agy_schema_decodes_known_event_tags_and_ignores_unknown_fields() -> None:
    init_evt = agy_schema.decode_event(
        '{"event":"init","conversation_id":"c1","init":{"cwd":".","extra_field":1},"unknown":true}'
    )
    assert isinstance(init_evt, agy_schema.InitEvent)
    assert init_evt.conversation_id == "c1"
    assert init_evt.init is not None
    assert init_evt.init.cwd == "."

    step_evt = agy_schema.decode_event(
        '{"event":"step_update","step_update":{"step_index":2,"state":"ACTIVE","step_type":"tool","tool_name":"run_command","future_key":"ok"}}'
    )
    assert isinstance(step_evt, agy_schema.StepUpdateEvent)
    assert step_evt.step_update.step_index == 2

    result_evt = agy_schema.decode_event(
        '{"event":"result","result":{"conversation_id":"c1","status":"SUCCESS","response":"ok","finished_reason":"stop"}}'
    )
    assert isinstance(result_evt, agy_schema.ResultEvent)
    assert result_evt.result.status == "SUCCESS"
    assert result_evt.result.finished_reason == "stop"


def test_agy_schema_decodes_structured_and_string_tool_errors() -> None:
    structured_evt = agy_schema.decode_event(
        '{"event":"step_update","step_update":{"step_index":1,"state":"DONE","step_type":"tool","tool_name":"run_command","tool_info":{"name":"run_command","error":{"type":"PERMISSION_DENIED","message":"denied","code":403}}}}'
    )
    assert isinstance(structured_evt, agy_schema.StepUpdateEvent)
    assert structured_evt.step_update.tool_info is not None
    err = structured_evt.step_update.tool_info.error
    assert isinstance(err, agy_schema.ToolError)
    assert err.type == "PERMISSION_DENIED"
    assert err.message == "denied"

    message_only_evt = agy_schema.decode_event(
        '{"event":"step_update","step_update":{"step_index":2,"state":"DONE","step_type":"tool","tool_name":"run_command","tool_info":{"name":"run_command","error":{"message":"disk full"}}}}'
    )
    assert isinstance(message_only_evt, agy_schema.StepUpdateEvent)
    assert message_only_evt.step_update.tool_info is not None
    msg_err = message_only_evt.step_update.tool_info.error
    assert isinstance(msg_err, agy_schema.ToolError)
    assert msg_err.type is None
    assert msg_err.message == "disk full"

    string_evt = agy_schema.decode_event(
        '{"event":"step_update","step_update":{"step_index":3,"state":"DONE","step_type":"tool","tool_name":"run_command","tool_info":{"name":"run_command","error":"plain error"}}}'
    )
    assert isinstance(string_evt, agy_schema.StepUpdateEvent)
    assert string_evt.step_update.tool_info is not None
    assert string_evt.step_update.tool_info.error == "plain error"


def test_agy_schema_fixtures_exercise_structured_error_and_distinct_response() -> None:
    error_events = [
        agy_schema.decode_event(line)
        for line in _fixture_path("agy_stream_error.jsonl").read_bytes().splitlines()
        if line.strip()
    ]
    tool_done = next(
        evt
        for evt in error_events
        if isinstance(evt, agy_schema.StepUpdateEvent)
        and evt.step_update.state == "DONE"
        and evt.step_update.tool_info is not None
    )
    assert tool_done.step_update.tool_info is not None
    assert isinstance(tool_done.step_update.tool_info.error, agy_schema.ToolError)
    assert tool_done.step_update.tool_info.error.type == "PERMISSION_DENIED"

    success_events = [
        agy_schema.decode_event(line)
        for line in _fixture_path("agy_stream_success.jsonl").read_bytes().splitlines()
        if line.strip()
    ]
    streamed_text = "".join(
        evt.step_update.text_delta
        for evt in success_events
        if isinstance(evt, agy_schema.StepUpdateEvent)
        and evt.step_update.step_type == "agent_response"
        and evt.step_update.text_delta
    )
    result_evt = next(
        evt for evt in success_events if isinstance(evt, agy_schema.ResultEvent)
    )
    assert streamed_text
    assert result_evt.result.response
    assert result_evt.result.response != streamed_text


def test_agy_schema_rejects_unknown_event_tag() -> None:
    with pytest.raises(msgspec.DecodeError):
        agy_schema.decode_event('{"event":"unknown_event","payload":{}}')
