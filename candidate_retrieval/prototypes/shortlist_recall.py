"""Shortlist recall@k on PyMigBench's mined API pairs.

For every (source API -> target APIs) pair, rank the target library's whole API surface
against the source API and count a hit when a true target is in the top k.
Prototype only: not used by the gate.

    uv run --extra mapping --with scipy --with einops \
        python -m candidate_retrieval.prototypes.shortlist_recall \
        --pymigbench <main checkout>/data/priors/pymigbench \
        --data-dir <main checkout>/data/priors --out <scratch dir>
"""

from __future__ import annotations

import argparse
import difflib
import glob
import json
import math
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import yaml
from scipy.optimize import linear_sum_assignment

from candidate_retrieval.ecosystems import PyPIEcosystem
from candidate_retrieval.main import load_import_map
from candidate_retrieval.ranking.api_mapping import distinct, embedding_text
from candidate_retrieval.services.api_surface import ApiObject, PyPIApiSurface, _own_paths, matches
from candidate_retrieval.services.registry import RegistryService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

EMBEDDING_MODELS = {
    "general": "BAAI/bge-base-en-v1.5",
    "coderank": "nomic-ai/CodeRankEmbed",
    "jina_code": "jinaai/jina-embeddings-v2-base-code",
}
RRF_K = 60
#: Each ranker's list is cut here; a true target ranked lower counts as not found.
DEPTH = 100


@dataclass(frozen=True)
class Pair:
    source_library: str
    target_library: str
    source_api: str
    target_apis: tuple[str, ...]

    @property
    def same_name(self) -> bool:
        return self.source_api.split(".")[-1] in {api.split(".")[-1] for api in self.target_apis}


def load_pairs(pymigbench: Path) -> list[Pair]:
    pairs = set()
    for path in glob.glob(str(pymigbench / "data" / "migration" / "*.yaml")):
        migration = yaml.safe_load(Path(path).read_text())
        for file in migration.get("files") or []:
            for change in file.get("code_changes") or []:
                if "import" in (change.get("source_program_elements") or []):
                    continue
                sources, targets = change.get("source_apis") or [], change.get("target_apis") or []
                for source_api in sources if targets else []:
                    pairs.add(
                        Pair(migration["source"], migration["target"], source_api, tuple(sorted(targets)))
                    )
    return sorted(pairs, key=lambda pair: (pair.source_library, pair.target_library, pair.source_api))


def str_sim(left: str, right: str) -> float:
    return difflib.SequenceMatcher(None, left, right).ratio()


def param_sim(old: tuple[str, ...], new: tuple[str, ...]) -> float:
    """Pig's ParamSim: best one-to-one pairing of parameter names, penalised by length difference."""
    if not old or not new:
        total = 0.0
    else:
        scores = np.array([[str_sim(a, b) for b in new] for a in old])
        rows, cols = linear_sum_assignment(scores, maximize=True)
        total = float(scores[rows, cols].sum())
    return total / math.sqrt(abs(len(old) - len(new)) + 1)


def _parameters(obj: ApiObject) -> tuple[str, ...]:
    return tuple(name for name in obj.parameters if name not in {"self", "cls"})


def pig_order(source: ApiObject, targets: list[ApiObject], depth: int) -> list[int]:
    """Indices of the `depth` best targets by Pig's lexicographic (name, parameter) score.

    Parameters only break name ties, so ParamSim is computed for the ties at the top only.
    """
    name = source.path.rsplit(".", 1)[-1]
    names = [str_sim(name, t.path.rsplit(".", 1)[-1]) for t in targets]
    by_name = sorted(range(len(targets)), key=lambda i: -names[i])
    if not by_name:
        return []
    floor = names[by_name[min(depth, len(by_name)) - 1]]
    params = _parameters(source)
    head = [i for i in by_name if names[i] >= floor]
    scores = {i: (names[i], param_sim(params, _parameters(targets[i]))) for i in head}
    return sorted(head, key=lambda i: (-scores[i][0], -scores[i][1]))[:depth]


class Surfaces:
    """Latest-release API surface per library; stdlib modules are read from this interpreter."""

    def __init__(self, store: SnapshotStore, data_dir: Path):
        self._ecosystem = PyPIEcosystem(import_map=load_import_map(data_dir))
        self._registry = RegistryService(self._ecosystem, store)
        self._surface = PyPIApiSurface(self._ecosystem, store)

    def get(self, library: str) -> list[ApiObject]:
        if library in sys.stdlib_module_names:
            ref = self._ecosystem.ref(library, "stdlib")
            surface = self._surface.surface_from_path(sysconfig.get_paths()["stdlib"], ref)
        else:
            version = self._registry.latest_version(library)
            surface = self._surface.surface(self._ecosystem.ref(library, version)) if version else {}
        return distinct([surface[path] for path in _own_paths(surface)])


def resolve(api: str, surface: list[ApiObject]) -> ApiObject | None:
    """The shortest surface path ending in `api`: module level before class members."""
    found = [obj for obj in surface if matches(api, obj.path)]
    return min(found, key=lambda obj: (obj.path.count("."), obj.path)) if found else None


def rank_of_first_hit(order: list[int], targets: list[ApiObject], pair: Pair) -> int | None:
    for rank, index in enumerate(order, start=1):
        if any(matches(api, targets[index].path) for api in pair.target_apis):
            return rank
    return None


def rrf(*orders: list[int]) -> list[int]:
    fused: dict[int, float] = {}
    for order in orders:
        for rank, index in enumerate(order, start=1):
            fused[index] = fused.get(index, 0.0) + 1 / (RRF_K + rank)
    return sorted(fused, key=lambda index: -fused[index])


class Embedder:
    def __init__(self, model_id: str, cache: Path):
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(model_id, trust_remote_code=True)
        # CodeRankEmbed accepts 8192 tokens; a long docstring then needs 25 GiB of attention.
        self._model.max_seq_length = 512
        self._cache = cache
        cache.mkdir(parents=True, exist_ok=True)

    def encode(self, key: str, texts: list[str]) -> np.ndarray:
        path = self._cache / f"{key}.npy"
        if path.exists():
            return np.load(path)
        vectors = self._model.encode(texts, batch_size=64, normalize_embeddings=True, show_progress_bar=False)
        np.save(path, vectors)
        return vectors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pymigbench", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--models", nargs="*", default=list(EMBEDDING_MODELS))
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    store = SnapshotStore(root=args.out / "store", snapshot_id="shortlist-recall", mode=SnapshotMode.RECORD)
    surfaces = Surfaces(store, args.data_dir)
    pairs = load_pairs(args.pymigbench)

    cache: dict[str, list[ApiObject]] = {}
    resolved = []
    for pair in pairs:
        for library in (pair.source_library, pair.target_library):
            if library not in cache:
                cache[library] = surfaces.get(library)
                print(f"surface {library}: {len(cache[library])} objects", file=sys.stderr, flush=True)
        source = resolve(pair.source_api, cache[pair.source_library])
        targets = cache[pair.target_library]
        reachable = any(resolve(api, targets) for api in pair.target_apis)
        resolved.append((pair, source, reachable))

    usable = [(pair, source) for pair, source, reachable in resolved if source and reachable]
    print(f"{len(pairs)} pairs, {len(usable)} with source and target in the surfaces", file=sys.stderr)

    orders: dict[str, list[list[int]]] = {
        "pig": [pig_order(source, cache[pair.target_library], DEPTH) for pair, source in usable]
    }

    for model in args.models:
        embedder = Embedder(EMBEDDING_MODELS[model], args.out / "embeddings" / model)
        orders[model] = []
        for pair, source in usable:
            targets = cache[pair.target_library]
            matrix = embedder.encode(pair.target_library, [embedding_text(t) for t in targets])
            query = embedder.encode(
                f"{pair.source_library}__{source.path}", [embedding_text(source)]
            )[0]
            orders[model].append(list(np.argsort(-(matrix @ query))[:DEPTH]))
        orders[f"pig+{model}"] = [rrf(a, b) for a, b in zip(orders["pig"], orders[model])]

    rows = []
    for position, (pair, source) in enumerate(usable):
        targets = cache[pair.target_library]
        row = {**pair.__dict__, "same_name": pair.same_name, "source_path": source.path}
        for name, per_pair in orders.items():
            row[name] = rank_of_first_hit(per_pair[position], targets, pair)
            row[f"{name}_top"] = [targets[i].path for i in per_pair[position][:3]]
        rows.append(row)
    (args.out / "pairs.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    for subset, selected in (
        ("all", rows),
        ("same name", [r for r in rows if r["same_name"]]),
        ("different name", [r for r in rows if not r["same_name"]]),
    ):
        cells = [
            f"{name} {sum(1 for r in selected if r[name] and r[name] <= args.k) / max(len(selected), 1):.2f}"
            for name in orders
        ]
        print(f"recall@{args.k} {subset} (n={len(selected)}): " + ", ".join(cells))
    return 0


if __name__ == "__main__":
    assert round(param_sim(("u_name", "u_age"), ("name", "age", "phone")) * math.sqrt(2), 2) == 1.55
    raise SystemExit(main())
