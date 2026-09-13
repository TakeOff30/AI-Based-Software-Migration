import pytest

from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem


def sorted_by(ecosystem, versions):
    return sorted(versions, key=ecosystem.version_key)


class TestPyPIOrdering:
    def test_orders_numerically_not_lexically(self):
        assert sorted_by(PyPIEcosystem(), ["1.10.0", "1.2.3", "1.9.0"]) == [
            "1.2.3",
            "1.9.0",
            "1.10.0",
        ]

    def test_prereleases_sort_below_their_release(self):
        assert sorted_by(PyPIEcosystem(), ["2.0.0", "2.0.0rc1", "2.0.0b1"]) == [
            "2.0.0b1",
            "2.0.0rc1",
            "2.0.0",
        ]

    def test_post_releases_sort_above(self):
        assert sorted_by(PyPIEcosystem(), ["1.0.0.post1", "1.0.0"]) == ["1.0.0", "1.0.0.post1"]

    def test_unparseable_versions_sort_last_rather_than_crashing(self):
        assert sorted_by(PyPIEcosystem(), ["not-a-version", "1.0.0"])[0] == "1.0.0"


class TestMavenOrdering:
    def test_orders_numerically_not_lexically(self):
        assert sorted_by(MavenEcosystem(), ["4.5.13", "4.5.2", "4.10.0"]) == [
            "4.5.2",
            "4.5.13",
            "4.10.0",
        ]

    @pytest.mark.parametrize(
        "lower,higher",
        [
            ("1.0-alpha", "1.0-beta"),
            ("1.0-beta", "1.0-rc1"),
            ("1.0-rc1", "1.0"),
            ("1.0-SNAPSHOT", "1.0"),
            ("1.0", "1.0-sp1"),
            ("1.0", "1.0.1"),
        ],
    )
    def test_qualifiers_follow_maven_precedence(self, lower, higher):
        eco = MavenEcosystem()
        assert eco.version_key(lower) < eco.version_key(higher)

    def test_missing_trailing_segments_are_treated_as_zero(self):
        eco = MavenEcosystem()
        assert eco.version_key("1.0") == eco.version_key("1.0.0")

    def test_qualifier_case_is_ignored(self):
        eco = MavenEcosystem()
        assert eco.version_key("1.0-RC1") == eco.version_key("1.0-rc1")
