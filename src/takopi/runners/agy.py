"""Google Antigravity CLI (agy) runner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any

import msgspec

from ..backends import EngineBackend, EngineConfig
from ..config import ConfigError
from ..events import EventFactory
from ..logging import get_logger
from ..model import Action, ActionKind, EngineId, ResumeToken, TakopiEvent
from ..runner import JsonlSubprocessRunner, ResumeTokenMixin, Runner
from ..schemas import agy as agy_schema
from ..utils.paths import relativize_command, relativize_path
from .run_options import get_run_options
from .tool_actions import tool_input_path, tool_kind_and_title

logger = get_logger(__name__)

ENGINE: EngineId = "agy"

_RESUME_RE = re.compile(
    r"(?im)^[ \t]*`?agy[ \t]+(?:--resume|--conversation|-r)[ \t]+(?P<token>[^`\s]+)`?[ \t]*\r?$"
)

_MAX_GO_DURATION_NS = (1 << 63) - 1
_NS_PER_SECOND = 1_000_000_000
_GO_DURATION_UNIT_NS: dict[str, int] = {
    "ns": 1,
    "us": 1_000,
    "\u00b5s": 1_000,
    "\u03bcs": 1_000,
    "ms": 1_000_000,
    "s": _NS_PER_SECOND,
    "m": 60 * _NS_PER_SECOND,
    "h": 3600 * _NS_PER_SECOND,
}
_GO_DURATION_ZERO_RE = re.compile(r"^\+?0$", re.ASCII)
_GO_DURATION_PART_RE = re.compile(
    r"(?P<num>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))(?P<unit>ns|us|µs|μs|ms|s|m|h)",
    re.ASCII,
)
_GO_DURATION_RE = re.compile(
    r"^\+?(?:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:ns|us|µs|μs|ms|s|m|h))+$",
    re.ASCII,
)

_VALID_MODES = frozenset({"accept-edits", "auto", "plan"})

_SUBAGENT_ROLE_KEYS: tuple[str, ...] = (
    "role",
    "Role",
    "type_name",
    "TypeName",
    "agent",
    "Agent",
    "name",
    "Name",
)

_SUBAGENT_DESC_KEYS: tuple[str, ...] = (
    "initial_prompt",
    "InitialPrompt",
    "description",
    "Description",
    "prompt",
    "Prompt",
    "task",
    "Task",
)

_AGY_PATH_KEYS: tuple[str, ...] = (
    "Path",
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "file_path",
    "path",
)

_FILE_CHANGE_TOOLS = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "sed_file",
        "notebook_edit",
    }
)


@dataclass(slots=True)
class AgyStreamState:
    factory: EventFactory = field(default_factory=lambda: EventFactory(ENGINE))
    found_session: ResumeToken | None = None
    pending_actions: dict[str, Action] = field(default_factory=dict)
    completed_actions: set[str] = field(default_factory=set)
    last_assistant_text: str | None = None
    assistant_step_index: int | None = None
    assistant_text_chunks: list[str] = field(default_factory=list)
    note_seq: int = 0


def _first_str(
    mapping: Mapping[str, Any] | None,
    keys: Sequence[str],
) -> str | None:
    if mapping is None:
        return None
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _subagent_entries(mapping: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    if mapping is None:
        return []
    raw = mapping.get("subagents")
    if raw is None:
        raw = mapping.get("Subagents")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _subagent_title(
    tool_name: str,
    tool_input: Mapping[str, Any],
    subagent_info: Mapping[str, Any] | None,
) -> str:
    info_entries = _subagent_entries(subagent_info)
    input_entries = _subagent_entries(tool_input)
    count = max(len(info_entries), len(input_entries))
    if count > 0:
        labels: list[str] = []
        for idx in range(count):
            info_entry = info_entries[idx] if idx < len(info_entries) else None
            input_entry = input_entries[idx] if idx < len(input_entries) else None
            role = _first_str(info_entry, _SUBAGENT_ROLE_KEYS) or _first_str(
                input_entry, _SUBAGENT_ROLE_KEYS
            )
            desc = _first_str(info_entry, _SUBAGENT_DESC_KEYS) or _first_str(
                input_entry, _SUBAGENT_DESC_KEYS
            )
            if role and desc:
                labels.append(f"{role}: {desc}")
            elif role or desc:
                labels.append(role or desc or "")
        if len(labels) == 1:
            return labels[0]
        if len(labels) > 1:
            return f"{labels[0]} (+{len(labels) - 1} more)"

    role = _first_str(tool_input, _SUBAGENT_ROLE_KEYS) or _first_str(
        subagent_info, _SUBAGENT_ROLE_KEYS
    )
    desc = _first_str(tool_input, _SUBAGENT_DESC_KEYS) or _first_str(
        subagent_info, _SUBAGENT_DESC_KEYS
    )
    if role and desc:
        return f"{role}: {desc}"
    return role or desc or tool_name or "subagent"


def _merge_subagent_info(
    prev: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if prev is None:
        return dict(incoming) if incoming is not None else None
    if incoming is None:
        return dict(prev)
    merged = {**prev, **incoming}
    prev_list = prev.get("subagents")
    inc_list = incoming.get("subagents")
    if isinstance(prev_list, list) and isinstance(inc_list, list):
        combined: list[Any] = []
        for idx in range(max(len(prev_list), len(inc_list))):
            old_item = prev_list[idx] if idx < len(prev_list) else None
            new_item = inc_list[idx] if idx < len(inc_list) else None
            if isinstance(old_item, dict) and isinstance(new_item, dict):
                combined.append({**old_item, **new_item})
            elif new_item is not None:
                combined.append(new_item)
            else:
                combined.append(old_item)
        merged["subagents"] = combined
    return merged


def _format_tool_error(
    error: agy_schema.ToolError | str,
) -> tuple[str, str | None]:
    if isinstance(error, agy_schema.ToolError):
        msg = error.message.strip() if isinstance(error.message, str) else ""
        err_type = error.type.strip() if isinstance(error.type, str) else ""
        return (msg or err_type or "tool error"), (err_type or None)
    cleaned = error.strip()
    return (cleaned or "tool error"), None


def _extract_subagent_error(
    subagent_info: Mapping[str, Any],
) -> tuple[str, str | None] | None:
    raw = subagent_info.get("error")
    if raw is not None:
        if isinstance(raw, str):
            return (raw.strip() or "subagent error"), None
        if isinstance(raw, Mapping):
            msg = _first_str(raw, ("message", "Message"))
            err_type = _first_str(raw, ("type", "Type"))
            return (msg or err_type or "subagent error"), err_type
        return str(raw), None
    for entry in _subagent_entries(subagent_info):
        entry_err = entry.get("error")
        if entry_err is not None:
            if isinstance(entry_err, str):
                return (entry_err.strip() or "subagent error"), None
            if isinstance(entry_err, Mapping):
                msg = _first_str(entry_err, ("message", "Message"))
                err_type = _first_str(entry_err, ("type", "Type"))
                return (msg or err_type or "subagent error"), err_type
            return str(entry_err), None
    return None


def _tool_kind_and_title(
    tool_name: str,
    tool_input: Mapping[str, Any],
    *,
    subagent_info: Mapping[str, Any] | None = None,
) -> tuple[ActionKind, str]:
    name_lower = tool_name.lower()

    if subagent_info is not None or name_lower in {
        "invoke_subagent",
        "browser_subagent",
    }:
        return "subagent", _subagent_title(tool_name, tool_input, subagent_info)

    if name_lower == "run_command":
        command = _first_str(
            tool_input, ("CommandLine", "command_line", "command", "Command")
        )
        return "command", relativize_command(command or tool_name)

    if name_lower in _FILE_CHANGE_TOOLS:
        path = tool_input_path(tool_input, path_keys=_AGY_PATH_KEYS)
        if path:
            return "file_change", relativize_path(path)
        return "file_change", tool_name

    if name_lower in {"read_file", "view_file"}:
        path = tool_input_path(tool_input, path_keys=_AGY_PATH_KEYS)
        if path:
            return "tool", f"read: `{relativize_path(path)}`"
        return "tool", "read"

    if name_lower == "find_by_name":
        pattern = _first_str(tool_input, ("Pattern", "pattern"))
        if pattern:
            return "tool", f"find: {pattern}"
        return "tool", "find"

    if name_lower == "grep_search":
        pattern = _first_str(tool_input, ("Query", "query", "Pattern", "pattern"))
        if pattern:
            return "tool", f"grep: {pattern}"
        return "tool", "grep"

    if name_lower == "list_dir":
        path = tool_input_path(tool_input, path_keys=_AGY_PATH_KEYS)
        if path:
            return "tool", f"ls: `{relativize_path(path)}`"
        return "tool", "ls"

    if name_lower == "search_web":
        query = _first_str(tool_input, ("query", "Query"))
        return "web_search", query or "search"

    if name_lower == "read_url_content":
        url = _first_str(tool_input, ("Url", "url"))
        return "web_search", url or "fetch"

    if name_lower == "ask_question":
        return "note", "ask user"

    return tool_kind_and_title(tool_name, tool_input, path_keys=_AGY_PATH_KEYS)


def _tool_action(
    *,
    action_id: str,
    tool_name: str,
    tool_input: dict[str, Any],
    subagent_info: dict[str, Any] | None = None,
) -> Action:
    kind, title = _tool_kind_and_title(
        tool_name,
        tool_input,
        subagent_info=subagent_info,
    )
    detail: dict[str, Any] = {
        "name": tool_name,
        "input": tool_input,
    }
    if subagent_info is not None:
        detail["subagent_info"] = subagent_info
    if kind == "file_change":
        path = tool_input_path(tool_input, path_keys=_AGY_PATH_KEYS)
        if path:
            detail["changes"] = [{"path": path, "kind": "update"}]
    return Action(id=action_id, kind=kind, title=title, detail=detail)


def _extract_error(result: agy_schema.ResultPayload) -> str:
    if isinstance(result.error, str) and result.error:
        return result.error
    if isinstance(result.status, str) and result.status:
        return f"agy run failed ({result.status.lower()})"
    return "agy run failed"


def _usage_payload(result: agy_schema.ResultPayload) -> dict[str, Any]:
    usage: dict[str, Any] = {}
    if result.duration_seconds is not None:
        usage["duration_seconds"] = result.duration_seconds
        usage["duration_ms"] = round(result.duration_seconds * 1000)
    if result.num_turns is not None:
        usage["num_turns"] = result.num_turns
    if result.usage is not None:
        raw_usage = msgspec.to_builtins(result.usage)
        filtered = {k: v for k, v in raw_usage.items() if v is not None}
        if filtered:
            usage["usage"] = filtered
    return usage


def _translate_step_update(
    update: agy_schema.StepUpdatePayload,
    *,
    state: AgyStreamState,
    factory: EventFactory,
) -> list[TakopiEvent]:
    step_type = (update.step_type or "").strip().lower()

    if step_type == "agent_response":
        if isinstance(update.text_delta, str) and update.text_delta:
            if state.assistant_step_index != update.step_index:
                state.assistant_step_index = update.step_index
                state.assistant_text_chunks = [update.text_delta]
            else:
                state.assistant_text_chunks.append(update.text_delta)
            state.last_assistant_text = "".join(state.assistant_text_chunks)
        return []

    action_id = f"agy.step.{update.step_index}"
    if action_id in state.completed_actions:
        return []

    stripped_tool_name = (
        update.tool_name.strip() if isinstance(update.tool_name, str) else ""
    )
    is_tool_step = (
        step_type == "tool"
        or update.tool_info is not None
        or update.subagent_info is not None
        or (not step_type and bool(stripped_tool_name))
        or action_id in state.pending_actions
    )
    if not is_tool_step:
        return []

    tool_info = update.tool_info
    subagent_info = update.subagent_info
    step_state = (update.state or "").upper()

    tool_info_name = (
        tool_info.name.strip()
        if tool_info is not None and isinstance(tool_info.name, str)
        else ""
    )
    explicit_name = tool_info_name or stripped_tool_name or None
    raw_input = (
        dict(tool_info.parameters)
        if tool_info is not None and isinstance(tool_info.parameters, dict)
        else {}
    )

    if step_state != "DONE":
        existing = state.pending_actions.get(action_id)
        if existing is None:
            effective_name = explicit_name or (
                "subagent" if subagent_info is not None else "tool"
            )
            action = _tool_action(
                action_id=action_id,
                tool_name=effective_name,
                tool_input=raw_input,
                subagent_info=dict(subagent_info)
                if subagent_info is not None
                else None,
            )
            state.pending_actions[action_id] = action
            return [
                factory.action_started(
                    action_id=action.id,
                    kind=action.kind,
                    title=action.title,
                    detail=action.detail,
                )
            ]

        prev_name = (
            existing.detail.get("name")
            if isinstance(existing.detail.get("name"), str)
            and existing.detail.get("name")
            else None
        )
        prev_input = (
            dict(existing.detail["input"])
            if isinstance(existing.detail.get("input"), dict)
            else {}
        )
        prev_subagent = (
            existing.detail.get("subagent_info")
            if isinstance(existing.detail.get("subagent_info"), dict)
            else None
        )
        merged_input = {**prev_input, **raw_input} if raw_input else prev_input
        merged_subagent = _merge_subagent_info(prev_subagent, subagent_info)
        effective_name = (
            explicit_name
            or prev_name
            or ("subagent" if merged_subagent is not None else "tool")
        )
        action = _tool_action(
            action_id=action_id,
            tool_name=effective_name,
            tool_input=merged_input,
            subagent_info=merged_subagent,
        )
        if action == existing:
            return []
        state.pending_actions[action_id] = action
        return [
            factory.action_updated(
                action_id=action.id,
                kind=action.kind,
                title=action.title,
                detail=action.detail,
            )
        ]

    events: list[TakopiEvent] = []
    pending = state.pending_actions.pop(action_id, None)
    if pending is not None:
        prev_name = (
            pending.detail.get("name")
            if isinstance(pending.detail.get("name"), str)
            and pending.detail.get("name")
            else None
        )
        prev_input = (
            dict(pending.detail["input"])
            if isinstance(pending.detail.get("input"), dict)
            else {}
        )
        prev_subagent = (
            pending.detail.get("subagent_info")
            if isinstance(pending.detail.get("subagent_info"), dict)
            else None
        )
        merged_input = {**prev_input, **raw_input} if raw_input else prev_input
        merged_subagent = _merge_subagent_info(prev_subagent, subagent_info)
        effective_name = (
            explicit_name
            or prev_name
            or ("subagent" if merged_subagent is not None else "tool")
        )
        action = _tool_action(
            action_id=action_id,
            tool_name=effective_name,
            tool_input=merged_input,
            subagent_info=merged_subagent,
        )
    else:
        effective_name = explicit_name or (
            "subagent" if subagent_info is not None else "tool"
        )
        merged_subagent = dict(subagent_info) if subagent_info is not None else None
        action = _tool_action(
            action_id=action_id,
            tool_name=effective_name,
            tool_input=raw_input,
            subagent_info=merged_subagent,
        )
        events.append(
            factory.action_started(
                action_id=action.id,
                kind=action.kind,
                title=action.title,
                detail=dict(action.detail),
            )
        )

    detail = dict(action.detail)
    if update.duration_seconds is not None:
        detail["duration_seconds"] = update.duration_seconds

    error_text: str | None = None
    error_type: str | None = None
    if tool_info is not None:
        if tool_info.output is not None:
            detail["output"] = tool_info.output
        if tool_info.error is not None:
            error_text, error_type = _format_tool_error(tool_info.error)
            detail["error"] = error_text
            if error_type is not None:
                detail["error_type"] = error_type
    if merged_subagent is not None:
        detail["subagent_info"] = merged_subagent
        if error_text is None:
            subagent_err = _extract_subagent_error(merged_subagent)
            if subagent_err is not None:
                error_text, error_type = subagent_err
                detail["error"] = error_text
                if error_type is not None:
                    detail["error_type"] = error_type

    ok = error_text is None
    detail["is_error"] = not ok
    state.completed_actions.add(action_id)

    events.append(
        factory.action_completed(
            action_id=action.id,
            kind=action.kind,
            title=action.title,
            ok=ok,
            detail=detail,
            message=error_text,
        )
    )
    return events


def _started_session(
    state: AgyStreamState,
    factory: EventFactory,
    found_session: ResumeToken | None,
) -> ResumeToken | None:
    return found_session or state.found_session or factory.resume


def _active_session(
    state: AgyStreamState,
    factory: EventFactory,
    found_session: ResumeToken | None,
    resume: ResumeToken | None,
) -> ResumeToken | None:
    return found_session or state.found_session or factory.resume or resume


def translate_agy_event(
    event: agy_schema.AgyEvent,
    *,
    title: str,
    state: AgyStreamState,
    factory: EventFactory,
    resume: ResumeToken | None = None,
    found_session: ResumeToken | None = None,
) -> list[TakopiEvent]:
    match event:
        case agy_schema.InitEvent(conversation_id=conversation_id, init=init):
            if not conversation_id:
                return []
            token = ResumeToken(engine=ENGINE, value=conversation_id)
            active = _active_session(state, factory, found_session, resume)
            if active is not None and active != token:
                return [
                    factory.completed_error(
                        error=(
                            f"agy init conversation_id {conversation_id!r} "
                            f"does not match session {active.value!r}"
                        ),
                        answer=state.last_assistant_text or "",
                        resume=active,
                    )
                ]
            started = _started_session(state, factory, found_session)
            if started is not None:
                return []
            meta: dict[str, Any] = {}
            model: str | None = None
            if init is not None:
                for key in ("cwd", "tools", "permission_mode", "model", "agent"):
                    value = getattr(init, key, None)
                    if value is not None:
                        meta[key] = value
                model = init.model
            event_title = model if isinstance(model, str) and model else title
            started_evt = factory.started(token, title=event_title, meta=meta or None)
            state.found_session = token
            return [started_evt]

        case agy_schema.StepUpdateEvent(step_update=update):
            update_cid = (
                update.conversation_id
                if isinstance(update.conversation_id, str) and update.conversation_id
                else None
            )
            active = _active_session(state, factory, found_session, resume)
            if (
                active is not None
                and update_cid is not None
                and update_cid != active.value
            ):
                return []

            prefix: list[TakopiEvent] = []
            started = _started_session(state, factory, found_session)
            if started is None and update_cid is not None:
                token = ResumeToken(engine=ENGINE, value=update_cid)
                prefix.append(factory.started(token, title=title))
                state.found_session = token

            step_events = _translate_step_update(update, state=state, factory=factory)
            return [*prefix, *step_events]

        case agy_schema.ResultEvent(result=result):
            status = (result.status or "").upper()
            status_ok = status == "SUCCESS"
            session_id = (
                result.conversation_id
                if isinstance(result.conversation_id, str) and result.conversation_id
                else None
            )
            active = _active_session(state, factory, found_session, resume)
            started = _started_session(state, factory, found_session)
            prefix = []

            if (
                active is not None
                and session_id is not None
                and session_id != active.value
            ):
                completed_resume: ResumeToken | None = active
                result_text = state.last_assistant_text or ""
                usage: dict[str, Any] | None = None
                mismatch = (
                    f"agy result conversation_id {session_id!r} "
                    f"does not match session {active.value!r}"
                )
                ok = False
                if isinstance(result.error, str) and result.error:
                    error: str | None = f"{mismatch}: {result.error}"
                elif not status_ok:
                    error = f"{mismatch}: {_extract_error(result)}"
                else:
                    error = mismatch
            else:
                result_text = result.response or state.last_assistant_text or ""
                usage = _usage_payload(result) or None
                if session_id is not None:
                    token = (
                        active
                        if active is not None
                        else ResumeToken(engine=ENGINE, value=session_id)
                    )
                    if started is None:
                        prefix.append(factory.started(token, title=title))
                        state.found_session = token
                    completed_resume = token
                    ok = status_ok
                    error = None if ok else _extract_error(result)
                elif status_ok:
                    if active is not None:
                        if started is None:
                            prefix.append(factory.started(active, title=title))
                            state.found_session = active
                        completed_resume = active
                        ok = True
                        error = None
                    else:
                        completed_resume = None
                        ok = False
                        error = "agy finished without a conversation_id"
                else:
                    completed_resume = active
                    ok = False
                    error = _extract_error(result)

            return [
                *prefix,
                factory.completed(
                    ok=ok,
                    answer=result_text,
                    resume=completed_resume,
                    error=error,
                    usage=usage,
                ),
            ]

        case _:
            return []


@dataclass(slots=True)
class AgyRunner(ResumeTokenMixin, JsonlSubprocessRunner):
    engine: EngineId = ENGINE
    resume_re: re.Pattern[str] = _RESUME_RE

    agy_cmd: str = "agy"
    model: str | None = None
    effort: str | None = None
    mode: str | None = None
    agent: str | None = None
    dangerously_skip_permissions: bool = False
    sandbox: bool = False
    disable_slash_commands: bool = True
    print_timeout: str | None = None
    extra_args: list[str] = field(default_factory=list)
    session_title: str = "agy"
    logger = logger

    def format_resume(self, token: ResumeToken) -> str:
        if token.engine != ENGINE:
            raise RuntimeError(f"resume token is for engine {token.engine!r}")
        return f"`agy --resume {token.value}`"

    def _build_args(self, prompt: str, resume: ResumeToken | None) -> list[str]:
        _ = prompt
        run_options = get_run_options()
        args: list[str] = [
            *self.extra_args,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        if self.disable_slash_commands:
            args.append("--disable-slash-commands")
        if resume is not None:
            args.extend(["--resume", resume.value])
        model = self.model
        if run_options is not None and run_options.model:
            model = run_options.model
        if model:
            args.extend(["--model", str(model)])
        effort = self.effort
        if run_options is not None and run_options.reasoning:
            effort = run_options.reasoning
        if effort:
            args.extend(["--effort", str(effort)])
        if self.mode:
            args.extend(["--mode", self.mode])
        if self.agent:
            args.extend(["--agent", self.agent])
        if self.dangerously_skip_permissions:
            args.append("--dangerously-skip-permissions")
        if self.sandbox:
            args.append("--sandbox")
        if self.print_timeout:
            args.extend(["--print-timeout", self.print_timeout])
        return args

    def command(self) -> str:
        return self.agy_cmd

    def build_args(
        self,
        prompt: str,
        resume: ResumeToken | None,
        *,
        state: Any,
    ) -> list[str]:
        _ = state
        return self._build_args(prompt, resume)

    def stdin_payload(
        self,
        prompt: str,
        resume: ResumeToken | None,
        *,
        state: Any,
    ) -> bytes | None:
        _ = resume, state
        payload = json.dumps(
            {"event": "user", "message": {"content": prompt}},
            ensure_ascii=False,
        )
        return f"{payload}\n".encode()

    def new_state(self, prompt: str, resume: ResumeToken | None) -> AgyStreamState:
        _ = prompt, resume
        return AgyStreamState()

    def start_run(
        self,
        prompt: str,
        resume: ResumeToken | None,
        *,
        state: AgyStreamState,
    ) -> None:
        _ = prompt, resume, state

    def decode_jsonl(
        self,
        *,
        line: bytes,
    ) -> agy_schema.AgyEvent:
        return agy_schema.decode_event(line)

    def decode_error_events(
        self,
        *,
        raw: str,
        line: str,
        error: Exception,
        state: AgyStreamState,
    ) -> list[TakopiEvent]:
        if isinstance(error, msgspec.DecodeError):
            self.get_logger().warning(
                "jsonl.msgspec.invalid",
                tag=self.tag(),
                error=str(error),
                error_type=error.__class__.__name__,
            )
            return []
        return super().decode_error_events(
            raw=raw,
            line=line,
            error=error,
            state=state,
        )

    def invalid_json_events(
        self,
        *,
        raw: str,
        line: str,
        state: AgyStreamState,
    ) -> list[TakopiEvent]:
        _ = raw, line, state
        return []

    def translate(
        self,
        data: agy_schema.AgyEvent,
        *,
        state: AgyStreamState,
        resume: ResumeToken | None,
        found_session: ResumeToken | None,
    ) -> list[TakopiEvent]:
        return translate_agy_event(
            data,
            title=self.session_title,
            state=state,
            factory=state.factory,
            resume=resume,
            found_session=found_session,
        )

    def process_error_events(
        self,
        rc: int,
        *,
        resume: ResumeToken | None,
        found_session: ResumeToken | None,
        state: AgyStreamState,
    ) -> list[TakopiEvent]:
        message = f"agy failed (rc={rc})."
        resume_for_completed = found_session or state.found_session or resume
        return [
            self.note_event(message, state=state, ok=False),
            state.factory.completed_error(
                error=message,
                answer=state.last_assistant_text or "",
                resume=resume_for_completed,
            ),
        ]

    def stream_end_events(
        self,
        *,
        resume: ResumeToken | None,
        found_session: ResumeToken | None,
        state: AgyStreamState,
    ) -> list[TakopiEvent]:
        session = found_session or state.found_session
        if not session:
            message = "agy finished but no conversation_id was captured"
            return [
                state.factory.completed_error(
                    error=message,
                    answer=state.last_assistant_text or "",
                    resume=resume,
                )
            ]

        message = "agy finished without a result event"
        return [
            state.factory.completed_error(
                error=message,
                answer=state.last_assistant_text or "",
                resume=session,
            )
        ]


def _optional_str(
    config: EngineConfig,
    key: str,
    config_path: Path,
) -> str | None:
    value = config.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"Invalid `agy.{key}` in {config_path}; expected a string.")
    cleaned = value.strip()
    return cleaned or None


def _optional_bool(
    config: EngineConfig,
    key: str,
    config_path: Path,
    *,
    default: bool,
) -> bool:
    value = config.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"Invalid `agy.{key}` in {config_path}; expected a boolean.")
    return value


def _format_numeric_timeout(value: int | float, config_path: Path) -> str:
    if not math.isfinite(value) or value < 0:
        raise ConfigError(
            f"Invalid `agy.print_timeout` in {config_path}; expected a non-negative finite duration."
        )
    if value == 0:
        return "0s"
    if isinstance(value, int):
        if value * _NS_PER_SECOND > _MAX_GO_DURATION_NS:
            raise ConfigError(
                f"Invalid `agy.print_timeout` in {config_path}; duration exceeds Go time.Duration max."
            )
        return f"{value}s"
    dec = Decimal(str(value))
    if dec * _NS_PER_SECOND > _MAX_GO_DURATION_NS:
        raise ConfigError(
            f"Invalid `agy.print_timeout` in {config_path}; duration exceeds Go time.Duration max."
        )
    normalized = dec.normalize()
    return f"{format(normalized, 'f')}s"


def _validate_go_duration(value: str, config_path: Path) -> str:
    if _GO_DURATION_ZERO_RE.fullmatch(value):
        return value
    if not _GO_DURATION_RE.fullmatch(value):
        raise ConfigError(
            f"Invalid `agy.print_timeout` in {config_path}; expected a valid Go duration (e.g. '30s', '1m30s', '0s')."
        )
    total_ns = Fraction(0)
    for match in _GO_DURATION_PART_RE.finditer(value):
        num_str = match.group("num")
        unit_ns = _GO_DURATION_UNIT_NS[match.group("unit")]
        if "." in num_str:
            int_part, frac_part = num_str.split(".", 1)
        else:
            int_part, frac_part = num_str, ""
        stripped_int = int_part.lstrip("0")
        if len(stripped_int) > 19:
            raise ConfigError(
                f"Invalid `agy.print_timeout` in {config_path}; duration exceeds Go time.Duration max."
            )
        int_val = int(stripped_int) if stripped_int else 0
        if int_val * unit_ns > _MAX_GO_DURATION_NS:
            raise ConfigError(
                f"Invalid `agy.print_timeout` in {config_path}; duration exceeds Go time.Duration max."
            )
        part_ns = Fraction(int_val * unit_ns)
        trimmed_frac = frac_part.rstrip("0")
        if trimmed_frac:
            part_ns += Fraction(int(trimmed_frac) * unit_ns, 10 ** len(trimmed_frac))
        total_ns += part_ns
        if total_ns > _MAX_GO_DURATION_NS:
            raise ConfigError(
                f"Invalid `agy.print_timeout` in {config_path}; duration exceeds Go time.Duration max."
            )
    return value


def _optional_print_timeout(
    config: EngineConfig,
    config_path: Path,
) -> str | None:
    value = config.get("print_timeout")
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(
            f"Invalid `agy.print_timeout` in {config_path}; expected a duration string or number of seconds."
        )
    if isinstance(value, (int, float)):
        return _format_numeric_timeout(value, config_path)
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        return _validate_go_duration(cleaned, config_path)
    raise ConfigError(
        f"Invalid `agy.print_timeout` in {config_path}; expected a duration string or number of seconds."
    )


def build_runner(config: EngineConfig, config_path: Path) -> Runner:
    agy_cmd = shutil.which("agy") or "agy"

    model = _optional_str(config, "model", config_path)
    effort = _optional_str(config, "effort", config_path)
    reasoning = _optional_str(config, "reasoning", config_path)
    resolved_effort = effort if effort is not None else reasoning

    mode = _optional_str(config, "mode", config_path)
    if mode is not None and mode not in _VALID_MODES:
        valid = ", ".join(sorted(_VALID_MODES))
        raise ConfigError(
            f"Invalid `agy.mode` in {config_path}; expected one of: {valid}."
        )

    agent = _optional_str(config, "agent", config_path)
    dangerously_skip_permissions = _optional_bool(
        config,
        "dangerously_skip_permissions",
        config_path,
        default=False,
    )
    sandbox = _optional_bool(config, "sandbox", config_path, default=False)
    disable_slash_commands = _optional_bool(
        config,
        "disable_slash_commands",
        config_path,
        default=True,
    )
    print_timeout = _optional_print_timeout(config, config_path)

    extra_args_value = config.get("extra_args")
    if extra_args_value is None:
        extra_args: list[str] = []
    elif isinstance(extra_args_value, list) and all(
        isinstance(item, str) for item in extra_args_value
    ):
        extra_args = list(extra_args_value)
    else:
        raise ConfigError(
            f"Invalid `agy.extra_args` in {config_path}; expected a list of strings."
        )

    title = model if model is not None else "agy"

    return AgyRunner(
        agy_cmd=agy_cmd,
        model=model,
        effort=resolved_effort,
        mode=mode,
        agent=agent,
        dangerously_skip_permissions=dangerously_skip_permissions,
        sandbox=sandbox,
        disable_slash_commands=disable_slash_commands,
        print_timeout=print_timeout,
        extra_args=extra_args,
        session_title=title,
    )


BACKEND = EngineBackend(
    id="agy",
    build_runner=build_runner,
    cli_cmd="agy",
)
