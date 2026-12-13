#!/usr/bin/env bash
# Run inside the Studio right after it boots on a GPU machine. Second cap, next to the
# laptop's gpu_guard.sh: at boot time + cap this Studio switches itself back to CPU
# (or stops, if the switch fails), even if the laptop has lost its connection.
#   bash ai/studio/self_cap.sh --minutes 45 --usd 3 --price-per-hour P
# The clock starts at machine boot, so start-up already counts. Prints the seconds left,
# minus a 5 minute margin, to pass as SESSION_TIMEOUT_S to smoke_doc2fhir.sh.
set -euo pipefail
MINUTES="" USD="" PRICE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --minutes) MINUTES="$2"; shift 2 ;;
    --usd) USD="$2"; shift 2 ;;
    --price-per-hour) PRICE="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
[[ -n "$MINUTES" && -n "$USD" && -n "$PRICE" ]] || { echo "need --minutes, --usd and --price-per-hour" >&2; exit 2; }
nvidia-smi -L >/dev/null 2>&1 || { echo "no GPU here: nothing to cap" >&2; exit 3; }

CAP_S=$(python3 -c "print(int(min(float('$MINUTES') * 60, float('$USD') / float('$PRICE') * 3600)))")
UP_S=$(cut -d. -f1 /proc/uptime)
LEFT_S=$(( CAP_S - UP_S ))
(( LEFT_S > 900 )) || { echo "only ${LEFT_S}s left of the ${CAP_S}s cap: switching back now" >&2; LEFT_S=0; }
LOG="$HOME/cfi/self_cap.log"
AI="$(cd "$(dirname "$0")/.." && pwd)"
echo "$(date -Is) cap ${CAP_S}s, machine up ${UP_S}s, switch to CPU in ${LEFT_S}s" | tee -a "$LOG"
nohup bash -c "
  sleep $LEFT_S
  echo \"\$(date -Is) cap reached: switching to CPU\" >> '$LOG'
  (cd '$AI' && python3 -m ops.notify --priority high 'Studio' 'GPU cap reached: switching to CPU') >> '$LOG' 2>&1
  python3 -c 'from lightning_sdk import Studio, Machine; Studio().switch_machine(Machine.CPU)' >> '$LOG' 2>&1 \
    || python3 -c 'from lightning_sdk import Studio; Studio().stop()' >> '$LOG' 2>&1
" > /dev/null 2>&1 &
echo "watchdog pid $!"
echo "SESSION_TIMEOUT_S=$(( LEFT_S > 300 ? LEFT_S - 300 : 0 ))"
