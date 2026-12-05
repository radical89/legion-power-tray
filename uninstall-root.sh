#!/usr/bin/bash
# Remove the root side of legion-power-tray: sudo ./uninstall-root.sh [--purge]   (--purge also deletes the config)
set -euo pipefail
purge=0
case "${1:-}" in "") ;; --purge) purge=1 ;; *) echo "usage: sudo ./uninstall-root.sh [--purge]" >&2; exit 2 ;; esac
[ "$EUID" = 0 ] || { echo "Run with sudo: sudo ./uninstall-root.sh" >&2; exit 1; }
# leave the GPU unlocked: nothing would show or undo the lock once the helper is gone
[ -e /run/legion-power/clocks-locked ] && [ -x /usr/local/bin/legion-ctl ] && /usr/local/bin/legion-ctl clocks unlock || true
if [ -e /etc/systemd/system/legion-power-profile.service ]; then
  systemctl disable --now legion-power-profile.service || true
  rm -f /etc/systemd/system/legion-power-profile.service
  systemctl daemon-reload
  echo "Removed legion-power-profile: the CPU limit returns to the firmware default (30 W on affected models) at the next boot."
fi
rm -f /usr/local/bin/legion-ctl /usr/local/bin/legion-power-profile /etc/sudoers.d/legion-ctl
rm -rf /run/legion-power
[ $purge = 1 ] && rm -f /etc/default/legion-power
echo "Root side removed."
