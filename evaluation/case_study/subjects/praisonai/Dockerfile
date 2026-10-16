# syntax=docker/dockerfile:1
# Test image for the PraisonAI subject (the praisonai-agents package). Dependencies come from the
# frozen PyPI proxy at the base-commit date (docker-compose service pypi-timemachine).
# The checkout is not baked in: the runner mounts the tree under test at /app, and the
# test script reinstalls it, so dependency changes made by the migration take effect.
FROM mirror.gcr.io/python:3.12.11

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2026-03-26 \
    PIP_TRUSTED_HOST=localhost \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp

COPY MervinPraison__PraisonAI /tmp/base
RUN python -m venv /opt/venv \
 && pip install -q "/tmp/base/src/praisonai-agents[llm,memory]" pytest pytest-asyncio pytest-mock pytest-timeout setuptools wheel \
 && pip uninstall -q -y praisonaiagents \
 && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/venv

# pytest's --deselect matches node-id prefixes (test_x also drops test_x_async); this plugin drops exact ids.
COPY <<'PLUGIN' /opt/case_study/case_study_deselect.py
from pathlib import Path


def pytest_collection_modifyitems(config, items):
    ids = set(Path("/opt/case_study/deselect.txt").read_text().splitlines()) - {""}
    dropped = [item for item in items if item.nodeid in ids]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = [item for item in items if item.nodeid not in ids]
PLUGIN

# Tests that fail on the untouched tree in this image (see subjects/praisonai/README.md for the reasons).
COPY <<'DESELECT' /opt/case_study/deselect.txt
DESELECT

# The tests run offline: a dead proxy blocks every outbound request, loopback stays reachable for the
# HTTP-level tests' local fake provider (tests/oracle). pytest.ini's addopts (-v, --timeout=60 with
# timeout_method=thread) are replaced: a thread timeout aborts the whole run, a signal fails one test.
# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV); the baseline and the oracle run do not.
RUN printf '%s\n' \
  'set -e' \
  'cd /app/src/praisonai-agents' \
  'pip install -q --no-build-isolation -e ".[llm,memory]"' \
  'export HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9' \
  'export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost PYTHONHASHSEED=0 PYTHONPATH=/opt/case_study' \
  'python -m pytest -p no:cacheprovider -q -o addopts= --timeout=120 -o timeout_method=signal ${CASE_STUDY_MAXFAIL:+--maxfail=$CASE_STUDY_MAXFAIL} -p case_study_deselect tests' \
  > /opt/case_study/run_tests.sh

WORKDIR /app
