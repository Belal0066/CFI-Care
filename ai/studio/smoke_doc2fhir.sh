#!/usr/bin/env bash
# DOC2FHIR smoke on a GPU machine: N dev reports through the real stack of one profile.
#   bash ai/studio/smoke_doc2fhir.sh [profile=doc2fhir_smoke_small_gpu] [reports=5]
# Env: SESSION_TIMEOUT_S = hard cap for the whole GPU session (start-up + run + scoring), default 2400;
#      gpu_guard.sh prints the value to use. GPU_PRICE_PER_HOUR (for the cost line).
#      TOPUP="scan_noisy,photo:4" also runs the first 4 dev reports that have those conditions,
#      in the same session (no second start-up), into the same results file.
#      CONDITIONS="scan_noisy,photo" restricts the main run to those conditions (the first N
#      dev reports that have them), to spend a session on what is not measured yet.
#      DETACH=1 re-runs this script in its own session (setsid), so it survives the shell or
#      Claude process that started it; the log goes to $CFI_HOME/runs/latest-smoke.log.
# Always: brings everything down on exit (also on Ctrl-C or timeout) and checks the GPU is released.
# Resume: by default an unfinished run with the same profile, set, reports and conditions is
#      continued in its own folder (finished items are skipped). FRESH=1 starts a new folder.
#      Leftover processes from earlier runs are stopped first, and busy ports stop the start.
# Status: $RUN_DIR/status.json (phase, done/total, rate, ETA, cost) and the link $CFI_HOME/runs/latest;
#      phone pushes (ai/ops/notify.py) at 25/50/75% and on finished, stopped or failed.
# Output: $CFI_HOME/runs/<run_id>/{manifest.json,gpu.csv,logs/,doc2fhir_dev.jsonl,scores.json,summary.json}
set -euo pipefail
if [[ "${DETACH:-0}" == "1" ]]; then
  log="${CFI_HOME:-$HOME/cfi}/runs/latest-smoke.log"; mkdir -p "$(dirname "$log")"
  DETACH=0 setsid nohup bash "$0" "$@" > "$log" 2>&1 < /dev/null &
  echo "detached (pid $!), log: $log"; exit 0
fi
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
SET="${SET:-dev}"   # dev, test_primary or test_generalisation
cd "$REPO/ai"
mkdir -p "$CFI_HOME/runs"
echo "== stale processes from earlier runs"
"$PY" -m runner.session cleanup || true
KEY=(--profile "$PROFILE" --set "$SET" --reports "$REPORTS" --conditions "${CONDITIONS:-}")
RUN_DIR=""
[[ "${FRESH:-0}" == "1" ]] || RUN_DIR="$("$PY" -m runner.runs pick --runs "$CFI_HOME/runs" "${KEY[@]}")"
if [[ -n "$RUN_DIR" ]]; then
  echo "== resuming $RUN_DIR ($(cat "$RUN_DIR/doc2fhir_dev.jsonl" 2>/dev/null | wc -l) items already written)"
  [[ -f "$RUN_DIR/manifest.json" ]] && mv "$RUN_DIR/manifest.json" "$RUN_DIR/manifest.$(date -u +%Y%m%dT%H%M%SZ).json"
else
  RUN_DIR="$CFI_HOME/runs/$(date -u +%Y%m%dT%H%M%SZ)-$PROFILE-$SET$REPORTS"
  mkdir -p "$RUN_DIR"
fi
"$PY" -m runner.runs key "$RUN_DIR" "${KEY[@]}"
ln -sfn "$RUN_DIR" "$CFI_HOME/runs/latest"
STATUS="$RUN_DIR/status.json"
CUT=0   # 1 when the item run was cut short (cap or Ctrl-C)
st() { python3 -m ops.jobstatus "$STATUS" --job doc2fhir "$@" > /dev/null 2>&1 || true; }
st --phase starting --new-session --note "$SET, $REPORTS reports${CONDITIONS:+, $CONDITIONS}"

cleanup() {
  local code=$?
  if (( code == 0 && CUT == 0 )); then st --phase finished
  elif (( code == 0 || code == 130 )); then st --phase stopped
  else st --phase failed --error "exit $code"; fi
  echo "== down (exit $code)"
  "$PY" -m runner.session down --run-dir "$RUN_DIR" || echo "WARNING: GPU not released, see $RUN_DIR/manifest.json"
  [[ -f "$RUN_DIR/doc2fhir_dev.jsonl" && -f "$RUN_DIR/manifest.json" ]] && \
    "$PY" eval-data/summarize_run.py "$RUN_DIR" > /dev/null && echo "summary: $RUN_DIR/summary.json"
  exit "$code"
}
trap cleanup EXIT
trap 'echo "interrupted"; exit 130' INT TERM

echo "== files (sha256-checked; no-op when present)"
"$PY" eval-data/fetch_corpus_files.py "$SET"
echo "== up $PROFILE -> $RUN_DIR"
timeout --signal=INT "$(left 240)" "$PY" -m runner.session up "$PROFILE" --run-dir "$RUN_DIR"
python3 -m runner.profile_run "$RUN_DIR" > "$RUN_DIR/profile_run.log" 2>&1 &   # stops with the session
echo "== run $REPORTS $SET reports${CONDITIONS:+ ($CONDITIONS only)} ($(left 180)s left before the cap; 180s kept for scoring and shutdown)"
timeout --signal=INT "$(left 180)" "$PY" eval-data/run_doc2fhir.py --set "$SET" --limit "$REPORTS" ${CONDITIONS:+--conditions "$CONDITIONS"} \
  --out "$RUN_DIR/doc2fhir_dev.jsonl" --status "$STATUS" || { echo "run stopped early (exit $?); partial results kept"; CUT=1; }
if [[ -n "${TOPUP:-}" && "$(left 180)" -gt 60 ]]; then
  echo "== top-up ${TOPUP%%:*}, first ${TOPUP##*:} reports ($(left 180)s left)"
  timeout --signal=INT "$(left 180)" "$PY" eval-data/run_doc2fhir.py --set "$SET" --conditions "${TOPUP%%:*}" \
    --limit "${TOPUP##*:}" --out "$RUN_DIR/doc2fhir_dev.jsonl" || { echo "top-up stopped early (exit $?); partial results kept"; CUT=1; }
fi
echo "== score"
st --phase scoring
"$PY" eval-data/score_doc2fhir.py --set "$SET" --pred "$RUN_DIR/doc2fhir_dev.jsonl" --only-predicted --out "$RUN_DIR/scores.json"
