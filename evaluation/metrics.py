import json
import re
import sys
from collections import defaultdict
from collections.abc import Set as AbstractSet
from itertools import groupby
from pathlib import Path

from evaluation.results_jsonl import load_valid_result_dicts

_RE_FILE_SEPARATOR = re.compile(r'(?=^--- )', re.MULTILINE)
_RE_FILE_HEADER = re.compile(r"^--- ([^\t\n]+)$")
_RE_NEW_FILE_HEADER = re.compile(r"^\+\+\+ ([^\t\n]+)$", re.MULTILINE)
_RE_HUNK_START = re.compile(r"(?=^@@ )", re.MULTILINE)
_RE_HUNK_HEADER = re.compile(r"^@@ \-(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
_RE_GIT_PATH_PREFIX = re.compile(r"^[ab]/")


def result_passed(result: dict) -> bool:
    """True when the migrated repo's test container exited 0.

    ``docker_recheck_passed`` is the current key; ``passed`` is the former name
    for the same docker-run exit status, still used by older result files.
    """
    return bool(result.get("docker_recheck_passed") or result.get("passed"))


def _normalize_diff_path(path: str) -> str:
    """Strip git diff ``a/`` / ``b/`` prefixes so agent and gold paths align."""
    path = path.strip()
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


def _extract_edits(diff_text: str) -> dict[str, set[int]]:
    """Parse a unified diff into {filename: {source line numbers touched}}."""
    edits: dict[str, set[int]] = defaultdict(set)

    for file_diff in _RE_FILE_SEPARATOR.split(diff_text):
        if not file_diff.strip():
            continue
        header_match = _RE_FILE_HEADER.match(file_diff.splitlines()[0])
        if not header_match:
            continue
        # git diff writes a/pkg/mod.py; the benchmark's gold patches are p0 and
        # write pkg/mod.py. Both sides must key on the same repo-relative path.
        filename = header_match.group(1)
        if filename == "/dev/null":
            new_header = _RE_NEW_FILE_HEADER.search(file_diff)
            if not new_header:
                continue
            filename = new_header.group(1)
        filename = _normalize_diff_path(filename)

        for block in _RE_HUNK_START.split(file_diff):
            if not block.startswith("@@"):
                continue
            header, *lines = block.splitlines(keepends=True)
            hunk_match = _RE_HUNK_HEADER.match(header)
            if not hunk_match:
                continue

            current_line = int(hunk_match.group(1))
            for is_change, group in groupby(lines, key=lambda l: l.startswith(("+", "-"))):
                group_lines = list(group)
                if not is_change:
                    current_line += len(group_lines)
                    continue
                has_removal = any(l.startswith("-") for l in group_lines)
                if has_removal:
                    for line in group_lines:
                        if line.startswith("-"):
                            edits[filename].add(current_line)
                            current_line += 1
                else:
                    # pure insertion: record the insertion point once
                    edits[filename].add(current_line)

    return edits


def _drop_files(edits: dict[str, set[int]], excluded: AbstractSet[str]) -> dict[str, set[int]]:
    return {f: lines for f, lines in edits.items() if f not in excluded}


def _calc_prec(gold_edits: dict, model_edits: dict) -> float:
    gold = {f"{f}_{n}" for f, lines in gold_edits.items() for n in lines}
    model = {f"{f}_{n}" for f, lines in model_edits.items() for n in lines}
    if not model:
        return 0.0
    return len(model & gold) / len(model)


def prec_for(gold_patch: str, agent_diff: str, test_files: AbstractSet[str] = frozenset()) -> float:
    """Precision of one agent diff against one gold patch."""
    return _calc_prec(
        _extract_edits(gold_patch),
        _drop_files(_extract_edits(agent_diff), test_files),
    )


def compute_pass_at_1(results: list[dict]) -> dict:
    total = len(results)
    if total == 0:
        return {"overall": 0.0, "by_difficulty": {}, "by_module": {}}

    overall = sum(1 for r in results if result_passed(r)) / total
    return {
        "overall": round(overall, 4),
        "by_difficulty": _breakdown(results, key="difficulty"),
        "by_module": _breakdown_modules(results),
    }


def compute_prec_at_1(
    results: list[dict],
    test_files_by_repo: dict[str, set[str]] | None = None,
) -> dict:
    """Precision of the agent's edits against the gold patch.

    ``test_files_by_repo`` maps repo_name to the files the benchmark declares as
    tests. Upstream ``get_patch.sh`` drops exactly those before diffing, so edits
    to them must stay out of the precision denominator.
    """
    scorable = [r for r in results if r.get("agent_diff") and r.get("gold_patch")]
    total = len(scorable)
    if total == 0:
        return {"overall": 0.0, "by_difficulty": {}, "by_module": {}}

    prec_scores = [
        prec_for(
            r["gold_patch"],
            r["agent_diff"],
            (test_files_by_repo or {}).get(r.get("repo_name"), frozenset()),
        )
        for r in scorable
    ]
    overall = sum(prec_scores) / total

    scored = [{**r, "_prec": p} for r, p in zip(scorable, prec_scores)]
    return {
        "overall": round(overall, 4),
        "by_difficulty": _breakdown(scored, key="difficulty", value_key="_prec"),
        "by_module": _breakdown_modules(scored, value_key="_prec"),
    }


def _breakdown(results: list[dict], key: str, value_key: str = "passed") -> dict[str, float]:
    groups: dict[str, list[float]] = defaultdict(list)
    for r in results:
        group = r.get(key) or "unknown"
        value = float(r[value_key]) if value_key != "passed" else float(result_passed(r))
        groups[group].append(value)
    return {g: round(sum(v) / len(v), 4) for g, v in groups.items()}


def _breakdown_modules(results: list[dict], value_key: str = "passed") -> dict[str, float]:
    groups: dict[str, list[float]] = defaultdict(list)
    for r in results:
        modules = r.get("related_modules") or ["unknown"]
        if isinstance(modules, str):
            modules = [modules]
        value = float(r[value_key]) if value_key != "passed" else float(result_passed(r))
        for module in modules:
            groups[module].append(value)
    return {m: round(sum(v) / len(v), 4) for m, v in groups.items()}


def _declared_test_files(result: dict) -> frozenset[str]:
    """`test_files` as the benchmark ships it: a list, or one whitespace-separated string."""
    raw = result.get("test_files") or ()
    if isinstance(raw, str):
        raw = raw.replace(",", " ").split()
    return frozenset(_RE_GIT_PATH_PREFIX.sub("", f) for f in raw)


def _covers(occurrence: dict, line: int, window: int) -> bool:
    start = int(occurrence.get("line_start", 0)) - window
    end = int(occurrence.get("line_end", occurrence.get("line_start", 0))) + window
    return start <= line <= end


def compute_retrieval_quality(results: list[dict], window: int = 3) -> dict:
    """How well the retrieved occurrences point at the lines the gold patch edits.

    An occurrence is *relevant* when a gold edit in the same file lies within
    ``window`` lines of it; a gold edit is *covered* when some occurrence is
    relevant to it. Precision averages over tasks that retrieved anything,
    recall over tasks whose gold patch edits a non-test file. The metric is
    independent of the migrator, so it isolates the retriever's contribution.
    """
    precisions: list[float] = []
    recalls: list[float] = []
    removed_precisions: list[float] = []
    removed_recalls: list[float] = []
    removed_rows = 0
    empty_manifests = 0
    scored_tasks = 0

    for result in results:
        gold_edits = _drop_files(
            _extract_edits(result.get("gold_patch") or ""), _declared_test_files(result)
        )
        gold_locations = [(f, n) for f, lines in gold_edits.items() for n in lines]
        if not gold_locations:
            continue
        scored_tasks += 1

        occurrences = result.get("occurrences") or []
        if not occurrences:
            empty_manifests += 1
            recalls.append(0.0)
            continue

        relevant = [
            occ
            for occ in occurrences
            if any(f == occ.get("file") and _covers(occ, n, window) for f, n in gold_locations)
        ]
        covered = [
            (f, n)
            for f, n in gold_locations
            if any(f == occ.get("file") and _covers(occ, n, window) for occ in occurrences)
        ]
        precisions.append(len(relevant) / len(occurrences))
        recalls.append(len(covered) / len(gold_locations))

        # Rows the API-surface check marked `removed` are the leads the migrator is
        # told to patch unconditionally, so they get their own precision/recall.
        removed = [occ for occ in occurrences if occ.get("api_status") == "removed"]
        removed_rows += len(removed)
        if removed:
            removed_precisions.append(sum(1 for occ in removed if occ in relevant) / len(removed))
            removed_recalls.append(
                sum(
                    1
                    for f, n in gold_locations
                    if any(f == occ.get("file") and _covers(occ, n, window) for occ in removed)
                )
                / len(gold_locations)
            )

    def _mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 4) if values else 0.0

    return {
        "window": window,
        "scored_tasks": scored_tasks,
        "precision_tasks": len(precisions),
        "empty_manifests": empty_manifests,
        "precision": _mean(precisions),
        "recall": _mean(recalls),
        "removed_rows": removed_rows,
        "removed_precision": _mean(removed_precisions),
        "removed_recall": _mean(removed_recalls),
    }


def _mean_of(results: list[dict], key: str) -> float | None:
    values = [float(r[key]) for r in results if r.get(key) is not None]
    return round(sum(values) / len(values), 2) if values else None


def summarize_run(results: list[dict]) -> dict:
    """Every figure the comparison report needs for one results file."""
    return {
        "total": len(results),
        "passed": sum(1 for r in results if result_passed(r)),
        "errors": sum(1 for r in results if r.get("error") and not r.get("timed_out")),
        "timeouts": sum(1 for r in results if r.get("timed_out")),
        "pass_at_1": compute_pass_at_1(results),
        "prec_at_1": compute_prec_at_1(results),
        "retrieval": compute_retrieval_quality(results),
        "mean_duration_seconds": _mean_of(results, "duration_seconds"),
        "mean_iterations": _mean_of(results, "pipeline_iterations"),
        "mean_llm_calls": _mean_of(results, "pipeline_llm_calls"),
        "mean_input_tokens": _mean_of(results, "pipeline_input_tokens"),
        "mean_output_tokens": _mean_of(results, "pipeline_output_tokens"),
        "mean_occurrences": _mean_of(results, "occurrence_count"),
    }


def load_results(results_path: Path) -> list[dict]:
    return load_valid_result_dicts(results_path)


def save_metrics(results_path: Path, metrics_path: Path) -> None:
    metrics_path.write_text(json.dumps(summarize_run(load_results(results_path)), indent=2))


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3:
        print("Usage: python -m evaluation.metrics <results.jsonl> <metrics.json>")
        sys.exit(1)
    save_metrics(Path(sys.argv[1]), Path(sys.argv[2]))
