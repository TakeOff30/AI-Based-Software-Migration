from evaluation.quota import daily_quota_reset_epoch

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
