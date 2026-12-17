---
added: 2026-12-17
found-during: sinan-run on 20261217-agy-runner-docs (finding R1-F10, deferred)
owner: docs/how-to/
cost: edit plus docs build gate (docs_prebuild.py && zensical build)
blocks: nothing — deferred by choice
tags: docs, hygiene
---

**What.** Add `agy` alongside `codex`, `claude`, `opencode`, and `pi` in the user-facing how-to and tutorial guides (`docs/how-to/index.md`, `docs/how-to/switch-engines.md`, and `docs/tutorials/first-run.md`).

**Why.** After landing `20261217-agy-runner` and `20261217-agy-runner-docs`, Takopi ships 5 built-in engines, but 3 user-facing guides still enumerate only the original 4 engines (`codex`, `claude`, `opencode`, `pi`): `docs/how-to/index.md:10`, `docs/how-to/switch-engines.md:10-13,37`, and `docs/tutorials/first-run.md:73`.

**Done when.**
- command: `uv run --no-sync python scripts/docs_prebuild.py && uv run --group docs zensical build`
- prose: `docs/how-to/index.md`, `docs/how-to/switch-engines.md`, and `docs/tutorials/first-run.md` include `agy` / `/agy` wherever they enumerate Takopi's built-in engines, matching `readme.md` and `docs/reference/runners/index.md`.

**Files.**
docs/how-to/index.md:10
docs/how-to/switch-engines.md:10-38
docs/tutorials/first-run.md:70-76
docs/reference/runners/agy/runner.md:1-60
