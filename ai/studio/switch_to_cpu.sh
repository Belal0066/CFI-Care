#!/usr/bin/env bash
# Switch this Studio to the CPU machine; stop it if the switch fails. Used by self_cap.sh and on_boot.sh.
#   bash ai/studio/switch_to_cpu.sh            # does it
#   bash ai/studio/switch_to_cpu.sh --check    # only checks that the Lightning SDK can be loaded
# The boot environment's PATH can differ from an SSH shell's, so the Python that has lightning_sdk
# is looked up, not assumed.
set -uo pipefail
sdk_python() {
  local c
  for c in "${CFI_SDK_PYTHON:-}" "$(command -v python3 2>/dev/null)" /home/zeus/miniconda3/envs/cloudspace/bin/python \
           /home/zeus/miniconda3/bin/python3; do
    [[ -n "$c" && -x "$c" ]] && "$c" -c "import lightning_sdk" 2>/dev/null && { echo "$c"; return 0; }
  done
  return 1
}
PY="$(sdk_python)" || { echo "no Python with lightning_sdk found: cannot switch or stop this Studio" >&2; exit 3; }
[[ "${1:-}" == "--check" ]] && { echo "lightning_sdk via $PY"; exit 0; }
echo "$(date -Is) switching to CPU"
"$PY" -c 'from lightning_sdk import Studio, Machine; Studio().switch_machine(Machine.CPU)' \
  || { echo "$(date -Is) switch failed: stopping the Studio"; "$PY" -c 'from lightning_sdk import Studio; Studio().stop()'; }
