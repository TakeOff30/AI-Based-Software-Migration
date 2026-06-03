import json
import re
import sys
from collections import defaultdict
from itertools import groupby
from pathlib import Path

from evaluation.results_jsonl import load_valid_result_dicts

_RE_FILE_SEPARATOR = re.compile(r'(?=^--- )', re.MULTILINE)
_RE_FILE_HEADER = re.compile(r"^--- ([^\t\n]+)$")
_RE_HUNK_START = re.compile(r"(?=^@@ )", re.MULTILINE)
_RE_HUNK_HEADER = re.compile(r"^@@ \-(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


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
        filename = _normalize_diff_path(header_match.group(1))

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


def _calc_prec(gold_edits: dict, model_edits: dict) -> float:
    gold = {f"{f}_{n}" for f, lines in gold_edits.items() for n in lines}
    model = {f"{f}_{n}" for f, lines in model_edits.items() for n in lines}
    if not model:
        return 0.0
    return len(model & gold) / len(model)


def compute_pass_at_1(results: list[dict]) -> dict:
    total = len(results)
    if total == 0:
        return {"overall": 0.0, "by_difficulty": {}, "by_module": {}}

    overall = sum(1 for r in results if r.get("passed")) / total
    return {
        "overall": round(overall, 4),
        "by_difficulty": _breakdown(results, key="difficulty"),
        "by_module": _breakdown_modules(results),
    }


def compute_prec_at_1(results: list[dict]) -> dict:
    scorable = [r for r in results if r.get("agent_diff") and r.get("gold_patch")]
    total = len(scorable)
    if total == 0:
        return {"overall": 0.0, "by_difficulty": {}, "by_module": {}}

    prec_scores = [
        _calc_prec(_extract_edits(r["gold_patch"]), _extract_edits(r["agent_diff"]))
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
        value = float(r[value_key]) if value_key != "passed" else float(bool(r.get("passed")))
        groups[group].append(value)
    return {g: round(sum(v) / len(v), 4) for g, v in groups.items()}


def _breakdown_modules(results: list[dict], value_key: str = "passed") -> dict[str, float]:
    groups: dict[str, list[float]] = defaultdict(list)
    for r in results:
        modules = r.get("related_modules") or ["unknown"]
        if isinstance(modules, str):
            modules = [modules]
        value = float(r[value_key]) if value_key != "passed" else float(bool(r.get("passed")))
        for module in modules:
            groups[module].append(value)
    return {m: round(sum(v) / len(v), 4) for m, v in groups.items()}


def load_results(results_path: Path) -> list[dict]:
    return load_valid_result_dicts(results_path)


def save_metrics(results_path: Path, metrics_path: Path) -> None:
    results = load_results(results_path)
    metrics = {
        "total": len(results),
        "passed": sum(1 for r in results if r.get("passed")),
        "errors": sum(1 for r in results if r.get("error")),
        "pass_at_1": compute_pass_at_1(results),
        "prec_at_1": compute_prec_at_1(results),
    }
    metrics_path.write_text(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3:
        print("Usage: python -m evaluation.metrics <results.jsonl> <metrics.json>")
        sys.exit(1)
    save_metrics(Path(sys.argv[1]), Path(sys.argv[2]))
