#!/usr/bin/bash
# Install the root side of legion-power-tray. Run from the repo: sudo ./install-root.sh [--power-service] [--force]
#   always:          /usr/local/bin/legion-ctl, /etc/sudoers.d/legion-ctl (for the user running sudo),
#                    /etc/default/legion-power (only if it doesn't exist yet)
#   --power-service: the legion-power-profile service that lifts the firmware's 30 W CPU cap (see README first)
#   --force:         install on a machine that doesn't identify as a Lenovo Legion
set -euo pipefail
umask 022
PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"   # visudo lives in sbin on Debian/Ubuntu
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
power=0 force=0
for a in "$@"; do
  case $a in --power-service) power=1 ;; --force) force=1 ;; *) echo "unknown option: $a" >&2; exit 2 ;; esac
done
[ "$EUID" = 0 ] || { echo "Run with sudo: sudo ./install-root.sh" >&2; exit 1; }
user=${SUDO_USER:-}
[[ $user =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] && [ "$user" != root ] && getent passwd "$user" >/dev/null \
  || { echo "Run it with sudo from your own account (SUDO_USER='$user')." >&2; exit 1; }

dmi() { cat "/sys/class/dmi/id/$1" 2>/dev/null || true; }
vendor=$(dmi sys_vendor); model="$(dmi product_version) $(dmi product_family)"
echo "Machine: $vendor $model"
if [[ ${vendor,,} != lenovo* || ${model,,} != *legion* ]] && [ $force = 0 ]; then
  echo "This doesn't look like a Lenovo Legion. legion-power-tray is only tested on Legion laptops; use --force to install anyway." >&2
  exit 1
fi
[ -e /sys/firmware/acpi/platform_profile ] || echo "Warning: /sys/firmware/acpi/platform_profile is missing (is lenovo-wmi-gamezone loaded?); profile switching won't work."
command -v visudo >/dev/null || { echo "visudo not found; can't check the sudoers rule safely." >&2; exit 1; }
command -v flock >/dev/null || { echo "flock not found: install util-linux." >&2; exit 1; }

# stage the sudoers rule in /etc/sudoers.d itself (a dotted name sudo ignores): root-owned dir, same filesystem,
# validated before anything is installed, then renamed into place atomically
[ -d /etc/sudoers.d ] || install -d -o root -g root -m 750 /etc/sudoers.d
tmp=$(mktemp /etc/sudoers.d/.legion-ctl.XXXXXX); trap 'rm -f "$tmp"' EXIT
sed "s/@USER@/$user/g" "$here/root/legion-ctl.sudoers.in" > "$tmp"
chown root:root "$tmp"; chmod 440 "$tmp"
visudo -cqf "$tmp" || { echo "The generated sudoers rule failed visudo; nothing installed." >&2; exit 1; }

install -D -o root -g root -m 755 "$here/root/legion-ctl" /usr/local/bin/legion-ctl
if [ -e /etc/default/legion-power ]; then
  echo "Kept your /etc/default/legion-power (compare with root/legion-power.conf for new settings)."
else
  install -D -o root -g root -m 644 "$here/root/legion-power.conf" /etc/default/legion-power
fi

mv -f "$tmp" /etc/sudoers.d/legion-ctl
echo "Installed legion-ctl and the sudoers rule for $user."

if [ $power = 1 ]; then
  mmio=/sys/class/powercap/intel-rapl-mmio:0
  pl1=$(cat $mmio/constraint_0_power_limit_uw 2>/dev/null || true); pl2=$(cat $mmio/constraint_1_power_limit_uw 2>/dev/null || true)
  if [[ $pl1 =~ ^[0-9]+$ && $pl2 =~ ^[0-9]+$ ]]; then
    echo "CPU limit now (RAPL MMIO): $(( pl1 / 1000000 ))/$(( pl2 / 1000000 )) W"
  else
    echo "No usable $mmio here: the service won't set CPU limits, but still undoes Extreme and the clock lock on unplug."
  fi
  install -o root -g root -m 755 "$here/root/legion-power-profile" /usr/local/bin/legion-power-profile
  install -o root -g root -m 644 "$here/root/legion-power-profile.service" /etc/systemd/system/legion-power-profile.service
  systemctl daemon-reload
  systemctl enable legion-power-profile.service
  systemctl restart legion-power-profile.service
  echo "legion-power-profile running. Watch it: journalctl -u legion-power-profile -f"
fi
[ -e /etc/sudoers.d/nvidia-mem-lock ] && echo "Note: /etc/sudoers.d/nvidia-mem-lock (rule for the old nvidia-state-tray) is no longer used; delete it once the new tray works."
exit 0
