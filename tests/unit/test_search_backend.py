"""Live search engines: both Yahoo layouts, blocks told apart from empty answers, cooldown and retry."""

from pathlib import Path

import pytest

from tools.search_backend import (
    EngineBlocked,
    LiveDDGSBackend,
    SearchUnavailable,
    YahooEngine,
    make_engine,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _yahoo_results(fixture: str):
    engine = YahooEngine()
    return engine.post_extract_results(engine.extract_results((FIXTURES / fixture).read_text(encoding="utf-8")))


@pytest.mark.parametrize(("fixture", "count"), [("yahoo_relsrch.html", 7), ("yahoo_algo_sr.html", 10)])
def test_yahoo_parses_both_result_layouts(fixture, count):
    """ddgs 9.16 found 0 of the 10 results on the algo_sr page: its items are `section`s without `relsrch`."""
    results = _yahoo_results(fixture)

    assert len(results) == count
    assert all(r.title and r.href.startswith("https://") and "r.search.yahoo.com" not in r.href for r in results)


class _Response:
    def __init__(self, status_code: int, text: str = ""):
        self.status_code = status_code
        self.text = text


class _HttpClient:
    def __init__(self, response: _Response):
        self.response = response

    def request(self, *args, **kwargs):
        return self.response


@pytest.mark.parametrize("status", [202, 403, 429])
def test_a_block_status_raises_instead_of_looking_like_no_results(status):
    engine = make_engine("duckduckgo", timeout=5)
    engine.http_client = _HttpClient(_Response(status))

    with pytest.raises(EngineBlocked):
        engine.search("any_llm completion")


def test_a_captcha_page_served_with_200_is_a_block():
    engine = make_engine("duckduckgo", timeout=5)
    engine.http_client = _HttpClient(_Response(200, "<html><body>Captcha. JavaScript is required to complete this challenge.</body></html>"))

    with pytest.raises(EngineBlocked):
        engine.search("any_llm completion")


class _Engine:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def search(self, query, **kwargs):
        self.calls += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Hit:
    def __init__(self, title, href, body=""):
        self.title, self.href, self.body = title, href, body


def _backend(monkeypatch, engines: dict, **env) -> LiveDDGSBackend:
    monkeypatch.setenv(LiveDDGSBackend.BACKENDS_ENV, ",".join(engines))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return LiveDDGSBackend(engine_factory=lambda name, timeout: engines[name])


HIT = _Hit("any_llm completion docs", "https://mozilla-ai.github.io/any-llm/")


def test_a_blocked_engine_hands_over_to_the_next(monkeypatch):
    yahoo, ddg = _Engine(EngineBlocked("yahoo", 429)), _Engine([HIT])
    backend = _backend(monkeypatch, {"yahoo": yahoo, "duckduckgo": ddg})

    assert [r.url for r in backend.search("any_llm completion", 5)] == [HIT.href]


def test_one_engine_answering_with_nothing_while_another_is_blocked_is_an_empty_result(monkeypatch):
    backend = _backend(monkeypatch, {"yahoo": _Engine(EngineBlocked("yahoo", 429)), "duckduckgo": _Engine([])})

    assert backend.search("any_llm completion", 5) == []


def test_no_engine_answering_is_unavailability_not_an_empty_result(monkeypatch):
    backend = _backend(
        monkeypatch, {"yahoo": _Engine(EngineBlocked("yahoo", 429)), "duckduckgo": _Engine(TimeoutError("read timed out"))}
    )

    with pytest.raises(SearchUnavailable) as raised:
        backend.search("any_llm completion", 5)
    assert raised.value.blocked == ["yahoo"]


def test_a_blocked_engine_is_skipped_until_its_cooldown_ends(monkeypatch):
    yahoo, ddg = _Engine(EngineBlocked("yahoo", 429)), _Engine([HIT])
    backend = _backend(monkeypatch, {"yahoo": yahoo, "duckduckgo": ddg}, WEB_SEARCH_BLOCK_COOLDOWN_S="600")

    backend.search("any_llm completion", 5)
    backend.search("any_llm acompletion", 5)

    assert yahoo.calls == 1 and ddg.calls == 2


def test_a_transport_failure_is_retried_once_after_the_pause(monkeypatch):
    monkeypatch.setattr("tools.search_backend.time.sleep", lambda seconds: None)
    ddg = _Engine(ConnectionError("reset"), [HIT])
    backend = _backend(monkeypatch, {"duckduckgo": ddg}, WEB_SEARCH_RETRY_AFTER_S="5")

    assert [r.url for r in backend.search("any_llm completion", 5)] == [HIT.href]
    assert ddg.calls == 2
