from candidate_retrieval.graph.library_search import (
    build_search_task_prompt,
    codeql_members_from_rows,
)


class TestTaskPrompt:
    def test_carries_the_library_angle_capabilities_and_members(self):
        prompt = build_search_task_prompt(
            "sphinx alternatives",
            source_library="Sphinx",
            source_version="1.5.2",
            capabilities=["generate documentation", "parse RST files"],
            codeql_members=["build", "setup"],
        )

        assert "Sphinx 1.5.2" in prompt
        assert "sphinx alternatives" in prompt
        assert "generate documentation" in prompt
        assert "build, setup" in prompt

    def test_demands_a_citation_for_every_named_package(self):
        prompt = build_search_task_prompt(
            "q", source_library="Sphinx", source_version="1.5.2"
        )

        assert "evidence_ids" in prompt
        assert "Never name a package you cannot cite." in prompt
        assert "relation_label" in prompt

    def test_names_the_ecosystem_rather_than_assuming_python(self):
        prompt = build_search_task_prompt(
            "q",
            source_library="org.apache.httpcomponents:httpclient",
            source_version="4.5.13",
            ecosystem="maven",
        )

        assert "maven dependencies" in prompt


class TestCodeqlMembers:
    def test_deduplicates_case_insensitively_keeping_first_seen_order(self):
        rows = [{"memberName": "build"}, {"memberName": "Build"}, {"memberName": "setup"}]

        assert codeql_members_from_rows(rows) == ["build", "setup"]

    def test_rows_without_a_member_name_are_skipped(self):
        assert codeql_members_from_rows([{"filePath": "a.py"}, {"memberName": "x"}]) == ["x"]

    def test_no_rows_means_no_members(self):
        assert codeql_members_from_rows(None) == []
        assert codeql_members_from_rows([]) == []
