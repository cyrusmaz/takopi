---
added: 2026-12-17
found-during: scoping agy (Antigravity CLI) engine support in takopi
owner: docs/reference/runners/agy/
cost: edit plus docs build gate (zensical build)
blocks: nothing — deferred by choice (sequenced after 20261217-agy-runner)
tags: docs, design
completed: 2026-12-17
by: d0813619bd712fae2106022a84ebcf06d4553346
---

**What.** Document the `agy` engine runner across Takopi's reference docs, config reference, site navigation, and README once `20261217-agy-runner` lands.

**Why.** Every built-in runner (`claude`, `opencode`, `pi`) ships a 3-page reference folder under `docs/reference/runners/<engine>/` (`runner.md`, `stream-json-cheatsheet.md`, `takopi-events.md` — 383 lines for `pi`, 738 lines for `claude`), an entry in `docs/reference/runners/index.md:5-8` and `zensical.toml:49-70`, a `[<engine>]` table in `docs/reference/config.md:177-246`, and mentions in `readme.md:5,24,54`. Separating docs from `20261217-agy-runner` keeps the implementation loop focused and guarantees the docs match the final shipped `[agy]` config keys, flags, and event mapping.

**Gotchas.**
- **Prerequisite:** Wait until `20261217-agy-runner` is merged (or read its final `src/takopi/runners/agy.py` and `src/takopi/schemas/agy.py`) so every documented config key, default, CLI flag, and event translation matches shipped code exactly.
- **Headless auth & permissions caveats:** Document that `agy` headless mode requires cached interactive login (`agy login` / interactive `agy`), and explain headless permission soft-denials (`--mode`, `--dangerously-skip-permissions`, or `permissions.allow` in `~/.gemini/antigravity-cli/settings.json`) and `--disable-slash-commands`.
- **Docs build step:** `Justfile:14-16` runs `scripts/docs_prebuild.py` before `zensical build`; verify with both steps so nav links in `zensical.toml` and generated pages stay valid.

**Done when.**
- command: `uv run --no-sync python scripts/docs_prebuild.py && uv run --group docs zensical build`
- prose: `docs/reference/runners/agy/runner.md`, `docs/reference/runners/agy/stream-json-cheatsheet.md`, and `docs/reference/runners/agy/takopi-events.md` accurately match `src/takopi/runners/agy.py` and `src/takopi/schemas/agy.py` (config keys, resume format, headless auth/permissions, `init`/`step_update`/`result` stream-json events, and Takopi event mapping).
- prose: `docs/reference/runners/index.md`, `zensical.toml`, `docs/reference/config.md`, and `readme.md` include `agy` alongside `codex`, `claude`, `opencode`, and `pi`.

**Files.**
docs/reference/runners/index.md:1-9
docs/reference/runners/claude/runner.md:1-80
docs/reference/runners/pi/runner.md:1
docs/reference/config.md:177-246
zensical.toml:49-70
readme.md:1-72
Justfile:14-16

**Resolution.** Landed `chore/todo-20261217-agy-runner-docs` into `master` at `d0813619bd712fae2106022a84ebcf06d4553346` after 4 adversarial review rounds (run report `.sinan/runs/20261217T0932Z-chore~todo-20261217-agy-runner-docs.md`). Added `docs/reference/runners/agy/{runner.md,stream-json-cheatsheet.md,takopi-events.md}` and updated `docs/reference/runners/index.md`, `docs/reference/index.md`, `docs/reference/config.md`, `zensical.toml`, and `readme.md`. Per-criterion verification on `master` (`d0813619bd712fae2106022a84ebcf06d4553346`, `git merge-base --is-ancestor` confirmed): `uv run --no-sync python scripts/docs_prebuild.py && uv run --group docs zensical build` exit 0 (`Build finished in 0.74s`); prose 1 signed off by supervisor after inspecting `docs/reference/runners/agy/runner.md`, `docs/reference/runners/agy/stream-json-cheatsheet.md`, and `docs/reference/runners/agy/takopi-events.md` against `src/takopi/runners/agy.py` and `src/takopi/schemas/agy.py`; prose 2 signed off by supervisor after inspecting `docs/reference/runners/index.md:5-9`, `zensical.toml:52-73`, `docs/reference/config.md:249-295`, and `readme.md:5,54`.
