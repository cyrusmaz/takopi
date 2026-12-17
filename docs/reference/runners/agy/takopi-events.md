# Agy -> Takopi event mapping

This document describes how the `agy` runner translates `agy --input-format stream-json --output-format stream-json` JSONL events into Takopi's normalized event model (`StartedEvent`, `ActionEvent`, `CompletedEvent`).

> **Authoritative source:** The schema definitions are in `src/takopi/schemas/agy.py` and the translation logic is in `src/takopi/runners/agy.py`. When in doubt, refer to the code.

---

## 1. Input stream contract

`AgyRunner` invokes `agy` with:

```text
agy [extra_args...] --input-format stream-json --output-format stream-json [options...]
```

and writes a single NDJSON line to stdin before closing it:

```json
{"event": "user", "message": {"content": "<prompt>"}}
```

Stdout lines are decoded via `takopi.schemas.agy.decode_event` into `InitEvent | StepUpdateEvent | ResultEvent`. Stderr is drained separately to the logger.

---

## 2. Resume tokens and session validation

- Engine id: `agy`
- Canonical resume line:

```text
`agy --resume <conversation_id>`
```

- Resume extraction regex (`_RESUME_RE`):

```regex
(?im)^[ \t]*`?agy[ \t]+(?:--resume|--conversation|-r)[ \t]+(?P<token>[^`\s]+)`?[ \t]*\r?$
```

`extract_resume` returns the last match in a message and treats `conversation_id` as an opaque non-whitespace, non-backtick string.

### Session mismatch protection

To prevent a conflicting `conversation_id` from either crashing `JsonlSubprocessRunner` with an unhandled `RuntimeError` or silently switching the resume footer to a foreign session, `translate_agy_event` validates every incoming `conversation_id` against the active session (`found_session or state.found_session or factory.resume or resume`):

- **`init` mismatch:** Never emits a mismatched `StartedEvent`. Immediately emits a terminal `CompletedEvent(ok=False, resume=active, answer=state.last_assistant_text or "", error="agy init conversation_id '<got>' does not match session '<active>'")`.
- **`step_update` mismatch:** Silently drops the foreign `step_update` (`[]`).
- **`result` mismatch:** Never adopts the foreign `conversation_id`, `response`, or `usage`. Emits `CompletedEvent(ok=False, resume=active, answer=state.last_assistant_text or "", usage=None, error=...)` preserving the established session token (appending `result.error` or the derived status error when present).

---

## 3. Session lifecycle and serialization

`AgyRunner` inherits per-session serialization from `BaseRunner` / `SessionLockMixin` (lock key `agy:<conversation_id>`):

- **Resumed runs (`resume` provided):** Acquires the session lock immediately on entry and holds it until the run finishes.
- **New runs (`resume=None`):** Acquires the session lock as soon as the first `StartedEvent` is yielded and holds it until the run finishes.

---

## 4. Event translation (`agy` JSONL -> Takopi)

### 4.1 `init`

Example:

```json
{"event":"init","conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","init":{"cwd":"/workspace/repo","tools":["run_command"],"permission_mode":"auto","model":"Gemini 4 Neon (High)","agent":"default"}}
```

Mapping:

- If `conversation_id` is empty or missing: ignored (`[]`).
- If `conversation_id` disagrees with the active session: emits terminal error `CompletedEvent` (see Section 2).
- If a `StartedEvent` was already emitted for this run: ignored (`[]`).
- Otherwise emits `StartedEvent`:
    - `resume = ResumeToken(engine="agy", value=conversation_id)`
    - `title = init.model` if non-empty string, else `runner.session_title` (configured `agy.model` or `"agy"`)
    - `meta` = non-`None` subset of `{"cwd", "tools", "permission_mode", "model", "agent"}` from `init` (or `None` if empty)

### 4.2 `step_update`

Before translating the step body:

- If `step_update.conversation_id` is present and disagrees with the active session: ignored (`[]`).
- If no `StartedEvent` has been emitted yet and `step_update.conversation_id` is non-empty: prepends a fallback `StartedEvent(resume=ResumeToken("agy", conversation_id), title=runner.session_title)`.

Then `_translate_step_update` branches on `step_type` (stripped, lowercased):

#### A) `step_type == "agent_response"`

- Handled **before** the `state.completed_actions` duplicate check (`src/takopi/runners/agy.py`), so a later `agent_response` sharing a completed action's `step_index` (such as default `step_index=0`) is still processed.
- Does **not** emit an `ActionEvent`.
- When `text_delta` is a non-empty string, appends it to `state.assistant_text_chunks` for the current `step_index` (resetting the chunk buffer whenever `step_index` changes) and updates `state.last_assistant_text`.
- `state.last_assistant_text` serves as the fallback final answer if `result.response` is empty or the run terminates before `result`.

#### B) Tool and subagent steps

A `step_update` is treated as a tool/subagent step if any of the following hold:

- `step_type == "tool"`
- `tool_info is not None`
- `subagent_info is not None`
- `step_type` is empty and `tool_name` is non-empty
- `action_id` is already tracked in `state.pending_actions`

Step translation rules (`ActionEvent` carries `engine`, `action`, `phase`, `ok`, `message`, and `level`; `id`, `kind`, `title`, and `detail` live on `event.action` of type `Action` per `src/takopi/model.py` and `src/takopi/events.py`):

- **Stable action ID:** `event.action.id = f"agy.step.{step_index}"`. Once an `action_id` completes (`state.completed_actions`), any later non-`agent_response` `step_update` with the same `step_index` is ignored (`agent_response` updates run before this check and are still processed).
- **Name and payload merging:** Tool name resolves in order: `tool_info.name` -> `step_update.tool_name` -> prior pending action name -> `"subagent"` (if `subagent_info` is present) -> `"tool"`. `tool_info.parameters` and `subagent_info` (including element-wise entries in `subagent_info["subagents"]`) are merged across incremental updates for the same `step_index`.
- **Non-`DONE` states** (`(state or "").upper() != "DONE"`, e.g. `"ACTIVE"`):
    - First sighting: stores the `Action` in `state.pending_actions` and emits `ActionEvent(phase="started", action=action)`.
    - Subsequent updates: rebuilds the `Action` with merged fields. If the `Action` is unchanged, emits nothing; otherwise emits `ActionEvent(phase="updated", action=action)`.
- **`DONE` state** (`(state or "").upper() == "DONE"`):
    - If the `step_index` was not previously started, synthesizes `ActionEvent(phase="started", action=action)` first.
    - Extracts errors from `tool_info.error` (`ToolError` `{type, message}` or `str`) or, if absent, from `subagent_info["error"]` / `subagent_info["subagents"][*]["error"]` (also accepts `"Subagents"`).
    - Sets `ok = error_text is None`, records `action_id` in `state.completed_actions`, and emits `ActionEvent(phase="completed", ok=ok, message=error_text, action=Action(id=action.id, kind=action.kind, title=action.title, detail=detail))`.
    - `event.action.detail` includes `name`, `input`, `is_error`, and when present: `subagent_info`, `changes` (for `file_change`), `duration_seconds`, `output`, `error`, and `error_type`.

#### C) Other step types (`user_input`, `checkpoint`, etc.)

Non-tool steps without `tool_info`, `subagent_info`, or a pending `action_id` are ignored (`[]`).

### 4.3 `result`

The terminal `result` event maps to a single `CompletedEvent` (optionally preceded by a fallback `StartedEvent` if no session event was emitted yet):

- `status_ok = (result.status or "").upper() == "SUCCESS"`.
- **Session mismatch:** see Section 2 (`ok=False`, `resume=active`, `answer=state.last_assistant_text or ""`, `usage=None`).
- **Normal path:**
    - `answer = result.response or state.last_assistant_text or ""`
    - `usage = _usage_payload(result) or None` (see Section 6)
    - If `result.conversation_id` is non-empty:
        - Emits fallback `StartedEvent` if none was emitted yet.
        - `resume = active or ResumeToken("agy", result.conversation_id)`, `ok = status_ok`, `error = None if ok else _extract_error(result)`.
    - If `result.conversation_id` is empty/missing and `status_ok`:
        - If an active session already exists: emits fallback `StartedEvent` if needed, then `CompletedEvent(ok=True, resume=active, ...)`.
        - If no session was ever observed: emits `CompletedEvent(ok=False, resume=None, error="agy finished without a conversation_id", ...)`.
    - If `result.conversation_id` is empty/missing and `not status_ok` (e.g. early startup error):
        - Emits `CompletedEvent(ok=False, resume=active, error=_extract_error(result), ...)`.
- **Error text fallback (`_extract_error`):** `result.error` (if non-empty) -> `"agy run failed (<status.lower()>)"` (if `result.status` is non-empty) -> `"agy run failed"`.
- Once `CompletedEvent` is emitted, `JsonlSubprocessRunner` drops any trailing JSONL lines.

### 4.4 Decode errors, process errors, and premature EOF

- **Malformed JSON or unknown `event` tag (`msgspec.DecodeError`):** Logged as a warning (`jsonl.msgspec.invalid`) and ignored (`[]`); does not emit a user-facing warning action or abort the run.
- **Non-zero exit code without `CompletedEvent`:** Emits a warning `ActionEvent` (`phase="completed"`, `ok=False`, `level="warning"`, `message="agy failed (rc=<rc>)."`, with `event.action = Action(id="agy.note.<n>", kind="warning", title="agy failed (rc=<rc>).", detail={})`) followed by `CompletedEvent(ok=False, error="agy failed (rc=<rc>).", answer=state.last_assistant_text or "", resume=found_session or state.found_session or resume)`.
- **Clean EOF (`rc == 0`) without `result`:**
    - If no session was captured: emits `CompletedEvent(ok=False, error="agy finished but no conversation_id was captured", answer=state.last_assistant_text or "", resume=resume)`.
    - If a session was captured: emits `CompletedEvent(ok=False, error="agy finished without a result event", answer=state.last_assistant_text or "", resume=session)`.

---

## 5. Tool name -> `ActionKind` mapping

`agy` tool names are matched case-insensitively. File paths are extracted from `tool_info.parameters` using `_AGY_PATH_KEYS`: `Path`, `TargetFile`, `AbsolutePath`, `DirectoryPath`, `file_path`, `path`.

| Condition / Tool name | `ActionKind` | Title logic |
| --- | --- | --- |
| `subagent_info` present, or `invoke_subagent`, `browser_subagent` | `subagent` | `<role>: <desc>` (or whichever is present; multiple labeled entries add `(+N more)`); fallback to tool name or `"subagent"` |
| `run_command` | `command` | Relativized `CommandLine` / `command_line` / `command` / `Command` (fallback tool name) |
| `edit_file`, `write_file`, `write_to_file`, `replace_file_content`, `multi_replace_file_content`, `sed_file`, `notebook_edit` | `file_change` | Relativized path from `_AGY_PATH_KEYS` (fallback tool name) |
| `read_file`, `view_file` | `tool` | ``read: `<path>` `` (or `"read"`) |
| `find_by_name` | `tool` | `find: <pattern>` from `Pattern` / `pattern` (or `"find"`) |
| `grep_search` | `tool` | `grep: <pattern>` from `Query` / `query` / `Pattern` / `pattern` (or `"grep"`) |
| `list_dir` | `tool` | ``ls: `<path>` `` (or `"ls"`) |
| `search_web` | `web_search` | `query` / `Query` (fallback `"search"`) |
| `read_url_content` | `web_search` | `Url` / `url` (fallback `"fetch"`) |
| `ask_question` | `note` | `"ask user"` |
| Shared fallback (`tool_kind_and_title`) | varies | `bash`/`shell`/`killshell` -> `command`; `edit`/`write`/`notebookedit`/`multiedit` -> `file_change`; `read`/`glob`/`grep`/`find`/`ls` -> `tool`; `websearch`/`web_search`/`webfetch`/`web_fetch` -> `web_search`; `todowrite`/`todoread`/`askuserquestion` -> `note`; `task`/`agent` -> `subagent`; all others -> `tool` with raw tool name |

Notes:

- Whenever `event.action.kind == "file_change"` and a path is found via `_AGY_PATH_KEYS`, `event.action.detail["changes"]` is set to `[{"path": <raw_path>, "kind": "update"}]`.
- For the Agy-specific subagent branch (`subagent_info` present, or `invoke_subagent` / `browser_subagent`), `_subagent_title` inspects `subagents`/`Subagents` entries in `subagent_info` and `tool_info.parameters` (then top-level keys) using role keys (`role`, `Role`, `type_name`, `TypeName`, `agent`, `Agent`, `name`, `Name`) and description keys (`initial_prompt`, `InitialPrompt`, `description`, `Description`, `prompt`, `Prompt`, `task`, `Task`). For multi-entry calls such as `invoke_subagent`, `(+N more)` counts only entries that contribute a non-empty role or description, excluding unlabeled or status-only entries; if no entry (or top-level key) has a non-empty role or description, the title falls back to the tool name (e.g. `"invoke_subagent"`) or `"subagent"`. By contrast, the shared fallback tools `task` and `agent` (when `subagent_info` is absent) also map to `kind="subagent"`, but derive their title from `description`, then `prompt`, then the tool name (`src/takopi/runners/tool_actions.py`).

---

## 6. Usage mapping

`_usage_payload(result)` builds the usage dictionary from `ResultPayload` (omitting `None` fields and returning `{}` when no fields are present), and `translate_agy_event` passes `usage = _usage_payload(result) or None` so `CompletedEvent.usage` becomes `None` when the dict is empty:

```json
{
  "duration_seconds": 5.0,
  "duration_ms": 5000,
  "num_turns": 1,
  "usage": {
    "input_tokens": 1500,
    "output_tokens": 70,
    "thinking_tokens": 25,
    "cache_read_tokens": 800,
    "total_tokens": 1570
  }
}
```

`duration_ms` is computed as `round(result.duration_seconds * 1000)` whenever `result.duration_seconds` is present.
