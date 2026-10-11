"""API mapping for substitutes that rename their API: shortlist by embedding, an LLM chooses.

For each source member the candidate does not expose by name, the candidate's own API
objects are ranked by cosine similarity to the member, and an LLM picks the one that
does the same job from the top entries, or none. Answers are option numbers, so a
target is always a real object of the candidate. Each candidate's result goes through
the snapshot store, so a replay needs neither the embedding model nor the LLM.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Callable, Protocol

import numpy as np
from pydantic import BaseModel

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.ranking.gate import ApiSurfaceProvider
from candidate_retrieval.services.api_surface import (
    ApiObject,
    _matches_at_module_level,
    _own_paths,
    matches,
)
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

SOURCE = "api_mapping"
SHORTLIST_SIZE = 10

#: Chosen in the shortlist benchmark: recall@10 0.70, 0.58 on pairs with different names.
EMBEDDING_MODEL = "jinaai/jina-embeddings-v2-base-code"
EMBEDDING_REVISION = "516f4baf13dec4ddddda8631e019b5737c8bc250"
#: The model's code lives in a second repository, executed on load.
EMBEDDING_CODE_REVISION = "3baf9e3ac750e76e8edd3019170176884695fb94"

_CALLABLE_KINDS = frozenset({"function", "class", "method"})


def embedding_text(obj: ApiObject) -> str:
    """The same shape on both sides: `flask.helpers.abort(code) | function | Raise ...`."""
    return f"{obj.path}{obj.signature} | {obj.kind} | {obj.docstring}"


def distinct(objects: list[ApiObject]) -> list[ApiObject]:
    """One entry per object re-exported under several paths, under its shortest path."""
    kept: dict[tuple, ApiObject] = {}
    for obj in sorted(objects, key=lambda o: (o.path.count("."), o.path)):
        kept.setdefault((obj.path.rsplit(".", 1)[-1], obj.kind, obj.signature, obj.docstring), obj)
    return list(kept.values())


@dataclass(frozen=True)
class MappingQuestion:
    member: str
    source_text: str
    #: Embedding texts of the shortlisted candidate objects, best first; answers are 1-based.
    options: tuple[str, ...]


class Embedder(Protocol):
    def encode(self, texts: list[str]) -> np.ndarray:
        """One L2-normalised row per text."""


class MappingChooser(Protocol):
    #: Identifies the question asked (the prompt), so a changed prompt is asked again.
    fingerprint: str

    def choose(
        self, source: PackageRef, candidate: PackageRef, questions: list[MappingQuestion]
    ) -> dict[str, int | None]:
        """Member -> chosen option number, or None for no equivalent."""


class ShortlistApiMapper:
    def __init__(
        self,
        ecosystem: Ecosystem,
        *,
        api_surface: ApiSurfaceProvider,
        store: SnapshotStore,
        embedder: Embedder,
        chooser: MappingChooser,
        shortlist_size: int = SHORTLIST_SIZE,
    ):
        self._ecosystem = ecosystem
        self._api_surface = api_surface
        self._store = store
        self._embedder = embedder
        self._chooser = chooser
        self._shortlist_size = shortlist_size

    def propose(
        self,
        source: PackageRef,
        candidate: PackageRef,
        members: list[str],
        surface: dict[str, ApiObject],
    ) -> dict[str, str]:
        digest = hashlib.sha256(json.dumps(sorted(members)).encode()).hexdigest()[:16]
        key = f"{self._ecosystem.name}/{source}->{candidate}/{digest}/{self._chooser.fingerprint}"
        record = self._store.fetch(SOURCE, key, lambda: self._map(source, candidate, members, surface))
        return {member: entry["target"] for member, entry in record.items() if entry["target"]}

    def _map(
        self,
        source: PackageRef,
        candidate: PackageRef,
        members: list[str],
        surface: dict[str, ApiObject],
    ) -> dict[str, dict]:
        """Member -> {shortlist, choice, target}; the shortlist is kept for review."""
        targets = distinct([surface[path] for path in _own_paths(surface)])
        if not targets:
            return {}
        source_surface = self._api_surface.surface(source, include_imported=True)
        source_objects = [self._source_object(source, member, source_surface) for member in members]
        target_vectors = self._embedder.encode([embedding_text(t) for t in targets])
        query_vectors = self._embedder.encode([embedding_text(o) for o in source_objects])

        shortlists = [
            [targets[i] for i in np.argsort(-(target_vectors @ query))[: self._shortlist_size]]
            for query in query_vectors
        ]
        questions = [
            MappingQuestion(member, embedding_text(obj), tuple(embedding_text(t) for t in shortlist))
            for member, obj, shortlist in zip(members, source_objects, shortlists)
        ]
        choices = self._chooser.choose(source, candidate, questions)

        record = {}
        for member, obj, shortlist in zip(members, source_objects, shortlists):
            choice = choices.get(member)
            target = shortlist[choice - 1] if choice and 1 <= choice <= len(shortlist) else None
            if target is not None and not _compatible(obj, target):
                logger.info("%s: %s -> %s rejected, kinds differ", candidate, member, target.path)
                target = None
            record[member] = {
                "shortlist": [t.path for t in shortlist],
                "choice": choice,
                "target": target.path if target else None,
            }
        return record

    def _source_object(self, source: PackageRef, member: str, surface: dict[str, ApiObject]) -> ApiObject:
        """The member's entry in the source's own surface, else just its dotted path."""
        found = [path for path in surface if _matches_at_module_level(member, path, surface)]
        found = found or [path for path in surface if matches(member, path)]
        if found:
            return surface[min(found, key=lambda path: (path.count("."), path))]
        root = self._ecosystem.code_prefixes(source)[0]
        return ApiObject(f"{root}.{member}", "unknown")


def _compatible(source: ApiObject, target: ApiObject) -> bool:
    """A callable maps to a callable; a class counts as one (`abort` -> `HTTPException`)."""
    return source.kind not in _CALLABLE_KINDS or target.kind in _CALLABLE_KINDS


class SentenceTransformerEmbedder:
    """jina-embeddings-v2-base-code, loaded on first use from pinned revisions."""

    def __init__(self, *, max_seq_length: int = 512, batch_size: int = 64):
        self._max_seq_length = max_seq_length
        self._batch_size = batch_size
        self._model = None

    def encode(self, texts: list[str]) -> np.ndarray:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            revisions = {"code_revision": EMBEDDING_CODE_REVISION}
            self._model = SentenceTransformer(
                EMBEDDING_MODEL,
                revision=EMBEDDING_REVISION,
                trust_remote_code=True,
                model_kwargs=revisions,
                config_kwargs=revisions,
            )
            # The model accepts 8192 tokens; one long docstring then needs gigabytes of attention.
            self._model.max_seq_length = self._max_seq_length
        return self._model.encode(
            texts, batch_size=self._batch_size, normalize_embeddings=True, show_progress_bar=False
        )


class MappingChoices(BaseModel):
    # Flat on purpose: asked for a list of {member, choice} entries, gemma4 answered
    # `{"abort": 1, "flash": null}` three times out of three.
    same_purpose: bool
    #: Source API name -> number of the option that does the same job, or null.
    choices: dict[str, int | None]


_PROMPT = """You map the API of one Python library to another for a code migration.
The project uses APIs of {source}. It may migrate to {candidate}.
First decide whether {candidate} serves the same purpose as {source}, so that it could
replace it in this project (same_purpose). A library for another job, such as a
command-line toolkit offered for a web framework, does not.
Then, for each source API below, pick the numbered {candidate} API that does the same job,
so that code calling the source API could call it instead. The replacement may have a
different name or design, for example a class you raise instead of a function you call.
Answer null when none of the options does the same job. Do not pick an option only
because its name looks similar. Answer with one JSON object:
{{"same_purpose": true or false, "choices": {{source API name exactly as written between
backticks: option number or null}}}}"""


class LlmMappingChooser:
    """Asks a chat model, a few members per call so the prompt fits a small context.

    Each call also asks whether the candidate serves the source's purpose at all; one
    "no" maps nothing, because a command-line toolkit still has an `echo` to offer for
    Flask's `flash`, and an existence check cannot tell it is wrong.
    """

    def __init__(self, make_model: Callable, *, members_per_call: int = 5, option_chars: int = 200):
        self._make_model = make_model
        self._model = None
        self.fingerprint = hashlib.sha256(_PROMPT.encode()).hexdigest()[:12]
        self._members_per_call = members_per_call
        self._option_chars = option_chars

    def choose(
        self, source: PackageRef, candidate: PackageRef, questions: list[MappingQuestion]
    ) -> dict[str, int | None]:
        from graph.structured_output import coerce_structured_output

        if self._model is None:
            self._model = self._make_model()
        prompt = _PROMPT.format(source=source, candidate=candidate)
        chosen: dict[str, int | None] = {}
        for start in range(0, len(questions), self._members_per_call):
            batch = questions[start : start + self._members_per_call]
            try:
                answer = coerce_structured_output(
                    self._model, MappingChoices, prompt, self._render(batch), formatter_name="api_mapping"
                )
            except ValueError as exc:
                logger.warning("%s: no mapping answer for %d members: %s", candidate, len(batch), exc)
                continue
            if not answer.same_purpose:
                logger.info("%s: does not serve the purpose of %s, nothing mapped", candidate, source)
                return {}
            asked = {question.member for question in batch}
            chosen.update({member: choice for member, choice in answer.choices.items() if member in asked})
        return chosen

    def _render(self, questions: list[MappingQuestion]) -> str:
        blocks = []
        for question in questions:
            options = "\n".join(
                f"  {number}. {option[: self._option_chars]}"
                for number, option in enumerate(question.options, start=1)
            )
            blocks.append(f"Source API `{question.member}`: {question.source_text[: self._option_chars]}\n{options}")
        return "\n\n".join(blocks)
