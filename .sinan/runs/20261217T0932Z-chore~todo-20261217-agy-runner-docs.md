# sinan-run — chore/todo-20261217-agy-runner-docs

**Status:** clean pass
**UTC start:** 2026-12-17T09:32Z
**UTC end:** 2026-12-17T10:27Z
**Base:** `master`
**Branch:** `chore/todo-20261217-agy-runner-docs`
**Run report:** `.sinan/runs/20261217T0932Z-chore~todo-20261217-agy-runner-docs.md`
**Landing authority:** local-only (default)
**Task:** `20261217-agy-runner-docs` (`.sinan/todo/20261217-agy-runner-docs.md`)
**Iteration cap:** soft cap 3, hard cap 6 (Round 4/4 granted by supervisor under `sinan-run` §3.6 item 4 convergence)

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

### Round 4/4 (Clean Pass)

- **Builder tip:** `5daf270cad01abc3d8b590005e4d8d9ee7672762` (`docs(agy): document TAKOPI__DEFAULT_ENGINE in startup default-engine precedence`)
- **Objective gate:** `MERGEABLE` (clean `merge-tree` vs `master` at `b68d67fe9d10cc053620fb813d6f1106e86e2ca6`, 1 behind due to docs/records-only batch record commit; `ruff format --check`, `ruff check`, `ty check`, `pytest` 704 passed / 82.33% coverage, `docs_prebuild.py && zensical build` 0.73s, `sinan-verify citations` 0 errors)
- **Review scope:** `cumulative` + individual verification of Round 4 `+4/-4` fix (1 fresh Codex reviewer: Angle E claims verification + Angle F black-box Zensical HTML acceptance) — **No actionable findings**
- **Remaining rounds:** 0 (granted cap 4) / 2 (hard cap 6) — clean pass achieved; Round 4 fix (`+4/-4`) was small and individually verified by Round 4's reviewer (`sinan-run` §3.6 item 1)
- **Single automatic defense-only test-fix pass used:** no
- **Round & cumulative deltas (`sinan-report round --base 3d2056c42a34a3d2f59da06a7e62606e781da5d1`, pre-final-report commit):**
  - `net diff delta`: `+27/-10` (37 lines) across 3 files (run report +23/-6, `docs/reference/runners/agy/runner.md` +3/-3, `docs/reference/config.md` +1/-1)
  - `cumulative delta`: `+788/-3` (791 lines)
  - `file-set widening`: 0

## Findings history

### Round 1 (10 deduplicated findings: 9 `fixed` in Round 2, 1 `filed / deferred`)

1. **[R1-F1] Secondary-engine invalid `[agy]` config fallback drops settings instead of raising `ConfigError`** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`, refined in Round 3 `72b4df1` and Round 4 `5daf270`).
2. **[R1-F2] 2-space nested Markdown lists flatten in Zensical HTML** (`docs/reference/runners/agy/stream-json-cheatsheet.md`, `docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`, verified in rendered HTML).
3. **[R1-F3] `ActionEvent` fields (`detail`, `kind`, `title`) documented on `ActionEvent` instead of `event.action`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`).
4. **[R1-F4] Resume footer visibility described as unconditional** (`docs/reference/runners/agy/runner.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`).
5. **[R1-F5] Completed action IDs do not suppress subsequent `agent_response` updates sharing `step_index`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`).
6. **[R1-F6] Blank/whitespace optional string config values (`mode`, `effort`, etc.) accepted as unset** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`).
7. **[R1-F7] Cheatsheet overstates `result.status` comparison as case-sensitive and omits missing-session failure** (`docs/reference/runners/agy/stream-json-cheatsheet.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`, refined in Round 3 `72b4df1`).
8. **[R1-F8] Subagent title `(+N more)` counts only entries with non-empty `role` or `description`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 2 `deec050`, scoped in Round 3 `72b4df1`).
9. **[R1-F9] Main Reference overview omits Agy runner links** (`docs/reference/index.md`) — `target: deliverable`, `route: fix-here`, `reach: adjacent` (`none`), `parent-clean: no`. **Disposition:** `fixed` (Round 2 `deec050`).
10. **[R1-F10] User-facing how-to and tutorial guides still enumerate only four engines** (`docs/how-to/index.md`, `docs/how-to/switch-engines.md`, `docs/tutorials/first-run.md`) — `target: deliverable`, `route: tracker-candidate`, `reach: peripheral` (`none`), `parent-clean: no`. **Disposition:** `filed / deferred` (deferred tracker entry below; confirmed out of scope by Round 2, 3, and 4 reviewers).

### Round 2 (4 deduplicated findings: 4 `fixed` in Round 3)

1. **[R2-F1] Invalid `[agy]` config fallback depends on effective startup default engine and CLI availability** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 3 `72b4df1`, refined in Round 4 `5daf270`).
2. **[R2-F2] Cheatsheet `result.status` omits session-mismatch failure condition** (`docs/reference/runners/agy/stream-json-cheatsheet.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 3 `72b4df1`).
3. **[R2-F3] Subagent title extraction rules scoped too broadly across shared `task`/`agent` fallback tools** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 3 `72b4df1`).
4. **[R2-F4] `_usage_payload(result)` return value when empty misattributed as `None`** (`docs/reference/runners/agy/takopi-events.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 3 `72b4df1`).

### Round 3 (1 deduplicated finding: 1 `fixed` in Round 4)

1. **[R3-F1] Startup default-engine precedence omits `TAKOPI__DEFAULT_ENGINE`** (`docs/reference/runners/agy/runner.md`, `docs/reference/config.md`) — `target: deliverable`, `route: fix-here`, `reach: contract-case` (Done when #2), `parent-clean: yes`. **Disposition:** `fixed` (Round 4 `5daf270`, verified across 27 startup precedence combinations in Round 4 review).

### Round 4 (0 actionable findings)

- **No actionable findings.** All 14 `fix-here` findings from Rounds 1–3 verified and settled; 1 peripheral finding (R1-F10) deferred as a tracker candidate below.

## Cost

| Round | Wall clock | Suite runs | Tokens | Net diff delta | File-set widening | Defensive share | Contract-case share |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Builder 6m14s; Reviewers 6m42s / 7m32s (parallel) | 2 (builder + detached gate) | Builder ~289k (2.09M cache); Rev A ~3.15M (3.01M cache); Rev B ~3.64M (3.51M cache) | +686/-3 (689 lines) | 1 | 0/10 (0%) | 8/10 (80%) |
| 2 | Builder 6m02s; Reviewer 8m40s | 2 (builder + detached gate) | Builder ~258k (1.52M cache); Rev ~4.75M (4.59M cache) | +126/-61 (187 lines) | 1 | 0/4 (0%) | 4/4 (100%) |
| 3 | Builder 2m08s; Reviewer 6m30s | 2 (builder + detached gate) | Builder ~101k (591k cache); Rev ~2.59M (2.48M cache) | +32/-12 (44 lines) | 0 | 0/1 (0%) | 1/1 (100%) |
| 4 | Builder 1m56s; Reviewer 6m17s | 3 (builder + R4 gate + final gate) | Builder ~83k (560k cache); Rev ~2.79M (2.66M cache) | +27/-10 (37 lines) | 0 | 0/0 (n/a) | 0/0 (n/a) |

## What this run measured about the loop

- **`sinan-lessons-recall` outcome:** Returned 2 entries from `docs/lessons/2026-12-17-agy-runner-protocol.md`:
  - `docs/lessons/2026-12-17-agy-runner-protocol.md` (Entry 1 — Go `time.ParseDuration` rules for `agy --print-timeout`): `heeded` — documented accurately in Round 1 and passed all 4 adversarial review rounds without defect.
  - `docs/lessons/2026-12-17-agy-runner-protocol.md` (Entry 2 — `JsonlSubprocessRunner` session ID mismatch handling): `heeded` — documented accurately in Round 1 (`takopi-events.md`), later aligned into `stream-json-cheatsheet.md` via R2-F2, and verified across 1,440 session/result combinations in Round 4.
- **`sinan-lessons` capture at exit:** No qualifying lessons (normal outcome; all findings converged cleanly within the loop and resulting behavior is documented directly in the reference pages).
- **Convergence profile:** Monotonic deliverable finding convergence (`10 [9 fix-here, 1 deferred] -> 4 -> 1 -> 0`) with monotonically shrinking deliverable diffs (`+622/-3 -> +84/-57 -> +9/-9 -> +4/-4`), `0%` defensive share across all rounds, and `80% -> 100% -> 100%` contract-case share. Tapering from 2 concurrent reviewers in Round 1 (where 5/9 findings overlapped) to 1 fresh claims+HTML reviewer in Rounds 2–4 eliminated redundant overlap while still catching subtle cross-module precedence gaps (`TAKOPI__DEFAULT_ENGINE`, `runtime_loader.py` fallback).

## Still specific to this task's shape

- Pure documentation and navigation change (`docs/`, `zensical.toml`, `readme.md`, zero Python logic edits): skipping the mutation/test-quality angle (c) and pairing code-to-docs claims verification (e) with black-box Zensical HTML build inspection (f) caught both rendered-HTML structure bugs (2-space nested lists flattened by Python-Markdown) and subtle behavioral overstatements against `src/takopi/`.

## Proposed improvements

### Deferred tracker entries (to be filed on landing by supervisor / user)

- **Update user-facing how-to and tutorial guides to include `agy`:** `docs/how-to/index.md`, `docs/how-to/switch-engines.md`, and `docs/tutorials/first-run.md` still list only `codex`, `claude`, `opencode`, and `pi` when enumerating built-in engines and `/engine` prefixes. (From R1-F10, `reach: peripheral`, pre-existing on `master`, confirmed out of scope by Rounds 2–4 reviewers.)

## Landing

- Landed locally into `master` via `sinan-land` at merge commit `d0813619bd712fae2106022a84ebcf06d4553346` (unpushed).
- Closed tracker entry: `.sinan/todo/done/20261217-agy-runner-docs.md`.
- Deferred tracker entry filed on `master` (backlog, not part of the batch):
  - `20261217-agy-howto-tutorial-guides` (`.sinan/todo/20261217-agy-howto-tutorial-guides.md`)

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

### Provenance roll-up

- **Iteration 1/3**
  - Orchestrator: Antigravity · gemini-4-neon-high · high
  - Builder: Antigravity · gemini-4-neon-high · high · adapter
  - Reviewer: Codex · gpt-6.3-astra · xhigh · adapter
  - `d03177979` docs(agy): add runner reference, config table, nav entries, and README mentions (worker)
- **Iteration 2/3**
  - Orchestrator: Antigravity · gemini-4-neon-high · high
  - Builder: Antigravity · gemini-4-neon-high · high · adapter
  - Reviewer: Codex · gpt-6.3-astra · xhigh · adapter
  - `deec05009` docs(agy): apply round 1 review findings across runner and reference docs (fixer)
- **Iteration 3/3**
  - Orchestrator: Antigravity · gemini-4-neon-high · high
  - Builder: Antigravity · gemini-4-neon-high · high · adapter
  - Reviewer: Codex · gpt-6.3-astra · xhigh · adapter
  - `72b4df165` docs(agy): apply round 2 review findings across runner and config docs (fixer)
- **Iteration 4/4**
  - Orchestrator: Antigravity · gemini-4-neon-high · high
  - Builder: Antigravity · gemini-4-neon-high · high · adapter
  - Reviewer: Codex · gpt-6.3-astra · xhigh · adapter
  - `5daf270ca` docs(agy): document TAKOPI__DEFAULT_ENGINE in startup default-engine precedence (fixer)
- **Orchestrator commits** (not build iterations)
  - `cbc16affe` chore(sinan): initialize run report for chore/todo-20261217-agy-runner-docs
  - `668dbd06f` chore(sinan): checkpoint round 1/3 adjudication for chore/todo-20261217-agy-runner-docs
  - `7c4e13b44` chore(sinan): checkpoint round 2/3 adjudication for chore/todo-20261217-agy-runner-docs
  - `5875de5be` chore(sinan): checkpoint round 3/3 adjudication and request round 4/4
  - `e913bb281` chore(sinan): record round 4/4 supervisor grant for chore/todo-20261217-agy-runner-docs
  - Final report commit (`Sinan-Role: orchestrator`, `Sinan-Iteration: 4/4`, committed at branch tip)
