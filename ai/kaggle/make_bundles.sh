#!/usr/bin/env bash
# Code bundles for kaggle/eval_session.sh, from git objects only (no working-tree files, nothing pushed).
#   baseline.tgz: the frozen system (src, prompts, scripts) at BASE_TAG + the eval harness (eval/) at HARNESS
#                 (decision M-09: a frozen system is measured with the current harness)
#   ragv2.tgz:    everything from RAGV2 (system + harness of the new system)
# Usage: bash ai/kaggle/make_bundles.sh OUT_DIR [BASE_TAG] [HARNESS] [RAGV2]
set -euo pipefail
OUT="$1"; BASE="${2:-rag-baseline-freeze-2026-12-14}"; HARNESS="${3:-ai-eval-v1}"; RAGV2="${4:-rag-v2}"
mkdir -p "$OUT"; T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/b0"
git archive "$BASE" ai/src/ai/src ai/src/ai/prompts ai/src/ai/scripts ai/src/ai/mcps ai/profiles ai/studio | tar -x -C "$T/b0"
git archive "$HARNESS" ai/src/ai/eval ai/eval-data | tar -x -C "$T/b0"
tar -czf "$OUT/baseline.tgz" -C "$T/b0" ai
mkdir -p "$T/r"; git archive "$RAGV2" ai/src/ai ai/profiles ai/studio ai/eval-data ai/kaggle | tar -x -C "$T/r"
tar -czf "$OUT/ragv2.tgz" -C "$T/r" ai
{ echo "baseline system $(git rev-parse --short "$BASE^{commit}") harness $(git rev-parse --short "$HARNESS")";
  echo "ragv2 $(git rev-parse --short "$RAGV2")"; sha256sum "$OUT/baseline.tgz" "$OUT/ragv2.tgz"; } | tee "$OUT/BUNDLES.txt"
