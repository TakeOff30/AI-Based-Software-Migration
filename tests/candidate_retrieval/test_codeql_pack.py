from pathlib import Path

from candidate_retrieval.codeql_analysis import _prepare_query_pack


def test_prepare_query_pack_writes_qlpack_and_query(tmp_path: Path):
    pack_dir, query_path = _prepare_query_pack("Sphinx", tmp_path)

    assert pack_dir == tmp_path / "query_pack"
    assert query_path.name == "find_Sphinx_query.ql"
    assert (pack_dir / "qlpack.yml").exists()
    assert "Sphinx" in query_path.read_text(encoding="utf-8")
    assert "codeql/python-all" in (pack_dir / "qlpack.yml").read_text(encoding="utf-8")
