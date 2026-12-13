#!/usr/bin/env bash
# Make every Studio start run ai/studio/on_boot.sh (detached, logged to ~/cfi/boot.log).
#   bash ai/studio/install_boot_hook.sh            # install (idempotent; backs up on_start.sh first)
#   bash ai/studio/install_boot_hook.sh --remove   # take the block out again
set -euo pipefail
HOOK="$HOME/.lightning_studio/on_start.sh"
BOOT="$(cd "$(dirname "$0")" && pwd)/on_boot.sh"
BEGIN="# >>> cfi on_boot (ai/studio/install_boot_hook.sh)"
END="# <<< cfi on_boot"
[[ -f "$HOOK" ]] || { echo "no $HOOK on this machine (not a Lightning Studio?)" >&2; exit 2; }
cp -p "$HOOK" "$HOOK.bak-$(date -u +%Y%m%dT%H%M%SZ)"
awk -v b="$BEGIN" -v e="$END" '$0 == b {skip = 1} !skip {print} $0 == e {skip = 0}' "$HOOK" > "$HOOK.tmp" \
  && cat "$HOOK.tmp" > "$HOOK" && rm "$HOOK.tmp"
if [[ "${1:-}" == "--remove" ]]; then echo "removed from $HOOK"; exit 0; fi
cat >> "$HOOK" <<EOF
$BEGIN
mkdir -p "\$HOME/cfi" && setsid nohup bash "$BOOT" >> "\$HOME/cfi/boot.log" 2>&1 < /dev/null &
$END
EOF
echo "installed in $HOOK -> $BOOT"
