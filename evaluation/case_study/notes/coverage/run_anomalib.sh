#!/bin/sh
# Measures which of anomalib's Lightning call sites (R) its passing, Lightning-free tests execute offline.
# Pass 1 runs the Lightning-free test files without coverage to find the tests that pass offline.
# Pass 2 reruns only those tests with plain line coverage, so no per-test data is kept in memory.
# Needs git, uv and network for the install; the tests themselves run with the network blocked.
# usage: [WORKERS=2] sh evaluation/case_study/notes/coverage/run_anomalib.sh [work_dir]
# On Linux, cap the memory so an out-of-memory test kills only its worker, not the machine:
#   systemd-run --user --scope -p MemoryMax=10G -p OOMPolicy=continue sh .../run_anomalib.sh
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${1:-$HERE/../../../../workspace/coverage}"
WORKERS="${WORKERS:-2}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
PY="$WORK/venv_anomalib/bin/python"

if [ ! -d "$WORK/anomalib" ]; then
  git init --quiet "$WORK/anomalib"
  git -C "$WORK/anomalib" fetch --quiet --depth 1 https://github.com/open-edge-platform/anomalib \
    f19431f1ae54a1ac9624c916898251fc8044c39d
fi
git -C "$WORK/anomalib" checkout --quiet f19431f1ae54a1ac9624c916898251fc8044c39d

if [ ! -x "$PY" ]; then
  uv venv -q -p 3.12 "$WORK/venv_anomalib"
fi
# Dependencies as released on the base-commit date (2026-05-01); extras the tests import.
uv pip install --python "$PY" --exclude-newer 2026-05-02T00:00:00Z \
  -e "$WORK/anomalib[test,cpu,datasets,video,clip]"

cd "$WORK/anomalib"
# The dead proxy blocks downloads, so tests that need pretrained weights fail and do not count.
# One torch thread per worker: torch otherwise starts one thread per core in every worker.
# A worker killed for memory is replaced; xdist reports its test as failed, so pass 2 skips it.
offline() {
  env PYTHONHASHSEED=0 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 \
    https_proxy=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9 NO_PROXY= \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    "$PY" -m pytest -p no:cacheprovider -n "$WORKERS" --max-worker-restart 50 --timeout 1800 -q -o addopts= "$@"
}

"$PY" "$HERE/score.py" lightning-free . \
  | grep -v -e '^tests/unit/engine/test_engine.py$' -e '^tests/unit/pipelines/tiled_ensemble/test_helper_functions.py$' \
  > "$WORK/anomalib_free_tests.txt"
set +e
offline @"$WORK/anomalib_free_tests.txt" \
  --json-report --json-report-file="$WORK/anomalib_report.json" > "$WORK/anomalib_pass1.log" 2>&1
set -e
"$PY" "$HERE/score.py" passed "$WORK/anomalib_report.json" > "$WORK/anomalib_passed.txt"
if [ ! -s "$WORK/anomalib_passed.txt" ]; then
  echo "pass 1: no test passed, see $WORK/anomalib_pass1.log" >&2
  exit 1
fi

set +e
offline @"$WORK/anomalib_passed.txt" --cov=anomalib --cov-report= > "$WORK/anomalib_pass2.log" 2>&1
set -e

"$PY" "$HERE/score.py" score "$HERE/../anomalib.draft.R_pre.csv" .coverage . "$WORK/anomalib_uncovered.csv" \
  | tee "$WORK/anomalib_score.txt"
echo "DONE: $WORK/anomalib_score.txt and $WORK/anomalib_uncovered.csv"
