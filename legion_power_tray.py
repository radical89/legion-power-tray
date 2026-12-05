#!/usr/bin/env python3
"""legion-power-tray — power-state tray for Lenovo Legion laptops on Linux: platform profile (incl. the hidden
Extreme mode), dGPU state, GPU clock lock and a one-click Gaming mode. https://github.com/radical89/legion-power-tray"""

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QActionGroup, QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

# Everything on the 2 s timer is a plain sysfs read. GPU queries (nvidia-smi / NVML) stall the whole machine ~4-5 ms
# on this driver (open-gpu-kernel-modules#1248) and can wake the GPU, so they only run when the user asks.
POLL_MS = 2_000
POLL_DISPLAY_MS = 5_000   # refresh rate via kscreen-doctor: a subprocess, but never touches the GPU

PROFILE_FILE = Path("/sys/firmware/acpi/platform_profile")
SUPPLY_DIR = Path("/sys/class/power_supply")
MMIO_DIR = Path("/sys/class/powercap/intel-rapl-mmio:0")
HWMON_DIR = Path("/sys/class/hwmon")
STATE_DIR = Path("/run/legion-power")            # clocks-locked marker, written by legion-ctl (root)
PRIOR_FILE = Path.home() / ".local/state/legion-power-tray/prior-profile"   # profile to restore after Gaming mode
LEGION_CTL = "/usr/local/bin/legion-ctl"
LLM_UNIT = ""   # systemd --user unit Gaming mode stops to free VRAM (--llm-unit, e.g. llama-server.service)
FIRMWARE_CAP_W = 30   # what firmware boots the CPU limit at; seeing it on AC means legion-power-profile isn't working

ICON_SIZE = 64
COLOR_ERROR = QColor("#888888")
COLOR_GPU_DOT = QColor("#00E676")
COLOR_LOCK = QColor("#FFC107")


@dataclass(frozen=True)
class ProfileStyle:
    label: str
    color: str
    glyph: str
    dark_glyph: bool = False   # dark text on a light background


# colours follow the keyboard/power LED so the icon and the laptop agree
PROFILES = {
    "low-power": ProfileStyle("Quiet", "#2979FF", "Q"),
    "balanced": ProfileStyle("Balanced", "#DCDCDC", "B", dark_glyph=True),
    "performance": ProfileStyle("Performance", "#E53935", "P"),
    "max-power": ProfileStyle("Extreme", "#9C27B0", "E"),
    "custom": ProfileStyle("Custom", "#FF9800", "C"),
}
MENU_PROFILES = ["low-power", "balanced", "performance", "max-power"]


# ---------- sysfs readers (cheap, never touch the GPU) ----------

def read_text(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def read_power_state(pci_address: str, sysfs_base: str = "/sys/bus/pci/devices") -> str:
    """Read GPU power state from sysfs. Returns 'D3cold', 'D0', etc., or 'error'."""
    return read_text(Path(sysfs_base) / pci_address / "power_state") or "error"


def find_nvidia_pci_address(sysfs_base: str = "/sys/bus/pci/devices") -> str | None:
    """Scan sysfs for an NVIDIA display device (VGA 0x0300 or 3D controller 0x0302). Returns its PCI address or None."""
    for dev in sorted(Path(sysfs_base).iterdir()):
        try:
            vendor = (dev / "vendor").read_text().strip()
            cls = (dev / "class").read_text().strip()
            if vendor == "0x10de" and cls.startswith(("0x0300", "0x0302")):
                return dev.name
        except (FileNotFoundError, PermissionError):
            continue
    return None


def on_battery(supply_dir: Path = SUPPLY_DIR) -> bool:
    """True only if a mains supply exists and none is online (same rule as legion-power-profile)."""
    mains = [d for d in sorted(supply_dir.glob("*")) if read_text(d / "type") == "Mains"]
    return bool(mains) and not any(read_text(d / "online") == "1" for d in mains)


def read_cpu_limits(mmio_dir: Path = MMIO_DIR) -> tuple[int, int] | None:
    """Long- and short-term CPU power limits in whole watts, or None."""
    vals = [read_text(mmio_dir / f"constraint_{i}_power_limit_uw") for i in (0, 1)]
    if not all(v and v.isdigit() for v in vals):
        return None
    return round(int(vals[0]) / 1e6), round(int(vals[1]) / 1e6)


def _hwmon(name: str, hwmon_dir: Path) -> Path | None:
    return next((d for d in sorted(hwmon_dir.glob("hwmon*")) if read_text(d / "name") == name), None)


def read_cpu_temp(hwmon_dir: Path = HWMON_DIR) -> int | None:
    """CPU package temperature in °C from coretemp, or None."""
    d = _hwmon("coretemp", hwmon_dir)
    if not d:
        return None
    for label in sorted(d.glob("temp*_label")):
        if read_text(label) == "Package id 0":
            val = read_text(label.with_name(label.name.replace("_label", "_input")))
            return int(val) // 1000 if val and val.isdigit() else None
    return None


def read_fans(hwmon_dir: Path = HWMON_DIR) -> list[int]:
    """Fan speeds in rpm from the Lenovo WMI driver, or [] if it isn't there."""
    d = _hwmon("lenovo_wmi_other", hwmon_dir)
    if not d:
        return []
    vals = [read_text(f) for f in sorted(d.glob("fan*_input"))]
    return [int(v) for v in vals if v and v.isdigit()]


@dataclass
class Status:
    profile: str | None
    gpu: str                      # 'D3cold', 'D0', ..., 'error'
    locked: bool
    battery: bool
    cpu_limits: tuple[int, int] | None
    cpu_temp: int | None
    fans: list[int]

    @property
    def gpu_awake(self) -> bool:
        return self.gpu not in ("D3cold", "error")

    @property
    def gaming(self) -> bool:
        return self.locked and self.profile == "max-power"

    def key(self) -> tuple:
        """What the icon depends on: redraw only when this changes."""
        return (self.profile, self.gpu_awake, self.locked)


def read_status(pci_address: str, profile_file: Path = PROFILE_FILE, state_dir: Path = STATE_DIR,
                supply_dir: Path = SUPPLY_DIR, mmio_dir: Path = MMIO_DIR, hwmon_dir: Path = HWMON_DIR,
                pci_base: str = "/sys/bus/pci/devices") -> Status:
    return Status(
        profile=read_text(profile_file),
        gpu=read_power_state(pci_address, pci_base),
        locked=(state_dir / "clocks-locked").exists(),
        battery=on_battery(supply_dir),
        cpu_limits=read_cpu_limits(mmio_dir),
        cpu_temp=read_cpu_temp(hwmon_dir),
        fans=read_fans(hwmon_dir),
    )


# ---------- on-demand reads (subprocess) ----------

def read_power_draw() -> float | None:
    """nvidia-smi power draw in watts, or None. Stalls the whole machine once: run on demand only."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
        )
        val = result.stdout.strip().split("\n")[0].strip()
        if not val or val == "[N/A]":
            return None
        return float(val)
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def read_refresh_rate() -> float | None:
    """Query KScreen for the active output's refresh rate in Hz. None on any failure.

    Prefers the internal panel when several outputs are enabled, since that is what
    the Fn+R refresh-rate toggle acts on.
    """
    try:
        result = subprocess.run(
            ["kscreen-doctor", "-j"],
            capture_output=True, text=True, timeout=2,
        )
        outputs = json.loads(result.stdout).get("outputs", [])
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    enabled = [out for out in outputs if out.get("enabled")]
    if not enabled:
        return None
    panel = next(
        (out for out in enabled if str(out.get("name", "")).startswith("eDP")),
        enabled[0],
    )
    current_id = str(panel.get("currentModeId"))
    for mode in panel.get("modes", []):
        if str(mode.get("id")) == current_id:
            rate = mode.get("refreshRate")
            return float(rate) if rate else None
    return None


# ---------- actions (root via legion-ctl + a narrow sudoers rule) ----------

C_LOCALE = {**os.environ, "LC_ALL": "C"}   # error text is matched below, so keep it English

def legion_ctl(*args: str) -> str | None:
    """Run `sudo -n legion-ctl <args>`. Returns None on success, else a short reason."""
    try:
        result = subprocess.run(["sudo", "-n", LEGION_CTL, *args], capture_output=True, text=True, timeout=15,
                                env=C_LOCALE)
    except (subprocess.SubprocessError, OSError) as exc:
        return f"legion-ctl {' '.join(args)}: {exc}"
    if result.returncode == 0:
        return None
    reason = (result.stderr.strip().splitlines() or ["failed"])[-1]
    if "password" in reason or "not allowed" in reason:
        reason += " (is /etc/sudoers.d/legion-ctl installed?)"
    return reason


def stop_llama() -> str | None:
    """Stop the local LLM server (LLM_UNIT) to free VRAM. No unit configured, or a missing unit, is not an error."""
    if not LLM_UNIT:
        return None
    try:
        result = subprocess.run(["systemctl", "--user", "stop", "--", LLM_UNIT], capture_output=True, text=True,
                                timeout=30, env=C_LOCALE)
    except (subprocess.SubprocessError, OSError) as exc:
        return f"stop {LLM_UNIT}: {exc}"
    if result.returncode in (0, 5) or "not loaded" in result.stderr:   # 5 = unit not loaded
        return None
    return f"stop {LLM_UNIT}: {result.stderr.strip() or 'failed'}"


def enter_gaming(current_profile: str | None, prior_file: Path = PRIOR_FILE, supply_dir: Path = SUPPLY_DIR) -> list[str]:
    """Stop the LLM server, set max-power, lock GPU clocks, stopping at the first failure. Remembers the profile to come
    back to. If the clock lock fails, the profile is put back, so a failed attempt leaves nothing half-on."""
    if on_battery(supply_dir):
        return ["Gaming mode is not available on battery"]   # before anything is stopped
    try:
        if current_profile in MENU_PROFILES and current_profile != "max-power":
            prior_file.parent.mkdir(parents=True, exist_ok=True)
            prior_file.write_text(current_profile + "\n")
        elif current_profile != "max-power":   # custom/unknown: don't restore a stale profile from an old session
            prior_file.unlink(missing_ok=True)
    except OSError as exc:
        return [f"cannot save the current profile: {exc}"]
    for step in (stop_llama, lambda: legion_ctl("profile", "max-power")):
        if err := step():
            return [err]
    if err := legion_ctl("clocks", "lock"):
        errors = [err]
        if current_profile != "max-power":   # custom/unknown can't be set from here: performance, as leave_gaming does
            back_to = current_profile if current_profile in MENU_PROFILES else "performance"
            if back := legion_ctl("profile", back_to):
                errors.append(back)
        return errors
    return []


def leave_gaming(prior_file: Path = PRIOR_FILE) -> list[str]:
    """Unlock GPU clocks and go back to the remembered profile (performance if none). The LLM server stays off."""
    prior = read_text(prior_file)
    prior = prior if prior in MENU_PROFILES and prior != "max-power" else "performance"
    errs = [err for err in (legion_ctl("clocks", "unlock"), legion_ctl("profile", prior)) if err]
    prior_file.unlink(missing_ok=True)   # used once: a later session must not restore this one's profile
    return list(dict.fromkeys(errs))


# ---------- drawing ----------

def make_icon(status: Status) -> QIcon:
    """64×64 icon: background = platform profile (LED colour), letter = profile (G in Gaming mode),
    gold border = GPU clocks locked, green dot = dGPU awake."""
    style = PROFILES.get(status.profile or "")
    pixmap = QPixmap(ICON_SIZE, ICON_SIZE)
    pixmap.fill(QColor(0, 0, 0, 0))
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(style.color) if style else COLOR_ERROR)
    if status.locked:
        p.setPen(QPen(COLOR_LOCK, 8))
        p.drawRoundedRect(4, 4, ICON_SIZE - 8, ICON_SIZE - 8, 12, 12)
    else:
        p.setPen(QColor(0, 0, 0, 60))
        p.drawRoundedRect(2, 2, ICON_SIZE - 4, ICON_SIZE - 4, 12, 12)
    font = QFont()
    font.setPixelSize(42)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("#202020") if style and style.dark_glyph else QColor("white"))
    glyph = "G" if status.gaming else (style.glyph if style else "?")
    p.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    if status.gpu_awake:
        p.setPen(QPen(QColor("#1B1B1B"), 3))
        p.setBrush(COLOR_GPU_DOT)
        p.drawEllipse(ICON_SIZE - 28, ICON_SIZE - 28, 26, 26)
    p.end()
    return QIcon(pixmap)


def status_lines(status: Status, refresh_hz: float | None) -> list[str]:
    """Plain-text status, used for the tooltip and the menu header."""
    style = PROFILES.get(status.profile or "")
    name = style.label if style else (status.profile or "unknown")
    lines = [f"Legion · {name}{' · Gaming mode' if status.gaming else ''} · {'battery' if status.battery else 'AC'}"]
    cpu = []
    if status.cpu_limits:
        w1, w2 = status.cpu_limits
        cpu.append(f"CPU limit {w1}/{w2} W")
        if not status.battery and w2 <= FIRMWARE_CAP_W and status.profile in MENU_PROFILES:
            cpu.append("⚠ firmware cap: is legion-power-profile running?")
    if status.cpu_temp is not None:
        cpu.append(f"{status.cpu_temp} °C")
    if status.fans:
        cpu.append("fans " + "/".join(str(f) for f in status.fans) + " rpm")
    if cpu:
        lines.append(" · ".join(cpu))
    gpu = {"D3cold": "off (D3cold)", "error": "not found"}.get(status.gpu, f"awake ({status.gpu})")
    lines.append(f"GPU {gpu} · clocks {'LOCKED' if status.locked else 'unlocked'}")
    if refresh_hz:
        lines.append(f"Display {round(refresh_hz)} Hz")
    return lines


# ---------- tray ----------

class PowerTray:
    def __init__(self, pci_address: str) -> None:
        self.pci_address = pci_address
        self.status = read_status(pci_address)
        self.refresh_hz = read_refresh_rate()
        self._icon_key: tuple | None = None
        self.app = QApplication.instance() or QApplication(sys.argv)
        self.app.setQuitOnLastWindowClosed(False)
        self.tray = QSystemTrayIcon()
        self.menu = QMenu()
        # QMenu.clear() deletes actions but not a group parented to the menu: keep exactly one, or radio items pile up
        self.profile_group = QActionGroup(self.menu)
        self.profile_group.setExclusive(True)
        self.menu.aboutToShow.connect(self._rebuild_menu)
        self.tray.setContextMenu(self.menu)
        self.timer = QTimer()
        self.timer.timeout.connect(self._poll)
        self.timer.start(POLL_MS)
        self.display_timer = QTimer()
        self.display_timer.timeout.connect(self._poll_display)
        self.display_timer.start(POLL_DISPLAY_MS)
        self._render()
        self.tray.show()   # after the first icon is set

    def _refresh(self) -> None:
        """Every status read goes through here, so a Gaming mode ended outside the menu is always noticed."""
        was_gaming = self.status.gaming
        self.status = read_status(self.pci_address)
        # ended by Fn+Q or unplugging: forget its saved profile (not on an unreadable tick: profile None)
        if was_gaming and not self.status.gaming and self.status.profile is not None:
            try:
                PRIOR_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    def _poll(self) -> None:
        self._refresh()
        self._render()

    def _poll_display(self) -> None:
        self.refresh_hz = read_refresh_rate()
        self._render()

    def _render(self) -> None:
        if self.status.key() != self._icon_key:
            self.tray.setIcon(make_icon(self.status))
            self._icon_key = self.status.key()
        self.tray.setToolTip("\n".join(status_lines(self.status, self.refresh_hz)))

    def _notify(self, title: str, errors: list[str], ok_msg: str) -> None:
        if errors:
            self.tray.showMessage(title, "\n".join(errors), QSystemTrayIcon.MessageIcon.Warning, 8000)
        else:
            self.tray.showMessage(title, ok_msg, QSystemTrayIcon.MessageIcon.Information, 3000)
        self._poll()

    def _rebuild_menu(self) -> None:
        self._refresh()
        self.refresh_hz = read_refresh_rate()
        st = self.status
        self.menu.clear()
        for line in status_lines(st, self.refresh_hz):
            self.menu.addAction(line).setEnabled(False)
        self.menu.addSeparator()

        steps = ("stop AI server · " if LLM_UNIT else "") + "Extreme · lock GPU clocks"
        gaming = self.menu.addAction(f"Gaming mode ({steps})")
        gaming.setCheckable(True)
        gaming.setChecked(st.gaming)
        gaming.setEnabled(st.gaming or not st.battery)
        gaming.triggered.connect(self._on_gaming)
        self.menu.addSeparator()

        for prof in MENU_PROFILES:
            act = self.menu.addAction(PROFILES[prof].label)
            act.setCheckable(True)
            act.setChecked(st.profile == prof)
            act.setEnabled(not (prof == "max-power" and st.battery))
            act.setActionGroup(self.profile_group)
            act.triggered.connect(lambda _=False, prof=prof: self._on_profile(prof))
        self.menu.addSeparator()

        lock = self.menu.addAction("Lock GPU clocks (anti-stutter)")
        lock.setCheckable(True)
        lock.setChecked(st.locked)
        lock.setEnabled(st.locked or not st.battery)
        lock.triggered.connect(self._on_lock)
        draw = self.menu.addAction("Check GPU power draw now")
        draw.setEnabled(st.gpu_awake)
        draw.triggered.connect(self._on_check_draw)
        self.menu.addSeparator()
        self.menu.addAction("Quit", self.app.quit)

    def _on_gaming(self, checked: bool) -> None:
        if checked:
            done = ("AI server stopped, " if LLM_UNIT else "") + "Extreme, GPU clocks locked"
            self._notify("Gaming mode", enter_gaming(self.status.profile), f"On: {done}")
        else:
            self._notify("Gaming mode", leave_gaming(), "Off: GPU clocks unlocked, previous profile restored")

    def _on_profile(self, prof: str) -> None:
        self._refresh()   # the menu may have been open a while (Fn+Q, unplug)
        # the clock lock is for gaming: picking any other profile from the menu ends it too
        unlock = self.status.locked and prof != "max-power"
        if prof == self.status.profile and not unlock:   # clicking the checked item still fires; nothing to do
            return
        # unlock first (as leave_gaming does), so the service doesn't also see "left max-power" and unlock in parallel
        errs = [e for e in (legion_ctl("clocks", "unlock") if unlock else None,
                            legion_ctl("profile", prof) if prof != self.status.profile else None) if e]
        if unlock:
            PRIOR_FILE.unlink(missing_ok=True)   # Gaming mode ended here, not via leave_gaming
        self._notify("Power profile", list(dict.fromkeys(errs)),   # one cause (e.g. sudoers) fails both: show it once
                     PROFILES[prof].label + (", GPU clocks unlocked" if unlock else ""))

    def _on_lock(self, checked: bool) -> None:
        err = legion_ctl("clocks", "lock" if checked else "unlock")
        msg = "Locked (clocks set in /etc/default/legion-power)" if checked else "Unlocked"
        self._notify("GPU clocks", [err] if err else [], msg)

    def _on_check_draw(self) -> None:
        if read_power_state(self.pci_address) == "D3cold":   # slept since the menu opened: don't wake it to read it
            self.tray.showMessage("GPU power draw", "GPU is off (D3cold)", QSystemTrayIcon.MessageIcon.Information, 4000)
            return
        watts = read_power_draw()
        text = f"{watts:.1f} W" if watts is not None else "could not read"
        self.tray.showMessage("GPU power draw", text, QSystemTrayIcon.MessageIcon.Information, 4000)

    def run(self) -> int:
        return self.app.exec()


def main() -> None:
    global LLM_UNIT
    parser = argparse.ArgumentParser(description="Legion power-state system tray indicator")
    parser.add_argument(
        "--pci-address", default=None,
        help="PCI address of the GPU, e.g. 0000:02:00.0 (auto-detected if omitted)",
    )
    parser.add_argument(
        "--llm-unit", default=LLM_UNIT,
        help="systemd --user unit that Gaming mode stops to free VRAM, e.g. llama-server.service (default: none)",
    )
    args = parser.parse_args()
    LLM_UNIT = args.llm_unit.strip()

    pci_address = args.pci_address or find_nvidia_pci_address()
    if not pci_address:
        print("Error: could not find an NVIDIA GPU. Use --pci-address.", file=sys.stderr)
        sys.exit(1)

    tray = PowerTray(pci_address)
    sys.exit(tray.run())


if __name__ == "__main__":
    main()
