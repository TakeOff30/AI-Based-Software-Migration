"""Does the API mapping agree with the APIs developers chose? Measured on PyMigBench's pairs.

Like Pig's candidate evaluation, a mapping counts as correct when it is an API the
developers used in the migration. Per pair (source API -> target APIs):

    name step   the target exposes the source name at module level: agree if that name is a true target
    otherwise   jina top 10, then the LLM picks a number or none, and answers same_purpose
                split by whether a true target was in the top 10, so the LLM's errors
                are told apart from the shortlist's misses
    negatives   each library pair is asked once more against a library from another
                PyMigBench domain; same_purpose should be false

Prototype only. Needs MODEL and the provider settings `utils.llm_config` reads:

    MODEL=gemma4:31b-cloud uv run --with scipy \\
        python -m candidate_retrieval.prototypes.mapping_agreement \\
        --pymigbench <main checkout>/data/priors/pymigbench \\
        --data-dir <main checkout>/data/priors --out <scratch dir>/recall [--limit 5]

`--out` is the directory `shortlist_recall` wrote, so surfaces and embeddings are reused.
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import sys
from pathlib import Path

import numpy as np
import yaml

from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.prototypes.shortlist_recall import (
    EMBEDDING_MODELS,
    Embedder,
    Pair,
    Surfaces,
    load_pairs,
    pig_order,
    resolve,
)
from candidate_retrieval.ranking.api_mapping import _PROMPT, LlmMappingChooser, MappingChoices, MappingQuestion, embedding_text
from candidate_retrieval.services.api_surface import ApiObject, _matches_at_module_level, matches
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from graph.structured_output import coerce_structured_output
from utils.agent_utils import make_chat_model

SHORTLIST = 10


def domains(pymigbench: Path) -> dict[str, str]:
    """Target library -> PyMigBench domain, used to pick negatives from another domain."""
    found = {}
    for path in glob.glob(str(pymigbench / "data" / "migration" / "*.yaml")):
        record = yaml.safe_load(Path(path).read_text())
        found.setdefault(record["target"], (record.get("domain") or "").lower())
    return found


def ask(model, chooser: LlmMappingChooser, source: str, target: str, questions: list[MappingQuestion]):
    """(same_purpose per call, member -> choice). Same prompt and schema as the pipeline."""
    prompt = _PROMPT.format(source=source, candidate=target)
    verdicts, chosen = [], {}
    for start in range(0, len(questions), 5):
        batch = questions[start : start + 5]
        try:
            answer = coerce_structured_output(model, MappingChoices, prompt, chooser._render(batch), formatter_name="eval")
        except ValueError as exc:
            print(f"no answer {source}->{target}: {exc}", file=sys.stderr)
            continue
        verdicts.append(answer.same_purpose)
        chosen.update({m: c for m, c in answer.choices.items() if m in {q.member for q in batch}})
    return verdicts, chosen


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pymigbench", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=None, help="Library pairs to evaluate (smoke test).")
    args = parser.parse_args()

    store = SnapshotStore(root=args.out / "store", snapshot_id="shortlist-recall", mode=SnapshotMode.RECORD)
    surfaces = Surfaces(store, args.data_dir)
    embedder = Embedder(EMBEDDING_MODELS["jina_code"], args.out / "embeddings" / "jina_code")
    model = make_chat_model(temperature=0.0)
    chooser = LlmMappingChooser(lambda: model)
    domain_of = domains(args.pymigbench)

    groups: dict[tuple[str, str], list[Pair]] = collections.defaultdict(list)
    for pair in load_pairs(args.pymigbench):
        groups[(pair.source_library, pair.target_library)].append(pair)
    keys = sorted(groups)[: args.limit]

    cache: dict[str, list[ApiObject]] = {}

    def surface(library: str) -> list[ApiObject]:
        if library not in cache:
            cache[library] = surfaces.get(library)
        return cache[library]

    def shortlist(source_obj: ApiObject, source_library: str, library: str) -> list[ApiObject]:
        targets = surface(library)
        matrix = embedder.encode(library, [embedding_text(t) for t in targets])
        query = embedder.encode(f"{source_library}__{source_obj.path}", [embedding_text(source_obj)])[0]
        return [targets[i] for i in np.argsort(-(matrix @ query))[:SHORTLIST]]

    rows, negatives = [], []
    for source_library, target_library in keys:
        src, tgt = surface(source_library), surface(target_library)
        if not src or not tgt:
            continue
        by_path = {o.path: o for o in tgt}
        questions, truth = [], {}
        for pair in groups[(source_library, target_library)]:
            source_obj = resolve(pair.source_api, src)
            if source_obj is None or not any(resolve(api, tgt) for api in pair.target_apis):
                continue
            row = {"source": source_library, "target": target_library, "api": pair.source_api, "targets": list(pair.target_apis)}
            if any(_matches_at_module_level(pair.source_api, path, by_path) for path in by_path):
                row.update(step="name", correct=pair.same_name)
                rows.append(row)
                continue
            options = shortlist(source_obj, source_library, target_library)
            hit = any(matches(api, o.path) for o in options for api in pair.target_apis)
            pig_first = pig_order(source_obj, tgt, 1)
            pig_top = tgt[pig_first[0]].path if pig_first else None
            row.update(step="llm", in_shortlist=hit, options=[o.path for o in options],
                       pig_correct=bool(pig_top and any(matches(api, pig_top) for api in pair.target_apis)))
            truth[pair.source_api] = (row, options)
            questions.append(MappingQuestion(pair.source_api, embedding_text(source_obj), tuple(embedding_text(o) for o in options)))
        if questions:
            verdicts, chosen = ask(model, chooser, source_library, target_library, questions)
            same = all(verdicts) if verdicts else None
            for member, (row, options) in truth.items():
                choice = chosen.get(member)
                pick = options[choice - 1] if choice and 1 <= choice <= len(options) else None
                row.update(answered=same is not None, same_purpose=same, choice=choice, picked=pick.path if pick else None,
                           correct=bool(same and pick and any(matches(api, pick.path) for api in row["targets"])))
                rows.append(row)

            negative = next(
                (lib for lib in sorted(domain_of) if domain_of[lib] != domain_of.get(target_library)
                 and lib not in {source_library, target_library} and surface(lib)),
                None,
            )
            if negative:
                neg_questions = [
                    MappingQuestion(q.member, q.source_text, tuple(embedding_text(o) for o in shortlist(resolve(q.member, src), source_library, negative)))
                    for q in questions[:5]
                ]
                verdicts, _ = ask(model, chooser, source_library, negative, neg_questions)
                negatives.append({"source": source_library, "negative": negative, "same_purpose": all(verdicts) if verdicts else None})
        print(f"{source_library} -> {target_library}: {len(rows)} rows so far", file=sys.stderr, flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    tag = os.getenv("MODEL", "model").replace(":", "_").replace("/", "_")
    (args.out / f"agreement_{tag}.jsonl").write_text("\n".join(json.dumps(r) for r in rows + negatives) + "\n")
    report(rows, negatives)
    return 0


def report(rows: list[dict], negatives: list[dict]) -> None:
    def share(part, whole):
        return f"{len(part)}/{len(whole)} ({len(part) / len(whole):.2f})" if whole else "0/0"

    unanswered = [r for r in rows if r["step"] == "llm" and not r["answered"]]
    rows = [r for r in rows if r["step"] == "name" or r["answered"]]
    negatives_unanswered = [n for n in negatives if n["same_purpose"] is None]
    negatives = [n for n in negatives if n["same_purpose"] is not None]
    name = [r for r in rows if r["step"] == "name"]
    llm = [r for r in rows if r["step"] == "llm"]
    offered = [r for r in llm if r["in_shortlist"]]
    missing = [r for r in llm if not r["in_shortlist"]]
    print(f"pairs evaluated: {len(rows)} (left out, the LLM call failed: {len(unanswered)} pairs, {len(negatives_unanswered)} negatives)")
    print(f"name step agrees with developer: {share([r for r in name if r['correct']], name)}")
    print(f"LLM step, true target in top 10 ({len(offered)}):")
    print(f"   picks a true target      {share([r for r in offered if r['correct']], offered)}")
    print(f"   picks another object     {share([r for r in offered if r['same_purpose'] and r['picked'] and not r['correct']], offered)}")
    print(f"   answers none             {share([r for r in offered if r['same_purpose'] and not r['picked']], offered)}")
    print(f"   rejects the library      {share([r for r in offered if r['same_purpose'] is False], offered)}")
    print(f"   (Pig's top-1, no LLM     {share([r for r in offered if r['pig_correct']], offered)})")
    print(f"LLM step, true target not in top 10 ({len(missing)}):")
    print(f"   answers none (right)     {share([r for r in missing if r['same_purpose'] and not r['picked']], missing)}")
    print(f"   picks some object        {share([r for r in missing if r['same_purpose'] and r['picked']], missing)}")
    print(f"   rejects the library      {share([r for r in missing if r['same_purpose'] is False], missing)}")
    print(f"all pairs mapped as the developer did: {share([r for r in rows if r['correct']], rows)}")
    print(f"negatives judged 'different purpose': {share([n for n in negatives if n['same_purpose'] is False], negatives)}")


if __name__ == "__main__":
    raise SystemExit(main())
