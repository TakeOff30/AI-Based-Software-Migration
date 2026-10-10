import pytest

from candidate_retrieval.ecosystems import (
    Ecosystem,
    MavenEcosystem,
    PackageRef,
    PyPIEcosystem,
    for_name,
    package_roots,
)


class StubClassLister:
    """Returns canned jar entries so Maven prefix logic is tested without network."""

    def __init__(self, entries: list[str]):
        self.entries = entries
        self.calls: list[PackageRef] = []

    def class_entries(self, ref: PackageRef) -> list[str]:
        self.calls.append(ref)
        return list(self.entries)


class TestPyPICanonical:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Django", "django"),
            ("scikit_learn", "scikit-learn"),
            ("zope.interface", "zope-interface"),
            ("  Pillow  ", "pillow"),
        ],
    )
    def test_normalises_case_and_separators(self, raw, expected):
        assert PyPIEcosystem().canonical(raw) == expected

    def test_rejects_empty_name(self):
        with pytest.raises(ValueError):
            PyPIEcosystem().canonical("   ")


class TestPyPICodePrefixes:
    def test_applies_import_name_override(self):
        assert PyPIEcosystem().code_prefixes(PackageRef("pypi", "beautifulsoup4")) == ["bs4"]

    def test_falls_back_to_underscored_name(self):
        assert PyPIEcosystem().code_prefixes(PackageRef("pypi", "scikit-learn")) == ["sklearn"]
        assert PyPIEcosystem().code_prefixes(PackageRef("pypi", "python-json-logger")) == [
            "python_json_logger"
        ]


def usage_row(member: str, api_path: str | None = None, line: str = "1") -> dict[str, str]:
    row = {"filePath": "app.py", "startLine": line, "endLine": line, "memberName": member}
    if api_path is not None:
        row["apiPath"] = api_path
    return row


def chain(root: str, *members: str) -> str:
    return f'moduleImport("{root}")' + "".join(f'.getMember("{m}")' for m in members)


class TestUsedMembers:
    def test_pypi_reports_the_dotted_path_from_the_import_root(self):
        rows = [
            usage_row("safe_load", chain("yaml", "safe_load")),
            usage_row("SafeConstructor", chain("yaml", "constructor", "SafeConstructor"), line="2"),
            usage_row("safe_load", chain("yaml", "safe_load"), line="3"),
        ]

        members = PyPIEcosystem().used_members(rows, PackageRef("pypi", "pyyaml", "3.12"))

        assert members == ["constructor.SafeConstructor", "safe_load"]

    @pytest.mark.parametrize(
        "member,api_path",
        [
            # a method of the dict that yaml.load returned
            ("get", 'moduleImport("yaml").getMember("load").getReturn().getMember("get")'),
            # a field of the app's own pydantic model, reached while walking from fastapi
            ("password", 'moduleImport("pydantic").getMember("BaseModel").getASubclass().getAnnotatedInstance().getMember("password")'),
            ("custom", 'moduleImport("yaml").getMember("YAMLObject").getASubclass().getMember("custom")'),
        ],
    )
    def test_pypi_drops_members_that_are_not_the_librarys_api(self, member, api_path):
        members = PyPIEcosystem().used_members(
            [usage_row(member, api_path)], PackageRef("pypi", "pyyaml", "3.12")
        )

        assert members == []

    def test_pypi_keeps_the_most_specific_path_of_each_use(self):
        """`from fastapi.responses import HTMLResponse` yields a row for `responses` too."""
        rows = [
            usage_row("responses", chain("fastapi", "responses"), line="3"),
            usage_row("HTMLResponse", chain("fastapi", "responses", "HTMLResponse"), line="3"),
            usage_row("HTTPException", chain("fastapi", "HTTPException"), line="3"),
            usage_row("security", chain("fastapi", "security"), line="9"),
            usage_row("security", chain("fastapi", "security"), line="12"),
        ]

        members = PyPIEcosystem().used_members(rows, PackageRef("pypi", "fastapi", "0.141.1"))

        assert members == ["HTTPException", "responses.HTMLResponse", "security"]

    def test_pypi_does_not_collapse_names_that_only_share_a_prefix_string(self):
        rows = [usage_row("load", chain("yaml", "load")), usage_row("load_all", chain("yaml", "load_all"))]

        members = PyPIEcosystem().used_members(rows, PackageRef("pypi", "pyyaml", "3.12"))

        assert members == ["load", "load_all"]

    def test_pypi_drops_extensions_reached_through_flask_ext(self):
        """Flask < 1.0 redirected `flask.ext.login` to the Flask-Login distribution."""
        rows = [
            usage_row("ext", chain("flask", "ext"), line="1"),
            usage_row("login", chain("flask", "ext", "login"), line="1"),
            usage_row("LoginManager", chain("flask", "ext", "login", "LoginManager"), line="1"),
            usage_row("ext", chain("flask", "ext"), line="2"),
            usage_row("Flask", chain("flask", "Flask"), line="3"),
        ]

        members = PyPIEcosystem().used_members(rows, PackageRef("pypi", "flask", "0.10.1"))

        assert members == ["Flask"]

    def test_pypi_keeps_an_ext_module_that_is_the_librarys_own(self):
        rows = [usage_row("Extension", chain("jinja2", "ext", "Extension"))]

        members = PyPIEcosystem().used_members(rows, PackageRef("pypi", "jinja2", "2.11.3"))

        assert members == ["ext.Extension"]

    def test_maven_rows_carry_no_api_path_and_are_all_kept(self):
        """The Java query already matches only calls into the artifact's own packages."""
        rows = [usage_row("execute"), usage_row("HttpClients.createDefault")]

        members = MavenEcosystem(class_lister=StubClassLister([])).used_members(
            rows, PackageRef("maven", "org.apache.httpcomponents:httpclient", "4.5.13")
        )

        assert members == ["HttpClients.createDefault", "execute"]


class TestPackageRoots:
    def test_collapses_subpackages_under_their_ancestor(self):
        entries = [
            "org/apache/http/HttpHost.class",
            "org/apache/http/client/HttpClient.class",
            "org/apache/http/impl/client/Internal.class",
        ]
        assert package_roots(entries) == ["org.apache.http"]

    def test_keeps_disjoint_trees(self):
        """Shaded dependencies live beside the artifact's own packages."""
        entries = [
            "org/apache/http/client/HttpClient.class",
            "com/thirdparty/shaded/Util.class",
        ]
        assert package_roots(entries) == ["com.thirdparty.shaded", "org.apache.http.client"]

    def test_ignores_metadata_inner_classes_and_default_package(self):
        entries = [
            "META-INF/MANIFEST.MF",
            "META-INF/versions/9/module-info.class",
            "module-info.class",
            "Toplevel.class",
            "org/example/Api.class",
            "org/example/Api$Builder.class",
            "org/example/notes.txt",
        ]
        assert package_roots(entries) == ["org.example"]

    def test_empty_when_nothing_usable(self):
        assert package_roots(["META-INF/MANIFEST.MF"]) == []


class TestMavenEcosystem:
    def test_canonical_keeps_group_and_artifact(self):
        eco = MavenEcosystem(class_lister=StubClassLister([]))
        assert eco.canonical(" org.apache.httpcomponents : httpclient ") == (
            "org.apache.httpcomponents:httpclient"
        )

    @pytest.mark.parametrize("raw", ["httpclient", "a:b:c", "  :  ", ""])
    def test_canonical_rejects_malformed_coordinates(self, raw):
        eco = MavenEcosystem(class_lister=StubClassLister([]))
        with pytest.raises(ValueError):
            eco.canonical(raw)

    def test_code_prefixes_come_from_the_jar_not_the_coordinates(self):
        """`org.apache.httpcomponents:httpclient` ships `org.apache.http`."""
        lister = StubClassLister(
            [
                "org/apache/http/client/HttpClient.class",
                "org/apache/http/impl/client/HttpClients.class",
            ]
        )
        eco = MavenEcosystem(class_lister=lister)
        ref = PackageRef("maven", "org.apache.httpcomponents:httpclient", "4.5.13")

        assert eco.code_prefixes(ref) == ["org.apache.http.client", "org.apache.http.impl.client"]
        assert lister.calls == [ref]

    def test_code_prefixes_require_a_version(self):
        eco = MavenEcosystem(class_lister=StubClassLister([]))
        with pytest.raises(ValueError):
            eco.code_prefixes(PackageRef("maven", "g:a"))


class TestPurl:
    def test_pypi_purl_uses_canonical_name(self):
        ref = PackageRef("pypi", "Scikit_Learn", "1.4.0")
        assert PyPIEcosystem().purl(ref) == "pkg:pypi/scikit-learn@1.4.0"

    def test_maven_purl_splits_group_and_artifact(self):
        eco = MavenEcosystem(class_lister=StubClassLister([]))
        ref = PackageRef("maven", "org.apache.httpcomponents:httpclient", "4.5.13")
        assert eco.purl(ref) == "pkg:maven/org.apache.httpcomponents/httpclient@4.5.13"

    def test_purl_omits_version_when_unknown(self):
        assert PyPIEcosystem().purl(PackageRef("pypi", "requests")) == "pkg:pypi/requests"


class TestRegistry:
    def test_for_name_is_case_insensitive(self):
        assert isinstance(for_name("PyPI"), PyPIEcosystem)

    def test_for_name_rejects_unknown_ecosystem(self):
        with pytest.raises(ValueError, match="npm"):
            for_name("npm")

    def test_identity_fields_feed_downstream_services(self):
        pypi: Ecosystem = for_name("pypi")
        maven: Ecosystem = for_name("maven", class_lister=StubClassLister([]))

        assert (pypi.purl_type, pypi.osv_ecosystem, pypi.libraries_io_platform) == (
            "pypi",
            "PyPI",
            "PyPI",
        )
        assert (maven.purl_type, maven.osv_ecosystem, maven.libraries_io_platform) == (
            "maven",
            "Maven",
            "Maven",
        )
