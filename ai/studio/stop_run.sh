#!/usr/bin/env bash
# Stop the active DOC2FHIR smoke run cleanly, on the Studio:   bash ai/studio/stop_run.sh [wait_s=300]
# It interrupts the step the smoke script is waiting on (start-up, the item runner or the top-up,
# each run under `timeout --signal=INT`). The smoke script then scores the partial results, brings
# every process down, checks the GPU is released and records phase "stopped"; a later run resumes.
# Why not INT the smoke script itself: bash only runs its trap after the current step ends, and
# INT to its process group did not stop the item runner (seen 2026-12-13).
set -euo pipefail
WAIT_S="${1:-300}"
alive() { local s; s="$(ps -o stat= -p "$1" 2>/dev/null)"; [[ -n "$s" && "$s" != Z* ]]; }   # a zombie has ended
smoke="$(pgrep -f "bash .*smoke_doc2fhir\.sh" | head -1 || true)"
[[ -n "$smoke" ]] || { echo "no smoke run is active"; exit 0; }
step="$(pgrep -P "$smoke" -f "^timeout --signal=INT" | head -1 || true)"
if [[ -n "$step" ]]; then
  echo "interrupting: $(ps -o args= -p "$step" | cut -c1-120)"
  kill -INT "$step"
else
  echo "no capped step running (files or scoring): interrupting the smoke script (pid $smoke)"
  kill -INT "$smoke"
fi
for (( i = 0; i < WAIT_S; i += 5 )); do
  alive "$smoke" || { echo "stopped; partial results scored, processes down"; exit 0; }
  sleep 5
done
echo "still running after ${WAIT_S}s: sending TERM to the smoke script (its trap still brings everything down)"
kill -TERM "$smoke"
