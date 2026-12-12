#!/usr/bin/env bash
# LR-S04: download a profile's models on the CPU machine (pinned, sha256-checked, disk-checked).
#   bash ai/studio/download_models.sh <profile> [--dry-run|--delete]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
# shellcheck source=pins.env
source "$HERE/pins.env"
# Not ${HF_HOME:-...}: Lightning presets HF_HOME to ~/.cache/huggingface; weights live in CFI_HOME.
export HF_HOME="${CFI_HF_HOME:-$CFI_HOME/hf}" CFI_HOME
export HF_HUB_DISABLE_TELEMETRY=1
PY="$CFI_HOME/venvs/app/bin/python"
[[ -x "$PY" ]] || { echo "run ai/studio/setup_studio.sh first ($PY missing)" >&2; exit 1; }
cd "$REPO/ai"
exec "$PY" -m runner.download "$@"
