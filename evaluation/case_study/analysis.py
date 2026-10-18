"""From run folders to tables and figures, in one command.

Every number in the write-up is regenerable from the saved files: this module
reads `run.json`, `outcome.json` and `trace.jsonl` of every repetition, writes
`runs.csv`, `llm_calls.csv` and `summary.json`, and renders the plots. Each run
is a point; medians are overlaid, never substituted.

Rates are per arm (`harness`: pipeline or gemini-cli) and subject, over the runs that
ended for a reason inside the agent; infrastructure runs (`INFRA_REASONS`) are rerun,
so they are counted apart and never enter a rate.
"""

from __future__ import annotations

import csv
import json
import math
import tomllib
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from .study import STUDY_FILE
from .trace import TRACE_FILE

#: Same set as `runner.INFRA_REASONS`; not imported, so the analysis runs without the pipeline's dependencies.
INFRA_REASONS = frozenset({"test_timeout", "llm_timeout", "llm_unavailable", "harness_error", "infra_fail"})

RUN_FILE = "run.json"
OUTCOME_FILE = "outcome.json"
PRICES_FILE = "prices.toml"
FIGURES_DIR = "figures"

# --- statistics ------------------------------------------------------------------


def pass_at_1(successes: int, runs: int) -> float | None:
    return None if runs == 0 else successes / runs


def _comb(n: int, k: int) -> int:
    return math.comb(n, k) if 0 <= k <= n else 0


def pass_at_k_exact(runs: int, successes: int, k: int) -> float | None:
    """P(at least one success among k runs drawn from the n observed), Chen et al. 2021."""
    if runs == 0 or k > runs:
        return None
    return 1.0 - _comb(runs - successes, k) / _comb(runs, k)


def pass_pow_k_exact(runs: int, successes: int, k: int) -> float | None:
    """P(all k runs drawn from the n observed succeed), τ-bench's pass^k."""
    if runs == 0 or k > runs:
        return None
    return _comb(successes, k) / _comb(runs, k)


def pass_at_k_estimate(p: float, k: int) -> float:
    return 1.0 - (1.0 - p) ** k


def pass_pow_k_estimate(p: float, k: int) -> float:
    return p**k


def wilson_interval(successes: int, runs: int, z: float = 1.96) -> tuple[float, float] | None:
    """Small-sample interval for a proportion; never the normal approximation."""
    if runs == 0:
        return None
    p = successes / runs
    denominator = 1 + z**2 / runs
    centre = (p + z**2 / (2 * runs)) / denominator
    half = z * math.sqrt(p * (1 - p) / runs + z**2 / (4 * runs**2)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


# --- cost ----------------------------------------------------------------------


def load_prices(study_dir: Path) -> dict[str, Any]:
    path = study_dir / PRICES_FILE
    if not path.exists():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def cost_usd(tokens_in: int, tokens_out: int, tokens_cached: int, price: dict[str, float] | None) -> float | None:
    """USD from per-million prices; cached input tokens billed at `cached_input_per_m`."""
    if not price:
        return None
    uncached = max(0, tokens_in - tokens_cached)
    cached_rate = price.get("cached_input_per_m", price.get("input_per_m", 0.0))
    return round(
        uncached * price.get("input_per_m", 0.0) / 1e6
        + tokens_cached * cached_rate / 1e6
        + tokens_out * price.get("output_per_m", 0.0) / 1e6,
        8,
    )


# --- loading -------------------------------------------------------------------


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_dirs(study_dir: Path) -> list[Path]:
    return sorted(p for p in study_dir.glob("*/rep*") if p.is_dir() and (p / RUN_FILE).exists())


#: The orchestrator's delegating tools; their spans give wall time per pipeline step.
ORCHESTRATOR_TOOLS = frozenset({"run_code_reviewer", "run_web_search", "run_fixer", "run_patch_reviewer"})


def _trace_totals(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    totals: dict[str, Any] = {
        "tokens_in": 0, "tokens_out": 0, "tokens_cached": 0, "tokens_total": 0,
        "llm_calls": 0, "tool_calls": 0, "llm_latency_ms": 0, "tool_latency_ms": 0,
        "served_models": set(), "tokens_by_node": defaultdict(int), "wall_by_node_ms": defaultdict(int),
        "tokens_by_iteration": defaultdict(int), "files_read": set(),
    }
    for record in records:
        kind = record.get("kind")
        node = record.get("node") or "unattributed"
        if kind == "llm_call":
            for key in ("tokens_in", "tokens_out", "tokens_cached", "tokens_total"):
                totals[key] += int(record.get(key) or 0)
            totals["llm_calls"] += 1
            totals["llm_latency_ms"] += int(record.get("latency_ms") or 0)
            totals["tokens_by_node"][node] += int(record.get("tokens_total") or 0)
            totals["tokens_by_iteration"][int(record.get("iteration") or 0)] += int(record.get("tokens_total") or 0)
            if record.get("served_model"):
                totals["served_models"].add(record["served_model"])
        elif kind == "tool_call":
            totals["tool_calls"] += 1
            totals["tool_latency_ms"] += int(record.get("latency_ms") or 0)
            if record.get("tool_name") in ORCHESTRATOR_TOOLS:
                # Wall time per orchestrator step: the subagent it delegates to, plus tests and apply.
                totals["wall_by_node_ms"][record["tool_name"]] += int(record.get("latency_ms") or 0)
        elif kind == "node_span":
            totals["wall_by_node_ms"][node] += int(record.get("latency_ms") or 0)
    totals["served_models"] = sorted(totals["served_models"])
    totals["tokens_by_node"] = dict(totals["tokens_by_node"])
    totals["wall_by_node_ms"] = dict(totals["wall_by_node_ms"])
    totals["tokens_by_iteration"] = {str(k): v for k, v in sorted(totals["tokens_by_iteration"].items())}
    totals.pop("files_read")
    return totals


def load_runs(study_dir: Path) -> list[dict[str, Any]]:
    """One flat row per repetition, joining run.json, outcome.json and the trace."""
    prices = load_prices(study_dir).get("models", {})
    rows: list[dict[str, Any]] = []
    for run_dir in run_dirs(study_dir):
        run = _read_json(run_dir / RUN_FILE)
        outcome = _read_json(run_dir / OUTCOME_FILE)
        totals = _trace_totals(_read_jsonl(run_dir / TRACE_FILE))
        served = totals["served_models"][0] if totals["served_models"] else run.get("model")
        price = prices.get(served) or prices.get(run.get("model", ""), None)
        test_edits = outcome.get("test_edits") or {}
        rows.append(
            {
                "harness": run.get("harness", "pipeline"),
                "study_id": run.get("study_id"),
                "subject": run.get("subject"),
                "rep": run.get("rep"),
                "run_id": run.get("run_id"),
                "tier": run.get("tier"),
                "migration_kind": run.get("migration_kind"),
                "ecosystem": run.get("ecosystem"),
                "files_total": run.get("files_total"),
                "r_size": outcome.get("r_size", run.get("r_size")),
                "files_in_r": outcome.get("files_in_r", run.get("files_in_r")),
                "manifest_size": outcome.get("manifest_size"),
                "manifest_recall": outcome.get("manifest_recall"),
                "call_site_recall": outcome.get("call_site_recall"),
                "flow_site_recall": outcome.get("flow_site_recall"),
                "residual_refs": outcome.get("residual_refs"),
                "off_target_edits": len(outcome.get("off_target_edits") or []),
                "success": outcome.get("success"),
                "success_basis": outcome.get("success_basis"),
                "oracle_passed": outcome.get("oracle_passed"),
                "oracle_total": outcome.get("oracle_total"),
                "regressions": None if outcome.get("regressions") is None else len(outcome["regressions"]),
                "full_suite_pass": outcome.get("full_suite_pass"),
                "outgoing_removed": outcome.get("outgoing_removed"),
                "target_library_patched": outcome.get("target_library_patched"),
                "target_library_patches": len(outcome.get("target_library_patches") or []),
                "landed": outcome.get("landed"),
                "attribution": outcome.get("attribution"),
                "test_edits_accepted": test_edits.get("accepted"),
                "test_edits_rejected": test_edits.get("rejected"),
                "test_edits_restored": test_edits.get("restored_by_harness"),
                "termination_reason": run.get("termination_reason"),
                "infra": run.get("termination_reason") in INFRA_REASONS,
                "iterations": run.get("iterations"),
                "wall_time_s": run.get("wall_time_s"),
                "cost_usd": cost_usd(totals["tokens_in"], totals["tokens_out"], totals["tokens_cached"], price),
                **{k: v for k, v in totals.items() if k not in ("served_models",)},
                "served_model": served,
            }
        )
    return rows


def load_llm_calls(study_dir: Path) -> list[dict[str, Any]]:
    rows = []
    for run_dir in run_dirs(study_dir):
        run = _read_json(run_dir / RUN_FILE)
        for record in _read_jsonl(run_dir / TRACE_FILE):
            if record.get("kind") == "llm_call":
                rows.append({"subject": run.get("subject"), "rep": run.get("rep"), **record})
    return rows


# --- summaries -----------------------------------------------------------------


def _rate_block(successes: int, runs: int) -> dict[str, Any]:
    p = pass_at_1(successes, runs)
    return {
        "runs": runs,
        "successes": successes,
        "pass_at_1": p,
        "pass_at_k_estimate": None if p is None else pass_at_k_estimate(p, runs),
        "pass_pow_k_estimate": None if p is None else pass_pow_k_estimate(p, runs),
        "wilson_95": wilson_interval(successes, runs),
    }


def _median_or_none(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return median(clean) if clean else None


def summarize(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Per arm and subject: success, landed and full-suite rates over non-infra runs, cost medians, attributions."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in runs:
        groups[(str(row.get("harness") or "pipeline"), str(row["subject"]))].append(row)
    summary: dict[str, Any] = {}
    for (harness, subject), all_rows in sorted(groups.items()):
        rows = [r for r in all_rows if not r.get("infra")]
        n = len(rows)
        attributions: dict[str, int] = defaultdict(int)
        for row in rows:
            attributions[str(row.get("attribution"))] += 1
        summary.setdefault(harness, {})[subject] = {
            "tier": all_rows[0].get("tier"),
            "migration_kind": all_rows[0].get("migration_kind"),
            "infra_runs": len(all_rows) - n,
            "success": _rate_block(sum(1 for r in rows if r.get("success")), n),
            "landed": _rate_block(sum(1 for r in rows if r.get("landed")), n),
            "full_suite_pass": _rate_block(sum(1 for r in rows if r.get("full_suite_pass")), n),
            "median_tokens_total": _median_or_none([r.get("tokens_total") for r in rows]),
            "median_wall_time_s": _median_or_none([r.get("wall_time_s") for r in rows]),
            "median_cost_usd": _median_or_none([r.get("cost_usd") for r in rows]),
            "median_iterations": _median_or_none([r.get("iterations") for r in rows]),
            "attributions": dict(attributions),
            #: Runs whose production code wrote onto the target library's module (a flag, not part of success).
            "target_library_patched": sum(1 for r in rows if r.get("target_library_patched")),
        }
    return summary


def _write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = sorted({k for row in rows for k in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in row.items()})


def write_tables(study_dir: Path) -> dict[str, Any]:
    runs = load_runs(study_dir)
    _write_csv(runs, study_dir / "runs.csv")
    _write_csv(load_llm_calls(study_dir), study_dir / "llm_calls.csv")
    summary = summarize(runs)
    (study_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    return summary


# --- figures -------------------------------------------------------------------

_TIER_X = {"easy": 0, "medium": 1, "hard": 2}
_KIND_MARKER = {"version_minimal": "o", "version_maximal": "s", "substitution": "^", None: "x"}


def render_figures(study_dir: Path, runs: list[dict[str, Any]] | None = None) -> list[Path]:
    """P1–P8 of the study plan as PNGs under figures/; returns the files written."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    runs = runs if runs is not None else load_runs(study_dir)
    out = study_dir / FIGURES_DIR
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if not runs:
        return written

    def scatter(ax, x_key, y_key, *, log=False):
        for row in runs:
            x, y = row.get(x_key), row.get(y_key)
            if x is None or y is None:
                continue
            ax.scatter(x, y, marker=_KIND_MARKER.get(row.get("migration_kind"), "x"), alpha=0.8, label=row["subject"])
        if log:
            ax.set_xscale("log")
            ax.set_yscale("log")
        ax.set_xlabel(x_key)
        ax.set_ylabel(y_key)

    def save(fig, name: str) -> None:
        path = out / f"{name}.png"
        fig.tight_layout()
        fig.savefig(path, dpi=120)
        plt.close(fig)
        written.append(path)

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    scatter(axes[0], "r_size", "tokens_total", log=True)
    scatter(axes[1], "r_size", "wall_time_s", log=True)
    fig.suptitle("P1 cost vs required-edit set size")
    save(fig, "P1_cost_vs_r_size")

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    scatter(axes[0], "files_total", "tokens_total", log=True)
    scatter(axes[1], "files_in_r", "tokens_total", log=True)
    fig.suptitle("P2 cost vs repository size and spread")
    save(fig, "P2_cost_vs_files")

    def by_tier(ax, y_key, title):
        for row in runs:
            x = _TIER_X.get(row.get("tier"))
            y = row.get(y_key)
            if x is None or y is None:
                continue
            ax.scatter(x, y, marker=_KIND_MARKER.get(row.get("migration_kind"), "x"), alpha=0.8)
        for tier, x in _TIER_X.items():
            values = [r[y_key] for r in runs if r.get("tier") == tier and r.get(y_key) is not None]
            if values:
                ax.hlines(median(values), x - 0.2, x + 0.2, colors="black")
        ax.set_xticks(list(_TIER_X.values()), list(_TIER_X.keys()))
        ax.set_ylabel(y_key)
        ax.set_title(title)

    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    by_tier(axes[0], "tokens_total", "P3 tokens vs difficulty tier")
    by_tier(axes[1], "wall_time_s", "P3 wall time vs difficulty tier")
    save(fig, "P3_cost_vs_tier")

    fig, ax = plt.subplots(figsize=(10, 4))
    nodes = sorted({n for r in runs for n in (r.get("tokens_by_node") or {})})
    labels = [f"{r['subject']}/r{r['rep']}" for r in runs]
    bottom = [0] * len(runs)
    for node in nodes:
        heights = [(r.get("tokens_by_node") or {}).get(node, 0) for r in runs]
        ax.bar(labels, heights, bottom=bottom, label=node)
        bottom = [b + h for b, h in zip(bottom, heights)]
    ax.set_ylabel("tokens")
    ax.set_title("P4 tokens per node")
    ax.legend(fontsize=7)
    ax.tick_params(axis="x", labelrotation=90, labelsize=7)
    save(fig, "P4_tokens_per_node")

    fig, ax = plt.subplots(figsize=(6, 4))
    by_tier(ax, "iterations", "P5 iterations to converge vs tier")
    save(fig, "P5_iterations_vs_tier")

    fig, ax = plt.subplots(figsize=(6, 4))
    for row in runs:
        if row.get("r_size") and row.get("tokens_total") is not None:
            ax.scatter(row["r_size"], row["tokens_total"] / row["r_size"], marker=_KIND_MARKER.get(row.get("migration_kind"), "x"))
    ax.set_xscale("log")
    ax.set_xlabel("r_size")
    ax.set_ylabel("tokens per call site")
    ax.set_title("P6 normalised cost")
    save(fig, "P6_tokens_per_site")

    fig, ax = plt.subplots(figsize=(6, 4))
    scatter(ax, "r_size", "manifest_recall")
    ax.set_ylim(0, 1.05)
    ax.set_title("P7 manifest recall vs |R|")
    save(fig, "P7_manifest_recall")

    fig, ax = plt.subplots(figsize=(6, 4))
    summary = summarize(runs)
    for harness, subjects in summary.items():
        for subject, block in subjects.items():
            x = _TIER_X.get(block.get("tier"), 0)
            for key, offset, marker in (("success", -0.1, "o"), ("landed", 0.1, "s")):
                rate = block[key]["pass_at_1"]
                interval = block[key]["wilson_95"]
                if rate is None:
                    continue
                ax.scatter(x + offset, rate, marker=marker, label=f"{harness} {subject} {key}")
                if interval:
                    ax.vlines(x + offset, interval[0], interval[1], alpha=0.5)
    ax.set_xticks(list(_TIER_X.values()), list(_TIER_X.keys()))
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("pass@1 (Wilson 95%)")
    ax.set_title("P8 success vs difficulty tier")
    ax.legend(fontsize=7)
    save(fig, "P8_success_vs_tier")
    return written


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Tables and figures for one case study.")
    parser.add_argument("--study", type=Path, required=True, help="Study directory holding study.json")
    args = parser.parse_args(argv)
    if not (args.study / STUDY_FILE).exists():
        parser.error(f"{args.study} has no {STUDY_FILE}")
    summary = write_tables(args.study)
    figures = render_figures(args.study)
    print(json.dumps(summary, indent=2, default=str))
    print(f"{len(figures)} figures under {args.study / FIGURES_DIR}")


if __name__ == "__main__":
    main()
