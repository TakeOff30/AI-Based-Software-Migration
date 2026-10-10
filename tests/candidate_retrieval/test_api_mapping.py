import numpy as np
import pytest

from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.ranking.api_mapping import LlmMappingChooser, MappingQuestion, ShortlistApiMapper
from candidate_retrieval.services.api_surface import ApiObject
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

SOURCE = PackageRef("pypi", "flask", "0.10.1")
CANDIDATE = PackageRef("pypi", "fastapi", "0.143.0")

SOURCE_SURFACE = {
    "flask.helpers": ApiObject("flask.helpers", "module"),
    "flask.helpers.abort": ApiObject("flask.helpers.abort", "function", ("code",), "(code)", "Raise an HTTPException."),
}
TARGET_SURFACE = {
    "fastapi.exceptions": ApiObject("fastapi.exceptions", "module"),
    "fastapi.exceptions.HTTPException": ApiObject("fastapi.exceptions.HTTPException", "class", ("status_code",), "(status_code)", "An HTTP error."),
    "fastapi.exceptions.WebSocketException": ApiObject("fastapi.exceptions.WebSocketException", "class", ("code",), "(code)", "A WebSocket error."),
    "fastapi.routing.APIRoute.status_code": ApiObject("fastapi.routing.APIRoute.status_code", "attribute"),
}

#: Direction of each object's vector; the first path token of the embedded text picks it.
VECTORS = {
    "flask.helpers.abort": [1.0, 0.0, 0.0],
    "flask.request.form": [0.0, 0.0, 1.0],
    "fastapi.exceptions.HTTPException": [0.9, 0.1, 0.0],
    "fastapi.exceptions.WebSocketException": [0.7, 0.7, 0.0],
    "fastapi.routing.APIRoute.status_code": [0.8, 0.0, 0.6],
    "fastapi.exceptions": [0.0, 1.0, 0.0],
}


class FakeEmbedder:
    def encode(self, texts):
        rows = [VECTORS[text.split("(")[0].split(" ")[0]] for text in texts]
        matrix = np.array(rows, dtype=float)
        return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


class FakeChooser:
    def __init__(self, choices, fingerprint="p1"):
        self.choices = choices
        self.fingerprint = fingerprint
        self.questions = []

    def choose(self, source, candidate, questions):
        self.questions.extend(questions)
        return {question.member: self.choices.get(question.member) for question in questions}


class Explodes:
    fingerprint = "p1"

    def encode(self, texts):
        raise AssertionError("a replay must not embed")

    def choose(self, source, candidate, questions):
        raise AssertionError("a replay must not ask the LLM")


class FixedSurface:
    def __init__(self):
        self.asked = []

    def surface(self, ref, *, include_imported=False):
        self.asked.append((ref.name, include_imported))
        return SOURCE_SURFACE if ref.name == "flask" else TARGET_SURFACE


def mapper(tmp_path, chooser, *, embedder=None, mode=SnapshotMode.RECORD, size=2, surface=None):
    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=mode)
    return ShortlistApiMapper(
        PyPIEcosystem(),
        api_surface=surface or FixedSurface(),
        store=store,
        embedder=embedder or FakeEmbedder(),
        chooser=chooser,
        shortlist_size=size,
    )


def test_the_llm_picks_from_the_closest_candidate_apis_and_its_pick_is_the_target(tmp_path):
    chooser = FakeChooser({"abort": 1})

    mapping = mapper(tmp_path, chooser).propose(SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE)

    question = chooser.questions[0]
    assert question.source_text.startswith("flask.helpers.abort(code) | function")
    assert [option.split(" | ")[0].split("(")[0] for option in question.options] == [
        "fastapi.exceptions.HTTPException",
        "fastapi.routing.APIRoute.status_code",
    ]
    assert mapping == {"abort": "fastapi.exceptions.HTTPException"}


@pytest.mark.parametrize("choice", [None, 3, 0])
def test_no_equivalent_or_an_option_that_was_not_offered_maps_nothing(tmp_path, choice):
    mapping = mapper(tmp_path, FakeChooser({"abort": choice})).propose(
        SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE
    )

    assert mapping == {}


def test_a_callable_member_cannot_map_to_an_attribute(tmp_path):
    mapping = mapper(tmp_path, FakeChooser({"abort": 2})).propose(
        SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE
    )

    assert mapping == {}


def test_a_member_missing_from_the_source_surface_is_described_by_its_path(tmp_path):
    """`flask.request` is a proxy object, so `request.form` has no entry griffe can read."""
    chooser = FakeChooser({})

    mapper(tmp_path, chooser).propose(SOURCE, CANDIDATE, ["request.form"], TARGET_SURFACE)

    assert chooser.questions[0].source_text == "flask.request.form | unknown | "


def test_a_replay_serves_the_recorded_mapping_without_the_model_or_the_llm(tmp_path):
    mapper(tmp_path, FakeChooser({"abort": 1})).propose(SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE)

    replayed = mapper(
        tmp_path, Explodes(), embedder=Explodes(), mode=SnapshotMode.REPLAY
    ).propose(SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE)

    assert replayed == {"abort": "fastapi.exceptions.HTTPException"}


def test_a_changed_prompt_asks_again_instead_of_replaying_the_old_answers(tmp_path):
    mapper(tmp_path, FakeChooser({"abort": 1}, fingerprint="p1")).propose(
        SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE
    )

    again = mapper(tmp_path, FakeChooser({}, fingerprint="p2")).propose(
        SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE
    )

    assert again == {}


def test_source_members_are_described_from_the_surface_with_imported_names(tmp_path):
    surface = FixedSurface()

    mapper(tmp_path, FakeChooser({}), surface=surface).propose(SOURCE, CANDIDATE, ["abort"], TARGET_SURFACE)

    assert surface.asked == [("flask", True)]


class FakeChatModel:
    """Answers each prompt with the next of `answers`, as `with_structured_output` would."""

    def __init__(self, answers):
        self.answers = list(answers)

    def with_structured_output(self, schema):
        model = self

        class Structured:
            def invoke(self, prompt):
                return schema.model_validate(model.answers.pop(0))

        return Structured()


def question(member):
    return MappingQuestion(member, f"flask.{member} | function | ", ("click.echo(message) | function | ",))


def chooser(*answers):
    return LlmMappingChooser(lambda: FakeChatModel(answers), members_per_call=1)


def test_the_llm_choices_are_kept_when_the_candidate_serves_the_same_purpose():
    chosen = chooser(
        {"same_purpose": True, "choices": {"flash": 1}},
        {"same_purpose": True, "choices": {"redirect": None}},
    ).choose(SOURCE, CANDIDATE, [question("flash"), question("redirect")])

    assert chosen == {"flash": 1, "redirect": None}


def test_a_candidate_with_a_different_purpose_gets_no_mapping_at_all():
    """gemma4 mapped Flask's `flash` to click's `echo`; click is a command-line toolkit."""
    chosen = chooser(
        {"same_purpose": True, "choices": {"flash": 1}},
        {"same_purpose": False, "choices": {"redirect": 1}},
    ).choose(SOURCE, PackageRef("pypi", "click", "8.5.0"), [question("flash"), question("redirect")])

    assert chosen == {}
