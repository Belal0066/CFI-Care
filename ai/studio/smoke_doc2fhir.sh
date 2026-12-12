#!/usr/bin/env bash
# DOC2FHIR smoke on a GPU machine: N dev reports through the real stack of one profile.
#   bash ai/studio/smoke_doc2fhir.sh [profile=doc2fhir_smoke_small_gpu] [reports=5]
# Env: SESSION_TIMEOUT_S = hard cap for the whole GPU session (start-up + run + scoring), default 2400;
#      gpu_guard.sh prints the value to use. GPU_PRICE_PER_HOUR (for the cost line).
# Always: brings everything down on exit (also on Ctrl-C or timeout) and checks the GPU is released.
# Output: $CFI_HOME/runs/<run_id>/{manifest.json,gpu.csv,logs/,doc2fhir_dev.jsonl,scores.json,summary.json}
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
# shellcheck source=pins.env
source "$HERE/pins.env"
PROFILE="${1:-doc2fhir_smoke_small_gpu}"
REPORTS="${2:-5}"
SESSION_TIMEOUT_S="${SESSION_TIMEOUT_S:-2400}"
DEADLINE=$(( $(date +%s) + SESSION_TIMEOUT_S ))
left() { echo $(( DEADLINE - $(date +%s) - ${1:-0} )); }   # seconds left, minus a reserve
export CFI_HOME HF_HOME="${CFI_HF_HOME:-$CFI_HOME/hf}" HF_HUB_OFFLINE=1   # same place as download_models.sh
PY="$CFI_HOME/venvs/app/bin/python"
RUN_DIR="$CFI_HOME/runs/$(date -u +%Y%m%dT%H%M%SZ)-$PROFILE-dev$REPORTS"
mkdir -p "$RUN_DIR"
cd "$REPO/ai"

cleanup() {
  local code=$?
  echo "== down (exit $code)"
  "$PY" -m runner.session down --run-dir "$RUN_DIR" || echo "WARNING: GPU not released, see $RUN_DIR/manifest.json"
  [[ -f "$RUN_DIR/doc2fhir_dev.jsonl" && -f "$RUN_DIR/manifest.json" ]] && \
    "$PY" eval-data/summarize_run.py "$RUN_DIR" > /dev/null && echo "summary: $RUN_DIR/summary.json"
  exit "$code"
}
trap cleanup EXIT
trap 'echo "interrupted"; exit 130' INT TERM

echo "== files (sha256-checked; no-op when present)"
"$PY" eval-data/fetch_corpus_files.py dev
echo "== up $PROFILE -> $RUN_DIR"
timeout --signal=INT "$(left 240)" "$PY" -m runner.session up "$PROFILE" --run-dir "$RUN_DIR"
echo "== run $REPORTS dev reports ($(left 180)s left before the cap; 180s kept for scoring and shutdown)"
timeout --signal=INT "$(left 180)" "$PY" eval-data/run_doc2fhir.py --set dev --limit "$REPORTS" \
  --out "$RUN_DIR/doc2fhir_dev.jsonl" || echo "run stopped early (exit $?); partial results kept"
echo "== score"
"$PY" eval-data/score_doc2fhir.py --set dev --pred "$RUN_DIR/doc2fhir_dev.jsonl" --only-predicted --out "$RUN_DIR/scores.json"
