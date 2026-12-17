# Agy `stream-json` event cheatsheet

`agy --input-format stream-json --output-format stream-json` reads one NDJSON user message per line from stdin and writes **one JSON object per line** (JSONL) to stdout. Each stdout line is discriminated by a top-level `event` field.

> **Authoritative source:** The msgspec schema definitions are in `src/takopi/schemas/agy.py` and test fixtures live under `tests/fixtures/agy_stream_*.jsonl`.

---

## Stdin input format

In `--input-format stream-json` mode, each turn is triggered by writing a single `user` event line to stdin (followed by EOF for single-turn runs):

```json
{"event":"user","message":{"content":"List files and summarize README.md"}}
```

---

## Top-level stdout event lines

Takopi decodes three tagged event types (`tag_field="event"`): `init`, `step_update`, and `result`.

### `init`

Emitted at the start of a conversation turn with session metadata.

Fields:

- `event`: `"init"`
- `conversation_id`: string (optional; session identifier used for `--resume`)
- `init`: object (optional)
    - `cwd`: working directory string (optional)
    - `tools`: array of available tool name strings (optional)
    - `permission_mode`: active permission mode string (optional)
    - `model`: resolved model name string (optional)
    - `agent`: active agent name string (optional)

Example:

```json
{"event":"init","conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","init":{"cwd":"/workspace/repo","tools":["run_command","read_file","edit_file","write_to_file","search_web","invoke_subagent"],"permission_mode":"auto","model":"Gemini 4 Neon (High)","agent":"default"}}
```

### `step_update`

Emitted as conversation steps progress (user input, assistant responses, tool calls, subagent calls, and checkpoints).

Fields:

- `event`: `"step_update"`
- `step_update`: object (required)
    - `conversation_id`: string (optional)
    - `step_index`: integer (default `0`; identifies the step across updates)
    - `state`: string (optional, e.g. `"ACTIVE"`, `"DONE"`)
    - `step_type`: string (optional, e.g. `"user_input"`, `"agent_response"`, `"tool"`, `"checkpoint"`)
    - `tool_name`: string (optional)
    - `text_delta`: string (optional; incremental text chunk on `agent_response` steps)
    - `duration_seconds`: float (optional)
    - `usage`: `Usage` object (optional)
    - `tool_info`: `ToolInfo` object (optional)
    - `subagent_info`: arbitrary JSON object (optional)

#### Example: non-tool lifecycle steps (`user_input`, `checkpoint`)

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":0,"state":"DONE","step_type":"user_input"}}
```

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":7,"state":"DONE","step_type":"checkpoint"}}
```

#### Example: `agent_response` (streaming text deltas)

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":8,"state":"ACTIVE","step_type":"agent_response","text_delta":"Updated notes.md "}}
```

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":8,"state":"DONE","step_type":"agent_response","text_delta":"successfully.","duration_seconds":1.0,"usage":{"input_tokens":500,"output_tokens":20,"thinking_tokens":5,"cache_read_tokens":800,"total_tokens":520}}}
```

#### Example: `tool` (`ACTIVE` -> `DONE`)

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":2,"state":"ACTIVE","step_type":"tool","tool_name":"run_command","tool_info":{"name":"run_command","parameters":{"CommandLine":"ls -la"}}}}
```

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":2,"state":"DONE","step_type":"tool","tool_name":"run_command","duration_seconds":0.12,"tool_info":{"name":"run_command","parameters":{"CommandLine":"ls -la"},"output":"README.md\npyproject.toml\n"}}}
```

#### Example: `tool` error (headless permission soft-denial or string error)

Structured `ToolError` object:

```json
{"event":"step_update","step_update":{"conversation_id":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","step_index":1,"state":"DONE","step_type":"tool","tool_name":"run_command","duration_seconds":0.02,"tool_info":{"name":"run_command","parameters":{"CommandLine":"rm -rf /tmp/test"},"error":{"type":"PERMISSION_DENIED","message":"permission denied in headless mode"}}}}
```

Plain string error:

```json
{"event":"step_update","step_update":{"conversation_id":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","step_index":2,"state":"DONE","step_type":"tool","tool_name":"run_command","tool_info":{"name":"run_command","error":"command exited with status 1"}}}
```

#### Example: subagent tool (`invoke_subagent`)

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":6,"state":"ACTIVE","step_type":"tool","tool_name":"invoke_subagent","tool_info":{"name":"invoke_subagent","parameters":{"Subagents":[{"TypeName":"researcher","InitialPrompt":"Inspect schemas"}]}},"subagent_info":{"subagents":[{"type_name":"researcher","role":"researcher","initial_prompt":"Inspect schemas","status":"RUNNING"}]}}}
```

```json
{"event":"step_update","step_update":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","step_index":6,"state":"DONE","step_type":"tool","tool_name":"invoke_subagent","duration_seconds":2.1,"tool_info":{"name":"invoke_subagent","parameters":{"Subagents":[{"TypeName":"researcher","InitialPrompt":"Inspect schemas"}]},"output":"done"},"subagent_info":{"subagents":[{"type_name":"researcher","role":"researcher","initial_prompt":"Inspect schemas","status":"DONE"}]}}}
```

### `result`

Terminal event emitted at the end of a turn.

Fields:

- `event`: `"result"`
- `result`: object (required)
    - `conversation_id`: string (optional; may be empty on early startup errors)
    - `status`: string (optional; uppercased and compared case-insensitively against `"SUCCESS"` — e.g. `"SUCCESS"`, `"success"`, `"Success"` — while anything else such as `"ERROR"` indicates failure. `"SUCCESS"` yields `ok=True` only when a session ID is available from `result.conversation_id` or an already-active session **and** does not conflict with an already-established session: missing a session ID altogether produces `ok=False`, and a conflicting `result.conversation_id` also produces `ok=False` while preserving the established session token and discarding the foreign `response` and `usage`.)
    - `response`: final response text string (optional)
    - `error`: error message string (optional)
    - `duration_seconds`: float (optional)
    - `num_turns`: integer (optional)
    - `usage`: `Usage` object (optional)
    - `finished_reason`: string (optional, e.g. `"stop"`, `"error"`)

#### Example: success

```json
{"event":"result","result":{"conversation_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","status":"SUCCESS","response":"Updated notes.md successfully (final summary).","duration_seconds":5.0,"num_turns":1,"usage":{"input_tokens":1500,"output_tokens":70,"thinking_tokens":25,"cache_read_tokens":800,"total_tokens":1570}}}
```

#### Example: error after tool denial

```json
{"event":"result","result":{"conversation_id":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","status":"ERROR","response":"","error":"turn failed after tool denial","duration_seconds":1.2,"num_turns":1,"usage":{"input_tokens":300,"output_tokens":15,"thinking_tokens":0,"cache_read_tokens":0,"total_tokens":315},"finished_reason":"error"}}
```

#### Example: early error (no conversation created)

```json
{"event":"result","result":{"conversation_id":"","status":"ERROR","response":"","error":"invalid model selection: model nonexistent is not recognized","duration_seconds":0,"num_turns":0,"usage":{"input_tokens":0,"output_tokens":0,"thinking_tokens":0,"cache_read_tokens":0,"total_tokens":0},"finished_reason":"error"}}
```

---

## Shared nested objects

### `Usage`

Used in `step_update.usage` and `result.usage`:

- `input_tokens`: int (optional)
- `output_tokens`: int (optional)
- `thinking_tokens`: int (optional)
- `cache_read_tokens`: int (optional)
- `total_tokens`: int (optional)

### `ToolInfo` and `ToolError`

Used in `step_update.tool_info`:

- `name`: string (optional)
- `parameters`: JSON object (optional)
- `output`: any JSON value (optional)
- `error`: `ToolError` object (`{type?: string, message?: string}`) or plain string (optional)

---

## Schema decoding notes

- Every struct in `src/takopi/schemas/agy.py` sets `forbid_unknown_fields=False`, so additional fields added by newer `agy` releases inside `init`, `step_update`, or `result` are ignored cleanly.
- Unknown top-level `"event"` tags and malformed JSON lines raise `msgspec.DecodeError`. `AgyRunner` catches `msgspec.DecodeError`, logs `jsonl.msgspec.invalid`, and ignores the line so streaming continues.
