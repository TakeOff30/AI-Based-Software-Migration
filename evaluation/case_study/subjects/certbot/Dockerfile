# Test image for the certbot subject. Packages come from the frozen PyPI proxy and are
# pinned by the project's own constraints file (tools/requirements.txt), as certbot's CI
# does. The tree under test is mounted at /app; the test script reinstalls it with the
# constraints of that tree, so a migration that bumps a pin (josepy 2, say) takes effect.
FROM mirror.gcr.io/python:3.12.11

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2026-10-01 \
    PIP_TRUSTED_HOST=localhost \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp

COPY certbot__certbot /tmp/base
RUN python -m venv /opt/venv \
 && cd /tmp/base \
 && pip install -q -c tools/requirements.txt "./acme[test]" "./certbot[test]" "./certbot-nginx" pytest pytest-xdist \
 && pip uninstall -q -y acme certbot certbot-nginx \
 && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/venv

# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV) to stop after N failures;
# the baseline and the harness's oracle run leave it unset and run the full suite.
RUN mkdir -p /opt/case_study && printf '%s\n' \
  'set -e' \
  'cd /app' \
  'pip install -q -c tools/requirements.txt -e "./acme[test]" -e "./certbot[test]" -e ./certbot-nginx' \
  'python -m pytest -p no:cacheprovider -q -n 4 ${CASE_STUDY_MAXFAIL:+--maxfail=$CASE_STUDY_MAXFAIL} acme certbot certbot-nginx' \
  > /opt/case_study/run_tests.sh

WORKDIR /app
