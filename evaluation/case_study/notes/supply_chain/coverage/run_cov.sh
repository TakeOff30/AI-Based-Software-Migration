#!/bin/sh
# Measures which of a subject's call sites (R) its passing tests execute, with one per-test coverage run.
# Install runs in the case-study image with network, dependencies as released on the base-commit date;
# the tests run in a second container with no network at all.
# usage: run_cov.sh <id> <repo_url> <sha> <exclude_newer> <cov_pkg> <uses_regex> <R_pre.csv> <install args> [pytest args]
# PY=3.11 picks another interpreter (uv downloads it).
#   e.g. run_cov.sh minisweagent https://github.com/SWE-agent/mini-swe-agent ce4946e... 2026-03-24T01:11:41Z \
#        minisweagent '^\s*(from|import)\s+litellm\b' .../minisweagent.draft.R_pre.csv '-e .[full]' tests
set -eu
ID=$1 URL=$2 SHA=$3 DATE=$4 PKG=$5 USES=$6 RCSV=$7 INSTALL=$8
shift 8
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../../../.." && pwd)"
WORK="${WORK:-$ROOT/workspace/coverage_t1b}/$ID"
IMAGE="${IMAGE:-t1b-coverage}"  # docker build -t t1b-coverage <this folder>
TIMEOUT="${TEST_TIMEOUT:-600}"
PY="${PY:-}"
mkdir -p "$WORK"
RCSV="$(cd "$(dirname "$RCSV")" && pwd)/$(basename "$RCSV")"

in_image() {
  docker run --rm -v "$(dirname "$WORK"):$(dirname "$WORK")" -v "$HERE:$HERE" -v "$(dirname "$RCSV"):$(dirname "$RCSV")" -w "$WORK/repo" -e HOME="$WORK/home" -e UV_CACHE_DIR="$(dirname "$WORK")/uvcache" "$@"
}

if [ ! -d "$WORK/repo/.git" ]; then
  git init --quiet "$WORK/repo"
  git -C "$WORK/repo" fetch --quiet --depth 1 "$URL" "$SHA"
fi
git -C "$WORK/repo" checkout --quiet -f "$SHA"

if [ ! -f "$WORK/venv/pyvenv.cfg" ]; then
  in_image --entrypoint sh "$IMAGE" -c "
    uv venv -q -p ${PY:-/usr/local/bin/python3.12} $WORK/venv &&
    uv pip install -q --python $WORK/venv/bin/python --exclude-newer $DATE $INSTALL \
      pytest-cov pytest-json-report pytest-timeout"
fi
in_image --entrypoint sh "$IMAGE" -c "uv pip freeze --python $WORK/venv/bin/python" > "$WORK/freeze.txt"

# The repo's own coverage settings may omit files that hold call sites (dspy omits */__init__.py).
printf '[run]\nbranch = false\n' > "$WORK/coveragerc"
set +e
in_image --network none -e PATH="$WORK/venv/bin:/usr/local/bin:/usr/bin:/bin" -e PYTHONHASHSEED=0 -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
  -e HTTPS_PROXY=http://127.0.0.1:9 -e HTTP_PROXY=http://127.0.0.1:9 -e NO_PROXY=127.0.0.1,localhost -e no_proxy=127.0.0.1,localhost \
  --entrypoint "$WORK/venv/bin/python" "$IMAGE" -m pytest -p no:cacheprovider -o addopts= -q \
  --timeout "$TIMEOUT" --cov="$PKG" --cov-config="$WORK/coveragerc" --cov-context=test --cov-report= \
  --json-report --json-report-file="$WORK/report.json" "$@" > "$WORK/pytest.log" 2>&1
echo "pytest exit $?" >> "$WORK/pytest.log"
set -e
tail -3 "$WORK/pytest.log"

in_image --entrypoint "$WORK/venv/bin/python" "$IMAGE" "$HERE/score_ctx.py" "$RCSV" "$WORK/repo/.coverage" \
  "$WORK/repo" "$WORK/report.json" "$USES" "$HERE/${ID}_uncovered.csv" | tee "$HERE/${ID}_score.txt"
grep -iE "^(litellm|lightning|pytorch-lightning|mistralai)==" "$WORK/freeze.txt" | tee -a "$HERE/${ID}_score.txt"
