from takopi.model import ResumeToken
from takopi.runners.agy import AgyRunner
from takopi.runners.claude import ClaudeRunner
from takopi.runners.codex import CodexRunner
from takopi.runners.opencode import OpenCodeRunner, OpenCodeStreamState
from takopi.runners.pi import ENGINE as PI_ENGINE, PiRunner, PiStreamState
from takopi.runners.run_options import EngineRunOptions, apply_run_options


def test_codex_run_options_override_model_and_reasoning() -> None:
    runner = CodexRunner(codex_cmd="codex", extra_args=["-c", "notify=[]"])
    state = runner.new_state("hi", None)
    with apply_run_options(EngineRunOptions(model="gpt-4.1-mini", reasoning="low")):
        args = runner.build_args("hi", None, state=state)

    assert args == [
        "-c",
        "notify=[]",
        "--model",
        "gpt-4.1-mini",
        "-c",
        "model_reasoning_effort=low",
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--color=never",
        "-",
    ]


def test_claude_run_options_override_model() -> None:
    runner = ClaudeRunner(claude_cmd="claude", model="claude-sonnet")
    with apply_run_options(EngineRunOptions(model="claude-opus")):
        args = runner.build_args("hi", None, state=None)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "claude-opus"


def test_claude_run_options_override_reasoning() -> None:
    runner = ClaudeRunner(claude_cmd="claude")
    with apply_run_options(EngineRunOptions(reasoning="xhigh")):
        args = runner.build_args("hi", None, state=None)

    assert "--effort" in args
    assert args[args.index("--effort") + 1] == "xhigh"
    assert "--settings" in args
    assert args[args.index("--settings") + 1] == '{"alwaysThinkingEnabled":true}'


def test_opencode_run_options_override_model() -> None:
    runner = OpenCodeRunner(opencode_cmd="opencode", model="claude-sonnet")
    state = OpenCodeStreamState()
    with apply_run_options(EngineRunOptions(model="gpt-4o-mini")):
        args = runner.build_args("hi", None, state=state)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "gpt-4o-mini"


def test_pi_run_options_override_model() -> None:
    runner = PiRunner(extra_args=[], model="pi-default", provider=None)
    state = PiStreamState(resume=ResumeToken(engine=PI_ENGINE, value="sess.jsonl"))
    with apply_run_options(EngineRunOptions(model="pi-override")):
        args = runner.build_args("hi", None, state=state)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "pi-override"


def test_pi_run_options_override_reasoning() -> None:
    runner = PiRunner(extra_args=[], model=None, provider=None)
    state = PiStreamState(resume=ResumeToken(engine=PI_ENGINE, value="sess.jsonl"))
    with apply_run_options(EngineRunOptions(reasoning="high")):
        args = runner.build_args("hi", None, state=state)

    assert "--thinking" in args
    thinking_idx = args.index("--thinking") + 1
    assert args[thinking_idx] == "high"


def test_agy_run_options_override_model() -> None:
    runner = AgyRunner(agy_cmd="agy", model="Gemini 4 Carbon (Medium)")
    state = runner.new_state("hi", None)
    with apply_run_options(EngineRunOptions(model="Gemini 4 Neon (High)")):
        args = runner.build_args("hi", None, state=state)

    assert "--model" in args
    model_idx = args.index("--model") + 1
    assert args[model_idx] == "Gemini 4 Neon (High)"


def test_agy_run_options_override_reasoning() -> None:
    runner = AgyRunner(agy_cmd="agy", effort="low")
    state = runner.new_state("hi", None)
    with apply_run_options(EngineRunOptions(reasoning="xhigh")):
        args = runner.build_args("hi", None, state=state)

    assert "--effort" in args
    effort_idx = args.index("--effort") + 1
    assert args[effort_idx] == "xhigh"


def test_agy_run_options_override_model_and_reasoning_fresh_and_resumed() -> None:
    runner = AgyRunner(
        agy_cmd="agy",
        model="Gemini 4 Carbon (Medium)",
        effort="high",
    )

    fresh_state = runner.new_state("hi", None)
    with apply_run_options(
        EngineRunOptions(model="Gemini 4 Neon (High)", reasoning="none")
    ):
        fresh_args = runner.build_args("hi", None, state=fresh_state)

    assert "--resume" not in fresh_args
    assert fresh_args[fresh_args.index("--model") + 1] == "Gemini 4 Neon (High)"
    assert fresh_args[fresh_args.index("--effort") + 1] == "none"
    assert fresh_args.count("--model") == 1
    assert fresh_args.count("--effort") == 1

    resume = ResumeToken(engine="agy", value="conv-42")
    resumed_state = runner.new_state("follow up", resume)
    with apply_run_options(
        EngineRunOptions(model="Gemini 4 Neon (High)", reasoning="none")
    ):
        resumed_args = runner.build_args("follow up", resume, state=resumed_state)

    assert resumed_args[resumed_args.index("--resume") + 1] == "conv-42"
    assert resumed_args[resumed_args.index("--model") + 1] == "Gemini 4 Neon (High)"
    assert resumed_args[resumed_args.index("--effort") + 1] == "none"
    assert resumed_args.count("--model") == 1
    assert resumed_args.count("--effort") == 1


def test_agy_run_options_do_not_mutate_runner_and_support_single_or_no_defaults() -> (
    None
):
    runner = AgyRunner(
        agy_cmd="agy",
        model="Gemini 4 Carbon (Medium)",
        effort="high",
    )

    # Single-field model override keeps configured effort default
    with apply_run_options(EngineRunOptions(model="Gemini 4 Neon (High)")):
        model_only_args = runner.build_args(
            "hi", None, state=runner.new_state("hi", None)
        )
    assert model_only_args[model_only_args.index("--model") + 1] == (
        "Gemini 4 Neon (High)"
    )
    assert model_only_args[model_only_args.index("--effort") + 1] == "high"

    # Single-field reasoning override keeps configured model default
    with apply_run_options(EngineRunOptions(reasoning="low")):
        effort_only_args = runner.build_args(
            "hi", None, state=runner.new_state("hi", None)
        )
    assert effort_only_args[effort_only_args.index("--model") + 1] == (
        "Gemini 4 Carbon (Medium)"
    )
    assert effort_only_args[effort_only_args.index("--effort") + 1] == "low"

    # Subsequent unoverridden call on the same runner sees original defaults (no mutation)
    default_args = runner.build_args("hi", None, state=runner.new_state("hi", None))
    assert default_args[default_args.index("--model") + 1] == "Gemini 4 Carbon (Medium)"
    assert default_args[default_args.index("--effort") + 1] == "high"
    assert runner.model == "Gemini 4 Carbon (Medium)"
    assert runner.effort == "high"

    # Runner with no configured defaults applies overrides cleanly without leaking
    bare_runner = AgyRunner(agy_cmd="agy", model=None, effort=None)
    bare_before = bare_runner.build_args(
        "hi", None, state=bare_runner.new_state("hi", None)
    )
    assert "--model" not in bare_before
    assert "--effort" not in bare_before

    with apply_run_options(
        EngineRunOptions(model="Gemini 4 Neon (High)", reasoning="xhigh")
    ):
        bare_overridden = bare_runner.build_args(
            "hi", None, state=bare_runner.new_state("hi", None)
        )
    assert bare_overridden[bare_overridden.index("--model") + 1] == (
        "Gemini 4 Neon (High)"
    )
    assert bare_overridden[bare_overridden.index("--effort") + 1] == "xhigh"

    bare_after = bare_runner.build_args(
        "hi", None, state=bare_runner.new_state("hi", None)
    )
    assert "--model" not in bare_after
    assert "--effort" not in bare_after
    assert bare_runner.model is None
    assert bare_runner.effort is None
