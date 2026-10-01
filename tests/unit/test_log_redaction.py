import logging

from utils.log_redaction import install_secret_redaction


def test_an_api_key_in_a_logged_url_is_masked(caplog):
    install_secret_redaction()
    install_secret_redaction()

    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info(
            "HTTP Request: %s %s", "GET", "https://libraries.io/api/search?keywords=csv&api_key=s3cr3t&per_page=10"
        )

    assert "s3cr3t" not in caplog.text
    assert "api_key=<redacted>&per_page=10" in caplog.text
