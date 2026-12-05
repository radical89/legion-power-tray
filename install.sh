#!/usr/bin/env bash
# Install the tray for the current user (no root needed). The menu actions also need the root side: sudo ./install-root.sh
# Option: --llm-unit NAME   a systemd --user unit (e.g. llama-server.service) that Gaming mode stops to free VRAM
set -euo pipefail
[ "$EUID" != 0 ] || { echo "Run ./install.sh as your normal user, not with sudo (the root side is install-root.sh)." >&2; exit 1; }
llm=""
while [ $# -gt 0 ]; do
  case $1 in
    --llm-unit) [ -n "${2:-}" ] || { echo "--llm-unit needs a unit name like llama-server.service" >&2; exit 2; }
                llm=$2; shift 2 ;;
    *) echo "unknown option: $1 (usage: ./install.sh [--llm-unit NAME.service])" >&2; exit 2 ;;
  esac
done
[ -z "$llm" ] || [[ $llm =~ ^[A-Za-z0-9_][A-Za-z0-9@._-]*\.service$ ]] || { echo "--llm-unit must be a unit name like llama-server.service" >&2; exit 2; }
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bin="$HOME/.local/bin"; units="$HOME/.config/systemd/user"

python3 -c 'import sys; assert sys.version_info >= (3, 10)' 2>/dev/null || { echo "Needs Python 3.10 or newer." >&2; exit 1; }
python3 -c 'import PyQt6.QtWidgets' 2>/dev/null || {
  echo "PyQt6 is missing: install python-pyqt6 (Arch/CachyOS) or python3-pyqt6 (Debian, Ubuntu, Fedora)." >&2; exit 1; }

# the app used to be called nvidia-state-tray: remove that version so two trays don't run
if [ -e "$units/nvidia-state-tray.service" ] || [ -e "$bin/nvidia-state-tray" ]; then
  systemctl --user disable --now nvidia-state-tray.service 2>/dev/null || true
  rm -f "$units/nvidia-state-tray.service" "$bin/nvidia-state-tray"
  echo "Removed the old nvidia-state-tray."
fi

mkdir -p "$bin" "$units"
install -m 755 "$here/legion_power_tray.py" "$bin/legion-power-tray"
sed "s|^ExecStart=.*|ExecStart=%h/.local/bin/legion-power-tray${llm:+ --llm-unit $llm}|" "$here/legion-power-tray.service" > "$units/legion-power-tray.service"
chmod 644 "$units/legion-power-tray.service"
systemctl --user daemon-reload
systemctl --user enable legion-power-tray.service
systemctl --user restart legion-power-tray.service

echo "Installed: the tray icon should appear within a few seconds."
[ -x /usr/local/bin/legion-ctl ] || echo "Menu actions (profiles, Gaming mode, clock lock) need the root side: sudo ./install-root.sh"
echo "Logs: journalctl --user -u legion-power-tray"
