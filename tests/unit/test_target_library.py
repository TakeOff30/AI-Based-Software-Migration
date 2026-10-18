"""The target library's surface: a compact listing for prompts, and a check of the patched tree against it."""

from pathlib import Path

from graph.target_member_check import nonexistent_target_members
from models.research import TargetLibrarySurface

SURFACE = TargetLibrarySurface(
    distribution="any-llm-sdk",
    installed_version="1.12.1",
    import_roots=["any_llm"],
    kinds={
        "any_llm": "module",
        "any_llm.completion": "function",
        "any_llm.acompletion": "function",
        "any_llm.AnyLLM": "class",
        "any_llm.AnyLLM.create": "function",
        "any_llm.AnyLLM.model_dump": "function",
        "any_llm.ProviderError": "exception",
        "any_llm.Callable": "function",
        "any_llm.api": "module",
        "any_llm.api.completion": "function",
        "any_llm.types": "module",
        "any_llm.types.completion": "module",
        "any_llm.types.completion.ChatCompletion": "class",
        "any_llm._internal": "module",
        "any_llm._internal.helper": "function",
    },
    signatures={
        "any_llm.completion": "(model: str, messages: list, *, provider: str | None = None, **kwargs)",
        "any_llm.api.completion": "(model: str, messages: list, *, provider: str | None = None, **kwargs)",
        "any_llm.AnyLLM.create": "(provider: str, api_key: str | None = None)",
    },
    origins={
        "any_llm.completion": "any_llm.api.completion",
        "any_llm.api.completion": "any_llm.api.completion",
        "any_llm.AnyLLM": "any_llm.any_llm.AnyLLM",
        "any_llm.AnyLLM.model_dump": "pydantic.main.BaseModel.model_dump",
        "any_llm.Callable": "typing.Callable",
        "any_llm.ProviderError": "any_llm.exceptions.ProviderError",
    },
)


def test_the_listing_names_the_import_root_and_lists_a_reexport_once():
    listing = SURFACE.prompt_listing(4000)

    assert listing.splitlines()[0] == "any-llm-sdk 1.12.1: import any_llm"
    assert "exceptions: any_llm.ProviderError" in listing
    assert listing.count("def completion(") == 1
    assert "    .create(provider: str, api_key: str | None = None)" in listing


def test_the_listing_leaves_out_imported_names_inherited_methods_and_private_modules():
    listing = SURFACE.prompt_listing(4000)

    assert "Callable" not in listing
    assert "model_dump" not in listing
    assert "_internal" not in listing


def test_the_listing_is_cut_at_its_budget_with_a_note():
    listing = SURFACE.prompt_listing(150)

    assert len(listing) <= 150 + 120
    assert "not (fully) listed" in listing


def _tree(tmp_path: Path, source: str) -> Path:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "lm.py").write_text(source, encoding="utf-8")
    return tmp_path


def test_members_that_exist_are_not_reported(tmp_path):
    root = _tree(
        tmp_path,
        "import any_llm\n"
        "from any_llm import completion, AnyLLM\n"
        "from any_llm.types.completion import ChatCompletion\n"
        "import any_llm.types as types\n"
        "any_llm.acompletion(model='m', messages=[])\n"
        "AnyLLM.create('openai').whatever.deeper\n"
        "types.completion.ChatCompletion\n",
    )

    assert nonexistent_target_members(root, [SURFACE]) == []


def test_a_member_the_library_does_not_have_is_reported_with_its_location(tmp_path):
    root = _tree(
        tmp_path,
        "import any_llm\n"
        "from any_llm import completion, Router\n"
        "from any_llm.types.chat import Message\n"
        "any_llm.text_completion(model='m')\n",
    )

    assert nonexistent_target_members(root, [SURFACE]) == [
        "any_llm.Router does not exist in any-llm-sdk 1.12.1 (pkg/lm.py:2)",
        "any_llm.types.chat does not exist in any-llm-sdk 1.12.1 (pkg/lm.py:3)",
        "any_llm.text_completion does not exist in any-llm-sdk 1.12.1 (pkg/lm.py:4)",
    ]


def test_a_member_used_in_many_places_is_one_finding(tmp_path):
    root = _tree(tmp_path, "import any_llm\n" + "any_llm.Choices\n" * 6)

    assert nonexistent_target_members(root, [SURFACE]) == [
        "any_llm.Choices does not exist in any-llm-sdk 1.12.1 (pkg/lm.py:2, pkg/lm.py:3, pkg/lm.py:4, pkg/lm.py:5, +2 more)"
    ]


def test_an_import_by_the_distribution_name_is_reported_with_the_real_root(tmp_path):
    """The dspy run imported `any_llm_sdk`, the name the old heuristic derived from the distribution."""
    root = _tree(tmp_path, "import any_llm_sdk\nfrom any_llm_sdk import completion\n")

    assert nonexistent_target_members(root, [SURFACE]) == [
        "any_llm_sdk is not a module of any-llm-sdk 1.12.1; import any_llm (pkg/lm.py:1, pkg/lm.py:2)"
    ]


def test_class_attributes_and_files_that_do_not_parse_are_not_judged(tmp_path):
    root = _tree(tmp_path, "from any_llm import AnyLLM\nAnyLLM.provider_name\n")
    (root / "pkg" / "broken.py").write_text("import any_llm\nany_llm.nope(\n", encoding="utf-8")

    assert nonexistent_target_members(root, [SURFACE]) == []


def test_the_rescan_after_an_apply_reports_members_that_do_not_exist(tmp_path):
    from graph.target_member_check import with_target_member_check
    from models import Blackboard
    from models.research import TargetLibrary
    from tests.conftest import minimal_migration_spec

    surface_file = tmp_path / "surface.json"
    SURFACE.save(surface_file)
    (tmp_path / "repo").mkdir()
    repo = _tree(tmp_path / "repo", "import any_llm\nany_llm.text_completion()\n")
    board = Blackboard(
        spec=minimal_migration_spec(target_repo_path=repo),
        target_libraries=[TargetLibrary(distribution="any-llm-sdk", import_roots=["any_llm"], surface_file=str(surface_file))],
    )

    payload = with_target_member_check(lambda board: {"status": "ok", "remaining_removed": 0})(board)

    assert payload["remaining_removed"] == 0
    assert payload["nonexistent_target_members"] == ["any_llm.text_completion does not exist in any-llm-sdk 1.12.1 (pkg/lm.py:2)"]
    assert board.nonexistent_target_members == payload["nonexistent_target_members"]


def test_without_a_surface_the_rescan_is_unchanged(tmp_path):
    from graph.target_member_check import with_target_member_check
    from models import Blackboard
    from tests.conftest import minimal_migration_spec

    payload = with_target_member_check(lambda board: {"status": "ok"})(Blackboard(spec=minimal_migration_spec()))

    assert payload == {"status": "ok"}
