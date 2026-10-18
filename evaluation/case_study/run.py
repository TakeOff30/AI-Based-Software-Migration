"""CLI: run one subject for N repetitions inside a frozen study.

    python -m evaluation.case_study.run --study s1 --subject cs1 --reps 3

The first run of a study writes `study.json`; every later run must match it.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import MutableMapping

from dotenv import load_dotenv

load_dotenv()

from candidate_retrieval.snapshot import SnapshotMode
from utils.budget_tracker import load_budget_limits
from utils.code_retrieval import load_code_retrieval_limits
from utils.llm_config import load_llm_settings

from .gemini_cli import DEFAULT_MAX_TURNS, GEMINI_CLI_VERSION, GeminiCliHarness, settings as gemini_cli_settings
from .runner import CaseStudyRunner, RunnerSettings
from .study import (
    Journal,
    StudyConfig,
    StudyConfigMismatch,
    dirty_diff,
    freeze_or_verify,
    git_state,
    prompt_hashes,
    save_dirty_diff,
    subject_digest,
)
from .subject import Subject, TierThresholds

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SUBJECTS_DIR = Path(__file__).resolve().parent / "subjects"
DEFAULT_RESULTS_ROOT = REPO_ROOT / "evaluation" / "results" / "case_study"
DEFAULT_WORKSPACE = REPO_ROOT / "workspace" / "case_study"
DEFAULT_SNAPSHOT_DIR = REPO_ROOT / "snapshots" / "case_study"
PROMPT_DIR = REPO_ROOT / "system_prompts"


def _agent_temperatures() -> dict[str, float]:
    # Imported lazily: graph modules build LLM clients at import time.
    from utils.agent_utils import AGENT_TEMPERATURE

    agents = ("migration_orchestrator", "web-search-agent", "fixer-agent", "patch-reviewer-agent")
    return {agent: AGENT_TEMPERATURE for agent in agents}


#: What Gemini CLI 0.63.0 samples with when its settings set nothing (audit H12, checked on the smoke run);
#: its settings override the temperature and the output cap, top_p stays the model's default.
GEMINI_CLI_DEFAULT_SAMPLING: dict[str, float | None] = {"temperature": 1.0, "top_p": 0.95}
DEFAULT_CLI_TIMEOUT_S = 10_800


def _sampling_in(settings_value: object) -> dict[str, float | None]:
    """`temperature` / `topP` anywhere in a Gemini CLI settings dict."""
    found: dict[str, float | None] = {}
    if isinstance(settings_value, dict):
        for key, value in settings_value.items():
            if key == "temperature":
                found["temperature"] = value
            elif key in ("topP", "top_p"):
                found["top_p"] = value
            elif key == "maxOutputTokens":
                found["max_output_tokens"] = value
            else:
                found.update(_sampling_in(value))
    elif isinstance(settings_value, list):
        for value in settings_value:
            found.update(_sampling_in(value))
    return found


def sampling_settings(harness: str, model: str, max_turns: int) -> dict[str, dict[str, float | None]]:
    """The sampling each agent actually runs with, as recorded in study.json."""
    if harness == "gemini-cli":
        cli = gemini_cli_settings(model, max_turns, max_output_tokens=RUNAWAY_OUTPUT_TOKENS)
        return {"gemini-cli": {**GEMINI_CLI_DEFAULT_SAMPLING, **_sampling_in(cli)}}
    return {
        agent: {"temperature": value, "top_p": None, "max_output_tokens": RUNAWAY_OUTPUT_TOKENS}
        for agent, value in _agent_temperatures().items()
    }


#: The case study measures what the agents can do in a realistic setting, so their
#: recursion limits are out of reach and their per-call output cap only stops a runaway
#: generation (see `RUNAWAY_OUTPUT_TOKENS`). Each run
#: stays bounded by the orchestrator's budget (LLM calls over all agents, fixer rounds),
#: raised from the benchmark's 100 calls because a real migration touches far more sites.
#: Output tokens per call. The default 4,096 starved a reasoning model: Nemotron spent it
#: thinking and never wrote an edit. Uncapped, one call in 317 looped in hidden reasoning to
#: the server's 65,536 (8 minutes, empty answer) while every other stayed under 14,670.
RUNAWAY_OUTPUT_TOKENS = 32_768

CASE_STUDY_PROFILE: dict[str, str] = {
    "MAX_LLM_CALLS": "500",
    # The benchmark's 5 fixer rounds fit one-file tasks; on certbot (194 uses in 8 files) a
    # round covered about one file. The call budget above stays the bound on cost.
    "MAX_FIXER_ITERATIONS": "20",
    # The first dspy run spent ~120 calls per fixer round and started its fifth round with 47 calls left,
    # which ended with nothing to review. A round now stops at this many calls and is made to edit; no round
    # starts unless one patch review (the dearest so far, else the estimate) plus the margin stays available.
    "FIXER_ROUND_MAX_CALLS": "60",
    "REVIEWER_ESTIMATE_CALLS": "15",
    "LLM_RESERVE_MARGIN_CALLS": "10",
    # Test rounds in a row without progress (more oracle passes, or more suite passes at the same oracle count) after which the run stops as `no_progress`.
    "NO_PROGRESS_ROUNDS": "3",
    # ddgs 9.16 has no bing or yandex engine any more; naming them made it search "auto"
    # (Wikipedia first). From this host Yahoo answered 5 of 5 queries, DuckDuckGo 1 of 5,
    # Brave, Google, Mojeek and Startpage none. Engines also block a burst of queries.
    "WEB_SEARCH_BACKENDS": "yahoo,duckduckgo",
    "WEB_SEARCH_MIN_INTERVAL_S": "4",
    # Yahoo refused queries in bursts and answered the same query a minute later.
    "WEB_SEARCH_RETRY_AFTER_S": "20",
    # Two passes over two paced engines plus the pause must fit in one lookup's deadline.
    "LOOKUP_TIMEOUT_SECONDS": "90",
    # The benchmark's per-handoff research budget (6 searches, 3 pages) fits one-API tasks; a
    # substitution has several focus APIs, and the tweepy research used all 6 searches.
    "WEB_SEARCH_MAX_SEARCHES": "12",
    "WEB_SEARCH_MAX_PAGES": "8",
    # The benchmark's 40 reads per fixer round fit one-file tasks; a certbot round touches up to
    # 8 files, read in 400-line windows.
    "FIXER_MAX_READS": "80",
    # pipeline.toml's 180 s read timeout cut off a certbot fixer call; with long reasoning and
    # up to 32k output tokens a real call can take 4-5 minutes.
    "LLM_TIMEOUT": "600",
    "FIXER_NUM_PREDICT": str(RUNAWAY_OUTPUT_TOKENS),
    "WEB_SEARCH_NUM_PREDICT": str(RUNAWAY_OUTPUT_TOKENS),
    "PATCH_REVIEWER_NUM_PREDICT": str(RUNAWAY_OUTPUT_TOKENS),
    "ORCHESTRATOR_NUM_PREDICT": str(RUNAWAY_OUTPUT_TOKENS),
    "ORCHESTRATOR_RECURSION_LIMIT": "100000",
    "CODE_MIGRATOR_RECURSION_LIMIT": "100000",
    "WEB_SEARCH_RECURSION_LIMIT": "100000",
    "PATCH_REVIEWER_RECURSION_LIMIT": "100000",
}


#: `--reasoning` -> `LLM_REASONING`. A per-model choice, so not in the fixed profile: Nemotron
#: reasons before every answer and, unless the client keeps that reasoning, each call of the
#: fixer's loop started without its plan (api.py lines 1-20 read six times in one round); with
#: reasoning on, Gemini 2.5 Flash-Lite sent malformed tool calls (5 of 16 calls, 0 of 16 off).
REASONING_SETTINGS = {"on": "true", "off": "false", "default": None}


def apply_agent_profile(env: MutableMapping[str, str], *, reasoning: str = "default") -> None:
    """Override the agents' limits in `env` with the case-study profile and the reasoning choice."""
    env.update(CASE_STUDY_PROFILE)
    setting = REASONING_SETTINGS[reasoning]
    if setting is None:
        env.pop("LLM_REASONING", None)
    else:
        env["LLM_REASONING"] = setting


def _agent_limits() -> dict[str, int | None]:
    # Imported lazily: graph modules build LLM clients at import time.
    from graph.deep_orchestrator import max_resumes, orchestrator_recursion_limit, orchestrator_tool_call_repair_attempts
    from graph.orchestrator_delegate import patch_reviewer_recursion_limit, web_search_recursion_limit
    from graph.subagents.patch_reviewer import patch_reviewer_num_predict
    from graph.subagents.web_search import web_search_num_predict
    from graph.subgraphs.fixer_graph import fixer_empty_reply_retries, fixer_num_predict, migrator_recursion_limit

    return {
        "fixer_num_predict": fixer_num_predict(),
        "web_search_num_predict": web_search_num_predict(),
        "patch_reviewer_num_predict": patch_reviewer_num_predict(),
        "orchestrator_recursion_limit": orchestrator_recursion_limit(),
        "fixer_recursion_limit": migrator_recursion_limit(),
        "web_search_recursion_limit": web_search_recursion_limit(),
        "patch_reviewer_recursion_limit": patch_reviewer_recursion_limit(),
        "fixer_empty_reply_retries": fixer_empty_reply_retries(),
        "orchestrator_max_resumes": max_resumes(),
        "tool_call_repair_attempts": orchestrator_tool_call_repair_attempts(),
    }



def build_study_config(
    *,
    study_id: str,
    subject_paths: list[Path],
    snapshot_id: str,
    thresholds: TierThresholds,
    max_retries: int,
    round_maxfail: int | None,
    model_cutoff: str | None,
    price_list: str | None,
    reasoning: str = "default",
    harness: str = "pipeline",
    snapshot_mode: str = "record",
    max_turns: int = DEFAULT_MAX_TURNS,
    cli_timeout_s: int = DEFAULT_CLI_TIMEOUT_S,
    dirty_diff_sha256: str | None = None,
) -> StudyConfig:
    sha, dirty = git_state(REPO_ROOT)
    llm = load_llm_settings()
    cli = harness == "gemini-cli"
    return StudyConfig(
        study_id=study_id,
        pipeline_git_sha=sha,
        pipeline_dirty=dirty,
        pipeline_dirty_diff_sha256=dirty_diff_sha256,
        model=llm.model,
        provider=llm.provider,
        temperatures=_agent_temperatures(),
        sampling=sampling_settings(harness, llm.model, max_turns),
        max_retries=max_retries,
        budget_limits=asdict(load_budget_limits()),
        round_maxfail=round_maxfail,
        agent_limits=_agent_limits(),
        # The values in force, so an override such as --max-llm-calls is what gets frozen.
        environment_profile={key: os.environ.get(key, value) for key, value in CASE_STUDY_PROFILE.items()},
        llm_reasoning=reasoning,
        code_retrieval_limits=asdict(load_code_retrieval_limits()),
        snapshot_id=snapshot_id,
        snapshot_mode=snapshot_mode,
        model_knowledge_cutoff=model_cutoff,
        prompt_hashes=prompt_hashes(PROMPT_DIR),
        subject_hashes={p.stem: subject_digest(Subject.load(p), p) for p in subject_paths},
        tier_thresholds=thresholds,
        price_list=price_list,
        harness=harness,
        harness_version=GEMINI_CLI_VERSION if cli else None,
        max_turns=max_turns if cli else None,
        cli_timeout_s=cli_timeout_s if cli else None,
    )


def _subject_path(name: str, subjects_dir: Path) -> Path:
    path = Path(name)
    if path.suffix == ".toml" and path.exists():
        return path.resolve()
    candidate = subjects_dir / f"{name}.toml"
    if not candidate.exists():
        raise SystemExit(f"No subject file {candidate}")
    return candidate.resolve()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--study", required=True, help="Study id; results go to <results-root>/<study>/")
    parser.add_argument("--subject", required=True, help="Subject id under --subjects-dir, or a path to a .toml")
    parser.add_argument("--reps", type=int, default=3, help="Repetitions to run (default 3)")
    parser.add_argument("--start-rep", type=int, default=1, help="First repetition number (resume)")
    parser.add_argument("--measure-only", action="store_true", help="Measure |R| and files, assign the tier, stop")
    parser.add_argument("--rerun", metavar="REASON", help="Delete an existing rep folder first; REASON goes to the journal")
    parser.add_argument("--subjects-dir", type=Path, default=DEFAULT_SUBJECTS_DIR)
    parser.add_argument("--results-root", type=Path, default=DEFAULT_RESULTS_ROOT)
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--snapshot-dir", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    parser.add_argument("--snapshot-id", default=None, help="Defaults to the study id")
    parser.add_argument("--snapshot-mode", choices=[m.value for m in SnapshotMode], default="record")
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--round-maxfail", type=int, default=0,
                        help="Retry rounds stop after this many test failures; 0 (default) runs the full suite every round")
    parser.add_argument("--model-cutoff", default=os.getenv("MODEL_KNOWLEDGE_CUTOFF"), help="Model knowledge-cutoff date, recorded")
    parser.add_argument("--price-list", default=None, help="Label of the price list used (prices.toml is read by the analysis)")
    parser.add_argument("--files-easy-max", type=int, default=TierThresholds().files_easy_max)
    parser.add_argument("--files-medium-max", type=int, default=TierThresholds().files_medium_max)
    parser.add_argument("--r-easy-max", type=int, default=TierThresholds().r_easy_max)
    parser.add_argument("--r-medium-max", type=int, default=TierThresholds().r_medium_max)
    parser.add_argument(
        "--reasoning",
        choices=sorted(REASONING_SETTINGS),
        default="default",
        help="Keep the model's reasoning between calls (on), disable it (off), or use the provider default",
    )
    parser.add_argument("--harness", choices=["pipeline", "gemini-cli"], default="pipeline",
                        help="Multi-agent pipeline, or Gemini CLI as the single-agent arm (frozen in study.json)")
    parser.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help="Gemini CLI session turn cap")
    parser.add_argument("--cli-timeout-s", type=int, default=int(os.getenv("GEMINI_CLI_TIMEOUT_S", DEFAULT_CLI_TIMEOUT_S)),
                        help="Wall-clock cap of one Gemini CLI run (frozen in study.json)")
    parser.add_argument("--max-llm-calls", type=int, default=None,
                        help="Override the profile's LLM-call budget (smoke runs only)")
    parser.add_argument("--allow-dirty", action="store_true",
                        help="Run with uncommitted pipeline changes; the diff is saved in the study folder and its hash frozen")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    apply_agent_profile(os.environ, reasoning=args.reasoning)
    if args.max_llm_calls is not None:
        os.environ["MAX_LLM_CALLS"] = str(args.max_llm_calls)
    subject_path = _subject_path(args.subject, args.subjects_dir)
    subject = Subject.load(subject_path)
    study_dir = args.results_root / args.study
    thresholds = TierThresholds(
        files_easy_max=args.files_easy_max,
        files_medium_max=args.files_medium_max,
        r_easy_max=args.r_easy_max,
        r_medium_max=args.r_medium_max,
    )
    snapshot_id = args.snapshot_id or args.study
    journal = Journal(study_dir)
    smoke = args.max_llm_calls is not None or args.max_turns != DEFAULT_MAX_TURNS
    if not (args.model_cutoff or smoke or args.measure_only):
        print("Set the model's knowledge cutoff (--model-cutoff or MODEL_KNOWLEDGE_CUTOFF); it is frozen in study.json.",
              file=sys.stderr)
        return 2
    _, dirty = git_state(REPO_ROOT)
    if dirty and not args.allow_dirty and not args.measure_only:
        print("The pipeline working tree has uncommitted changes. Commit them, or pass --allow-dirty.", file=sys.stderr)
        return 2
    dirty_sha = save_dirty_diff(study_dir, dirty_diff(REPO_ROOT)) if dirty and args.allow_dirty else None

    current = build_study_config(
        study_id=args.study,
        subject_paths=[subject_path],
        snapshot_id=snapshot_id,
        thresholds=thresholds,
        max_retries=args.max_retries,
        round_maxfail=args.round_maxfail or None,
        model_cutoff=args.model_cutoff,
        price_list=args.price_list,
        reasoning=args.reasoning,
        harness=args.harness,
        snapshot_mode=args.snapshot_mode,
        max_turns=args.max_turns,
        cli_timeout_s=args.cli_timeout_s,
        dirty_diff_sha256=dirty_sha,
    )
    try:
        frozen = freeze_or_verify(study_dir, current)
    except StudyConfigMismatch as exc:
        print(exc, file=sys.stderr)
        return 2

    settings = RunnerSettings(
        study_dir=study_dir,
        workspace_dir=args.workspace,
        snapshot_dir=args.snapshot_dir,
        snapshot_id=snapshot_id,
        snapshot_mode=SnapshotMode(frozen.snapshot_mode),
        thresholds=frozen.tier_thresholds,
        max_retries=frozen.max_retries,
        round_maxfail=frozen.round_maxfail,
        model=frozen.model,
        provider=frozen.provider,
        harness=frozen.harness,
        pipeline=GeminiCliHarness(subject, model=frozen.model, max_turns=args.max_turns, timeout_s=args.cli_timeout_s,
                                  max_output_tokens=RUNAWAY_OUTPUT_TOKENS)
        if args.harness == "gemini-cli" else None,
    )
    runner = CaseStudyRunner(settings, journal)
    measurement, rows, tier = runner.prepare(subject, subject_path)
    print(f"{subject.id}: files_total={measurement.files_total} |R|={measurement.r_size} "
          f"files_in_R={measurement.files_in_r} api_breadth={measurement.api_breadth} -> tier={tier}")
    if args.measure_only:
        return 0

    for rep in range(args.start_rep, args.start_rep + args.reps):
        run_dir = runner.run_dir(subject, rep)
        if run_dir.exists():
            if not args.rerun:
                print(f"[SKIP] {run_dir} exists (use --rerun REASON to redo it)")
                continue
            journal.log("rerun", subject=subject.id, rep=rep, reason=args.rerun)
            import shutil

            shutil.rmtree(run_dir)
        record = runner.run_once(subject, rep, measurement=measurement, required_rows=rows, tier=tier)
        print(f"[DONE] {subject.id} rep{rep}: {record['termination_reason']} in {record['wall_time_s']}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
