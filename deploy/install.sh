#!/usr/bin/env bash
# Install / re-install lan-share server as a systemd --user service.
# Usage: deploy/install.sh [port] [data-dir]
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-8090}"
DATA="${2:-$REPO/data}"
PYTHON="${PYTHON:-/usr/bin/python3}"; [ -x "$PYTHON" ] || PYTHON="$(command -v python3)"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$UNIT_DIR/lan-share.service"

mkdir -p "$DATA" "$UNIT_DIR"

sed -e "s|%REPO%|$REPO|g" \
    -e "s|%PYTHON%|$PYTHON|g" \
    -e "s|%PORT%|$PORT|g" \
    -e "s|%DATA%|$DATA|g" \
    "$REPO/deploy/lan-share.service.in" > "$UNIT"

# Linger so the user service starts without an open login session.
if command -v loginctl >/dev/null 2>&1; then
  loginctl enable-linger "$USER" 2>/dev/null || true
fi

systemctl --user daemon-reload
systemctl --user enable --now lan-share.service
sleep 1
systemctl --user --no-pager --lines=5 status lan-share.service || true

echo
echo "lan-share server installed on 0.0.0.0:$PORT (data: $DATA)"
echo "If LAN devices cannot connect while this host can, open the Windows side:"
echo "  (admin PowerShell) New-NetFirewallHyperVRule -Name 'LanShare $PORT' -DisplayName 'LanShare $PORT' -Direction Inbound -Action Allow -LocalPorts $PORT"
echo "  (admin PowerShell) New-NetFirewallRule -DisplayName 'LanShare $PORT TCP' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $PORT -Profile Any"
