#!/bin/sh
# Measures which of anomalib's Lightning call sites (R) its passing, Lightning-free tests execute offline.
# Pass 1 runs the Lightning-free test files without coverage to find the tests that pass offline.
# Pass 2 reruns only those tests with plain line coverage, so no per-test data is kept in memory.
# Step 0 caches the pretrained weights first, so the model tests can run offline.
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
# All model caches (anomalib, Hugging Face/timm/open_clip, torchvision) live under XDG_CACHE_HOME.
CACHE="$WORK/cache"
# Step 0, with network: pretrained weights and auxiliary datasets the model tests need (~7.5 GB).
env XDG_CACHE_HOME="$CACHE" "$PY" "$HERE/prefetch_anomalib.py"

# The dead proxy blocks downloads, so tests can only use what step 0 cached.
# One torch thread per worker: torch otherwise starts one thread per core in every worker.
# A worker killed for memory is replaced; xdist reports its test as failed, so pass 2 skips it.
offline() {
  env XDG_CACHE_HOME="$CACHE" PYTHONHASHSEED=0 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 \
    https_proxy=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9 NO_PROXY= \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    "$PY" -m pytest -p no:cacheprovider --max-worker-restart 50 --timeout 1800 -q -o addopts= "$@"
}

# The model tests depend on each other: test_test and the others load the checkpoint test_fit saved
# in the session's temporary project folder. A worker killed for memory comes back with a new session
# and an empty folder, so each model's tests run in a session of their own, in file order.
MODEL_TESTS=tests/integration/model/test_models.py
MODELS="$WORK/anomalib_models"
rm -rf "$MODELS" && mkdir -p "$MODELS/collected" "$MODELS/passed" "$MODELS/reports"

# Writes one argfile per model into directory $2 from the node ids in file $1 (ids end in [model] or [export-model]).
split_by_model() {
  for model in $(sed -E 's/.*[[-]([^]-]+)\]$/\1/' "$1" | sort -u); do
    grep -E "[[-]$model\]$" "$1" > "$2/$model.txt"
  done
}

"$PY" "$HERE/score.py" lightning-free . \
  | grep -v -e '^tests/unit/engine/test_engine.py$' -e '^tests/unit/pipelines/tiled_ensemble/test_helper_functions.py$' \
    -e "^$MODEL_TESTS$" \
  > "$WORK/anomalib_free_tests.txt"
# offline() already passes -q; a second -q would list counts per file instead of node ids.
offline -n 0 --collect-only "$MODEL_TESTS" | grep "^$MODEL_TESTS::" > "$MODELS/collected.txt" || {
  echo "could not collect $MODEL_TESTS" >&2
  exit 1
}
split_by_model "$MODELS/collected.txt" "$MODELS/collected"

set +e
offline -n "$WORKERS" @"$WORK/anomalib_free_tests.txt" \
  --json-report --json-report-file="$WORK/anomalib_report.json" > "$WORK/anomalib_pass1.log" 2>&1
: > "$WORK/anomalib_pass1_models.log"
for tests in "$MODELS"/collected/*.txt; do
  offline -n 1 @"$tests" --json-report --json-report-file="$MODELS/reports/$(basename "$tests" .txt).json" \
    >> "$WORK/anomalib_pass1_models.log" 2>&1
done
set -e
"$PY" "$HERE/score.py" passed "$WORK/anomalib_report.json" "$MODELS"/reports/*.json > "$WORK/anomalib_passed.txt"
if [ ! -s "$WORK/anomalib_passed.txt" ]; then
  echo "pass 1: no test passed, see $WORK/anomalib_pass1.log" >&2
  exit 1
fi

# A worker killed for memory also loses the coverage it collected, so pass 2 keeps the same
# per-model sessions and appends them all to one data file.
grep -v "^$MODEL_TESTS::" "$WORK/anomalib_passed.txt" > "$WORK/anomalib_passed_rest.txt"
grep "^$MODEL_TESTS::" "$WORK/anomalib_passed.txt" > "$MODELS/passed.txt"
split_by_model "$MODELS/passed.txt" "$MODELS/passed"
set +e
offline -n "$WORKERS" @"$WORK/anomalib_passed_rest.txt" --cov=anomalib --cov-report= > "$WORK/anomalib_pass2.log" 2>&1
: > "$WORK/anomalib_pass2_models.log"
for tests in "$MODELS"/passed/*.txt; do
  offline -n 1 @"$tests" --cov=anomalib --cov-append --cov-report= >> "$WORK/anomalib_pass2_models.log" 2>&1
done
set -e

"$PY" "$HERE/score.py" score "$HERE/../anomalib.draft.R_pre.csv" .coverage . "$WORK/anomalib_uncovered.csv" \
  | tee "$WORK/anomalib_score.txt"
echo "DONE: $WORK/anomalib_score.txt and $WORK/anomalib_uncovered.csv"
