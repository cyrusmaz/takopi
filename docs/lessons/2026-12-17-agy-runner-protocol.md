# Agy Runner Protocol and Subprocess Runner Gotchas — 2026-12-17

## Context: Implementing the v1 `agy` runner (`20261217-agy-runner`) on `JsonlSubprocessRunner`

### 1. `agy --print-timeout` enforces Go `time.ParseDuration` rules (zero is valid, ASCII digits only, int64 nanosecond bound)

Initial config validation rejected `0` / `"0s"` while still passing values that `agy` 1.5.32 rejects with exit code 2 (`time: invalid duration`): Python float scientific notation (e.g. `1e-05s`), unitless non-zero strings (`"10"`), Unicode decimal digits matched by Python's default `\d` (`"３０s"`), and durations exceeding Go's signed 64-bit nanosecond maximum (`9223372036854775807ns`, e.g. `9223372037s`). Rejecting `print_timeout = 0` also broke valid configs because `agy --help` documents `--print-timeout` as `0 waits until the turn completes (default 0s)`, causing `runtime_loader` to discard the entire `[agy]` section when another engine is default.

**Kind:** world surprise

**Mitigation:** **Validate Go duration config values with `re.ASCII` (`[0-9]`), accept non-negative finite values including `0` / `"0s"`, format numeric seconds via `Decimal` without scientific notation, and enforce `0 <= total_ns <= (1 << 63) - 1`. Verify edge cases directly against `agy --print-timeout <val> --help` (or invalid-flag exit status).**

### 2. `JsonlSubprocessRunner` aborts with an unhandled `RuntimeError` if `StartedEvent.resume` disagrees with the requested resume token

When resuming a session (`resume=ResumeToken("agy", "conv-A")`), emitting a `StartedEvent` for a mismatched `init.conversation_id` (`"conv-B"`) causes `JsonlSubprocessRunner` (`src/takopi/runner.py`) to raise `RuntimeError("agy emitted session id conv-B but expected conv-A")` outside the translator's error path, tearing down the TaskGroup with zero events yielded to consumers of `runner.run()`. Conversely, emitting a `CompletedEvent` with a conflicting `result.conversation_id` is not checked by `EventFactory.completed()`, so the bridge silently switches the final resume footer to the foreign ID while still holding the original session lock.

**Kind:** world surprise, cross-session recall

**Mitigation:** **Validate incoming session IDs against the active session (`found_session or resume`) inside `translate_*_event` *before* emitting `StartedEvent` or `CompletedEvent`. On a mismatch, never emit a mismatched `StartedEvent` and never adopt the foreign `response` or `usage`; emit a terminal failure `CompletedEvent(ok=False, resume=active, ...)` preserving the established token.**
