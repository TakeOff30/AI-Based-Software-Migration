import json
from pathlib import Path

import pytest

from evaluation.case_study.analysis import (
    cost_usd,
    load_runs,
    pass_at_k_estimate,
    pass_at_k_exact,
    pass_pow_k_estimate,
    pass_pow_k_exact,
    render_figures,
    summarize,
    wilson_interval,
    write_tables,
)


def test_exact_forms_collapse_when_k_equals_n_and_estimates_do_not():
    assert pass_at_k_exact(3, 2, 3) == 1.0
    assert pass_pow_k_exact(3, 2, 3) == 0.0
    assert pass_pow_k_exact(5, 3, 3) == pytest.approx(0.1)
    assert pass_at_k_exact(5, 3, 3) == pytest.approx(1.0)
    assert pass_at_k_estimate(2 / 3, 3) == pytest.approx(0.963, abs=1e-3)
    assert pass_pow_k_estimate(2 / 3, 3) == pytest.approx(0.296, abs=1e-3)
    assert pass_at_k_exact(3, 2, 4) is None


def test_wilson_interval_is_wide_for_three_runs():
    low, high = wilson_interval(2, 3)
    assert low == pytest.approx(0.208, abs=1e-3)
    assert high == pytest.approx(0.939, abs=1e-3)
    assert wilson_interval(0, 0) is None


def test_cost_bills_cached_tokens_separately():
    price = {"input_per_m": 1.0, "cached_input_per_m": 0.1, "output_per_m": 4.0}
    assert cost_usd(1_000_000, 500_000, 400_000, price) == pytest.approx(0.6 + 0.04 + 2.0)
    assert cost_usd(1, 1, 0, None) is None


def _write_run(study: Path, subject: str, rep: int, *, success: bool, landed: bool, tokens: int, tier="easy",
               harness: str = "pipeline", reason: str = "success", patched: bool = False) -> None:
    run_dir = study / subject / f"rep{rep}"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": f"{subject}-{rep}", "subject": subject, "rep": rep, "tier": tier, "migration_kind": "substitution",
        "ecosystem": "pypi", "files_total": 30, "iterations": 2, "wall_time_s": 100.0, "termination_reason": reason,
        "model": "m", "harness": harness,
    }))
    (run_dir / "outcome.json").write_text(json.dumps({
        "r_size": 10, "files_in_r": 3, "manifest_size": 8, "manifest_recall": 0.8, "call_site_recall": 0.9,
        "residual_refs": 0 if landed else 2, "off_target_edits": [["a.py", 1]], "success": success,
        "full_suite_pass": success, "oracle_passed": 19 if success else 3, "oracle_total": 19, "regressions": [],
        "landed": landed, "attribution": "none" if landed else "incomplete_weak_suite",
        "test_edits": {"accepted": 1, "rejected": 2, "restored_by_harness": 0},
        "target_library_patched": patched,
        "target_library_patches": [{"file": "pkg/compat.py", "line": 3, "target": "lib.f", "kind": "attribute"}] if patched else [],
    }))
    trace = [
        {"kind": "node_span", "node": "deep_orchestrator", "latency_ms": 50, "iteration": 1},
        {"kind": "llm_call", "node": "fixer-agent", "iteration": 1, "tokens_in": tokens, "tokens_out": 10,
         "tokens_cached": 5, "tokens_total": tokens + 10, "latency_ms": 20, "served_model": "m-2026"},
        {"kind": "tool_call", "node": "migration_orchestrator", "iteration": 1, "tool_name": "run_fixer", "latency_ms": 30},
    ]
    (run_dir / "trace.jsonl").write_text("\n".join(json.dumps(t) for t in trace) + "\n")


def test_tables_summary_and_figures_from_a_synthetic_study(tmp_path: Path) -> None:
    study = tmp_path / "s1"
    study.mkdir()
    (study / "study.json").write_text("{}")
    (study / "prices.toml").write_text('[models."m-2026"]\ninput_per_m = 1.0\noutput_per_m = 2.0\ncached_input_per_m = 0.5\n')
    _write_run(study, "cs1", 1, success=True, landed=True, tokens=100)
    _write_run(study, "cs1", 2, success=True, landed=False, tokens=300)
    _write_run(study, "cs1", 3, success=False, landed=False, tokens=200)
    _write_run(study, "cs1", 4, success=False, landed=False, tokens=50, reason="infra_fail")
    _write_run(study, "cs2", 1, success=True, landed=True, tokens=1000, tier="hard", harness="gemini-cli", patched=True)

    runs = load_runs(study)
    assert len(runs) == 5
    first = next(r for r in runs if r["run_id"] == "cs1-1")
    assert first["tokens_total"] == 110 and first["tokens_by_node"] == {"fixer-agent": 110}
    assert first["wall_by_node_ms"] == {"deep_orchestrator": 50, "run_fixer": 30}
    assert first["tool_calls"] == 1 and first["served_model"] == "m-2026"
    assert first["cost_usd"] == pytest.approx((95 * 1.0 + 5 * 0.5 + 10 * 2.0) / 1e6)

    assert first["harness"] == "pipeline" and first["oracle_passed"] == 19 and first["test_edits_rejected"] == 2

    summary = summarize(runs)
    cs1 = summary["pipeline"]["cs1"]
    assert cs1["infra_runs"] == 1
    assert cs1["success"]["pass_at_1"] == pytest.approx(2 / 3)
    assert cs1["landed"]["pass_at_1"] == pytest.approx(1 / 3)
    assert cs1["landed"]["pass_pow_k_estimate"] == pytest.approx((1 / 3) ** 3)
    assert cs1["attributions"] == {"none": 1, "incomplete_weak_suite": 2}
    assert cs1["median_tokens_total"] == 210
    cli = next(r for r in runs if r["run_id"] == "cs2-1")
    assert cli["target_library_patched"] is True and cli["target_library_patches"] == 1
    assert summary["gemini-cli"]["cs2"]["target_library_patched"] == 1 and cs1["target_library_patched"] == 0

    write_tables(study)
    assert (study / "runs.csv").exists() and (study / "llm_calls.csv").exists() and (study / "summary.json").exists()

    figures = render_figures(study, runs)
    assert sorted(p.name[:2] for p in figures) == ["P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8"]
    assert all(p.stat().st_size > 0 for p in figures)


def test_arms_are_summarised_apart(tmp_path: Path) -> None:
    study = tmp_path / "s"
    _write_run(study, "dspy", 1, success=True, landed=True, tokens=10)
    _write_run(study, "dspy", 2, success=False, landed=False, tokens=10, harness="gemini-cli")

    summary = summarize(load_runs(study))

    assert summary["pipeline"]["dspy"]["success"]["pass_at_1"] == 1.0
    assert summary["gemini-cli"]["dspy"]["success"]["pass_at_1"] == 0.0
