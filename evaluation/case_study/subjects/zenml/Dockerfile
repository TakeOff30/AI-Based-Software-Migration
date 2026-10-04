# Test image for the ZenML subject. Packages come from the frozen PyPI proxy. The tree
# under test is mounted at /app; the test script reinstalls it, starts a local ZenML
# server (a daemon on sqlite) and runs the server-facing integration tests through
# ZenML's own REST client, so the tests do not depend on the web framework.
FROM mirror.gcr.io/python:3.12.11

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2026-10-01 \
    PIP_TRUSTED_HOST=localhost \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp \
    ZENML_ANALYTICS_OPT_IN=false \
    ZENML_DEBUG=1

COPY zenml-io__zenml /tmp/base
RUN python -m venv /opt/venv \
 && pip install -q "/tmp/base[local,server,dev]" \
 && pip uninstall -q -y zenml \
 && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/venv

# The local daemon server runs with password auth (setup.patch lets the daemon honour
# ZENML_SERVER_AUTH_SCHEME), so the login, API-key and permission tests are meaningful.
# One test fails on the untouched base commit and is deselected; see zenml.toml.
ENV ZENML_SERVER_AUTH_SCHEME=OAUTH2_PASSWORD_BEARER
# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV) to stop after N failures;
# the baseline and the harness's oracle run leave it unset and run the full suite.
RUN mkdir -p /opt/case_study && printf '%s\n' \
  'set -e' \
  'cd /app' \
  'pip install -q -e ".[local,server,dev]"' \
  './zen-test environment provision local-server > /tmp/provision.log 2>&1 || { tail -40 /tmp/provision.log; exit 1; }' \
  'python -m pytest -p no:cacheprovider -q -rfE ${CASE_STUDY_MAXFAIL:+--maxfail=$CASE_STUDY_MAXFAIL} --environment local-server --no-provision \' \
  '  --deselect tests/integration/functional/zen_stores/test_zen_store.py::test_name_uniqueness_checks_on_stack_crud \' \
  '  tests/integration/functional/test_zen_server_api.py tests/integration/functional/zen_stores' \
  > /opt/case_study/run_tests.sh

WORKDIR /app
