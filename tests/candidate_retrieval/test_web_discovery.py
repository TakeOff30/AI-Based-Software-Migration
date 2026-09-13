import json

import pytest
from langchain_core.messages import ToolMessage

from candidate_retrieval.ecosystems import MavenEcosystem, PyPIEcosystem
from candidate_retrieval.models import (
    QueryWebFindings,
    RelationLabel,
    SearchQueries,
    WebCandidate,
    WebCandidateSet,
)
from candidate_retrieval.run import (
    build_orchestrator_payload,
    keep_cited,
    merge_candidates,
    parse_candidate_set,
    subagent_findings,
)

PYPI = PyPIEcosystem()


def finding(query, *candidates):
    return QueryWebFindings(query=query, candidates=list(candidates))


class TestOrchestratorPayload:
    def test_carries_no_security_signal_so_the_agent_cannot_rank_on_it(self):
        payload = json.loads(
            build_orchestrator_payload(
                PYPI,
                "pandas",
                "1.5.3",
                SearchQueries(queries=["pandas alternatives"]),
                [],
                codeql_rows=[{"memberName": "read_csv"}],
            )
        )

        forbidden = {"cvss", "epss", "kev", "security_score", "vulnerabilities", "features"}
        assert forbidden.isdisjoint({key.lower() for key in payload})

    def test_names_the_ecosystem_and_the_allowed_labels(self):
        payload = json.loads(
            build_orchestrator_payload(
                MavenEcosystem(),
                "org.apache.httpcomponents:httpclient",
                "4.5.13",
                SearchQueries(queries=["httpclient alternatives"]),
                [],
            )
        )

        assert payload["ecosystem"] == "maven"
        assert set(payload["relation_labels"]) == {label.value for label in RelationLabel}

    def test_passes_codeql_members_through_to_the_example_task(self):
        payload = json.loads(
            build_orchestrator_payload(
                PYPI,
                "pandas",
                "1.5.3",
                SearchQueries(queries=["q"]),
                [],
                codeql_rows=[{"memberName": "read_csv"}, {"memberName": "DataFrame"}],
            )
        )

        assert payload["codeql_members"] == ["read_csv", "DataFrame"]
        assert "read_csv" in payload["example_subagent_task"]


class TestParsingAgentOutput:
    def test_reads_a_structured_candidate_set(self):
        result = {"structured_response": {"candidates": [{"name": "polars"}]}}

        assert parse_candidate_set(result).candidates[0].name == "polars"

    def test_returns_none_when_the_shape_is_wrong(self):
        assert parse_candidate_set({"structured_response": {"candidates": "nope"}}) is None
        assert parse_candidate_set({}) is None

    def test_recovers_subagent_findings_from_tool_messages(self):
        payload = finding("q", WebCandidate(name="polars", evidence_ids=["d1"])).model_dump_json()
        result = {
            "messages": [
                ToolMessage(content=payload, tool_call_id="1"),
                ToolMessage(content="not json", tool_call_id="2"),
                ToolMessage(content="", tool_call_id="3"),
            ]
        }

        findings = subagent_findings(result)

        assert len(findings) == 1
        assert findings[0].candidates[0].name == "polars"


class TestMerging:
    def test_unions_evidence_from_the_orchestrator_and_its_subagents(self):
        candidate_set = WebCandidateSet(
            candidates=[WebCandidate(name="polars", evidence_ids=["d1"])]
        )
        findings = [finding("q", WebCandidate(name="polars", evidence_ids=["d2", "d1"]))]

        merged = merge_candidates(PYPI, candidate_set, findings)

        assert len(merged) == 1
        assert merged[0].evidence_ids == ["d1", "d2"]

    def test_canonicalises_names_so_one_package_is_one_candidate(self):
        candidate_set = WebCandidateSet(
            candidates=[
                WebCandidate(name="Scikit_Learn", evidence_ids=["d1"]),
                WebCandidate(name="scikit-learn", evidence_ids=["d2"]),
            ]
        )

        merged = merge_candidates(PYPI, candidate_set, [])

        assert [c.name for c in merged] == ["scikit-learn"]
        assert merged[0].evidence_ids == ["d1", "d2"]

    def test_drops_names_the_ecosystem_cannot_parse(self):
        candidate_set = WebCandidateSet(
            candidates=[
                WebCandidate(name="httpclient", evidence_ids=["d1"]),
                WebCandidate(name="org.apache.httpcomponents:httpclient", evidence_ids=["d2"]),
            ]
        )

        merged = merge_candidates(MavenEcosystem(), candidate_set, [])

        assert [c.name for c in merged] == ["org.apache.httpcomponents:httpclient"]

    def test_output_order_is_stable(self):
        candidate_set = WebCandidateSet(
            candidates=[
                WebCandidate(name="vaex", evidence_ids=["d1"]),
                WebCandidate(name="polars", evidence_ids=["d2"]),
                WebCandidate(name="modin", evidence_ids=["d3"]),
            ]
        )

        assert [c.name for c in merge_candidates(PYPI, candidate_set, [])] == [
            "modin",
            "polars",
            "vaex",
        ]


class TestCitationChecking:
    def test_drops_candidates_that_cite_nothing(self):
        candidates = [
            WebCandidate(name="polars", evidence_ids=["d1"]),
            WebCandidate(name="vaex", evidence_ids=[]),
        ]

        assert [c.name for c in keep_cited(candidates, {"d1"})] == ["polars"]

    def test_drops_citations_that_do_not_resolve_in_the_corpus(self):
        candidates = [WebCandidate(name="polars", evidence_ids=["d1", "hallucinated"])]

        assert keep_cited(candidates, {"d1"})[0].evidence_ids == ["d1"]

    def test_a_candidate_whose_every_citation_is_invented_is_dropped(self):
        candidates = [WebCandidate(name="polars", evidence_ids=["nope"])]

        assert keep_cited(candidates, {"d1"}) == []

    def test_live_mode_cannot_check_ids_but_still_requires_a_citation(self):
        candidates = [
            WebCandidate(name="polars", evidence_ids=["whatever"]),
            WebCandidate(name="vaex", evidence_ids=[]),
        ]

        assert [c.name for c in keep_cited(candidates, None)] == ["polars"]
