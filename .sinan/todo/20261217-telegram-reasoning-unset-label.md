---
added: 2026-12-17
found-during: sinan-run on 20261217-agy-runner (finding F11, deferred)
owner: src/takopi/telegram/commands/reasoning.py
cost: edit plus repo verification gate (ruff, ty, pytest)
blocks: nothing — deferred by choice
tags: bin, design
---

**What.** Disambiguate unset topic/chat reasoning overrides from an explicit `"none"` reasoning level in Telegram `/reasoning` output (and decide whether sibling override commands should share the same unset label).

**Why.** `src/takopi/telegram/commands/reasoning.py:91-97` renders unset topic and chat overrides as `"none"` (`defaults: topic: {topic_label}, chat: {chat_label}`), which collides visually with `agy`'s valid `"none"` reasoning level in `src/takopi/telegram/engine_overrides.py:12` (`("none", "low", "medium", "high", "xhigh", "max")`). A user inspecting `/reasoning` for `agy` cannot tell from `defaults: topic: max, chat: none` whether the chat override is unset or explicitly set to `none`.

**Gotchas.** `src/takopi/telegram/commands/model.py:88`, `src/takopi/telegram/commands/trigger.py:83`, and `src/takopi/telegram/commands/agent.py` use the same `"none"` convention for unset overrides; check `tests/test_telegram_bridge.py:1507,1684` and decide whether to change only `reasoning.py` or align all override commands consistently.

**Done when.**
- command: `uv run ruff format --check src tests && uv run ruff check src tests && uv run ty check src tests && uv run pytest`
- prose: `src/takopi/telegram/commands/reasoning.py` renders unset topic/chat overrides distinctly from an explicit `"none"` reasoning value (e.g., `unset` or `default`), and `tests/test_telegram_bridge.py` covers both an unset `agy` override and an explicit `agy` `"none"` override.

**Files.**
src/takopi/telegram/commands/reasoning.py:85-104
src/takopi/telegram/engine_overrides.py:11-16
src/takopi/telegram/commands/model.py:80-90
src/takopi/telegram/commands/trigger.py:75-85
tests/test_telegram_bridge.py:1500-1700
