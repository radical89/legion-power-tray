#!/usr/bin/env bash
# Remove the tray for the current user. The root side has its own: sudo ./uninstall-root.sh
set -euo pipefail
[ $# = 0 ] || { echo "usage: ./uninstall.sh (no options)" >&2; exit 2; }
[ "$EUID" != 0 ] || { echo "Run ./uninstall.sh as your normal user, not with sudo." >&2; exit 1; }
systemctl --user disable --now legion-power-tray.service 2>/dev/null || true
rm -f "$HOME/.local/bin/legion-power-tray" "$HOME/.config/systemd/user/legion-power-tray.service"
rm -rf "$HOME/.config/systemd/user/legion-power-tray.service.d"
rm -rf "$HOME/.local/state/legion-power-tray"
systemctl --user daemon-reload
echo "Tray uninstalled."
