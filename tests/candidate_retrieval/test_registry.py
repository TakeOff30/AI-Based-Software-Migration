from unittest.mock import MagicMock, patch

from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem
from candidate_retrieval.services.registry import RegistryService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

MAVEN_METADATA = """<?xml version="1.0" encoding="UTF-8"?>
<metadata>
  <versioning>
    <release>5.7-alpha1</release>
    <versions>
      <version>5.4.4</version>
      <version>5.5</version>
      <version>5.6-beta1</version>
      <version>5.7-alpha1</version>
    </versions>
  </versioning>
</metadata>
"""


def _response(*, json=None, text="", status_code=200):
    response = MagicMock()
    response.status_code = status_code
    response.raise_for_status = MagicMock()
    response.json.return_value = json
    response.text = text
    return response


def _store(tmp_path):
    return SnapshotStore(root=tmp_path, snapshot_id="s1", mode=SnapshotMode.RECORD)


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_pypi_latest_is_the_version_pypi_reports(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _response(
        json={
            "info": {"version": "0.28.1"},
            "releases": {
                "0.27.0": [{"upload_time_iso_8601": "2024-02-21T13:07:33.000000Z"}],
                "0.28.1": [{"upload_time_iso_8601": "2024-12-06T15:37:21.000000Z"}],
                "0.0.1": [],
            },
        }
    )
    registry = RegistryService(PyPIEcosystem(), _store(tmp_path))

    assert registry.latest_version("httpx") == "0.28.1"
    assert registry.release_dates("httpx") == {
        "0.27.0": "2024-02-21T13:07:33.000000Z",
        "0.28.1": "2024-12-06T15:37:21.000000Z",
    }
    assert client.get.call_count == 1


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_maven_latest_skips_pre_releases(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _response(text=MAVEN_METADATA)
    registry = RegistryService(MavenEcosystem(), _store(tmp_path))

    assert registry.latest_version("org.apache.httpcomponents.client5:httpclient5") == "5.5"


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_pypi_stable_versions_leave_out_pre_releases_and_releases_without_files(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _response(
        json={
            "info": {"version": "1.7"},
            "releases": {
                "1.6.5": [{"upload_time_iso_8601": "2014-06-01T00:00:00Z"}],
                "1.7c3": [{"upload_time_iso_8601": "2014-08-01T00:00:00Z"}],
                "1.7": [{"upload_time_iso_8601": "2014-09-01T00:00:00Z"}],
                "1.11.19": [],
            },
        }
    )
    registry = RegistryService(PyPIEcosystem(), _store(tmp_path))

    assert registry.stable_versions("django") == {"1.6.5", "1.7"}


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_maven_stable_versions_leave_out_pre_releases(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _response(text=MAVEN_METADATA)
    registry = RegistryService(MavenEcosystem(), _store(tmp_path))

    assert registry.stable_versions("org.apache.httpcomponents.client5:httpclient5") == {"5.4.4", "5.5"}


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_an_unknown_package_has_no_latest_version(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _response(status_code=404)
    registry = RegistryService(PyPIEcosystem(), _store(tmp_path))

    assert registry.latest_version("unittest") is None


def _pypi_project(home_page, project_urls):
    return _response(
        json={
            "info": {"version": "1.0", "home_page": home_page, "project_urls": project_urls},
            "releases": {"1.0": [{"upload_time_iso_8601": "2024-01-01T00:00:00Z"}]},
        }
    )


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_the_source_repository_is_read_from_the_pypi_project_links(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _pypi_project(
        None,
        {
            "Funding": "https://github.com/sponsors/lepture",
            "Source": "https://github.com/authlib/authlib.git",
        },
    )
    registry = RegistryService(PyPIEcosystem(), _store(tmp_path))

    assert registry.source_repository("authlib") == "github.com/authlib/authlib"


@patch("candidate_retrieval.services.registry.httpx.Client")
def test_a_repository_scorecard_cannot_scan_is_not_returned(client_cls, tmp_path):
    client = client_cls.return_value.__enter__.return_value
    client.get.return_value = _pypi_project(
        None, {"Source": "https://sourceforge.net/p/ruamel-yaml/code/ci/default/tree/"}
    )
    registry = RegistryService(PyPIEcosystem(), _store(tmp_path))

    assert registry.source_repository("ruamel-yaml") is None
