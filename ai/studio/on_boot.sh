#!/usr/bin/env bash
# Runs at every Studio start (install once with ai/studio/install_boot_hook.sh). On CPU it does nothing.
# On a GPU machine:
#   1. arms the cost cap at once (self_cap.sh), queued job or not;
#   2. runs the queued DOC2FHIR job, if the queue allows this GPU type (resumes an unfinished run);
#   3. afterwards: release (switch to CPU) on a clean end, retry once on a fast failure, and keep the
#      GPU for debugging after a second fast failure (the cap still ends it). Phone push at each step.
# Queue: ~/cfi/queue/doc2fhir.env, shell variables:
#   PROFILE SET REPORTS CONDITIONS MINUTES USD GPUS (space list, e.g. "L4")
# A finished run renames the queue file to doc2fhir.env.done-<time>; a cut run keeps it, so the
# next GPU boot resumes. Log: ~/cfi/boot.log.
# Test hooks (env): CFI_SMOKE_CMD, CFI_CAP_CMD, CFI_SWITCH_CMD, CFI_NVIDIA_SMI, CFI_NO_PULL.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
CFI_HOME="${CFI_HOME:-$HOME/cfi}"
export CFI_HOME
QDIR="$CFI_HOME/queue"
Q="$QDIR/doc2fhir.env"
mkdir -p "$QDIR"
exec 9>"$QDIR/.lock"
flock -n 9 || { echo "$(date -Is) another on_boot is running (pid $(cat "$QDIR/.pid" 2>/dev/null), since $(stat -c %y "$QDIR/.pid" 2>/dev/null | cut -c1-19)): leaving it"; exit 0; }
echo $$ > "$QDIR/.pid"
say() { echo "$(date -Is) $*"; }
push() { (cd "$REPO/ai" && python3 -m ops.notify "$@" > /dev/null 2>&1) || true; }

export PATH="$PATH:/usr/bin:/usr/local/nvidia/bin:/usr/local/cuda/bin"   # boot PATH can be minimal
gpu="$(${CFI_NVIDIA_SMI:-nvidia-smi} --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)"
if [[ -z "$gpu" ]]; then
  if compgen -G "${CFI_DEV_GLOB:-/dev/nvidia[0-9]*}" > /dev/null; then
    say "GPU device present but nvidia-smi gave no name: cannot price or cap it, switching back to CPU"
    push --priority high "Studio" "GPU found but not identified: switching back to CPU"
    ${CFI_SWITCH_CMD:-bash "$HERE/switch_to_cpu.sh"}
    exit 1
  fi
  say "CPU boot: nothing to do"; exit 0
fi
case "$gpu" in
  *L4*) TYPE=L4 PRICE=0.80 ;;
  *T4*) TYPE=T4 PRICE=0.69 ;;
  *)    TYPE="" PRICE="" ;;
esac
say "GPU boot: $gpu"

PROFILE=doc2fhir_smoke_small_gpu SET=dev REPORTS=5 CONDITIONS="" MINUTES=45 USD=3 GPUS="L4 T4"
[[ -f "$Q" ]] && source "$Q"

if [[ -z "$PRICE" ]]; then
  say "no price for '$gpu': cannot cap it, switching back to CPU"
  push --priority high "Studio" "GPU of an unknown type: no price, so switching back to CPU"
  ${CFI_SWITCH_CMD:-bash "$HERE/switch_to_cpu.sh"}
  exit 0
fi
cap_out="$(${CFI_CAP_CMD:-bash "$HERE/self_cap.sh"} --minutes "$MINUTES" --usd "$USD" --price-per-hour "$PRICE")" \
  || { say "cap could not be armed: $cap_out"; push --priority high "Studio" "GPU cap could not be armed: switching back to CPU"
       ${CFI_SWITCH_CMD:-bash "$HERE/switch_to_cpu.sh"}; exit 1; }
say "$cap_out"
budget="$(sed -n 's/^SESSION_TIMEOUT_S=//p' <<< "$cap_out")"
DEADLINE=$(( $(date +%s) + ${budget:-0} ))

if [[ ! -f "$Q" ]]; then
  say "nothing queued"; push "Studio" "$TYPE machine is up; nothing queued (cap armed)"; exit 0
fi
if [[ " $GPUS " != *" $TYPE "* ]]; then
  say "queued job wants '$GPUS', this is $TYPE: not started"
  push "Studio" "$TYPE machine is up; the queued run wants $GPUS, so it was not started (cap armed)"; exit 0
fi
[[ -n "${CFI_NO_PULL:-}" ]] || git -C "$REPO" pull -q --ff-only origin ai-eval-v1 2>&1 \
  || say "git pull failed: using the checked-out code"
push "DOC2FHIR run" "$TYPE machine is up: starting the queued run"

attempt=1
while :; do
  left=$(( DEADLINE - $(date +%s) ))
  (( left > 600 )) || { say "under 10 minutes of budget left: not starting"; break; }
  t0=$(date +%s)
  say "attempt $attempt: $PROFILE $SET $REPORTS ${CONDITIONS:-all conditions}, ${left}s budget"
  SET="$SET" CONDITIONS="$CONDITIONS" SESSION_TIMEOUT_S="$left" GPU_PRICE_PER_HOUR="$PRICE" \
    ${CFI_SMOKE_CMD:-bash "$HERE/smoke_doc2fhir.sh"} "$PROFILE" "$REPORTS"
  code=$?
  elapsed=$(( $(date +%s) - t0 ))
  action="$(cd "$REPO/ai" && python3 -m runner.runs decide --status "$CFI_HOME/runs/latest/status.json" \
            --elapsed-s "$elapsed" --attempt "$attempt" --exit-code "$code" --since "$t0")"
  say "run ended (exit $code, ${elapsed}s): $action"
  case "$action" in
    retry) attempt=2; push "DOC2FHIR run" "failed soon after start; retrying once"; continue ;;
    keep)  push --priority high "DOC2FHIR run" "failed twice soon after start; GPU kept for debugging until the cap"
           exit 1 ;;
    *)     break ;;
  esac
done

phase="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("phase",""))' \
         "$CFI_HOME/runs/latest/status.json" 2>/dev/null)"
[[ "$phase" == "finished" ]] && mv "$Q" "$Q.done-$(date -u +%Y%m%dT%H%M%SZ)" && say "queue entry done"
say "releasing the GPU"
${CFI_SWITCH_CMD:-bash "$HERE/switch_to_cpu.sh"}
