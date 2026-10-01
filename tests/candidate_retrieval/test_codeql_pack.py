from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer, _artifact_slug
from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem


@pytest.fixture
def no_pack_install():
    """`codeql pack install` needs the CLI; the pack layout is what we assert on."""
    with patch("candidate_retrieval.codeql_analysis.subprocess.run") as run:
        yield run


def _commands(run) -> list[list[str]]:
    return [call.args[0][:3] for call in run.call_args_list]


class TestPackInstall:
    """`codeql pack install` contacts the registry even when every pack is cached."""

    def test_installed_dependencies_are_not_installed_again(self, tmp_path: Path):
        with patch("candidate_retrieval.codeql_analysis.subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path).prepare_query_pack(["yaml"], label="pyyaml")

        assert _commands(run) == [["codeql", "resolve", "library-path"]]

    def test_missing_dependencies_are_installed(self, tmp_path: Path):
        with patch("candidate_retrieval.codeql_analysis.subprocess.run") as run:
            run.return_value = MagicMock(returncode=1)
            CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path).prepare_query_pack(["yaml"], label="pyyaml")

        assert _commands(run) == [
            ["codeql", "resolve", "library-path"],
            ["codeql", "pack", "install"],
        ]


class TestPrepareQueryPack:
    def test_python_pack_carries_its_dependency_and_rendered_query(
        self, tmp_path: Path, no_pack_install
    ):
        analyzer = CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path)

        pack_dir, query_path = analyzer.prepare_query_pack(["sphinx"], label="sphinx")

        assert pack_dir == tmp_path / "query_pack"
        assert query_path.name == "find_sphinx_query.ql"
        assert '"sphinx"' in query_path.read_text(encoding="utf-8")
        assert "codeql/python-all" in (pack_dir / "qlpack.yml").read_text(encoding="utf-8")

    def test_java_pack_carries_the_java_dependency(self, tmp_path: Path, no_pack_install):
        analyzer = CodeQLAnalyzer(MavenEcosystem(), output_dir=tmp_path)

        pack_dir, query_path = analyzer.prepare_query_pack(
            ["org.apache.http"], label="org.apache.httpcomponents:httpclient"
        )

        assert query_path.name == "find_org.apache.httpcomponents_httpclient_query.ql"
        assert 'pkg = "org.apache.http"' in query_path.read_text(encoding="utf-8")
        assert "codeql/java-all" in (pack_dir / "qlpack.yml").read_text(encoding="utf-8")

    def test_rebuilding_replaces_a_stale_pack(self, tmp_path: Path, no_pack_install):
        analyzer = CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path)
        analyzer.prepare_query_pack(["yaml"], label="pyyaml")

        _, query_path = analyzer.prepare_query_pack(["bs4"], label="beautifulsoup4")

        assert not (tmp_path / "query_pack" / "find_pyyaml_query.ql").exists()
        assert query_path.exists()


class TestArtifactSlug:
    @pytest.mark.parametrize(
        "label,expected",
        [
            ("requests", "requests"),
            ("org.apache.httpcomponents:httpclient", "org.apache.httpcomponents_httpclient"),
            ("../../etc/passwd", "etc_passwd"),
            (":::", "usage"),
        ],
    )
    def test_keeps_labels_filesystem_safe(self, label, expected):
        assert _artifact_slug(label) == expected


class TestDatabaseCreation:
    def test_java_databases_skip_the_project_build(self, tmp_path: Path):
        with patch("candidate_retrieval.codeql_analysis.subprocess.run") as run:
            CodeQLAnalyzer(MavenEcosystem(), output_dir=tmp_path).create_database("/repo")

        command = run.call_args.args[0]
        assert "--language=java" in command
        assert "--build-mode=none" in command

    def test_python_databases_pass_no_build_mode(self, tmp_path: Path):
        with patch("candidate_retrieval.codeql_analysis.subprocess.run") as run:
            CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path).create_database("/repo")

        command = run.call_args.args[0]
        assert "--language=python" in command
        assert not any(arg.startswith("--build-mode") for arg in command)


class TestStaleDatabase:
    def test_an_existing_database_is_rebuilt_rather_than_failing(self, tmp_path: Path):
        """`codeql database create` refuses to write into an existing directory."""
        analyzer = CodeQLAnalyzer(PyPIEcosystem(), output_dir=tmp_path)
        stale = tmp_path / "repo-db-python"
        stale.mkdir(parents=True)
        (stale / "leftover.txt").write_text("from a previous run", encoding="utf-8")

        with patch("candidate_retrieval.codeql_analysis.subprocess.run"):
            analyzer.create_database("/repo")

        assert not (stale / "leftover.txt").exists()
