"""The case-study CLI lifts the per-agent limits; the run budget stays the only bound."""

from evaluation.case_study.run import CASE_STUDY_PROFILE, apply_agent_profile
from utils.budget_tracker import load_budget_limits


def test_agent_profile_switches_off_output_caps_and_lifts_recursion_limits(monkeypatch):
    env = {"FIXER_NUM_PREDICT": "4096", "PATH": "/bin"}

    apply_agent_profile(env)

    assert env["FIXER_NUM_PREDICT"] == "off"
    assert env["WEB_SEARCH_NUM_PREDICT"] == "off" and env["PATCH_REVIEWER_NUM_PREDICT"] == "off"
    assert int(env["ORCHESTRATOR_RECURSION_LIMIT"]) >= 10_000
    assert int(env["CODE_MIGRATOR_RECURSION_LIMIT"]) >= 10_000
    assert env["PATH"] == "/bin"
    assert set(CASE_STUDY_PROFILE) <= set(env)


def test_profile_raises_the_llm_call_budget_for_real_world_migrations(monkeypatch):
    env: dict[str, str] = {}
    apply_agent_profile(env)
    monkeypatch.setenv("MAX_LLM_CALLS", env["MAX_LLM_CALLS"])

    assert load_budget_limits().llm_calls_limit == 500
