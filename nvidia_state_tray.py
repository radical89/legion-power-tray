#!/usr/bin/env python3
"""nvidia-state-tray — NVIDIA GPU state indicator for the system tray."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon


def read_power_state(pci_address: str, sysfs_base: str = "/sys/bus/pci/devices") -> str:
    """Read GPU power state from sysfs. Returns 'D3cold', 'D0', etc., or 'error'."""
    path = Path(sysfs_base) / pci_address / "power_state"
    try:
        return path.read_text().strip()
    except (FileNotFoundError, PermissionError):
        return "error"


def find_nvidia_pci_address(sysfs_base: str = "/sys/bus/pci/devices") -> str | None:
    """Scan sysfs for an NVIDIA VGA device. Returns PCI address string or None."""
    devices = Path(sysfs_base)
    for dev in sorted(devices.iterdir()):
        try:
            vendor = (dev / "vendor").read_text().strip()
            cls = (dev / "class").read_text().strip()
            if vendor == "0x10de" and cls.startswith("0x0300"):
                return dev.name
        except (FileNotFoundError, PermissionError):
            continue
    return None


def read_power_draw() -> float | None:
    """Query nvidia-smi for current power draw in watts. Returns None on any failure."""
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


ICON_SIZE = 22
COLOR_COLD = QColor("#4A90D9")    # blue — D3cold / iGPU only
COLOR_ACTIVE = QColor("#4CAF50")  # green — dGPU active
COLOR_ERROR = QColor("#888888")   # grey — path not found

POLL_FAST_MS = 3_000   # GPU is actively working
POLL_IDLE_MS = 15_000  # GPU is off or low-power — give driver room to enter D3cold
IDLE_WATTS_THRESHOLD = 8.0

# Refresh rate lives on its own timer: reading it never touches the GPU, so it
# must not be folded into the GPU poll above, whose idle backoff is what lets the
# driver reach D3cold. Kept short so Fn+R feels responsive.
POLL_DISPLAY_MS = 5_000

# Anti-stutter: GPU clock switches stall the whole machine ~4-5 ms on this
# driver (open-gpu-kernel-modules#1248). Mem-clock switches caused storms on
# 610; with mem pinned, graphics-clock moves still caused them on 620, so the
# toggle pins both while gaming. Needs a sudoers rule:
#   karlos ALL=(root) NOPASSWD: /usr/bin/nvidia-smi -lmc 14001\,14001, /usr/bin/nvidia-smi -rmc, /usr/bin/nvidia-smi -lgc 2400\,2400, /usr/bin/nvidia-smi -rgc
MEM_LOCK_CLOCK_MHZ = 14001
GFX_LOCK_CLOCK_MHZ = 2400  # power limiter holds it ~2310, but steady is what matters

LOCK_ARGS = [
    ["-lmc", f"{MEM_LOCK_CLOCK_MHZ},{MEM_LOCK_CLOCK_MHZ}"],
    ["-lgc", f"{GFX_LOCK_CLOCK_MHZ},{GFX_LOCK_CLOCK_MHZ}"],
]
UNLOCK_ARGS = [["-rmc"], ["-rgc"]]


def _nvidia_smi(args: list[str]) -> bool:
    try:
        result = subprocess.run(
            ["sudo", "-n", "nvidia-smi", *args],
            capture_output=True, text=True, timeout=5,
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def set_clock_lock(enabled: bool) -> bool:
    """Lock (or unlock) the GPU memory + graphics clocks via passwordless sudo.

    Returns True only if every step succeeded. A failed lock is rolled back so
    the GPU is never left half-locked. False means the sudoers rule is missing,
    nvidia-smi failed, or sudo/nvidia-smi is unavailable.
    """
    steps = LOCK_ARGS if enabled else UNLOCK_ARGS
    ok = all([_nvidia_smi(args) for args in steps])  # list: run every step, even after a failure
    if enabled and not ok:
        for args in UNLOCK_ARGS:
            _nvidia_smi(args)
    return ok


def next_poll_ms(state: str, watts: float | None, fast_ms: int = POLL_FAST_MS) -> int:
    """Return the next poll interval based on GPU state.

    Backs off to POLL_IDLE_MS when the GPU is off or drawing low power so the
    NVIDIA driver's idle timer can fire and transition the device to D3cold.
    Frequent nvidia-smi calls reset that timer and prevent the transition.
    """
    if state in ("D3cold", "error"):
        return POLL_IDLE_MS
    if watts is None or watts <= IDLE_WATTS_THRESHOLD:
        return POLL_IDLE_MS
    return fast_ms


def make_icon(color: QColor, label: str = "", sublabel: str = "") -> QIcon:
    """Draw a 22×22 rounded-rect icon in the given colour with optional white text.

    Given both label and sublabel the two are stacked (upper and lower half); a
    lone label is centred, matching the single-value look.
    """
    pixmap = QPixmap(ICON_SIZE, ICON_SIZE)
    pixmap.fill(QColor(0, 0, 0, 0))  # transparent background
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(color)
    painter.setPen(QColor(0, 0, 0, 60))
    painter.drawRoundedRect(1, 1, ICON_SIZE - 2, ICON_SIZE - 2, 4, 4)
    if label or sublabel:
        painter.setPen(QColor("white"))
        font = QFont()
        font.setPixelSize(8)
        font.setBold(True)
        painter.setFont(font)
        rect = pixmap.rect()
        if label and sublabel:
            half = rect.height() // 2
            painter.drawText(
                rect.adjusted(0, 1, 0, -half + 1), Qt.AlignmentFlag.AlignCenter, label
            )
            painter.drawText(
                rect.adjusted(0, half - 1, 0, -1), Qt.AlignmentFlag.AlignCenter, sublabel
            )
        else:
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label or sublabel)
    painter.end()
    return QIcon(pixmap)


class GpuStateTray:
    def __init__(self, pci_address: str, interval_ms: int = POLL_FAST_MS) -> None:
        self.pci_address = pci_address
        self.fast_ms = interval_ms
        self.state = "error"
        self.watts: float | None = None
        self.refresh_hz: float | None = None
        self.app = QApplication.instance() or QApplication(sys.argv)
        self.app.setQuitOnLastWindowClosed(False)
        self.tray = QSystemTrayIcon()
        menu = QMenu()
        self.lock_action = menu.addAction("Lock GPU clocks (anti-stutter)")
        self.lock_action.setCheckable(True)
        self.lock_action.triggered.connect(self._on_lock_toggled)
        menu.addSeparator()
        menu.addAction("Quit", self.app.quit)
        self.tray.setContextMenu(menu)
        self.tray.show()
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._poll_gpu)
        self.display_timer = QTimer()
        self.display_timer.timeout.connect(self._poll_display)
        self.display_timer.start(POLL_DISPLAY_MS)
        self.refresh_hz = read_refresh_rate()
        self._poll_gpu()

    def _on_lock_toggled(self, checked: bool) -> None:
        if set_clock_lock(checked):
            msg = (
                f"Locked: mem {MEM_LOCK_CLOCK_MHZ} MHz, graphics {GFX_LOCK_CLOCK_MHZ} MHz"
                if checked else "Unlocked"
            )
            self.tray.showMessage(
                "GPU clocks", msg, QSystemTrayIcon.MessageIcon.Information, 3000,
            )
        else:
            self.lock_action.setChecked(not checked)
            self.tray.showMessage(
                "GPU clocks",
                "nvidia-smi failed — is the sudoers NOPASSWD rule installed? "
                "(see README / header of nvidia_state_tray.py)",
                QSystemTrayIcon.MessageIcon.Warning, 6000,
            )

    def _poll_display(self) -> None:
        """Re-read the refresh rate and redraw. Never touches the GPU."""
        self.refresh_hz = read_refresh_rate()
        self._render()

    def _poll_gpu(self) -> None:
        self.state = read_power_state(self.pci_address)
        self.watts = (
            read_power_draw() if self.state not in ("error", "D3cold") else None
        )
        self._render()
        self.timer.start(next_poll_ms(self.state, self.watts, self.fast_ms))

    def _render(self) -> None:
        """Paint icon and tooltip from the last known GPU and display state."""
        hz_label = f"{round(self.refresh_hz)}" if self.refresh_hz else ""
        hz_text = f"{round(self.refresh_hz)} Hz" if self.refresh_hz else "unknown"
        if self.state == "error":
            icon = make_icon(COLOR_ERROR, "?", hz_label)
            gpu_text = f"sysfs path not found ({self.pci_address})"
        elif self.state == "D3cold":
            icon = make_icon(COLOR_COLD, hz_label)
            gpu_text = "D3cold (powered off)"
        else:
            watts_label = f"{int(self.watts)}W" if self.watts is not None else "?W"
            tooltip_watts = f"{self.watts:.1f} W" if self.watts is not None else "unknown"
            icon = make_icon(COLOR_ACTIVE, watts_label, hz_label)
            gpu_text = f"Active · {tooltip_watts}"
        self.tray.setIcon(icon)
        self.tray.setToolTip(f"RTX 5080 — {gpu_text}\nDisplay — {hz_text}")

    def run(self) -> int:
        return self.app.exec()


def main() -> None:
    parser = argparse.ArgumentParser(description="NVIDIA GPU state system tray indicator")
    parser.add_argument(
        "--pci-address", default=None,
        help="PCI address of the GPU, e.g. 0000:02:00.0 (auto-detected if omitted)",
    )
    parser.add_argument(
        "--interval", type=int, default=3,
        help="Poll interval in seconds (default: 3)",
    )
    args = parser.parse_args()

    pci_address = args.pci_address or find_nvidia_pci_address()
    if not pci_address:
        print("Error: could not find an NVIDIA GPU. Use --pci-address.", file=sys.stderr)
        sys.exit(1)

    tray = GpuStateTray(pci_address, interval_ms=args.interval * 1000)
    sys.exit(tray.run())


if __name__ == "__main__":
    main()
