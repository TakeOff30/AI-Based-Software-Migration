#!/usr/bin/env bash
# Two capped smoke runs before any measured run (CASE_STUDY_TASKS.md, T2); each costs cents.
#   S1: the pipeline on Gemini, capped at 30 LLM calls.
#   S2: Gemini CLI, capped at 10 turns, on a copy of the subject with a canary AGENTS.md.
# Usage: SUBJECT=evaluation/case_study/subjects/<id>.toml evaluation/case_study/smoke.sh [s1|s2|all]
#   (needs GEMINI_API_KEY in .env)
set -euo pipefail
cd "$(dirname "$0")/../.."

WHICH=${1:-all}
MODEL=${MODEL:-gemini-3.8-flash}
SUBJECT=${SUBJECT:?set SUBJECT to a subject file, e.g. SUBJECT=evaluation/case_study/subjects/<id>.toml}
STAMP=$(date -u +%Y%m%dT%H%M%S)
RESULTS=evaluation/results/case_study
# A worktree's .git points into the main repository; the container needs that directory too.
GIT_COMMON_DIR=$(cd "$(git rev-parse --git-common-dir)" && pwd)
export GIT_COMMON_DIR

run() { docker compose run --rm --no-deps -e LLM_PROVIDER=gemini -e MODEL="$MODEL" case-study "$@"; }

docker compose up -d pypi-timemachine >/dev/null

if [ "$WHICH" = s1 ] || [ "$WHICH" = all ]; then
  run --study "smoke-pipeline-$STAMP" --subject "$SUBJECT" --reps 1 --reasoning default \
      --max-llm-calls 30 --snapshot-mode live --allow-dirty || true
  python3 evaluation/case_study/smoke_check.py "$RESULTS/smoke-pipeline-$STAMP"
fi

if [ "$WHICH" = s2 ] || [ "$WHICH" = all ]; then
  CANARY_DIR="$RESULTS/smoke-canary-$STAMP"
  CANARY_SUBJECT=$(python3 evaluation/case_study/smoke_check.py --make-canary "$SUBJECT" "$CANARY_DIR")
  run --study "smoke-geminicli-$STAMP" --subject "$CANARY_SUBJECT" --reps 1 --harness gemini-cli \
      --max-turns 10 --snapshot-mode live --allow-dirty || true
  python3 evaluation/case_study/smoke_check.py "$RESULTS/smoke-geminicli-$STAMP" --canary
fi
