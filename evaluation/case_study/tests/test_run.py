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
