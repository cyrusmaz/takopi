# sinan-run — chore/todo-20261217-agy-runner-docs

**Status:** in progress — round 4/4 granted (supervisor convergence grant)
**UTC start:** 2026-12-17T09:32Z
**Base:** `master`
**Branch:** `chore/todo-20261217-agy-runner-docs`
**Run report:** `.sinan/runs/20261217T0932Z-chore~todo-20261217-agy-runner-docs.md`
**Landing authority:** local-only (default)
**Task:** `20261217-agy-runner-docs` (`.sinan/todo/20261217-agy-runner-docs.md`)
**Iteration cap:** soft cap 3, hard cap 6 (default `sinan-run-batch` grant)

## Actors

| Role | Runtime | Model | Effort | Launch |
| :--- | :--- | :--- | :--- | :--- |
| Orchestrator | Antigravity | gemini-4-neon-high | high | — |
| Builder | Antigravity | gemini-4-neon-high | high | adapter |
| Reviewer | Codex | gpt-6.3-astra | xhigh | adapter |

## Acceptance contract

- command: `uv run --no-sync python scripts/docs_prebuild.py && uv run --group docs zensical build`
- prose: `docs/reference/runners/agy/runner.md`, `docs/reference/runners/agy/stream-json-cheatsheet.md`, and `docs/reference/runners/agy/takopi-events.md` accurately match `src/takopi/runners/agy.py` and `src/takopi/schemas/agy.py` (config keys, resume format, headless auth/permissions, `init`/`step_update`/`result` stream-json events, and Takopi event mapping).
- prose: `docs/reference/runners/index.md`, `zensical.toml`, `docs/reference/config.md`, and `readme.md` include `agy` alongside `codex`, `claude`, `opencode`, and `pi`.

## Iterations

### Round 1/3

- **Builder tip:** `d031779796b422990cee5a39dbdcb19cc2e97633` (`docs(agy): add runner reference, config table, nav entries, and README mentions`)
- **Objective gate:** `MERGEABLE` candidate (clean `merge-tree` vs `master`, `ruff format --check`, `ruff check`, `ty check`, `pytest` 704 passed / 82.33% coverage, `docs_prebuild.py && zensical build` 0.73s)
- **Review scope:** `cumulative` (2 concurrent Codex reviewers: Angle E claims verification + Angles D/F conventions & black-box docs build)
- **Remaining rounds:** 2 (soft cap 3) / 5 (hard cap 6)
- **Single automatic defense-only test-fix pass used:** no
- **Round & cumulative deltas (`sinan-report round --base 3d2056c42a34a3d2f59da06a7e62606e781da5d1`):**
  - `net diff delta`: `+686/-3` (689 lines) across 8 files (`docs/reference/runners/agy/takopi-events.md` +199/-0, `docs/reference/runners/agy/runner.md` +188/-0, `docs/reference/runners/agy/stream-json-cheatsheet.md` +180/-0, run report +64/-0, `docs/reference/config.md` +46/-0, `readme.md` +3/-3, `zensical.toml` +5/-0, `docs/reference/runners/index.md` +1/-0)
  - `cumulative delta`: `+686/-3` (689 lines)
  - `file-set widening`: 1 (`.sinan/runs/20261217T0932Z-chore~todo-20261217-agy-runner-docs.md`)

### Round 2/3

- **Builder tip:** `deec05009c44a278987d978c03c9eb46f55964b1` (`docs(agy): apply round 1 review findings across runner and reference docs`)
- **Objective gate:** `MERGEABLE` candidate (clean `merge-tree` vs `master`, `ruff format --check`, `ruff check`, `ty check`, `pytest` 704 passed / 82.33% coverage, `docs_prebuild.py && zensical build` 0.73s, `sinan-verify citations` 0 errors)
- **Review scope:** `cumulative` (1 fresh Codex reviewer: Angle E claims verification + Angle F black-box Zensical HTML acceptance)
- **Remaining rounds:** 1 (soft cap 3) / 4 (hard cap 6)
- **Single automatic defense-only test-fix pass used:** no
- **Round & cumulative deltas (`sinan-report round --base 3d2056c42a34a3d2f59da06a7e62606e781da5d1`):**
  - `net diff delta`: `+126/-61` (187 lines) across 6 files (`docs/reference/runners/agy/takopi-events.md` +28/-27, run report +42/-4, `docs/reference/runners/agy/stream-json-cheatsheet.md` +23/-23, `docs/reference/runners/agy/runner.md` +24/-4, `docs/reference/config.md` +5/-3, `docs/reference/index.md` +4/-0)
  - `cumulative delta`: `+751/-3` (754 lines)
  - `file-set widening`: 1 (`docs/reference/index.md`)

### Round 3/3

- **Builder tip:** `72b4df1655870740351204791a395c79462dac40` (`docs(agy): apply round 2 review findings across runner and config docs`)
- **Objective gate:** `MERGEABLE` candidate (clean `merge-tree` vs `master`, `ruff format --check`, `ruff check`, `ty check`, `pytest` 704 passed / 82.33% coverage, `docs_prebuild.py && zensical build` 0.74s, `sinan-verify citations` 0 errors)
- **Review scope:** `cumulative` (1 fresh Codex reviewer: Angle E claims verification + Angle F black-box Zensical HTML acceptance)
- **Remaining rounds:** 0 (soft cap 3) / 3 (hard cap 6) — Round 4/4 fixer round granted by supervisor under `sinan-run` §3.6 item 4 (strict deliverable convergence `10 [9 fix-here, 1 deferred] -> 4 -> 1`, Round 3 deliverable delta `+9/-9`, `file-set widening: 0`, zero mechanism/trust-boundary pivot; recorded in `.sinan/runs/20261217T0804Z-batch.md` on `master` at `b68d67fe9d10cc053620fb813d6f1106e86e2ca6`)
- **Single automatic defense-only test-fix pass used:** no
- **Round & cumulative deltas (`sinan-report round --base 3d2056c42a34a3d2f59da06a7e62606e781da5d1`):**
  - `net diff delta`: `+32/-12` (44 lines) across 5 files (run report +23/-3, `docs/reference/runners/agy/runner.md` +5/-5, `docs/reference/runners/agy/takopi-events.md` +2/-2, `docs/reference/config.md` +1/-1, `docs/reference/runners/agy/stream-json-cheatsheet.md` +1/-1)
  - `cumulative delta`: `+771/-3` (774 lines)
  - `file-set widening`: 0

## Findings history

### Round 1 (10 deduplicated findings: 9 `accepted -> fix-here`, 1 `filed / deferred`)

1. **[R1-F1] Secondary-engine invalid `[agy]` config fallback drops settings instead of raising `ConfigError`** (`docs/reference/runners/agy/runner.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document that invalid `[agy]` config raises `ConfigError` when `agy` is `default_engine`, whereas when `agy` is a secondary engine (`runtime_loader.py` / `router.py`), Takopi logs a warning, marks the entry `bad_config`, and falls back to an empty `[agy]` config (which silently drops settings like `sandbox = true` while still allowing `agy` to run).
2. **[R1-F2] 2-space nested Markdown lists flatten in Zensical HTML** (`docs/reference/runners/agy/stream-json-cheatsheet.md`, `docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: use 4-space indentation for all nested Markdown lists across the new `agy` reference pages so Zensical renders true nested `<ul>` elements (keeping `init`, `step_update`, `result`, and event-translation sub-bullets inside their parent items).
3. **[R1-F3] `ActionEvent` fields (`detail`, `kind`, `title`) documented on `ActionEvent` instead of `event.action`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document that `kind`, `title`, and `detail` live on `ActionEvent.action` (`Action`), matching `src/takopi/model.py` and `src/takopi/events.py`.
4. **[R1-F4] Resume footer visibility described as unconditional** (`docs/reference/runners/agy/runner.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: qualify the canonical resume line format with session availability and `show_resume_line` visibility (noting that stateful chat/topic modes with `show_resume_line = false`, as configured by assistant/workspace onboarding, omit the footer).
5. **[R1-F5] Completed action IDs do not suppress subsequent `agent_response` updates sharing `step_index`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document that `agent_response` handling runs before the completed-action duplicate check in `src/takopi/runners/agy.py`, so duplicate suppression by completed action ID applies only to non-`agent_response` step types.
6. **[R1-F6] Blank/whitespace optional string config values (`mode`, `effort`, etc.) accepted as unset** (`docs/reference/runners/agy/runner.md`, check `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document that optional string config keys (`mode`, `effort`, `reasoning`, `model`, `agent`) are stripped and blank strings (`""`, whitespace-only) are treated as unset before validation (so blank `mode` omits `--mode` without raising `ConfigError`, `" plan "` normalizes to `--mode plan`, and blank `effort` falls back to `reasoning`).
7. **[R1-F7] Cheatsheet overstates `result.status` comparison as case-sensitive and omits missing-session failure** (`docs/reference/runners/agy/stream-json-cheatsheet.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: align `stream-json-cheatsheet.md` with `src/takopi/runners/agy.py` and `takopi-events.md`: `result.status` is compared case-insensitively against `"SUCCESS"` (uppercased), and even `"SUCCESS"` yields `ok=False` if no `conversation_id` / active session was established.
8. **[R1-F8] Subagent title `(+N more)` counts only entries with non-empty `role` or `description`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document that `invoke_subagent` counts only subagent entries that contribute a non-empty `role` or `description` for `(+N more)` and falls back to `"invoke_subagent"` when none do.
9. **[R1-F9] Main Reference overview omits Agy runner links** (`docs/reference/index.md`) — `target: deliverable`, `route: fix-here`, `reach: adjacent` (`none`), `parent-clean: no`. **Disposition:** `accepted -> fix-here`. Invariant: add the three `agy` runner reference links under **Runner reference** in `docs/reference/index.md` alongside Claude, Codex, OpenCode, and Pi.
10. **[R1-F10] User-facing how-to and tutorial guides still enumerate only four engines** (`docs/how-to/index.md`, `docs/how-to/switch-engines.md`, `docs/tutorials/first-run.md`) — `target: deliverable`, `route: tracker-candidate`, `reach: peripheral` (`none`), `parent-clean: no`. **Disposition:** `filed / deferred` (deferred tracker entry below; out of scope for reference docs/config/nav/README task).

### Round 2 (4 deduplicated findings: 4 `accepted -> fix-here`; all 9 Round 1 findings settled)

1. **[R2-F1] Invalid `[agy]` config fallback depends on effective startup default engine and CLI availability** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: qualify the fallback rule using the effective startup default engine (CLI override `takopi <engine>` takes precedence over TOML `default_engine` per `src/takopi/cli/run.py` and `src/takopi/runtime_loader.py`), and note that secondary-engine fallback stays runnable only when the `agy` CLI is installed on `PATH` (otherwise `runtime_loader.py` overwrites `bad_config` with `missing_cli` / `available=False`).
2. **[R2-F2] Cheatsheet `result.status` omits session-mismatch failure condition** (`docs/reference/runners/agy/stream-json-cheatsheet.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: state that `"SUCCESS"` (case-insensitive) succeeds only when an active or `result.conversation_id` session exists *and* matches any already-established session (a conflicting `result.conversation_id` produces `ok=False`, preserving the established token and discarding foreign response/usage).
3. **[R2-F3] Subagent title extraction rules scoped too broadly across shared `task`/`agent` fallback tools** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: scope role/name/description/`Subagents` `(+N more)` title extraction specifically to the Agy-specific subagent branch (`invoke_subagent`, `browser_subagent`), noting that shared `task` and `agent` tools also map to `kind="subagent"` via `tool_kind_and_title` using `description`, then `prompt`, then the tool name.
4. **[R2-F4] `_usage_payload(result)` return value when empty misattributed as `None`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: state that `_usage_payload(result)` returns `{}` when no fields are present and `translate_agy_event` converts an empty dict to `None` (`usage=usage or None`) on `CompletedEvent`.

### Round 3 (1 deduplicated finding: 1 `accepted -> fix-here`; all 4 Round 2 findings settled)

1. **[R3-F1] Startup default-engine precedence omits `TAKOPI__DEFAULT_ENGINE`** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `accepted -> fix-here`. Invariant: document effective startup default-engine precedence as CLI override (`takopi <engine>`) -> `TAKOPI__DEFAULT_ENGINE` environment variable -> `default_engine` in `takopi.toml` -> `"codex"` (matching `src/takopi/settings.py` and `src/takopi/runtime_loader.py`), and align both the engine-selection paragraph and the invalid-config fallback section in `runner.md` as well as `docs/reference/config.md`.

### Open findings carried into Round 4/4 (granted)

- R3-F1 (1 `target: deliverable`, `fix-here`).

## Cost

| Round | Wall clock | Suite runs | Tokens | Net diff delta | File-set widening | Defensive share | Contract-case share |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Builder 6m14s; Reviewers 6m42s / 7m32s (parallel) | 2 (builder + detached gate) | Builder ~289k (2.09M cache); Rev A ~3.15M (3.01M cache); Rev B ~3.64M (3.51M cache) | +686/-3 (689 lines) | 1 | 0/10 (0%) | 8/10 (80%) |
| 2 | Builder 6m02s; Reviewer 8m40s | 2 (builder + detached gate) | Builder ~258k (1.52M cache); Rev ~4.75M (4.59M cache) | +126/-61 (187 lines) | 1 | 0/4 (0%) | 4/4 (100%) |
| 3 | Builder 2m08s; Reviewer 6m30s | 2 (builder + detached gate) | Builder ~101k (591k cache); Rev ~2.59M (2.48M cache) | +32/-12 (44 lines) | 0 | 0/1 (0%) | 1/1 (100%) |

## What this run measured about the loop

- `sinan-lessons-recall` returned 2 entries from `docs/lessons/2026-12-17-agy-runner-protocol.md` (to be evaluated at exit).

## Still specific to this task's shape

## Proposed improvements

### Deferred tracker entries (to be filed on landing by supervisor / user)

- **Update user-facing how-to and tutorial guides to include `agy`:** `docs/how-to/index.md`, `docs/how-to/switch-engines.md`, and `docs/tutorials/first-run.md` still list only `codex`, `claude`, `opencode`, and `pi` when enumerating built-in engines and `/engine` prefixes. (From R1-F10, `reach: peripheral`, pre-existing on `master`.)

## Landing

## Provenance

```
Publication: none
Run report: .sinan/runs/20261217T0932Z-chore~todo-20261217-agy-runner-docs.md

Adapter launches (self-contained prompt on stdin, host-captured output, no foreground cap):
  builder: .sinan/bin/sinan-agent-run --runtime agy --role builder --model gemini-4-neon-high --effort high --timeout-seconds 1800 --cwd <worktree>
  reviewer: .sinan/bin/sinan-agent-run --runtime codex --role reviewer --model gpt-6.3-astra --effort xhigh --sandbox workspace-write --timeout-seconds 1800 --cwd <worktree>

Sinan-Iteration: <i>/<N>
Sinan-Role: <worker | fixer>
Sinan-Orchestrator-Runtime: Antigravity
Sinan-Orchestrator-Model: gemini-4-neon-high
Sinan-Orchestrator-Effort: high
Sinan-Builder-Runtime: Antigravity
Sinan-Builder-Launch: adapter
Sinan-Builder-Model: gemini-4-neon-high
Sinan-Builder-Effort: high
Sinan-Reviewer-Runtime: Codex
Sinan-Reviewer-Launch: adapter
Sinan-Reviewer-Model: gpt-6.3-astra
Sinan-Reviewer-Effort: xhigh
```
