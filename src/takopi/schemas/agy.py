"""Msgspec models and decoder for agy --output-format stream-json output."""

from __future__ import annotations

from typing import Any

import msgspec


class Usage(msgspec.Struct, forbid_unknown_fields=False):
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    cache_read_tokens: int | None = None
    total_tokens: int | None = None


class InitPayload(msgspec.Struct, forbid_unknown_fields=False):
    cwd: str | None = None
    tools: list[str] | None = None
    permission_mode: str | None = None
    model: str | None = None
    agent: str | None = None


class ToolError(msgspec.Struct, forbid_unknown_fields=False):
    type: str | None = None
    message: str | None = None


class ToolInfo(msgspec.Struct, forbid_unknown_fields=False):
    name: str | None = None
    parameters: dict[str, Any] | None = None
    output: Any = None
    error: ToolError | str | None = None


class StepUpdatePayload(msgspec.Struct, forbid_unknown_fields=False):
    conversation_id: str | None = None
    step_index: int = 0
    state: str | None = None
    step_type: str | None = None
    tool_name: str | None = None
    text_delta: str | None = None
    duration_seconds: float | None = None
    usage: Usage | None = None
    tool_info: ToolInfo | None = None
    subagent_info: dict[str, Any] | None = None


class ResultPayload(msgspec.Struct, forbid_unknown_fields=False):
    conversation_id: str | None = None
    status: str | None = None
    response: str | None = None
    error: str | None = None
    duration_seconds: float | None = None
    num_turns: int | None = None
    usage: Usage | None = None
    finished_reason: str | None = None


class _Event(msgspec.Struct, tag_field="event", forbid_unknown_fields=False):
    pass


class InitEvent(_Event, tag="init"):
    conversation_id: str | None = None
    init: InitPayload | None = None


class StepUpdateEvent(_Event, tag="step_update"):
    step_update: StepUpdatePayload


class ResultEvent(_Event, tag="result"):
    result: ResultPayload


type AgyEvent = InitEvent | StepUpdateEvent | ResultEvent

_DECODER = msgspec.json.Decoder(AgyEvent)


def decode_event(line: str | bytes) -> AgyEvent:
    return _DECODER.decode(line)
