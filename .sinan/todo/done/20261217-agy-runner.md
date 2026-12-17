---
added: 2026-12-17
found-during: scoping agy (Antigravity CLI) engine support in takopi
owner: src/takopi/runners/agy.py
cost: edit plus repo verification gate (ruff, ty, pytest with 81% branch coverage); optional local agy call if refreshing live stream-json fixtures
blocks: 20261217-agy-runner-docs
tags: bin, design
completed: 2026-12-17
by: 65b6a2a5ce041013dac9b6f56a924d4494f59e72
---

**What.** Add a first-class v1 `agy` (Google Antigravity CLI) engine runner using `JsonlSubprocessRunner` and `ResumeTokenMixin`, backed by a `msgspec` stream-json schema, entry-point registration, Telegram `/reasoning` override support, and full unit/fixture test coverage.

**Why.** Takopi currently ships 4 built-in engine backends (`codex`, `claude`, `opencode`, `pi`) in `pyproject.toml:42-46` and lists 3 reasoning-capable engines (`claude`, `codex`, `pi`) in `src/takopi/telegram/engine_overrides.py:11-15`. Antigravity CLI (`agy`) is installed locally (`/home/echozulu/.local/bin/agy`) and already provides a headless NDJSON streaming interface (`--output-format stream-json`), session resumption (`--resume` / `--conversation` / `-r`), and `--model` / `--effort` flags, so it maps directly onto Takopi's existing `JsonlSubprocessRunner` architecture (existing runners are 911–1,190 lines across schema, runner, and tests).

**Gotchas.**
- **Discriminator field is `event`, not `type`.** `agy --output-format stream-json` emits NDJSON objects discriminated by `"event"` (`init`, `step_update`, `result`) — use `tag_field="event"` in `msgspec.Struct` definitions, unlike `src/takopi/schemas/claude.py:11` (`tag_field="type"`).
  - `init`: `{"event":"init","conversation_id":"<id>","init":{"cwd","tools","permission_mode","model"?,"agent"?}}` → emit `StartedEvent` immediately so `JsonlSubprocessRunner` acquires the per-session lock early.
  - `step_update`: `{"event":"step_update","step_update":{"conversation_id","step_index","state":"ACTIVE"|"DONE","step_type":"user_input"|"agent_response"|"tool"|"checkpoint","tool_name"?,"text_delta"?,"duration_seconds"?,"usage"?,"tool_info"?,"subagent_info"?}}` → key tool actions by `f"agy.step.{step_index}"`; emit `action_started` on `ACTIVE` (or first seen) and `action_completed(ok=tool_info.error is None)` on `DONE`; accumulate `text_delta` chunks on `agent_response` into `state.last_assistant_text` as a fallback if `result.response` is empty; map `subagent_info` to `kind="subagent"`.
  - `result`: `{"event":"result","result":{"conversation_id","status":"SUCCESS"|"ERROR"|"CANCELED"|"INTERRUPTED"|"INVALID"|"WAITING"|"RUNNING","response","error"?,"duration_seconds","num_turns","usage"}}` → emit `CompletedEvent(ok=(status == "SUCCESS"), ...)`.
- **Prompt delivery and slash commands.** Either pass `--input-format stream-json --output-format stream-json` and send `{"event":"user","message":{"content": prompt}}\n` via `stdin_payload()` (avoiding argv length limits and leading-dash prompt ambiguity since `JsonlSubprocessRunner` closes stdin after sending), or pass `-p <prompt> --output-format stream-json`. Default `--disable-slash-commands` on (configurable via `[agy]`), because prompts starting with `/` (like `/model` or `/usage`) are intercepted by the CLI and fail in streaming mode.
- **Tool name and parameter differences.** `src/takopi/runners/tool_actions.py:22-90` matches Claude/Codex tool names (`bash`, `read`, `edit`, `write`, `websearch`, `task`) and `file_path`/`path`/`command`. `agy` uses `run_command` (`CommandLine`), `read_file` / `edit_file` / `write_file` / `write_to_file` (`Path`), `search_web` (`query`), `invoke_subagent` (`Role`/`Prompt`); normalize these in `runners/agy.py` so Telegram progress rendering shows clean command/file_change/web_search/subagent actions.
- **Early errors emit empty `conversation_id`.** Unknown `--model` or missing auth emits a `result` event with `conversation_id: ""` and `status: "ERROR"` before any `init` event (and exits `1`). Fall back to `found_session or resume` rather than constructing an empty `ResumeToken`.
- **Headless permission soft-denials.** Without `--dangerously-skip-permissions` or `permissions.allow` rules in `~/.gemini/antigravity-cli/settings.json`, unapproved tool calls in headless mode are soft-denied while the process still exits `0`. Support `[agy]` config keys: `model`, `effort` (or `reasoning`), `mode` (`accept-edits` | `auto` | `plan`), `agent`, `dangerously_skip_permissions`, `sandbox`, `disable_slash_commands`, `print_timeout`, and `extra_args`.
- **Resume line format.** `agy` accepts `--resume`, `--conversation`, and `-r`; format canonically as `` `agy --resume <id>` `` and match `(?:--resume|--conversation|-r)` in `_RESUME_RE`.
- **Reasoning levels.** `agy --help` accepts `--effort` values `none|low|medium|high|xhigh|max`; register `"agy"` in `REASONING_LEVELS_BY_ENGINE` in `src/takopi/telegram/engine_overrides.py:11-15` and respect `get_run_options()` (`model` and `reasoning`) in `build_args`.
- **Coverage gate.** `pyproject.toml:70` enforces `--cov-branch --cov-fail-under=81` across `takopi`.

**Done when.**
- command: `uv run ruff format --check src tests`
- command: `uv run ruff check src tests`
- command: `uv run ty check src tests`
- command: `uv run pytest`
- command: `uv run python -c "from takopi import engines; b = engines.get_backend('agy'); assert b.id == 'agy' and (b.cli_cmd or b.id) == 'agy'"`
- prose: `src/takopi/schemas/agy.py` defines `msgspec` structs (`tag_field="event"`) for `init`, `step_update`, and `result` events, and `src/takopi/runners/agy.py` implements `AgyRunner`, `translate_agy_event`, `build_runner`, and `BACKEND` following `docs/how-to/add-a-runner.md` (single `StartedEvent`, single `CompletedEvent` last, matching resume token, process/stream-end error fallbacks).
- prose: `src/takopi/telegram/engine_overrides.py` includes `"agy"` in `REASONING_LEVELS_BY_ENGINE`, and `tests/test_agy_schema.py`, `tests/test_agy_runner.py`, `tests/test_runner_run_options.py`, and `tests/test_telegram_engine_overrides.py` cover schema decoding, resume parsing, success/error/early-error translation fixtures, session lock serialization, and model/reasoning overrides.

**Files.**
pyproject.toml:42-46
src/takopi/runners/claude.py:1-486
src/takopi/schemas/claude.py:1-238
src/takopi/runners/tool_actions.py:1-90
src/takopi/runners/run_options.py:1-38
src/takopi/runner.py:143-698
src/takopi/telegram/engine_overrides.py:10-16
tests/test_claude_runner.py:1
tests/test_claude_schema.py:1
tests/test_runner_run_options.py:1-81
tests/test_telegram_engine_overrides.py:1-45
docs/how-to/add-a-runner.md:1-644

**Resolution.** Landed `feat/todo-20261217-agy-runner` into `master` at `65b6a2a5ce041013dac9b6f56a924d4494f59e72` after 4 adversarial review rounds (run report `.sinan/runs/20261217T0804Z-feat~todo-20261217-agy-runner.md`). Implemented `src/takopi/schemas/agy.py`, `src/takopi/runners/agy.py`, `pyproject.toml` entry point, `src/takopi/telegram/engine_overrides.py`, fixtures, and tests, using `--input-format stream-json --output-format stream-json` with `stdin_payload()` and `--disable-slash-commands` defaulting on. Per-criterion verification on `master` (`65b6a2a5ce041013dac9b6f56a924d4494f59e72`, `git merge-base --is-ancestor` confirmed): `uv run ruff format --check src tests` exit 0; `uv run ruff check src tests` exit 0; `uv run ty check src tests` exit 0; `uv run pytest` exit 0 (704 passed, 82.35% branch coverage); `uv run python -c "from takopi import engines; b = engines.get_backend('agy'); assert b.id == 'agy' and (b.cli_cmd or b.id) == 'agy'"` exit 0; prose 1 signed off by supervisor after inspecting `src/takopi/schemas/agy.py` (`tag_field="event"`, `InitEvent`/`StepUpdateEvent`/`ResultEvent`) and `src/takopi/runners/agy.py` (`AgyRunner`, `translate_agy_event`, `build_runner`, `BACKEND`, `process_error_events`, `stream_end_events`); prose 2 signed off by supervisor after inspecting `src/takopi/telegram/engine_overrides.py:11-16` (`"agy"` in `REASONING_LEVELS_BY_ENGINE`) and test coverage across `tests/test_agy_schema.py`, `tests/test_agy_runner.py`, `tests/test_runner_run_options.py`, and `tests/test_telegram_engine_overrides.py`.
