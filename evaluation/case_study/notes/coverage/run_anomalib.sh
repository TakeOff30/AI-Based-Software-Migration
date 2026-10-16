#!/bin/sh
# Measures which of anomalib's Lightning call sites (R) its passing, Lightning-free tests execute offline.
# Needs git, uv and network for the install; the tests themselves run with the network blocked.
# usage: sh evaluation/case_study/notes/coverage/run_anomalib.sh [work_dir]
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${1:-$HERE/../../../../workspace/coverage}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"

if [ ! -d "$WORK/anomalib" ]; then
  git clone --quiet https://github.com/open-edge-platform/anomalib "$WORK/anomalib"
fi
git -C "$WORK/anomalib" checkout --quiet f19431f1ae54a1ac9624c916898251fc8044c39d

if [ ! -x "$WORK/venv_anomalib/bin/python" ]; then
  uv venv -q -p 3.12 "$WORK/venv_anomalib"
fi
# Dependencies as released on the base-commit date (2026-05-01); extras the tests import.
uv pip install --python "$WORK/venv_anomalib/bin/python" --exclude-newer 2026-05-02T00:00:00Z \
  -e "$WORK/anomalib[test,cpu,datasets,video,clip]"

cd "$WORK/anomalib"
# The dead proxy blocks downloads, so tests that need pretrained weights fail and do not count.
set +e
env PYTHONHASHSEED=0 HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 \
  https_proxy=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9 NO_PROXY= \
  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  "$WORK/venv_anomalib/bin/python" -m pytest tests -p no:cacheprovider -n 5 --timeout 1800 \
  --ignore=tests/unit/engine/test_engine.py \
  --ignore=tests/unit/pipelines/tiled_ensemble/test_helper_functions.py \
  --cov=anomalib --cov-context=test --cov-report= \
  --json-report --json-report-file="$WORK/anomalib_report.json" -q -o addopts= \
  2>&1 | tee "$WORK/anomalib_pytest.log"
set -e

"$WORK/venv_anomalib/bin/coverage" json --show-contexts -o "$WORK/anomalib_cov.json"
python3 "$HERE/score_ctx.py" "$HERE/../anomalib.draft.R_pre.csv" "$WORK/anomalib_cov.json" \
  "$WORK/anomalib_report.json" "$WORK/anomalib" "$WORK/anomalib_uncovered.csv" | tee "$WORK/anomalib_score.txt"
echo "DONE: $WORK/anomalib_score.txt and $WORK/anomalib_uncovered.csv"
