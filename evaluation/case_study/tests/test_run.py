"""The case-study CLI lifts the per-agent limits; the run budget stays the only bound."""

from evaluation.case_study.run import CASE_STUDY_PROFILE, RUNAWAY_OUTPUT_TOKENS, apply_agent_profile
from utils.budget_tracker import load_budget_limits


def test_agent_profile_keeps_only_a_runaway_output_guard_and_lifts_recursion_limits(monkeypatch):
    env = {"FIXER_NUM_PREDICT": "4096", "PATH": "/bin"}

    apply_agent_profile(env)

    for key in ("FIXER_NUM_PREDICT", "WEB_SEARCH_NUM_PREDICT", "PATCH_REVIEWER_NUM_PREDICT"):
        assert int(env[key]) == RUNAWAY_OUTPUT_TOKENS >= 2 * 14_670
    assert int(env["ORCHESTRATOR_RECURSION_LIMIT"]) >= 10_000
    assert int(env["CODE_MIGRATOR_RECURSION_LIMIT"]) >= 10_000
    assert env["PATH"] == "/bin"
    assert set(CASE_STUDY_PROFILE) <= set(env)


def test_profile_raises_the_llm_call_budget_for_real_world_migrations(monkeypatch):
    env: dict[str, str] = {}
    apply_agent_profile(env)
    monkeypatch.setenv("MAX_LLM_CALLS", env["MAX_LLM_CALLS"])

    monkeypatch.setenv("MAX_FIXER_ITERATIONS", env["MAX_FIXER_ITERATIONS"])

    limits = load_budget_limits()
    assert (limits.llm_calls_limit, limits.fixer_iterations_limit) == (500, 20)


def test_profile_lifts_the_recursion_limit_of_every_agent(monkeypatch):
    """A certbot web search died at the 32-step limit the profile had left in place."""
    from graph.orchestrator_delegate import patch_reviewer_recursion_limit, web_search_recursion_limit

    env: dict[str, str] = {}
    apply_agent_profile(env)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    assert web_search_recursion_limit() >= 10_000 and patch_reviewer_recursion_limit() >= 10_000


def test_reasoning_is_chosen_per_run_not_fixed_in_the_profile():
    """Nemotron needs its reasoning kept; with reasoning on, Gemini 2.5 Flash-Lite sent malformed tool calls."""
    assert "LLM_REASONING" not in CASE_STUDY_PROFILE

    on, off, default = {}, {}, {"LLM_REASONING": "true"}
    apply_agent_profile(on, reasoning="on")
    apply_agent_profile(off, reasoning="off")
    apply_agent_profile(default, reasoning="default")

    assert on["LLM_REASONING"] == "true" and off["LLM_REASONING"] == "false"
    assert "LLM_REASONING" not in default


def test_the_study_records_the_sampling_each_arm_really_uses():
    from evaluation.case_study.run import sampling_settings
    from utils.agent_utils import AGENT_TEMPERATURE

    assert sampling_settings("gemini-cli", "gemini-3.8-flash", 500) == {
        "gemini-cli": {"temperature": 0, "top_p": 0.95, "max_output_tokens": 32768}}
    pipeline = sampling_settings("pipeline", "gemini-3.8-flash", 500)
    assert pipeline["fixer-agent"] == {"temperature": AGENT_TEMPERATURE, "top_p": None, "max_output_tokens": 32768}
