import pytest

from evaluation.quota import daily_quota_reset_epoch, is_credit_exhausted

OPENROUTER_429 = (
    "OpenAIRateLimitError: Error code: 429 - {'error': {'message': 'Rate limit exceeded: "
    "free-models-per-day-high-balance. ', 'code': 429, 'metadata': {'headers': "
    "{'X-RateLimit-Limit': '1000', 'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': "
    "'1789776000000'}, 'limit_source': 'openrouter_free_tier_daily'}}}"
)


def test_daily_quota_error_yields_its_reset_time_in_seconds():
    assert daily_quota_reset_epoch(OPENROUTER_429) == 1789776000.0


def test_other_errors_are_not_quota_exhaustion():
    assert daily_quota_reset_epoch("Error code: 429 - too many requests per minute") is None
    assert daily_quota_reset_epoch("Error code: 400 - Provider returned error") is None


@pytest.mark.parametrize("text", [
    "Error code: 402 - {'error': {'message': 'Insufficient credits. Add more using https://openrouter.ai/settings/credits', 'code': 402}}",
    "This request requires more credits, or fewer max_tokens. You requested up to 4096 tokens, but can only afford 120.",
])
def test_openrouter_credit_exhaustion_is_recognised(text):
    assert is_credit_exhausted(text)


def test_other_errors_are_not_credit_exhaustion():
    assert not is_credit_exhausted("Error code: 429 - rate limited")
    assert not is_credit_exhausted("")


def test_an_exhausted_gemini_quota_stops_the_run():
    """The native client has already retried the 429 six times when this reaches the runner."""
    text = (
        "GoogleRateLimitError: Error calling model 'gemini-3.1-pro-preview' (RESOURCE_EXHAUSTED): "
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota, "
        "please check your plan and billing details.', 'status': 'RESOURCE_EXHAUSTED'}}"
    )
    assert is_credit_exhausted(text)
