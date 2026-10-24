from pathlib import Path

import pytest

from candidate_retrieval.ecosystems import MavenEcosystem, PackageRef, PyPIEcosystem
from candidate_retrieval.services.api_surface import (
    MavenJarClassLister,
    ApiObject,
    PyPIApiSurface,
    PyPIWheelImportRoots,
    coverage,
    matches,
    library_members,
    parse_javap,
    python_version_for,
    verify_mapping,
)
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

SURFACE = {
    "polars.read_csv": ApiObject("polars.read_csv", "function", ("source",)),
    "polars.DataFrame": ApiObject("polars.DataFrame", "class"),
    "polars.DataFrame.filter": ApiObject("polars.DataFrame.filter", "method"),
}

JAVAP_OUTPUT = """Compiled from "HttpClients.java"
public class org.apache.http.impl.client.HttpClients {
  public static org.apache.http.impl.client.CloseableHttpClient createDefault();
  public static org.apache.http.impl.client.HttpClientBuilder custom();
  public org.apache.http.impl.client.HttpClients(java.lang.String, int);
  public static final int DEFAULT_TIMEOUT;
}
"""


class TestMemberMatching:
    @pytest.mark.parametrize(
        "member,path,expected",
        [
            ("read_csv", "polars.read_csv", True),
            ("DataFrame.filter", "polars.DataFrame.filter", True),
            ("polars.read_csv", "polars.read_csv", True),
            ("csv", "polars.read_csv", False),
            ("read_csv", "polars.read_csv_batched", False),
        ],
    )
    def test_matches_on_the_qualified_tail(self, member, path, expected):
        assert matches(member, path) is expected


class TestCoverage:
    def test_is_the_share_of_used_members_the_candidate_exposes(self):
        assert coverage(["read_csv", "DataFrame"], SURFACE) == 1.0
        assert coverage(["read_csv", "to_parquet"], SURFACE) == 0.5

    def test_duplicated_members_are_counted_once(self):
        assert coverage(["read_csv", "read_csv", "to_parquet"], SURFACE) == 0.5

    def test_no_members_means_no_evidence_of_coverage(self):
        assert coverage([], SURFACE) == 0.0

    def test_an_empty_surface_covers_nothing(self):
        assert coverage(["read_csv"], {}) == 0.0

    def test_a_method_of_a_class_does_not_cover_a_module_level_member(self):
        """`yaml.dump` is a module function; `numpy.bool.dump` pickles an array."""
        surface = {
            "numpy.bool": ApiObject("numpy.bool", "class"),
            "numpy.bool.dump": ApiObject("numpy.bool.dump", "function"),
            "numpy.load": ApiObject("numpy.load", "function"),
        }

        assert coverage(["dump", "load"], surface) == 0.5

    def test_a_qualified_member_matches_the_same_path_under_any_module(self):
        """FastAPI's `responses.HTMLResponse` is Starlette's, re-exported."""
        surface = {
            "starlette.responses": ApiObject("starlette.responses", "module"),
            "starlette.responses.HTMLResponse": ApiObject("starlette.responses.HTMLResponse", "class"),
            "litestar.Response.HTMLResponse": ApiObject("litestar.Response.HTMLResponse", "attribute"),
        }

        assert coverage(["responses.HTMLResponse"], surface) == 1.0
        assert coverage(["Response.HTMLResponse"], surface) == 1.0
        assert coverage(["HTMLResponse"], {"litestar.Response.HTMLResponse": surface["litestar.Response.HTMLResponse"],
                                           "litestar.Response": ApiObject("litestar.Response", "class")}) == 0.0

    def test_a_vendored_copy_of_another_library_is_not_the_candidates_api(self):
        """dynaconf ships ruamel.yaml under `dynaconf.vendor`, which made it a 1.0 match for PyYAML."""
        surface = {
            path: ApiObject(path, "function")
            for path in (
                "dynaconf.vendor.ruamel.yaml.main.safe_load",
                "botocore.vendored.requests.get",
                "dynaconf.DataDict.get",
            )
        }

        assert coverage(["safe_load", "get"], surface) == 0.5


class TestVerifyMapping:
    def test_keeps_targets_that_exist(self):
        mapping = {"read_csv": "polars.read_csv", "DataFrame": "polars.DataFrame"}

        assert verify_mapping(mapping, SURFACE) == mapping

    def test_rejects_invented_targets(self):
        mapping = {"read_csv": "polars.read_csv", "to_sql": "polars.to_sql"}

        assert verify_mapping(mapping, SURFACE) == {"read_csv": "polars.read_csv"}

    def test_accepts_an_unqualified_target_that_resolves(self):
        assert verify_mapping({"read_csv": "read_csv"}, SURFACE) == {"read_csv": "read_csv"}


class TestJavapParsing:
    def test_reads_methods_constructors_and_the_declaring_type(self):
        surface = parse_javap(JAVAP_OUTPUT)

        assert surface["org.apache.http.impl.client.HttpClients"]["kind"] == "class"
        assert "org.apache.http.impl.client.HttpClients.createDefault" in surface
        assert "org.apache.http.impl.client.HttpClients.custom" in surface

    def test_constructors_use_the_simple_type_name_as_codeql_reports_them(self):
        """CodeQL emits `HttpClients.HttpClients`; javap spells the FQN."""
        surface = parse_javap(JAVAP_OUTPUT)

        constructor = surface["org.apache.http.impl.client.HttpClients.HttpClients"]
        assert constructor["parameters"] == ["java.lang.String", "int"]

    def test_a_codeql_constructor_member_matches_the_parsed_surface(self):
        surface = parse_javap(JAVAP_OUTPUT)

        assert any(matches("HttpClients.HttpClients", path) for path in surface)

    def test_fields_are_attributes(self):
        surface = parse_javap(JAVAP_OUTPUT)

        assert surface["org.apache.http.impl.client.HttpClients.DEFAULT_TIMEOUT"]["kind"] == "attribute"

    def test_a_static_initializer_is_no_member(self):
        surface = parse_javap("public class com.x.Box {\n  static {};\n}\n")

        assert surface == {"com.x.Box": {"kind": "class", "parameters": []}}

    def test_a_release_covers_its_own_types_annotations_and_fields_by_name(self):
        """A version candidate is the same library: rows that name a type, an
        annotation or a constant must match its surface, or its coverage drops."""
        surface = {
            path: ApiObject(path, entry["kind"])
            for path, entry in parse_javap(
                "public interface com.alibaba.fastjson.annotation.JSONField"
                " extends java.lang.annotation.Annotation {\n"
                "  public abstract java.lang.String name();\n"
                "}\n"
                "public final class com.alibaba.fastjson.serializer.SerializerFeature"
                " extends java.lang.Enum<com.alibaba.fastjson.serializer.SerializerFeature> {\n"
                "  public static final com.alibaba.fastjson.serializer.SerializerFeature SortField;\n"
                "}\n"
                "public class com.alibaba.fastjson.TypeReference<T> {\n"
                "  public java.lang.reflect.Type getType();\n"
                "}\n"
            ).items()
        }

        assert coverage(["JSONField", "SerializerFeature.SortField", "TypeReference"], surface) == 1.0

    def test_handles_generics_and_inheritance_in_the_declaration(self):
        surface = parse_javap(
            "public class com.x.Box<T> extends java.lang.Object implements java.io.Serializable {\n"
            "  public T get();\n"
            "}\n"
        )

        assert "com.x.Box.get" in surface

    def test_empty_output_yields_an_empty_surface(self):
        assert parse_javap("") == {}


FAKE_PACKAGE = '''
"""A tiny package standing in for an installed distribution."""

CONSTANT = 3


def read_table(source, *rest, lazy=False, **options):
    """Read a table from
    `source`.

    Longer notes that are not part of the summary.
    """
    return source


def _private():
    return None


class Frame:
    """A table."""

    def __init__(self, rows):
        self.rows = rows

    def filter(self, predicate):
        return self
'''


class TestPyPIApiSurface:
    """Runs griffe over a real installed tree, without importing it."""

    def provider(self, tmp_path: Path, module: str) -> PyPIApiSurface:
        class FixedPrefix(PyPIEcosystem):
            def code_prefixes(self, ref):
                return [module]

        store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.LIVE)
        return PyPIApiSurface(FixedPrefix(), store)

    @pytest.fixture
    def installed(self, tmp_path: Path) -> Path:
        site = tmp_path / "site"
        package = site / "fakelib"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(FAKE_PACKAGE, encoding="utf-8")
        return site

    def test_extracts_public_members_with_their_parameters(self, tmp_path, installed):
        surface = self.provider(tmp_path, "fakelib").surface_from_path(
            installed, PyPIEcosystem().ref("fakelib", "1.0")
        )

        assert surface["fakelib.read_table"].kind == "function"
        assert surface["fakelib.read_table"].parameters == ("source", "rest", "lazy", "options")
        assert "fakelib.CONSTANT" in surface

    def test_records_the_signature_and_the_docstring_summary(self, tmp_path, installed):
        surface = self.provider(tmp_path, "fakelib").surface_from_path(
            installed, PyPIEcosystem().ref("fakelib", "1.0")
        )

        assert surface["fakelib.read_table"].signature == "(source, *rest, lazy, **options)"
        assert surface["fakelib.read_table"].docstring == "Read a table from `source`."
        assert surface["fakelib.Frame"].signature == "(rows)"
        assert surface["fakelib.Frame"].docstring == "A table."
        assert surface["fakelib.CONSTANT"].signature == ""

    def test_descends_into_classes(self, tmp_path, installed):
        surface = self.provider(tmp_path, "fakelib").surface_from_path(
            installed, PyPIEcosystem().ref("fakelib", "1.0")
        )

        assert "fakelib.Frame" in surface
        assert "fakelib.Frame.filter" in surface

    def test_omits_private_members(self, tmp_path, installed):
        surface = self.provider(tmp_path, "fakelib").surface_from_path(
            installed, PyPIEcosystem().ref("fakelib", "1.0")
        )

        assert "fakelib._private" not in surface

    def test_an_absent_package_yields_an_empty_surface_not_a_crash(self, tmp_path, installed):
        assert (
            self.provider(tmp_path, "not_installed_anywhere").surface_from_path(
                installed, PyPIEcosystem().ref("nope", "1.0")
            )
            == {}
        )

    def test_a_surface_recorded_before_docstrings_still_loads(self, tmp_path):
        store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.RECORD)
        store.fetch("api_surface", "pypi/old@1.0", lambda: {"old.f": {"kind": "function", "parameters": ["x"]}})

        surface = PyPIApiSurface(PyPIEcosystem(), store).surface(PyPIEcosystem().ref("old", "1.0"))

        assert surface["old.f"] == ApiObject("old.f", "function", ("x",))

    def test_a_failed_install_yields_an_empty_surface(self, tmp_path, monkeypatch):
        import subprocess

        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface._requires_python", lambda name, version: None
        )
        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface.subprocess.run",
            lambda *a, **k: (_ for _ in ()).throw(
                subprocess.CalledProcessError(1, "uv", stderr="no such package")
            ),
        )

        provider = self.provider(tmp_path, "fakelib")
        assert provider.surface(PyPIEcosystem().ref("nonexistent-xyz", "9.9.9")) == {}

    def test_a_release_for_a_newer_python_is_installed_for_that_python(self, tmp_path, monkeypatch):
        """quart 0.23.1 needs Python >= 3.13; griffe never imports it, so 3.12 can read it."""
        commands = []
        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface._requires_python", lambda name, version: ">=3.13"
        )
        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface.subprocess.run",
            lambda command, **kwargs: commands.append(command),
        )

        self.provider(tmp_path, "quart").surface(PyPIEcosystem().ref("quart", "0.23.1"))

        assert commands[0][-3:] == ["--python-version", "3.14", "quart==0.23.1"]

    def test_names_re_exported_from_a_dependency_are_part_of_the_surface(self, tmp_path):
        """`fastapi.responses.RedirectResponse` is Starlette's class, re-exported."""
        site = tmp_path / "site"
        (site / "upstream").mkdir(parents=True)
        (site / "upstream" / "__init__.py").write_text("", encoding="utf-8")
        (site / "upstream" / "responses.py").write_text(
            'class RedirectResponse:\n    """Redirect to a URL."""\n\n'
            "    def __init__(self, url, status_code=307):\n        self.url = url\n",
            encoding="utf-8",
        )
        (site / "wrapper").mkdir()
        (site / "wrapper" / "__init__.py").write_text(
            "from upstream.responses import RedirectResponse as RedirectResponse\n", encoding="utf-8"
        )

        surface = self.provider(tmp_path, "wrapper").surface_from_path(
            site, PyPIEcosystem().ref("wrapper", "1.0")
        )

        assert surface["wrapper.RedirectResponse"].kind == "class"
        assert surface["wrapper.RedirectResponse"].docstring == "Redirect to a URL."
        assert surface["wrapper.RedirectResponse"].signature == "(url, status_code)"
        assert not any(path.startswith("upstream") for path in surface)

    def test_a_package_that_imports_itself_is_not_walked_again(self, tmp_path):
        """litellm/main.py has `import litellm`, which gave 19,034 `litellm.litellm...` paths."""
        site = tmp_path / "site"
        (site / "pkg").mkdir(parents=True)
        (site / "pkg" / "__init__.py").write_text("from pkg.main import *\n", encoding="utf-8")
        (site / "pkg" / "main.py").write_text(
            "import pkg as pkg\n\n__all__ = ['pkg', 'complete']\n\ndef complete(model):\n    return model\n",
            encoding="utf-8",
        )

        surface = self.provider(tmp_path, "pkg").surface_from_path(site, PyPIEcosystem().ref("pkg", "1.0"))

        assert "pkg.main.complete" in surface
        assert not any(path.startswith(("pkg.pkg.", "pkg.main.pkg.")) for path in surface)

    def test_imported_names_are_only_kept_when_asked_for(self, tmp_path):
        """Flask 0.10.1 has `from werkzeug.exceptions import abort`: used as Flask's, not re-exported."""
        site = tmp_path / "site"
        (site / "upstream").mkdir(parents=True)
        (site / "upstream" / "__init__.py").write_text(
            'def abort(code):\n    """Raise an HTTPException."""\n', encoding="utf-8"
        )
        (site / "wrapper").mkdir()
        (site / "wrapper" / "__init__.py").write_text(
            "from upstream import abort\nfrom typing import Any\n", encoding="utf-8"
        )
        provider = self.provider(tmp_path, "wrapper")
        ref = PyPIEcosystem().ref("wrapper", "1.0")

        assert "wrapper.abort" not in provider.surface_from_path(site, ref)
        with_imports = provider.surface_from_path(site, ref, include_imported=True)
        assert with_imports["wrapper.abort"].docstring == "Raise an HTTPException."

    def test_dependencies_are_installed_as_wheels_before_falling_back_to_no_deps(
        self, tmp_path, monkeypatch
    ):
        import subprocess

        commands = []

        def run(command, **kwargs):
            commands.append(command)
            if "--no-deps" not in command:
                raise subprocess.CalledProcessError(1, "uv", stderr="conflict")

        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface._requires_python", lambda name, version: None
        )
        monkeypatch.setattr("candidate_retrieval.services.api_surface.subprocess.run", run)

        self.provider(tmp_path, "fastapi").surface(PyPIEcosystem().ref("fastapi", "0.143.0"))

        assert "--no-deps" not in commands[0] and "--only-binary" in commands[0]
        assert "--no-deps" in commands[1]

    def test_a_package_without_wheels_is_built_from_source_with_wheel_only_dependencies(
        self, tmp_path, monkeypatch
    ):
        """Flask 0.10.1 is an sdist; its `abort` is Werkzeug's, so Werkzeug must be there."""
        import subprocess

        commands = []

        def run(command, **kwargs):
            commands.append(command)
            if len(commands) < 3:
                raise subprocess.CalledProcessError(1, "uv", stderr="no wheel")

        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface._requires_python", lambda name, version: None
        )
        monkeypatch.setattr("candidate_retrieval.services.api_surface.subprocess.run", run)

        self.provider(tmp_path, "flask").surface(PyPIEcosystem().ref("flask", "0.10.1"))

        source_build = commands[2]
        assert source_build[source_build.index("--no-binary") + 1] == "flask"
        assert "--only-binary" in source_build and "--no-deps" not in source_build


@pytest.mark.parametrize(
    "requires_python,running,expected",
    [
        (None, "3.12.14", None),
        (">=3.8", "3.12.14", None),
        (">=3.12.1", "3.12.14", None),
        (">=3.13", "3.12.14", "3.14"),
        (">=3.8,<3.12", "3.12.14", "3.11"),
        ("not a specifier", "3.12.14", None),
    ],
)
def test_python_version_for_a_release_is_only_set_when_the_running_one_is_excluded(
    requires_python, running, expected
):
    assert python_version_for(requires_python, running) == expected


def _jar(*entries: str) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for entry in entries:
            archive.writestr(entry, b"")
    return buffer.getvalue()


class TestMavenJarClassLister:
    HTTPCLIENT = PackageRef("maven", "org.apache.httpcomponents:httpclient", "4.5.13")

    def test_code_prefixes_come_from_the_jar_and_replay_without_a_download(self, tmp_path, monkeypatch):
        downloads = []

        def download(coordinates, version):
            downloads.append((coordinates, version))
            return _jar(
                "META-INF/MANIFEST.MF",
                "org/apache/http/HttpEntity.class",
                "org/apache/http/client/HttpClient.class",
                "org/apache/http/impl/client/HttpClients.class",
            )

        monkeypatch.setattr("candidate_retrieval.services.api_surface._download_jar", download)
        record = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)
        replay = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.REPLAY)

        recorded = MavenEcosystem(class_lister=MavenJarClassLister(record)).code_prefixes(self.HTTPCLIENT)
        replayed = MavenEcosystem(class_lister=MavenJarClassLister(replay)).code_prefixes(self.HTTPCLIENT)

        assert recorded == replayed == ["org.apache.http"]
        assert downloads == [("org.apache.httpcomponents:httpclient", "4.5.13")]

    def test_a_missing_jar_fails_instead_of_recording_no_classes(self, tmp_path, monkeypatch):
        monkeypatch.setattr("candidate_retrieval.services.api_surface._download_jar", lambda *a: None)
        store = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)

        with pytest.raises(LookupError):
            MavenJarClassLister(store).class_entries(self.HTTPCLIENT)

        assert store.content_hashes() == {}



def _wheel(*entries: str, top_level: str = "") -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for entry in entries:
            archive.writestr(entry, top_level if entry.endswith("top_level.txt") else b"")
    return buffer.getvalue()


class TestPyPIWheelImportRoots:
    ANY_LLM_SDK = PackageRef("pypi", "any-llm-sdk", "1.13.0")

    def test_code_prefixes_come_from_the_wheel_and_replay_without_a_download(self, tmp_path, monkeypatch):
        downloads = []

        def download(name, version):
            downloads.append((name, version))
            return _wheel(
                "any_llm/__init__.py",
                "any_llm/api.py",
                "any_llm_sdk-1.13.0.dist-info/METADATA",
                "any_llm_sdk-1.13.0.dist-info/top_level.txt",
                "any_llm_sdk-1.13.0.dist-info/RECORD",
                top_level="any_llm\n",
            )

        monkeypatch.setattr("candidate_retrieval.services.api_surface._download_wheel", download)
        record = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)
        replay = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.REPLAY)

        recorded = PyPIEcosystem(import_root_reader=PyPIWheelImportRoots(record)).code_prefixes(self.ANY_LLM_SDK)
        replayed = PyPIEcosystem(import_root_reader=PyPIWheelImportRoots(replay)).code_prefixes(self.ANY_LLM_SDK)

        assert recorded == replayed == ["any_llm"]
        assert downloads == [("any-llm-sdk", "1.13.0")]

    def test_without_top_level_txt_the_roots_are_the_wheels_top_level_packages(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "candidate_retrieval.services.api_surface._download_wheel",
            lambda *a: _wheel(
                "any_llm/__init__.py",
                "any_llm/providers/openai.py",
                "_any_llm_speedups.py",
                "any_llm_sdk-1.13.0.dist-info/RECORD",
                "any_llm_sdk-1.13.0.data/scripts/any-llm",
            ),
        )
        store = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)

        assert PyPIWheelImportRoots(store).import_roots(self.ANY_LLM_SDK) == ["any_llm"]

    def test_a_release_without_a_wheel_falls_back_to_the_name(self, tmp_path, monkeypatch):
        monkeypatch.setattr("candidate_retrieval.services.api_surface._download_wheel", lambda *a: None)
        store = SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)

        no_override = PackageRef("pypi", "acme-sdk", "1.0.0")
        prefixes = PyPIEcosystem(import_root_reader=PyPIWheelImportRoots(store)).code_prefixes(no_override)

        assert prefixes == ["acme_sdk"]
        assert "wheel_import_roots" in store.content_hashes()


LITELLM_SURFACE = {
    "litellm": ApiObject("litellm", "module"),
    "litellm.model_cost": ApiObject("litellm.model_cost", "attribute"),
    "litellm.acompletion": ApiObject("litellm.acompletion", "function"),
    "litellm.api": ApiObject("litellm.api", "module"),
    "litellm.api.get": ApiObject("litellm.api.get", "function"),
    "litellm.request": ApiObject("litellm.request", "attribute"),
}


@pytest.mark.parametrize(
    "member,expected",
    [
        # `model_cost` is a dict; `items` is the dict's method, not litellm's API
        ("model_cost.items", "model_cost"),
        # `get` is a function of the `api` module
        ("api.get", "api.get"),
        # `form` is not a method of any built-in type, so it belongs to the library
        ("request.form", "request.form"),
        # nothing in the surface says what `unknown` is
        ("unknown.keys", "unknown.keys"),
        ("acompletion", "acompletion"),
    ],
)
def test_a_built_in_method_called_on_a_library_attribute_is_not_a_member(member, expected):
    assert library_members([member], LITELLM_SURFACE) == [expected]


def test_members_that_collapse_into_the_same_attribute_are_counted_once():
    members = ["model_cost", "model_cost.items", "model_cost.keys", "acompletion"]

    assert library_members(members, LITELLM_SURFACE) == ["acompletion", "model_cost"]
