"""Google Antigravity CLI (agy) runner."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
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
    r"(?im)^\s*`?agy\s+(?:--resume|--conversation|-r)\s+(?P<token>[^`\s]+)`?\s*$"
)

_VALID_MODES = frozenset({"accept-edits", "auto", "plan"})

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
    pending_actions: dict[str, Action] = field(default_factory=dict)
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
        role = _first_str(tool_input, ("Role", "role", "Agent", "agent")) or _first_str(
            subagent_info, ("role", "Role", "agent", "Agent", "name", "Name")
        )
        desc = _first_str(
            tool_input,
            ("Description", "description", "Prompt", "prompt", "Task", "task"),
        ) or _first_str(
            subagent_info,
            ("description", "Description", "prompt", "Prompt", "task", "Task"),
        )
        if role and desc:
            return "subagent", f"{role}: {desc}"
        return "subagent", role or desc or tool_name or "subagent"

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
    step_type = (update.step_type or "").lower()

    if step_type == "agent_response":
        if isinstance(update.text_delta, str) and update.text_delta:
            if state.assistant_step_index != update.step_index:
                state.assistant_step_index = update.step_index
                state.assistant_text_chunks = [update.text_delta]
            else:
                state.assistant_text_chunks.append(update.text_delta)
            state.last_assistant_text = "".join(state.assistant_text_chunks)
        return []

    is_tool_step = (
        step_type == "tool"
        or update.tool_info is not None
        or update.subagent_info is not None
    )
    if not is_tool_step:
        return []

    action_id = f"agy.step.{update.step_index}"
    tool_info = update.tool_info
    subagent_info = update.subagent_info
    step_state = (update.state or "").upper()

    raw_name = (
        (tool_info.name if tool_info is not None and tool_info.name else None)
        or update.tool_name
        or ("subagent" if subagent_info is not None else "tool")
    )
    raw_input = (
        dict(tool_info.parameters)
        if tool_info is not None and isinstance(tool_info.parameters, dict)
        else {}
    )

    if step_state != "DONE":
        existing = state.pending_actions.get(action_id)
        if existing is None:
            action = _tool_action(
                action_id=action_id,
                tool_name=raw_name,
                tool_input=raw_input,
                subagent_info=subagent_info,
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

        merged_input = raw_input or (
            dict(existing.detail["input"])
            if isinstance(existing.detail.get("input"), dict)
            else {}
        )
        merged_subagent = subagent_info or (
            existing.detail.get("subagent_info")
            if isinstance(existing.detail.get("subagent_info"), dict)
            else None
        )
        action = _tool_action(
            action_id=action_id,
            tool_name=raw_name or str(existing.detail.get("name") or "tool"),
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

    pending = state.pending_actions.pop(action_id, None)
    if pending is not None:
        merged_input = raw_input or (
            dict(pending.detail["input"])
            if isinstance(pending.detail.get("input"), dict)
            else {}
        )
        merged_subagent = subagent_info or (
            pending.detail.get("subagent_info")
            if isinstance(pending.detail.get("subagent_info"), dict)
            else None
        )
        effective_name = raw_name or str(pending.detail.get("name") or "tool")
        if raw_input or (subagent_info is not None and pending.kind != "subagent"):
            action = _tool_action(
                action_id=action_id,
                tool_name=effective_name,
                tool_input=merged_input,
                subagent_info=merged_subagent,
            )
        else:
            action = pending
    else:
        action = _tool_action(
            action_id=action_id,
            tool_name=raw_name,
            tool_input=raw_input,
            subagent_info=subagent_info,
        )

    detail = dict(action.detail)
    if update.duration_seconds is not None:
        detail["duration_seconds"] = update.duration_seconds

    error_text: str | None = None
    if tool_info is not None:
        if tool_info.output is not None:
            detail["output"] = tool_info.output
        if isinstance(tool_info.error, str) and tool_info.error:
            error_text = tool_info.error
            detail["error"] = tool_info.error
    if subagent_info is not None:
        detail["subagent_info"] = subagent_info
        if error_text is None:
            subagent_error = subagent_info.get("error")
            if isinstance(subagent_error, str) and subagent_error:
                error_text = subagent_error
                detail["error"] = subagent_error

    ok = error_text is None
    detail["is_error"] = not ok

    return [
        factory.action_completed(
            action_id=action.id,
            kind=action.kind,
            title=action.title,
            ok=ok,
            detail=detail,
            message=error_text,
        )
    ]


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
            meta: dict[str, Any] = {}
            model: str | None = None
            if init is not None:
                for key in ("cwd", "tools", "permission_mode", "model", "agent"):
                    value = getattr(init, key, None)
                    if value is not None:
                        meta[key] = value
                model = init.model
            token = ResumeToken(engine=ENGINE, value=conversation_id)
            event_title = model if isinstance(model, str) and model else title
            return [factory.started(token, title=event_title, meta=meta or None)]

        case agy_schema.StepUpdateEvent(step_update=update):
            return _translate_step_update(update, state=state, factory=factory)

        case agy_schema.ResultEvent(result=result):
            status = (result.status or "").upper()
            ok = status == "SUCCESS"
            result_text = result.response or ""
            if ok and not result_text and state.last_assistant_text:
                result_text = state.last_assistant_text

            session_id = result.conversation_id
            if isinstance(session_id, str) and session_id:
                completed_resume: ResumeToken | None = ResumeToken(
                    engine=ENGINE, value=session_id
                )
            else:
                completed_resume = found_session or resume or factory.resume

            error = None if ok else _extract_error(result)
            usage = _usage_payload(result)
            return [
                factory.completed(
                    ok=ok,
                    answer=result_text,
                    resume=completed_resume,
                    error=error,
                    usage=usage or None,
                )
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
        resume_for_completed = found_session or resume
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
        if not found_session:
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
                resume=found_session,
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
        if value < 0:
            raise ConfigError(
                f"Invalid `agy.print_timeout` in {config_path}; expected a non-negative duration."
            )
        return f"{value}s"
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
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
