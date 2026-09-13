import pytest

from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem

SELECTED_COLUMNS = ("filePath", "startLine", "endLine", "memberName")


class TestSharedContract:
    """Both queries must emit the same four named columns the row mapper reads."""

    @pytest.mark.parametrize(
        "ecosystem,prefixes",
        [
            (PyPIEcosystem(), ["bs4"]),
            (MavenEcosystem(), ["org.apache.http"]),
        ],
    )
    def test_is_a_table_selecting_the_named_columns(self, ecosystem, prefixes):
        query = ecosystem.codeql_query(prefixes)

        assert "@kind table" in query
        for column in SELECTED_COLUMNS:
            assert f"as {column}" in query

    @pytest.mark.parametrize("ecosystem", [PyPIEcosystem(), MavenEcosystem()])
    def test_rejects_empty_prefixes(self, ecosystem):
        with pytest.raises(ValueError):
            ecosystem.codeql_query([])

    @pytest.mark.parametrize("ecosystem", [PyPIEcosystem(), MavenEcosystem()])
    @pytest.mark.parametrize("hostile", ['bs4"', "bs4\\", 'a" or 1=1 or "'])
    def test_rejects_prefixes_that_would_escape_the_string_literal(self, ecosystem, hostile):
        with pytest.raises(ValueError):
            ecosystem.codeql_query([hostile])


class TestPythonQuery:
    def test_matches_every_import_root(self):
        query = PyPIEcosystem().codeql_query(["bs4", "yaml"])

        assert 'moduleImport(["bs4", "yaml"])' in query
        assert "getMember(member).getACall()" in query


class TestJavaQuery:
    def test_matches_each_package_and_its_subpackages(self):
        query = MavenEcosystem().codeql_query(["org.apache.http", "com.shaded"])

        assert 'pkg = "org.apache.http"' in query
        assert 'pkg.matches("org.apache.http.%")' in query
        assert 'pkg = "com.shaded"' in query
        assert 'pkg.matches("com.shaded.%")' in query

    def test_covers_constructors_as_well_as_methods(self):
        """`Call.getCallee()` spans method calls and class instantiations."""
        query = MavenEcosystem().codeql_query(["org.example"])

        assert "getCallee()" in query
        assert "import java" in query


class TestLanguageWiring:
    def test_database_language_and_pack_differ_per_ecosystem(self):
        pypi, maven = PyPIEcosystem(), MavenEcosystem()

        assert pypi.codeql_language == "python"
        assert maven.codeql_language == "java"
        assert pypi.codeql_pack_dir().name == "python"
        assert maven.codeql_pack_dir().name == "java"
        assert pypi.codeql_pack_dir().is_dir()
        assert maven.codeql_pack_dir().is_dir()

    def test_java_databases_are_built_without_a_project_build(self):
        assert MavenEcosystem().codeql_database_args() == ["--build-mode=none"]
        assert PyPIEcosystem().codeql_database_args() == []
