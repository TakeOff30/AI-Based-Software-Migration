from unittest.mock import patch

from candidate_retrieval.main import _parse_args
from candidate_retrieval.models import LibrariesIoHit
from candidate_retrieval.run import libraries_io_to_candidates


def test_libraries_io_fallback_integration_pattern():
    """Documents main.py fallback: None orchestrator → libraries_io_to_candidates."""
    hits = [LibrariesIoHit(name="polars", platform="pypi", rank=1)]
    orchestrator_result = None

    if orchestrator_result is None:
        candidates = libraries_io_to_candidates(hits, top_k=5)
    else:
        candidates = orchestrator_result

    assert candidates.candidates[0].name == "polars"


def test_parse_args_top_k_default():
    with patch("sys.argv", ["main", "/repo", "pandas", "1.5.3"]):
        args = _parse_args()
    assert args.top_k == 10
    assert args.library_name == "pandas"
    assert args.library_version == "1.5.3"
