# sinan bindings

Written by `sinan-setup`; hand edits are welcome, and a re-run summarizes
changes before writing.

## Repository facts

Resolved by discovery; the host's own statements win if they disagree;
re-run `sinan-setup` to refresh.

- **Verification gate:** `uv run ruff format --check src tests && uv run ruff check src tests && uv run ty check src tests && uv run pytest`
- **Default branch:** `master`
- **Landing:** preserve commit identity — merge, never squash or rebase

## sinan settings

For `Run reports`, drop the line to take the `.sinan/runs/` default; any
non-empty value must be a repository-relative directory accepted by
`.sinan/bin/sinan-preflight` (`report_directory`).

- **Lessons:** `docs/lessons/`
- **Worktrees:** `.worktrees/`
- **Run reports:** `.sinan/runs/`
- **Builder:** `agy` · `gemini-4-neon-high` · `high`
- **Reviewer:** `codex` · `gpt-6.3-astra` · `xhigh`
- **Publication:** none
