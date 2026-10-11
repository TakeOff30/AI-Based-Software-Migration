from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv

load_dotenv()

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.datasets import FusedPairIndex, load_package_to_import
from candidate_retrieval.datasets.fetch import DEFAULT_DATA_DIR, PRIOR_FILENAME
from candidate_retrieval.datasets.import_map import SALM_IMPORT_MAP
from candidate_retrieval.ecosystems import ECOSYSTEM_NAMES, Ecosystem, PackageRef, for_name
from candidate_retrieval.pipeline import CandidateProvider, CandidateRetrievalPipeline
from candidate_retrieval.providers import (
    LibrariesIoProvider,
    LlmWebProvider,
    OsvVersionProvider,
    PriorProvider,
)
from candidate_retrieval.ranking import (
    AdvisoryScreen,
    AnalogicalGate,
    FeatureCollector,
    RankingConfig,
    SecurityScorer,
)
from candidate_retrieval.ranking.config import load_ranking_config
from candidate_retrieval.services import (
    DepsDevService,
    ExploitabilityService,
    LibrariesIoService,
    MavenApiSurface,
    MavenJarClassLister,
    OSVService,
    PyPIApiSurface,
    RegistryService,
    ScorecardService,
)
from candidate_retrieval.snapshot import ManifestRecorder, SnapshotMode, SnapshotStore

if TYPE_CHECKING:
    from candidate_retrieval.ranking.api_mapping import MappingChooser
from utils.log_redaction import install_secret_redaction

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Registries that only accept a key as a query parameter would otherwise
# have it logged verbatim by the HTTP client.
install_secret_redaction()

DEFAULT_SNAPSHOT_DIR = Path(os.getenv("CANDIDATE_RETRIEVAL_SNAPSHOT_DIR", "./snapshots"))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Retrieve substitute dependencies, ranked by security metrics."
    )
    parser.add_argument("ecosystem", choices=ECOSYSTEM_NAMES, help="Package ecosystem.")
    parser.add_argument("target_repo", help="Target repository path.")
    parser.add_argument(
        "library_name", help="Dependency name (pandas, or groupId:artifactId)."
    )
    parser.add_argument("library_version", help="Version currently in use.")
    parser.add_argument("--top-k", type=int, default=10, help="Maximum candidates to return.")
    parser.add_argument(
        "--mode",
        choices=[mode.value for mode in SnapshotMode],
        default=SnapshotMode.LIVE.value,
        help="live: call out freely. record: keep every answer. replay: snapshot only.",
    )
    parser.add_argument(
        "--snapshot-id",
        default=date.today().isoformat(),
        help="Names the snapshot and the corpus a run reads (default: today).",
    )
    parser.add_argument(
        "--snapshot-dir",
        type=Path,
        default=DEFAULT_SNAPSHOT_DIR,
        help="Root holding recorded lookups and frozen corpora.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Where to write the run manifest (default: alongside the snapshot).",
    )
    parser.add_argument(
        "--skip-codeql",
        action="store_true",
        help="Skip CodeQL and run without usage rows.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Holds the co-migration prior and the package->import map.",
    )
    parser.add_argument(
        "--no-prior",
        action="store_true",
        help="Ignore the co-migration prior; every pair looks cold-start.",
    )
    parser.add_argument(
        "--llm-mapping",
        action="store_true",
        help="Map renamed APIs with an embedding shortlist and an LLM choice (needs the `mapping` extra).",
    )
    parser.add_argument(
        "--llm-discovery",
        action="store_true",
        help="Also run LLM web discovery (off by default; see the README for why).",
    )
    return parser.parse_args()


def _load_prior(args: argparse.Namespace) -> FusedPairIndex:
    """The prior is a candidate source and a tie-break, never a requirement.

    Its absence is a supported configuration, not an error: an empty index proposes
    nothing and gives every pair zero support, which is the cold-start case.
    """
    path = Path(args.data_dir) / PRIOR_FILENAME
    if args.no_prior or not path.exists():
        logger.info("Running without a co-migration prior (%s)", path)
        return FusedPairIndex()

    prior = FusedPairIndex.load(path)
    logger.info("Loaded co-migration prior: %s", prior.stats())
    return prior


def load_import_map(data_dir: Path) -> dict[str, str]:
    path = Path(data_dir) / "salmc" / SALM_IMPORT_MAP
    return load_package_to_import(path) if path.exists() else {}


def _clean_head(repo: Path | str) -> str | None:
    """The commit `repo` is checked out at, or None when its tree differs from that commit."""

    def git(*args: str) -> str:
        # The repo is often mounted into a container whose user does not own it.
        return subprocess.run(
            ["git", "-c", f"safe.directory={Path(repo).resolve()}", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    try:
        head, changes = git("rev-parse", "HEAD"), git("status", "--porcelain")
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        logger.warning("No git commit for %s (%s)", repo, exc)
        return None
    return None if changes else head


def recorded_codeql_rows(
    analyzer: CodeQLAnalyzer,
    ecosystem: Ecosystem,
    ref: PackageRef,
    repo: Path | str,
    store: SnapshotStore,
) -> list[dict[str, str]]:
    """CodeQL usage rows, kept in the snapshot store per commit and query.

    Java extraction downloads dependency jars from Maven Central, so the rows depend on
    the network like any registry lookup. A repo with uncommitted changes is analysed
    fresh and not recorded, because no commit names what was analysed.
    """
    prefixes = ecosystem.code_prefixes(ref)
    logger.info("CodeQL analysis repo=%s prefixes=%s", repo, prefixes)

    def analyse() -> list[dict[str, str]]:
        return analyzer.analyse(repo, prefixes, label=ref.name)

    commit = _clean_head(repo)
    if commit is None:
        logger.info("CodeQL rows for %s are not recorded: no clean commit", repo)
        return analyse()
    query = hashlib.sha256(ecosystem.codeql_query(prefixes).encode("utf-8")).hexdigest()[:16]
    return store.fetch("codeql", f"{ecosystem.name}/{commit}/{query}", analyse)


def _codeql_rows(
    args: argparse.Namespace, ecosystem: Ecosystem, ref: PackageRef, store: SnapshotStore
) -> list[dict[str, str]]:
    if args.skip_codeql:
        logger.info("Skipping CodeQL analysis")
        return []
    return recorded_codeql_rows(CodeQLAnalyzer(ecosystem), ecosystem, ref, args.target_repo, store)


def _corpus_dir(args: argparse.Namespace) -> Path:
    return Path(args.snapshot_dir) / "corpus" / args.snapshot_id / args.ecosystem


def _install_search_backend(args: argparse.Namespace) -> tuple[str | None, set[str] | None]:
    """Point `web_search` at the frozen corpus when replaying.

    Returns the corpus id for the manifest and the citable doc ids, or `(None, None)`
    in live mode, where results carry no ids and citations cannot be verified.
    """
    if args.mode != SnapshotMode.REPLAY.value:
        return None, None

    from candidate_retrieval.snapshot.corpus import CorpusSearchBackend, FrozenCorpus
    from tools.search_backend import set_search_backend

    corpus = FrozenCorpus.open(_corpus_dir(args))
    set_search_backend(CorpusSearchBackend(corpus))
    logger.info("Replaying against corpus %s (%d documents)", corpus.corpus_id, corpus.size)
    return corpus.corpus_id, corpus.doc_ids


def _api_surface(ecosystem: Ecosystem, store: SnapshotStore):
    if ecosystem.name == "maven":
        return MavenApiSurface(ecosystem, store)
    return PyPIApiSurface(ecosystem, store)


def _mapper(ecosystem: Ecosystem, store: SnapshotStore, api_surface, chooser):
    if chooser is None:
        return None
    from candidate_retrieval.ranking.api_mapping import SentenceTransformerEmbedder, ShortlistApiMapper

    return ShortlistApiMapper(
        ecosystem,
        api_surface=api_surface,
        store=store,
        embedder=SentenceTransformerEmbedder(),
        chooser=chooser,
    )


def build_pipeline(
    ecosystem: Ecosystem,
    store: SnapshotStore,
    *,
    prior: FusedPairIndex,
    source_members: list[str],
    config: RankingConfig,
    extra_providers: list[CandidateProvider] | None = None,
    mapping_chooser: MappingChooser | None = None,
) -> CandidateRetrievalPipeline:
    """The deterministic pipeline; `extra_providers` is where the LLM provider plugs in.

    With a `mapping_chooser`, the gate also maps renamed APIs (`--llm-mapping`).
    """
    osv = OSVService(ecosystem, store)
    api_surface = _api_surface(ecosystem, store)
    deps_dev = DepsDevService(ecosystem, store)
    registry = RegistryService(ecosystem, store, deps_dev=deps_dev)
    advisories = AdvisoryScreen(osv=osv, exploitability=ExploitabilityService(store))
    return CandidateRetrievalPipeline(
        providers=[
            OsvVersionProvider(ecosystem, osv, registry),
            PriorProvider(ecosystem, prior),
            LibrariesIoProvider(ecosystem, LibrariesIoService(ecosystem, store)),
            *(extra_providers or []),
        ],
        releases=registry,
        gate=AnalogicalGate(
            ecosystem,
            api_surface=api_surface,
            source_members=source_members,
            prior=prior,
            health=registry,
            advisories=advisories,
            dependencies=deps_dev,
            config=config,
            mapper=_mapper(ecosystem, store, api_surface, mapping_chooser),
        ),
        features=FeatureCollector(
            ecosystem,
            deps_dev=deps_dev,
            scorecard=ScorecardService(store, deps_dev=deps_dev, registry=registry),
        ),
        ranker=SecurityScorer(config),
        advisories=advisories,
    )


def main() -> int:
    args = _parse_args()
    store = SnapshotStore(
        root=Path(args.snapshot_dir) / "store",
        snapshot_id=args.snapshot_id,
        mode=SnapshotMode(args.mode),
    )
    ecosystem = for_name(
        args.ecosystem,
        import_map=load_import_map(args.data_dir),
        class_lister=MavenJarClassLister(store),
    )
    ref = ecosystem.ref(args.library_name, args.library_version)

    corpus_id, known_evidence_ids = (
        _install_search_backend(args) if args.llm_discovery else (None, None)
    )
    ranking_config = load_ranking_config()
    recorder = ManifestRecorder(
        snapshot_id=args.snapshot_id,
        mode=SnapshotMode(args.mode),
        model=os.getenv("MODEL", "unknown") if args.llm_discovery or args.llm_mapping else None,
        corpus_id=corpus_id,
        ranking_weights=ranking_config.weight_values(),
    )

    codeql_rows = _codeql_rows(args, ecosystem, ref, store)
    logger.info("CodeQL phase complete: %d usage rows", len(codeql_rows))

    llm = (
        LlmWebProvider(
            ecosystem,
            codeql_rows=codeql_rows,
            top_k=args.top_k,
            known_evidence_ids=known_evidence_ids,
            callbacks=[recorder.callback_handler(stage="candidate_retrieval")],
        )
        if args.llm_discovery
        else None
    )
    pipeline = build_pipeline(
        ecosystem,
        store,
        prior=_load_prior(args),
        source_members=ecosystem.used_members(codeql_rows, ref),
        config=ranking_config,
        extra_providers=[llm] if llm else None,
        mapping_chooser=_mapping_chooser() if args.llm_mapping else None,
    )

    try:
        candidates = pipeline.run(ref, top_k=args.top_k)
    except Exception as exc:
        recorder.record_error(f"{type(exc).__name__}: {exc}")
        recorder.set_store_hashes(store.content_hashes())
        recorder.write(args.manifest or _default_manifest_path(args))
        raise

    recorder.set_store_hashes(store.content_hashes())
    manifest_path = recorder.write(args.manifest or _default_manifest_path(args))

    output = {
        "ecosystem": ecosystem.name,
        "source": {"name": ref.name, "version": args.library_version},
        "snapshot_id": args.snapshot_id,
        "corpus_id": corpus_id,
        "manifest": str(manifest_path),
        "codeql_rows": len(codeql_rows),
        "candidates": candidates.model_dump(),
    }
    if llm and llm.semantic:
        output["keywords"] = llm.semantic.model_dump()
    print(json.dumps(output, indent=2, default=str))
    logger.info("Pipeline complete: %d candidates", len(candidates.candidates))
    return 0


def _mapping_chooser():
    from candidate_retrieval.ranking.api_mapping import LlmMappingChooser
    from utils.chat_models import make_chat_model

    # Built on first use: a replay serves recorded choices and needs no MODEL.
    return LlmMappingChooser(lambda: make_chat_model(temperature=0.0))


def _default_manifest_path(args: argparse.Namespace) -> Path:
    return (
        Path(args.snapshot_dir)
        / "runs"
        / args.snapshot_id
        / f"{args.ecosystem}_{args.library_name.replace(':', '_')}.json"
    )


if __name__ == "__main__":
    sys.exit(main())
