---
added: 2026-12-17
found-during: sinan-run on 20261217-agy-runner (Round 4 finding R4-T1, deferred)
owner: tests/test_agy_runner.py
cost: edit plus repo verification gate (ruff, ty, pytest)
blocks: nothing — deferred by choice
tags: tests, hygiene
withdrawn: 2026-12-17
by: user-decision
---

**What.** Add test coverage for `agy` `step_update` events that omit outer `tool_name` and provide only a whitespace-padded nested `tool_info.name`.

**Why.** `src/takopi/runners/agy.py:393-398` extracts and strips `tool_info.name` before falling back to `update.tool_name`, but Round 4 closing review (`R4-T1`) observed that existing tests and `tests/fixtures/agy_stream_success.jsonl` always populate outer `tool_name` alongside `tool_info.name`, so removing `tool_info.name` lookup or stripping would not fail `pytest`.

**Done when.**
- command: `uv run ruff format --check src tests && uv run ruff check src tests && uv run ty check src tests && uv run pytest`
- prose: `tests/test_agy_runner.py` includes a unit/translation test where `step_update` has `tool_name=None` and padded `tool_info.name` (e.g., `"  run_command  "`), asserting the normalized `Action` kind and title fail if `tool_info.name` lookup or `.strip()` in `src/takopi/runners/agy.py:393-398` is removed.

**Files.**
src/takopi/runners/agy.py:389-415
tests/test_agy_runner.py:1167-1291
tests/fixtures/agy_stream_success.jsonl:1-17

**Resolution.** withdrawn — overkill relative to existing runner test suites (`tests/test_agy_runner.py` already has 3,373 lines vs. 425–551 lines for other runners); synthetic payload with missing outer `tool_name` and whitespace-padded nested `tool_info.name` does not warrant another test entry.
