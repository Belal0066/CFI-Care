#!/usr/bin/env bash
# Run on the laptop. Puts a Studio on a GPU machine and takes it off again at the cap,
# whatever happens inside the Studio (hang, lost connection, crash).
#   bash ai/studio/gpu_guard.sh --name STUDIO --machine L4 --minutes 45 --usd 3 --price-per-hour P [--dry-run]
# Cap = min(minutes, usd / price * 60). The clock starts when the switch command is sent
# (conservative: start-up counts). At the cap: switch to CPU; if that fails, stop the Studio.
# Prints the in-Studio time budget to pass as SESSION_TIMEOUT_S (cap minus 5 min margin).
set -euo pipefail
NAME="" MACHINE="L4" MINUTES="" USD="" PRICE="" DRY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --machine) MACHINE="$2"; shift 2 ;;
    --minutes) MINUTES="$2"; shift 2 ;;
    --usd) USD="$2"; shift 2 ;;
    --price-per-hour) PRICE="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
[[ -n "$NAME" && -n "$MINUTES" && -n "$USD" && -n "$PRICE" ]] || {
  echo "need --name, --minutes, --usd and --price-per-hour (from the Studio machine picker)" >&2; exit 2; }

CAP_S=$(python3 -c "print(int(min(float('$MINUTES') * 60, float('$USD') / float('$PRICE') * 3600)))")
BUDGET_S=$(( CAP_S - 300 ))
(( BUDGET_S > 600 )) || { echo "cap of ${CAP_S}s leaves under 10 minutes for the run; not starting" >&2; exit 3; }
LOG="${TMPDIR:-/tmp}/gpu_guard-$NAME-$(date +%Y%m%dT%H%M%S).log"
echo "cap: ${CAP_S}s ($(( CAP_S / 60 )) min) = min(${MINUTES} min, \$${USD} at \$${PRICE}/h); in-Studio SESSION_TIMEOUT_S=${BUDGET_S}"
echo "log: $LOG"
run() { if (( DRY )); then echo "DRY: $*"; else "$@"; fi; }

run lightning studio switch --name "$NAME" --machine "$MACHINE"
START=$(date +%s)
echo "$(date -Is) switched $NAME to $MACHINE; back to CPU at $(date -d "@$(( START + CAP_S ))" -Is)" | tee -a "$LOG"
(( DRY )) && { echo "DRY: would sleep ${CAP_S}s then: lightning studio switch --name $NAME --machine CPU"; exit 0; }

nohup bash -c "
  sleep $CAP_S
  echo \"\$(date -Is) cap reached: switching $NAME to CPU\" >> '$LOG'
  if ! lightning studio switch --name '$NAME' --machine CPU >> '$LOG' 2>&1; then
    echo \"\$(date -Is) switch failed: stopping $NAME\" >> '$LOG'
    lightning studio stop --name '$NAME' >> '$LOG' 2>&1
  fi
  echo \"\$(date -Is) guard done\" >> '$LOG'
" > /dev/null 2>&1 &
echo "guard pid $! (kill it only after switching back to CPU yourself)"
