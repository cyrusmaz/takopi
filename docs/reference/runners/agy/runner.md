# Agy Runner

This runner integrates the Google Antigravity CLI (`agy`) as a built-in Takopi engine (`engine = "agy"`, entry point `takopi.runners.agy:BACKEND`).

> **Authoritative source:** The runner implementation is in `src/takopi/runners/agy.py` and the JSONL schema is in `src/takopi/schemas/agy.py`.

---

## Scope

### Capabilities

- Run `agy` headlessly using `--input-format stream-json --output-format stream-json`.
- Deliver prompts over stdin as NDJSON `user` events (so prompts starting with `-` do not require CLI flag guarding).
- Stream live progress by translating `init`, `step_update`, and `result` JSONL events into Takopi `started`, `action`, and `completed` events.
- Resume conversations via `--resume <conversation_id>` using a canonical backticked resume line.
- Support per-chat and per-topic Telegram overrides for `/model` and `/reasoning` (mapped to `--effort` with levels `none`, `low`, `medium`, `high`, `xhigh`, `max`).

### Non-goals

- Interactive TUI flows (interactive session picker, interactive permission dialogs, or mid-run `ask_question` prompts).
- Mid-turn steering or cooperative turn interrupts (runs use the subprocess `JsonlSubprocessRunner` lifecycle).

---

## Installation and authentication

Install the `agy` CLI and ensure `agy` is available on `PATH` (Takopi resolves `shutil.which("agy") or "agy"`).

### Headless authentication

`agy` headless (`stream-json`) mode does not open an interactive sign-in flow and requires cached credentials from a prior login. Before using `agy` with Takopi, sign in interactively:

```sh
agy login
```

On remote or headless hosts without a browser, use:

```sh
agy login --no-browser
```

You can also sign in by running `agy` interactively once, and verify cached authentication status with:

```sh
agy login --status
```

---

## UX and behavior

### Engine selection

- Default: `takopi` (resolves the startup default engine from `TAKOPI__DEFAULT_ENGINE`, then `default_engine` in `~/.takopi/takopi.toml`, defaulting to `"codex"`)
- CLI override: `takopi agy` (overrides both `TAKOPI__DEFAULT_ENGINE` and `default_engine` in `takopi.toml`)
- Chat directive: prefix a message with `/agy`

### Resume UX (canonical line)

When a session token is present and resume lines are enabled (`transports.telegram.show_resume_line`, or in stateless mode), Takopi appends a single backticked resume line at the end of a run:

```text
`agy --resume <conversation_id>`
```

In stateful chat or topic modes with `show_resume_line = false` (the Assistant and Workspace onboarding defaults), Takopi omits the resume footer. Runs that fail before a `conversation_id` is established also have no resume token to display.

When extracting a resume token from chat messages, Takopi recognizes all three `agy` resume flags (case-insensitive, with or without surrounding backticks, taking the last matching line):

- `agy --resume <id>`
- `agy --conversation <id>`
- `agy -r <id>`

Conversation IDs are treated as opaque non-whitespace, non-backtick strings.

### Prompt delivery and `--disable-slash-commands`

Takopi sends each prompt on stdin as a single NDJSON line rather than a positional CLI argument:

```json
{"event": "user", "message": {"content": "<prompt>"}}
```

By default, Takopi also passes `--disable-slash-commands` (`disable_slash_commands = true`) so user prompts starting with `/` are delivered verbatim instead of triggering `agy` slash command or skill expansion in print mode. Set `disable_slash_commands = false` in `[agy]` if you want `agy` to expand slash commands and skills.

### Headless permissions and soft-denials

Because Takopi runs `agy` non-interactively, it cannot answer interactive tool-approval prompts. When `agy` attempts to run a tool that is not pre-authorized in headless mode, `agy` returns a **soft denial** (a completed tool `step_update` carrying an error such as `PERMISSION_DENIED`) instead of blocking for confirmation. The model either adapts around the denial or ends the turn with an error.

To authorize tools for headless runs, choose one of:

1. **Execution mode (`mode`):** Set `mode = "auto"` or `mode = "accept-edits"` in `[agy]` (passed as `--mode`). Use `mode = "plan"` for read-only planning.
2. **Pre-approved allow rules (`settings.json`):** Add explicit allow rules under `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`.
3. **Skip all permission prompts (`dangerously_skip_permissions`):** Set `dangerously_skip_permissions = true` in `[agy]` to pass `--dangerously-skip-permissions`. This auto-approves all tool permission requests without prompting — use only in trusted environments and consider pairing with `sandbox = true` (`--sandbox`).

---

## Configuration

Configure the `agy` engine under `[agy]` in `~/.takopi/takopi.toml`:

=== "takopi config"

    ```sh
    takopi config set default_engine "agy"
    takopi config set agy.model "gemini-3-pro"
    takopi config set agy.effort "high"
    takopi config set agy.mode "auto"
    takopi config set agy.agent "default"
    takopi config set agy.dangerously_skip_permissions false
    takopi config set agy.sandbox false
    takopi config set agy.disable_slash_commands true
    takopi config set agy.print_timeout "0s"
    takopi config set agy.extra_args "[]"
    ```

=== "toml"

    ```toml
    # ~/.takopi/takopi.toml

    default_engine = "agy"

    [agy]
    model = "gemini-3-pro"
    effort = "high"
    # reasoning = "high"              # alias for effort (effort takes precedence)
    mode = "auto"                     # "accept-edits", "auto", or "plan"
    agent = "default"
    dangerously_skip_permissions = false
    sandbox = false
    disable_slash_commands = true
    print_timeout = "0s"              # Go duration string or non-negative seconds
    extra_args = []
    ```

| Key | Type | Default | CLI flag / behavior |
| --- | --- | --- | --- |
| `model` | string | (unset) | Passed as `--model <model>`. Also used as the default session title (fallback `"agy"`). Overridden at runtime by Telegram `/model`. |
| `effort` | string | (unset) | Passed as `--effort <effort>` (`none`, `low`, `medium`, `high`, `xhigh`, `max`). Overridden at runtime by Telegram `/reasoning`. |
| `reasoning` | string | (unset) | Fallback alias for `effort`; used as `--effort` only when `effort` is unset or blank. |
| `mode` | `"accept-edits"`\|`"auto"`\|`"plan"` | (unset) | Passed as `--mode <mode>` (whitespace-stripped; blank strings are treated as unset). Any other non-empty string raises a `ConfigError`. |
| `agent` | string | (unset) | Passed as `--agent <agent>`. |
| `dangerously_skip_permissions` | bool | `false` | Appends `--dangerously-skip-permissions` when `true`. |
| `sandbox` | bool | `false` | Appends `--sandbox` when `true`. |
| `disable_slash_commands` | bool | `true` | Appends `--disable-slash-commands` when `true`. |
| `print_timeout` | string\|int\|float | (unset) | Passed as `--print-timeout <duration>`. When unset or blank, the flag is omitted (`agy` defaults to `0s`, waiting until the turn completes). |
| `extra_args` | string[] | `[]` | Prepended verbatim before Takopi-managed CLI flags. |

### Optional string normalization

Optional string keys (`model`, `effort`, `reasoning`, `mode`, `agent`) are stripped of surrounding whitespace (`str.strip()`), and blank strings (`""` or whitespace-only) are treated as unset (`None`) before validation and flag assembly:

- `mode = ""` or whitespace-only omits `--mode` without raising a `ConfigError`.
- `" plan "` normalizes to `--mode plan`.
- Only non-empty strings outside `"accept-edits"`, `"auto"`, and `"plan"` raise a `ConfigError`.
- A blank `effort` falls back to `reasoning` (and a blank `model` omits `--model` and falls back to `"agy"` as the default session title).

### `print_timeout` validation

`agy --print-timeout` parses durations with Go's `time.ParseDuration`, and Takopi validates `agy.print_timeout` up front so invalid values raise a `ConfigError` during runner construction rather than failing at `agy` runtime (see [Invalid `[agy]` configuration fallback](#invalid-agy-configuration-fallback) when `agy` is not the effective startup default engine):

- **Numbers (`int` or `float`, seconds):** Must be finite and `>= 0`. `0` / `0.0` is formatted as `"0s"`. Positive numbers are formatted as seconds without scientific notation (e.g. `30` -> `"30s"`, `1.5` -> `"1.5s"`, `1e-5` -> `"0.00001s"`). Booleans are rejected.
- **Strings:** Must be `"0"` / `"+0"` or a non-negative Go duration sequence using ASCII digits (`0`–`9`, optional decimal fraction) with units `ns`, `us`, `µs`, `μs`, `ms`, `s`, `m`, or `h` (e.g. `"0s"`, `"30s"`, `"1m30s"`, `"500ms"`). Unitless non-zero strings (e.g. `"10"`), negative values, and non-ASCII digits are rejected.
- **Upper bound:** Total duration must fit in Go's signed 64-bit nanosecond `time.Duration` (`<= 9223372036854775807ns`).

### Invalid `[agy]` configuration fallback

How Takopi handles a `ConfigError` from `[agy]` (such as an invalid non-empty `mode`, a malformed `print_timeout`, or a wrong value type) depends on the **effective startup default engine**, resolved in precedence order: CLI override (e.g. `takopi agy` or `takopi codex`) -> `TAKOPI__DEFAULT_ENGINE` environment variable -> `default_engine` in `takopi.toml` -> `"codex"`:

- **Effective startup default is `agy`:** Startup fails immediately with `ConfigError`.
- **Effective startup default is another engine:** `src/takopi/runtime_loader.py` logs a `setup.warning`, marks the `agy` router entry `bad_config`, and rebuilds `AgyRunner` with an empty `{}` config. Provided the `agy` CLI is installed on `PATH`, `src/takopi/router.py` treats `"bad_config"` entries as available (`RunnerEntry.available` is `True`), so `agy` remains runnable with default settings. If `agy` is missing from `PATH`, `runtime_loader.py` overwrites the status with `missing_cli` (`RunnerEntry.available` becomes `False`).

**Operational consequence:** When another engine is the effective startup default and `agy` is installed on `PATH`, an invalid `[agy]` setting (such as a malformed `print_timeout`) silently drops **all** other `[agy]` settings — including restrictions like `sandbox = true` or `mode = "plan"` — and runs `agy` with default runner options until the invalid setting is fixed.

---

## Subprocess invocation

For each run, `AgyRunner` spawns `agy` in the current project/worktree directory with flags assembled in this order:

```text
agy [extra_args...] \
  --input-format stream-json \
  --output-format stream-json \
  [--disable-slash-commands] \
  [--resume <conversation_id>] \
  [--model <model>] \
  [--effort <effort>] \
  [--mode <mode>] \
  [--agent <agent>] \
  [--dangerously-skip-permissions] \
  [--sandbox] \
  [--print-timeout <duration>]
```

- Stdin receives one NDJSON line (`{"event": "user", "message": {"content": "<prompt>"}}`) and is then closed.
- Stdout is read line-by-line as JSONL and translated to Takopi events.
- Stderr is drained and logged separately (not merged into stdout).

---

## Further reading

- [Stream JSON cheatsheet](stream-json-cheatsheet.md) — `agy` NDJSON input and `init` / `step_update` / `result` stdout event shapes.
- [Takopi events](takopi-events.md) — exact translation rules, session validation, tool mapping, and error handling.
