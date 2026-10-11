# Test image for the nanobot subject. Dependencies come from the frozen PyPI proxy
# (docker-compose service pypi-timemachine), so every build resolves the same versions.
# The checkout is not baked in: the runner mounts the tree under test at /app, and the
# test script reinstalls it, so dependency changes made by the migration take effect.
FROM mirror.gcr.io/python:3.12.11

ENV PIP_INDEX_URL=http://localhost:5000/snapshot/2026-10-01 \
    PIP_TRUSTED_HOST=localhost \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp

COPY HKUDS__nanobot /tmp/base
RUN python -m venv /opt/venv \
 && pip install -q "/tmp/base[dev,matrix,weixin,wecom]" hatchling editables \
 && pip uninstall -q -y nanobot-ai \
 && rm -rf /tmp/base \
 && chmod -R a+rwX /opt/venv

# The deselected test fails on the untouched tree too: the snapshot's nh3 strips mxc:// image sources.
# Retry rounds set CASE_STUDY_MAXFAIL (runner.ROUND_MAXFAIL_ENV) to stop after N failures;
# the baseline and the harness's oracle run leave it unset and run the full suite.
RUN mkdir -p /opt/case_study && printf '%s\n' \
  'set -e' \
  'cd /app' \
  'pip install -q --no-build-isolation -e ".[dev,matrix,weixin,wecom]"' \
  'python -m pytest -p no:cacheprovider -q ${CASE_STUDY_MAXFAIL:+--maxfail=$CASE_STUDY_MAXFAIL} tests --deselect tests/channels/test_matrix_channel.py::test_send_keeps_only_mxc_image_sources' \
  > /opt/case_study/run_tests.sh

WORKDIR /app
