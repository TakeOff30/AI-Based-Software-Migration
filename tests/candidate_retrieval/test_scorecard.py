from candidate_retrieval.ecosystems import PackageRef
from candidate_retrieval.services.scorecard import ScorecardService
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

ALTAIR = PackageRef("pypi", "altair", "6.3.0")


class StubDepsDev:
    def __init__(self, repository=None, scorecards=None):
        self.repository = repository
        self.scorecards = scorecards or {}

    def source_repository(self, ref):
        return self.repository

    def project_scorecard(self, repository):
        return dict(self.scorecards.get(repository, {}))


class StubRegistry:
    def __init__(self, repository=None):
        self.repository = repository

    def source_repository(self, name):
        return self.repository


class StubCli:
    def __init__(self, checks=None, error=None):
        self.checks = checks or []
        self.error = error
        self.runs = []

    def run(self, repository):
        self.runs.append(repository)
        if self.error:
            raise self.error
        return {"repo": {"name": repository}, "checks": self.checks}


def service(tmp_path, *, deps_dev=None, registry=None, cli=None, mode=SnapshotMode.RECORD):
    return ScorecardService(
        SnapshotStore(root=tmp_path, snapshot_id="s", mode=mode),
        deps_dev=deps_dev or StubDepsDev(),
        registry=registry or StubRegistry(),
        cli=cli or StubCli(),
    )


CLI_CHECKS = [
    {"name": "Maintained", "score": 10},
    {"name": "Code-Review", "score": 4},
    {"name": "Security-Policy", "score": -1},
]


def test_a_scorecard_deps_dev_already_has_is_used_without_running_the_tool(tmp_path):
    deps_dev = StubDepsDev("github.com/tobgu/pyrsistent", {"github.com/tobgu/pyrsistent": {"maintained": 0.0}})
    cli = StubCli(CLI_CHECKS)

    assert service(tmp_path, deps_dev=deps_dev, cli=cli).checks(ALTAIR) == {"maintained": 0.0}
    assert cli.runs == []


def test_a_repository_outside_the_weekly_scan_is_scored_by_the_tool(tmp_path):
    """altair: deps.dev links github.com/vega/altair but holds no Scorecard for it."""
    cli = StubCli(CLI_CHECKS)

    checks = service(tmp_path, deps_dev=StubDepsDev("github.com/vega/altair"), cli=cli).checks(ALTAIR)

    assert cli.runs == ["github.com/vega/altair"]
    assert checks == {"maintained": 10.0, "code_review": 4.0}


def test_without_a_deps_dev_link_the_registry_names_the_repository(tmp_path):
    cli = StubCli(CLI_CHECKS)

    service(tmp_path, registry=StubRegistry("github.com/vega/altair"), cli=cli).checks(ALTAIR)

    assert cli.runs == ["github.com/vega/altair"]


def test_a_repository_the_tool_cannot_scan_stays_unscored(tmp_path):
    """ruamel-yaml lives on SourceForge, which Scorecard does not support."""
    cli = StubCli(CLI_CHECKS)

    checks = service(tmp_path, deps_dev=StubDepsDev("sourceforge.net/p/ruamel-yaml"), cli=cli).checks(ALTAIR)

    assert checks == {}
    assert cli.runs == []


def test_a_tool_result_is_recorded_and_replayed(tmp_path):
    deps_dev = StubDepsDev("github.com/vega/altair")
    service(tmp_path, deps_dev=deps_dev, cli=StubCli(CLI_CHECKS)).checks(ALTAIR)
    replay_cli = StubCli()

    checks = service(tmp_path, deps_dev=deps_dev, cli=replay_cli, mode=SnapshotMode.REPLAY).checks(ALTAIR)

    assert checks == {"maintained": 10.0, "code_review": 4.0}
    assert replay_cli.runs == []


def test_a_failed_tool_run_leaves_the_candidate_unscored(tmp_path):
    cli = StubCli(error=RuntimeError("GITHUB_AUTH_TOKEN not set"))

    checks = service(tmp_path, deps_dev=StubDepsDev("github.com/vega/altair"), cli=cli).checks(ALTAIR)

    assert checks == {}
