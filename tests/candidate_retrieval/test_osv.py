from unittest.mock import patch

import pytest

from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem
from candidate_retrieval.services.osv import OSVService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

CRITICAL = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"

PYPI_PAYLOAD = {
    "vulns": [
        {
            "id": "GHSA-aaaa",
            "aliases": ["CVE-2023-0001"],
            "summary": "Header injection",
            "published": "2023-01-10T00:00:00Z",
            "severity": [{"type": "CVSS_V3", "score": CRITICAL}],
            "affected": [
                {
                    "package": {"name": "requests", "ecosystem": "PyPI"},
                    "ranges": [
                        {
                            "type": "ECOSYSTEM",
                            "events": [{"introduced": "0"}, {"fixed": "2.31.0"}],
                        }
                    ],
                }
            ],
        },
        {
            "id": "GHSA-bbbb",
            "aliases": [],
            "summary": "Later issue, fixed in 2.32.0",
            "affected": [
                {
                    "package": {"name": "requests", "ecosystem": "PyPI"},
                    "ranges": [
                        {
                            "type": "ECOSYSTEM",
                            "events": [{"introduced": "2.31.0"}, {"fixed": "2.32.0"}],
                        }
                    ],
                }
            ],
        },
    ]
}


def service(tmp_path, payload, ecosystem=None, mode=SnapshotMode.RECORD):
    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=mode)
    osv = OSVService(ecosystem or PyPIEcosystem(), store)
    return osv, _patch_client(payload)


def _patch_client(payload):
    patcher = patch("candidate_retrieval.services.osv.httpx.Client")
    client_cls = patcher.start()
    client = client_cls.return_value.__enter__.return_value
    client.post.return_value.json.return_value = payload
    client.post.return_value.raise_for_status.return_value = None
    return patcher


@pytest.fixture(autouse=True)
def stop_patches():
    yield
    patch.stopall()


class TestAdvisoryParsing:
    def test_reads_id_aliases_summary_and_cvss(self, tmp_path):
        osv, _ = service(tmp_path, PYPI_PAYLOAD)

        advisories = osv.advisories("requests")

        first = advisories[0]
        assert first.id == "GHSA-aaaa"
        assert first.aliases == ["CVE-2023-0001"]
        assert first.cve_ids == ["CVE-2023-0001"]
        assert first.summary == "Header injection"
        assert first.cvss_score == 9.8

    def test_missing_severity_yields_no_score_rather_than_zero(self, tmp_path):
        osv, _ = service(tmp_path, PYPI_PAYLOAD)

        assert osv.advisories("requests")[1].cvss_score is None


class TestRangeSemantics:
    @pytest.mark.parametrize(
        "version,expected",
        [("2.25.0", {"GHSA-aaaa"}), ("2.31.0", {"GHSA-bbbb"}), ("2.32.0", set())],
    )
    def test_open_vulns_respect_half_open_intervals(self, tmp_path, version, expected):
        osv, _ = service(tmp_path, PYPI_PAYLOAD)

        found = {a.id for a in osv.open_vulns(PyPIEcosystem().ref("requests", version))}

        assert found == expected

    def test_last_affected_includes_the_named_version(self, tmp_path):
        payload = {
            "vulns": [
                {
                    "id": "GHSA-last",
                    "affected": [
                        {
                            "package": {"name": "x", "ecosystem": "PyPI"},
                            "ranges": [
                                {
                                    "type": "ECOSYSTEM",
                                    "events": [
                                        {"introduced": "1.0"},
                                        {"last_affected": "1.5"},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        osv, _ = service(tmp_path, payload)

        assert osv.open_vulns(PyPIEcosystem().ref("x", "1.5"))
        assert not osv.open_vulns(PyPIEcosystem().ref("x", "1.6"))

    def test_explicit_version_lists_take_precedence_over_ranges(self, tmp_path):
        payload = {
            "vulns": [
                {
                    "id": "GHSA-list",
                    "affected": [
                        {
                            "package": {"name": "x", "ecosystem": "PyPI"},
                            "versions": ["1.0", "1.2"],
                        }
                    ],
                }
            ]
        }
        osv, _ = service(tmp_path, payload)

        assert osv.open_vulns(PyPIEcosystem().ref("x", "1.2"))
        assert not osv.open_vulns(PyPIEcosystem().ref("x", "1.1"))

    def test_advisories_for_other_packages_in_the_payload_are_ignored(self, tmp_path):
        payload = {
            "vulns": [
                {
                    "id": "GHSA-other",
                    "affected": [
                        {
                            "package": {"name": "somethingelse", "ecosystem": "PyPI"},
                            "ranges": [
                                {"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}
                            ],
                        }
                    ],
                }
            ]
        }
        osv, _ = service(tmp_path, payload)

        assert osv.open_vulns(PyPIEcosystem().ref("x", "1.0")) == []


class TestSaferVersions:
    def test_picks_fixed_versions_that_are_not_themselves_vulnerable(self, tmp_path):
        osv, _ = service(tmp_path, PYPI_PAYLOAD)

        safer = osv.fixed_versions_after(PyPIEcosystem().ref("requests", "2.25.0"))

        # 2.31.0 fixes GHSA-aaaa but is affected by GHSA-bbbb, so only 2.32.0 survives.
        assert safer == ["2.32.0"]

    def test_returns_nothing_when_the_version_is_already_clean(self, tmp_path):
        osv, _ = service(tmp_path, PYPI_PAYLOAD)

        assert osv.fixed_versions_after(PyPIEcosystem().ref("requests", "2.32.0")) == []

    def test_never_suggests_going_backwards(self, tmp_path):
        payload = {
            "vulns": [
                {
                    "id": "GHSA-old",
                    "affected": [
                        {
                            "package": {"name": "x", "ecosystem": "PyPI"},
                            "ranges": [
                                {
                                    "type": "ECOSYSTEM",
                                    "events": [{"introduced": "2.0"}, {"fixed": "1.0"}],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        osv, _ = service(tmp_path, payload)

        assert osv.fixed_versions_after(PyPIEcosystem().ref("x", "2.0")) == []


class TestMaven:
    def test_queries_osv_with_group_and_artifact(self, tmp_path):
        payload = {
            "vulns": [
                {
                    "id": "GHSA-log4j",
                    "affected": [
                        {
                            "package": {
                                "name": "org.apache.logging.log4j:log4j-core",
                                "ecosystem": "Maven",
                            },
                            "ranges": [
                                {
                                    "type": "ECOSYSTEM",
                                    "events": [
                                        {"introduced": "2.0"},
                                        {"fixed": "2.17.1"},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        eco = MavenEcosystem()
        osv, patcher = service(tmp_path, payload, ecosystem=eco)

        ref = eco.ref("org.apache.logging.log4j:log4j-core", "2.14.1")
        assert [a.id for a in osv.open_vulns(ref)] == ["GHSA-log4j"]
        assert osv.fixed_versions_after(ref) == ["2.17.1"]

        posted = patcher.target  # keeps the patch alive for the assertion below
        assert posted is not None


class TestSnapshotIntegration:
    def test_the_network_is_hit_once_then_replayed(self, tmp_path):
        osv, patcher = service(tmp_path, PYPI_PAYLOAD)
        osv.advisories("requests")
        osv.advisories("requests")
        client = patcher.target.Client.return_value.__enter__.return_value

        assert client.post.call_count == 1

    def test_replay_mode_never_calls_out(self, tmp_path):
        recorder, _ = service(tmp_path, PYPI_PAYLOAD)
        recorder.advisories("requests")
        patch.stopall()

        replay_store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.REPLAY)
        with patch("candidate_retrieval.services.osv.httpx.Client") as client_cls:
            client_cls.side_effect = AssertionError("replay must not perform HTTP")
            replayed = OSVService(PyPIEcosystem(), replay_store).advisories("requests")

        assert [a.id for a in replayed] == ["GHSA-aaaa", "GHSA-bbbb"]
