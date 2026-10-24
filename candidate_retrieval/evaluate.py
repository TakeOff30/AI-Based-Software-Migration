"""Evaluate the pipeline on PyMigBench migrations.

Each migration names a source library S, the target G its developers moved to, the
repository and the migration commit. The project is checked out at the commit's
parent and the pipeline runs three times:

    A  full prior                       G is a known pair: the best case
    B  prior with (pypi, S, G) removed  G is cold-start
    C  like B, with min_coverage 0      separates discovery losses from gate losses

One JSON row per run goes to `evaluation/results/candidate_retrieval_<timestamp>.jsonl`,
with a markdown summary beside it.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import yaml
from packaging.version import InvalidVersion, Version

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.datasets import FusedPairIndex
from candidate_retrieval.datasets.fetch import DEFAULT_DATA_DIR, PRIOR_FILENAME
from candidate_retrieval.ecosystems import Ecosystem, PackageRef, for_name
from candidate_retrieval.main import (
    DEFAULT_SNAPSHOT_DIR,
    build_pipeline,
    load_import_map,
    mapping_chooser,
    recorded_codeql_rows,
    require_mapping_model,
)
from candidate_retrieval.models import CandidateFeatures, LibraryCandidate
from candidate_retrieval.pipeline import PipelineTrace
from candidate_retrieval.ranking import FeatureCollector
from candidate_retrieval.ranking.config import load_ranking_config
from candidate_retrieval.services import (
    DepsDevService,
    PyPIWheelImportRoots,
    RegistryService,
    ScorecardService,
)
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

logger = logging.getLogger(__name__)

CONFIGS = ("A", "B", "C")

#: Column -> whether a larger value is safer. Added dependencies are left out: the
#: source adds nothing relative to itself, so the comparison would always favour it.
SECURITY_COLUMNS = {
    "scorecard_maintained": True,
    "scorecard_code_review": True,
    "scorecard_security_policy": True,
}

_REQUIREMENT_FILES = ("requirements*.txt", "setup.py", "setup.cfg", "pyproject.toml")
_VENDORED_DIRS = {".git", ".tox", "venv", ".venv", "site-packages", "node_modules"}


def gold_outcome(trace: PipelineTrace, gold: str) -> dict:
    """How far the gold target got: generated, kept by the gate, and its rank."""
    generated = next((c for c in trace.generated.candidates if c.ref.name == gold), None)
    evaluated = next((c for c in trace.evaluated if c.ref.name == gold), None)
    rank = next((i for i, c in enumerate(trace.ranked, start=1) if c.ref.name == gold), None)
    return {
        "generated": generated is not None,
        "providers": list(generated.sources) if generated else [],
        "kept": rank is not None,
        "drop_reasons": list(evaluated.gate.drop_reasons) if evaluated else [],
        "api_coverage": evaluated.gate.api_coverage if evaluated else None,
        "rank": rank,
    }


def security_delta(source: CandidateFeatures, top: CandidateFeatures) -> dict:
    """Per-column change from the source to the top pick.

    `safer` is better on at least one column and worse on none. A column missing on
    either side (no Scorecard) is not compared.
    """
    deltas: dict[str, float | None] = {}
    better = worse = False
    for column, higher_is_safer in SECURITY_COLUMNS.items():
        before, after = getattr(source, column), getattr(top, column)
        if before is None or after is None:
            deltas[column] = None
            continue
        delta = round(after - before, 6)
        deltas[column] = delta
        gain = delta if higher_is_safer else -delta
        better |= gain > 0
        worse |= gain < 0
    verdict = "worse" if worse else "safer" if better else "no_change"
    return {"deltas": deltas, "verdict": verdict}


def _reason_kind(reason: str) -> str:
    return "API coverage below min_coverage" if reason.startswith("API coverage") else reason


def summarize(rows: list[dict]) -> dict[str, dict]:
    summary: dict[str, dict] = {}
    for config in sorted({row["config"] for row in rows}):
        runs = [row for row in rows if row["config"] == config]
        generated = [row for row in runs if row["gold"]["generated"]]
        kept = [row for row in runs if row["gold"]["kept"]]
        summary[config] = {
            "runs": len(runs),
            "discovery_recall": len(generated) / len(runs),
            "gate_recall": len(kept) / len(runs),
            "kept_given_generated": len(kept) / len(generated) if generated else None,
            "gold_drop_reasons": dict(
                Counter(
                    _reason_kind(reason)
                    for row in generated
                    if not row["gold"]["kept"]
                    for reason in row["gold"]["drop_reasons"]
                )
            ),
            "gold_providers": dict(
                Counter(provider for row in generated for provider in row["gold"]["providers"])
            ),
            "libraries_io": {
                "generated": sum(row["generated_by_provider"].get("libraries_io", 0) for row in runs),
                "kept": sum(row["kept_by_provider"].get("libraries_io", 0) for row in runs),
            },
            "outcomes": dict(
                Counter(
                    f"{row['top_pick']['kind']}/{row['security']['verdict']}"
                    if row["top_pick"]
                    else "no candidate"
                    for row in runs
                )
            ),
        }
    return summary


def _name_pattern(name: str) -> str:
    """`ruamel-yaml` also matches `ruamel.yaml` and `Ruamel_YAML`, as PEP 503 says."""
    return r"[-_.]".join(re.escape(part) for part in re.split(r"[-_.]+", name))


def pinned_version(repo: Path, name: str) -> str | None:
    """The `name==version` pin in the project's requirement files, if there is one."""
    pin = re.compile(
        rf"(?i)(?<![\w.-]){_name_pattern(name)}\s*(?:\[[^\]]*\])?\s*==\s*([0-9][\w.!+-]*)"
    )
    files = sorted(
        path
        for pattern in _REQUIREMENT_FILES
        for path in repo.rglob(pattern)
        if path.is_file() and not _VENDORED_DIRS & set(path.relative_to(repo).parts)
    )
    for path in files:
        match = pin.search(path.read_text(encoding="utf-8", errors="replace"))
        if match:
            return match.group(1)
    return None


def latest_before(released: dict[str, str], when: str) -> str | None:
    """Highest final release uploaded before `when` — what `pip install` gave that day."""
    cutoff = datetime.fromisoformat(when)
    eligible: list[tuple[Version, str]] = []
    for version, uploaded in released.items():
        try:
            parsed = Version(version)
        except InvalidVersion:
            continue
        if parsed.is_prerelease or parsed.is_devrelease:
            continue
        if datetime.fromisoformat(uploaded) < cutoff:
            eligible.append((parsed, version))
    return max(eligible)[1] if eligible else None


@dataclass(frozen=True)
class Migration:
    id: str
    repo: str
    commit: str
    source: str
    target: str
    source_apis: tuple[str, ...]


def load_migrations(directory: Path, ecosystem: Ecosystem) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.yaml")):
        record = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        apis = {
            api
            for file in record.get("files") or []
            for change in file.get("code_changes") or []
            for api in change.get("source_apis") or []
        }
        migrations.append(
            Migration(
                id=path.stem,
                repo=str(record["repo"]),
                commit=str(record["commit"]),
                source=ecosystem.canonical(str(record["source"])),
                target=ecosystem.canonical(str(record["target"])),
                source_apis=tuple(sorted(apis)),
            )
        )
    return migrations


def by_pair(migrations: list[Migration], seed: int) -> list[list[Migration]]:
    """The migrations of each library pair, pairs in a seeded order, so a sample spreads."""
    grouped: dict[tuple[str, str], list[Migration]] = defaultdict(list)
    for migration in migrations:
        grouped[(migration.source, migration.target)].append(migration)
    pairs = sorted(grouped)
    random.Random(seed).shuffle(pairs)
    return [grouped[pair] for pair in pairs]


class CountingStore(SnapshotStore):
    """Counts lookups per source, and how many of them went to the network."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.reset_counts()

    def reset_counts(self) -> None:
        self._lookups: Counter[str] = Counter()
        self._network: Counter[str] = Counter()

    def counts(self) -> dict[str, dict[str, int]]:
        return {
            "lookups": dict(sorted(self._lookups.items())),
            "network": dict(sorted(self._network.items())),
        }

    def fetch(self, source, key, fetcher):
        self._lookups[source] += 1

        def counted():
            self._network[source] += 1
            return fetcher()

        return super().fetch(source, key, counted)


def _git(*args: str, timeout: int = 900) -> str:
    return subprocess.run(
        ["git", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).stdout.strip()


def checkout_parent(migration: Migration, repos_dir: Path) -> Path:
    path = repos_dir / migration.repo.replace("/", "__")
    if not path.exists():
        _git("clone", "--quiet", "--filter=blob:none", f"https://github.com/{migration.repo}.git", str(path))
    _git("-C", str(path), "checkout", "--quiet", "--force", f"{migration.commit}^")
    return path


def usage_members(
    analyzer: CodeQLAnalyzer,
    ecosystem: Ecosystem,
    ref: PackageRef,
    repo: Path,
    source_apis: tuple[str, ...],
    store: SnapshotStore,
) -> tuple[list[str], dict]:
    """CodeQL's used members; PyMigBench's `source_apis` when CodeQL finds none."""
    expected = sorted({api.rsplit(".", 1)[-1] for api in source_apis})
    try:
        rows = recorded_codeql_rows(analyzer, ecosystem, ref, repo, store)
        status = "ok" if rows else "empty"
    except (subprocess.CalledProcessError, ValueError, OSError) as exc:
        logger.error("CodeQL failed on %s: %s", repo, exc)
        rows, status = [], "error"
    members = ecosystem.used_members(rows, ref)
    member_names = {member.rsplit(".", 1)[-1] for member in members}
    info = {
        "status": status,
        "rows": len(rows),
        "members": len(members),
        "source_apis": len(expected),
        "source_apis_found": sum(api in member_names for api in expected),
        "fallback": not members,
    }
    return (members or expected), info


def _summary_of(candidate: LibraryCandidate) -> dict:
    return {
        "name": candidate.ref.name,
        "version": candidate.ref.version,
        "kind": candidate.kind,
        "sources": list(candidate.sources),
        "passed": candidate.gate.passed,
        "drop_reasons": list(candidate.gate.drop_reasons),
        "api_coverage": candidate.gate.api_coverage,
    }


def _provider_counts(candidates: list[LibraryCandidate]) -> dict[str, int]:
    return dict(sorted(Counter(s for c in candidates for s in c.sources).items()))


def _top_pick(candidate: LibraryCandidate | None) -> dict | None:
    if candidate is None:
        return None
    return {
        "name": candidate.ref.name,
        "version": candidate.ref.version,
        "kind": candidate.kind,
        "sources": list(candidate.sources),
        "security_score": candidate.security_score,
        "features": candidate.features.model_dump(),
    }


def render_report(summary: dict[str, dict], meta: dict) -> str:
    lines = [
        f"# Candidate retrieval evaluation ({meta['started']})",
        "",
        f"{meta['evaluated']} PyMigBench migrations, one per library pair (seed {meta['seed']}), "
        f"snapshot `{meta['snapshot_id']}`, mode `{meta['mode']}`, mapping model `{meta['model']}`.",
        "A: full prior. B: the gold pair held out of the prior. C: B with `min_coverage` 0.",
        "",
        "| Config | Runs | Discovery recall | Gate recall | Kept given generated |",
        "|--------|------|------------------|-------------|----------------------|",
    ]
    for config, numbers in summary.items():
        kept_given = numbers["kept_given_generated"]
        lines.append(
            f"| {config} | {numbers['runs']} | {numbers['discovery_recall']:.2f} | "
            f"{numbers['gate_recall']:.2f} | {'-' if kept_given is None else f'{kept_given:.2f}'} |"
        )
    for config, numbers in summary.items():
        lines += [
            "",
            f"## {config}",
            "",
            f"- Gold target dropped by the gate because: {numbers['gold_drop_reasons'] or 'never dropped'}",
            f"- Providers that produced the gold target: {numbers['gold_providers'] or 'none'}",
            f"- Libraries.io candidates generated / kept: {numbers['libraries_io']['generated']} / "
            f"{numbers['libraries_io']['kept']}",
            f"- Top pick kind / security verdict: {numbers['outcomes']}",
        ]
    if meta["skipped"]:
        lines += ["", "## Skipped", ""]
        lines += [f"- `{item['migration']}`: {item['reason']}" for item in meta["skipped"]]
    return "\n".join(lines) + "\n"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--n", type=int, default=30, help="Migrations to evaluate.")
    parser.add_argument("--seed", type=int, default=0, help="Order in which library pairs are tried.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--repos-dir", type=Path, default=Path("./workspace/repos/pymigbench"))
    parser.add_argument("--snapshot-dir", type=Path, default=DEFAULT_SNAPSHOT_DIR)
    parser.add_argument("--snapshot-id", default=f"eval-{datetime.now(timezone.utc).date().isoformat()}")
    parser.add_argument("--mode", choices=[m.value for m in SnapshotMode], default=SnapshotMode.RECORD.value)
    parser.add_argument("--results-dir", type=Path, default=Path("./evaluation/results"))
    parser.add_argument(
        "--resume", type=Path, default=None, help="A previous JSONL: keep its finished migrations, run the rest."
    )
    return parser.parse_args()


def finished_rows(path: Path) -> list[dict]:
    """Rows of migrations that completed every configuration; a half-run one is redone."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    configs: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        configs[row["migration"]].add(row["config"])
    return [row for row in rows if configs[row["migration"]] == set(CONFIGS)]


def main() -> int:
    args = _parse_args()
    require_mapping_model(args.mode)
    chooser = mapping_chooser()
    prior = FusedPairIndex.load(args.data_dir / PRIOR_FILENAME)
    base_config = load_ranking_config()
    store = CountingStore(
        root=args.snapshot_dir / "store", snapshot_id=args.snapshot_id, mode=SnapshotMode(args.mode)
    )
    ecosystem = for_name(
        "pypi", import_map=load_import_map(args.data_dir), import_root_reader=PyPIWheelImportRoots(store)
    )
    registry = RegistryService(ecosystem, store)
    deps_dev = DepsDevService(ecosystem, store)
    source_metrics = FeatureCollector(
        ecosystem,
        deps_dev=deps_dev,
        scorecard=ScorecardService(store, deps_dev=deps_dev, registry=registry),
    )
    analyzer = CodeQLAnalyzer(ecosystem)

    started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.results_dir.mkdir(parents=True, exist_ok=True)
    args.repos_dir.mkdir(parents=True, exist_ok=True)
    results_path = args.resume or args.results_dir / f"candidate_retrieval_{started}.jsonl"
    migrations = load_migrations(args.data_dir / "pymigbench" / "data" / "migration", ecosystem)

    rows: list[dict] = finished_rows(args.resume) if args.resume else []
    done = {row["migration"] for row in rows}
    skipped: list[dict] = []
    evaluated = 0
    with results_path.open("w", encoding="utf-8") as results:
        for row in rows:
            results.write(json.dumps(row, sort_keys=True) + "\n")
        for pair in by_pair(migrations, args.seed):
            if evaluated == args.n:
                break
            if any(migration.id in done for migration in pair):
                evaluated += 1
                continue
            for migration in pair:
                try:
                    repo = checkout_parent(migration, args.repos_dir)
                    commit_date = _git("-C", str(repo), "show", "-s", "--format=%cI", migration.commit)
                    version, version_from = pinned_version(repo, migration.source), "pin"
                    if version is None:
                        version = latest_before(registry.release_dates(migration.source), commit_date)
                        version_from = "latest before commit"
                    if version is None:
                        raise LookupError(f"no release of {migration.source} before {commit_date}")
                    ref = PackageRef(ecosystem.name, migration.source, version)
                    members, codeql = usage_members(
                        analyzer, ecosystem, ref, repo, migration.source_apis, store
                    )
                    source_features = source_metrics.features_for(ref)
                    held_out = prior.holdout({(ecosystem.name, migration.source, migration.target)})

                    for config in CONFIGS:
                        pipeline = build_pipeline(
                            ecosystem,
                            store,
                            prior=prior if config == "A" else held_out,
                            source_members=members,
                            config=replace(base_config, min_coverage=0.0) if config == "C" else base_config,
                            mapping_chooser=chooser,
                        )
                        store.reset_counts()
                        clock = time.perf_counter()
                        trace = pipeline.trace(ref)
                        seconds = round(time.perf_counter() - clock, 2)
                        top = trace.ranked[0] if trace.ranked else None
                        row = {
                            "migration": migration.id,
                            "config": config,
                            "repo": migration.repo,
                            "commit": migration.commit,
                            "commit_date": commit_date,
                            "source": {"name": ref.name, "version": version, "version_from": version_from},
                            "gold_target": migration.target,
                            "codeql": codeql,
                            "generated": len(trace.generated.candidates),
                            "kept": len(trace.ranked),
                            "generated_by_provider": _provider_counts(trace.generated.candidates),
                            "kept_by_provider": _provider_counts(trace.ranked),
                            "gold": gold_outcome(trace, migration.target),
                            "top_pick": _top_pick(top),
                            "source_features": source_features.model_dump(),
                            "security": security_delta(source_features, top.features) if top else None,
                            "seconds": seconds,
                            "api_calls": store.counts(),
                            "candidates": [_summary_of(c) for c in trace.evaluated],
                        }
                        rows.append(row)
                        results.write(json.dumps(row, sort_keys=True) + "\n")
                        results.flush()
                    evaluated += 1
                    logger.info("Evaluated %d/%d: %s", evaluated, args.n, migration.id)
                    break
                except Exception as exc:
                    logger.error("Skipping %s: %s", migration.id, exc)
                    skipped.append({"migration": migration.id, "reason": f"{type(exc).__name__}: {exc}"})

    summary = summarize(rows)
    meta = {
        "started": started,
        "evaluated": evaluated,
        "seed": args.seed,
        "snapshot_id": args.snapshot_id,
        "mode": args.mode,
        "model": os.getenv("MODEL"),
        "skipped": skipped,
    }
    report_path = results_path.with_suffix(".md")
    report_path.write_text(render_report(summary, meta), encoding="utf-8")
    results_path.with_suffix(".summary.json").write_text(
        json.dumps({"meta": meta, "summary": summary}, indent=2, sort_keys=True), encoding="utf-8"
    )
    logger.info("Wrote %s and %s", results_path, report_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
