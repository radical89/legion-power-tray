# legion-power-tray

Power control for Lenovo Legion laptops on Linux, in the system tray.

- **Fixes the 30 W CPU cap.** On some Legions the firmware leaves the CPU's power limit at 30 W under Linux, whatever
  Fn+Q says. A Core Ultra 9 275HX then sits at about 1.9 GHz all-core. A small root service sets the limit to match
  the profile you pick (90/110 W in Performance by default, about 3.4 GHz all-core).
- **Shows the power state at a glance**: profile, whether the NVIDIA GPU is asleep, whether the GPU clocks are locked.
- **Reaches Extreme mode.** The firmware has a fourth profile, `max-power`, that Fn+Q never selects. With it the fans
  can reach full speed, which gave about 10 % more GPU throughput under combined CPU and GPU load.
- **One-click Gaming mode**: Extreme plus locked GPU clocks, and back to your previous profile when you're done.
- **Stops GPU stutter.** On current NVIDIA drivers every GPU clock change stalls the whole machine for 4 to 5 ms
  ([open-gpu-kernel-modules#1248]), which shows up as audio crackle and frame hitches. Locking the clocks while
  gaming stops it.
- **Safe on battery**: Extreme and the clock lock are refused on battery, and unplugging while they're on undoes both.

Built and tested on a Legion Pro 7 16IAX10H. Other Legions with the same Lenovo WMI drivers should work; see
[Will it work on my laptop?](#will-it-work-on-my-laptop).

## The icon

| Icon | Meaning |
|---|---|
| Colour + letter | The profile, matching the power-button LED: **Q** blue = Quiet, **B** white = Balanced, **P** red = Performance, **E** purple = Extreme, **C** orange = Custom, **?** grey = can't read |
| **G** on purple | Gaming mode is on (Extreme + GPU clocks locked) |
| Gold border | GPU clocks are locked (unlock when you're done: it raises idle power) |
| Green dot | The NVIDIA GPU is awake. No dot = powered off (D3cold), saving battery |

Hover for details: CPU power limit, CPU temperature, fan speeds, GPU state, clock lock and display refresh rate.
A 30 W CPU limit on AC is flagged, because it means the power service isn't running.

Right-click for the menu:

- **Gaming mode**: switches to Extreme and locks the GPU clocks. Can also stop a local AI server to free GPU memory
  (see [Options](#options)). Turning it off unlocks the clocks and puts back the profile you had before.
- **Quiet / Balanced / Performance / Extreme**: the four profiles. Fn+Q only cycles through the first three. Picking
  anything but Extreme here also unlocks the GPU clocks, since the lock is only for gaming.
- **Lock GPU clocks (anti-stutter)**: the clock lock on its own.
- **Check GPU power draw now**: asks the GPU for its current watts. This is the only thing that talks to the GPU, and
  only when you click it (see [Design](#design)).

Gaming mode shows as on only while both parts are true. Leaving Extreme ends it: Fn+Q can't select Extreme, so
pressing Fn+Q mid-game switches profile and the power service unlocks the clocks within about 2 seconds (the tray
never sees the key, so this needs the service from `--power-service`). A lock you set on its own in another profile
is left alone; to drop it, pick any profile except Extreme from the menu (the current one works too), or untick
**Lock GPU clocks**.

## Will it work on my laptop?

It needs a Lenovo Legion with the mainline Lenovo WMI drivers (`lenovo_wmi_gamezone`, `lenovo_wmi_other`) and an
NVIDIA GPU (the tray won't start without one). The CPU power-limit fix is for Intel CPUs. Check:

```bash
cat /sys/firmware/acpi/platform_profile_choices
# want: low-power balanced performance max-power ...    (no max-power = no Extreme mode)

cat /sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw
# on AC: 30000000 means you have the 30 W cap and want the power service
```

`tools/cpu-cap-check.sh` measures the cap directly: it runs a short CPU load ladder and logs clocks, package watts,
temperatures and the limit to a CSV (needs `stress-ng`, and `lm_sensors` for fan speeds; read-only, changes no
settings; about 5.5 minutes for three steps):

```bash
sudo tools/cpu-cap-check.sh before 1 8 24     # label, then thread counts
```

## Install

Requirements: Python 3.10+, PyQt6 (`python-pyqt6` on Arch/CachyOS, `python3-pyqt6` on Debian, Ubuntu and Fedora),
systemd with a systemd-managed desktop session, the NVIDIA driver with `nvidia-smi`, and a system tray. KDE Plasma 6
is tested (the refresh rate in the tooltip needs KDE's `kscreen-doctor`). GNOME needs the AppIndicator extension to
show tray icons.

```bash
git clone https://github.com/radical89/legion-power-tray.git
cd legion-power-tray
./install.sh                            # the tray, for your user (no root)
sudo ./install-root.sh --power-service  # the root side, including the 30 W CPU fix
```

`install-root.sh` installs:

| What | Where | Why |
|---|---|---|
| `legion-ctl` | `/usr/local/bin/` | The only root helper the tray uses (see [Security](#security)) |
| sudoers rule | `/etc/sudoers.d/legion-ctl` | Lets your user run exactly six `legion-ctl` commands without a password. Checked with `visudo` before it's installed |
| config | `/etc/default/legion-power` | Power limits and lock clocks. Never overwritten on reinstall |
| `legion-power-profile` service | `/usr/local/bin/`, `/etc/systemd/system/` | Only with `--power-service`: keeps the CPU limit matched to the profile, undoes Extreme and the clock lock on unplug, and unlocks the clocks when you leave Extreme (Fn+Q) |

Leave out `--power-service` if your CPU limit isn't capped and you only want the tray and Gaming mode. The battery
safety net and the Fn+Q unlock are part of the service, though, so without it unplugging or Fn+Q won't end Gaming
mode automatically.

The installer refuses machines that don't identify as a Lenovo Legion; `--force` overrides that at your own risk.

**Not an RTX 5080 Laptop GPU or a Core Ultra 9 275HX?** Edit `/etc/default/legion-power` before using Gaming mode
(see [Options](#options)). The default lock clocks are RTX 5080 values, and locking fails on a GPU that doesn't
support them.

To check it's working:

```bash
systemctl --user status legion-power-tray
journalctl -u legion-power-profile -f      # logs each limit change, e.g. "performance: 90/110 W (was 30/30 W)"
```

### Upgrading from nvidia-state-tray

This project used to be `nvidia-state-tray`. `./install.sh` removes the old tray. The old sudoers rule
`/etc/sudoers.d/nvidia-mem-lock` isn't used any more: delete it once the new tray works
(`sudo rm /etc/sudoers.d/nvidia-mem-lock`).

## Options

**Stop a local AI server in Gaming mode.** If you run a local LLM as a systemd user service, Gaming mode can stop it to
free GPU memory:

```bash
./install.sh --llm-unit llama-server.service
```

It isn't restarted when Gaming mode ends; start it again yourself when you want it. Re-running `./install.sh`
without the option turns this off.

**Power limits and clock lock values** are in `/etc/default/legion-power`:

```bash
# CPU limits in watts: long-term short-term (PL1 PL2)
LIMIT_LOW_POWER="35 45"
LIMIT_BALANCED="65 90"
LIMIT_PERFORMANCE="90 110"
LIMIT_MAX_POWER="90 110"
# every profile, on battery
LIMIT_BATTERY="35 45"
# GPU lock clocks in MHz (RTX 5080 Laptop values)
GPU_LOCK_MEM_MHZ="14001"
GPU_LOCK_GFX_MHZ="2400"
```

After changing a limit: `sudo systemctl restart legion-power-profile`. Limits must be whole watts from 5 to 300,
written without leading zeros, with short-term at least long-term. A bad line is ignored and the default used; the
service logs the limits it loaded when it starts (`journalctl -u legion-power-profile`). Clock changes apply at the
next lock: unlock and lock again if the clocks are locked now. The defaults were measured on a 275HX: at 90/110 W it holds about 3.4 GHz all-core at 91 °C; above
about 125 W it sits at 105 °C and throttles, so more buys nothing. The CPU's own thermal protection stays in charge
whatever you set here.

The clock values are for an RTX 5080 Laptop GPU. For another GPU pick a supported pair from
`nvidia-smi -q -d SUPPORTED_CLOCKS`: the top memory clock, and a graphics clock your GPU holds under load. If that
prints N/A, `nvidia-smi --query-gpu=clocks.max.memory,clocks.max.graphics --format=csv` shows the maximums. Check
that the lock works with `sudo legion-ctl clocks lock`, then `sudo legion-ctl clocks unlock`.

## Uninstall

```bash
./uninstall.sh                     # the tray
sudo ./uninstall-root.sh           # the root side; add --purge to delete /etc/default/legion-power too
```

`uninstall-root.sh` unlocks the GPU clocks first if they're locked. Without the power service the CPU limit goes back
to the firmware's default (30 W on affected models) at the next boot.

## How it works

**The 30 W cap.** Intel CPUs have two sets of power limits: one in a CPU register (MSR) and one in a memory-mapped
block (MMIO) that the firmware programs. The CPU obeys whichever is lower. On the Legion Pro 7 16IAX10H the firmware
sets the MMIO limit to 30/30 W at boot under Linux and nothing raises it again: Fn+Q changes the fan curve and the
LED, but the limits the firmware keeps per profile are never applied. `legion-power-profile` reads the profile every
2 seconds and writes the matching limit to `/sys/class/powercap/intel-rapl-mmio:0`. It polls rather than waiting for
events because the firmware resets the limit silently (at boot and after resume) and sysfs gives no event for that.
Each write is read back, so a failed or clamped write is logged, not assumed.

**GPU clock stutter.** On current NVIDIA drivers each GPU clock change, and each query through `nvidia-smi` or NVML,
stalls the whole machine for 4 to 5 ms ([open-gpu-kernel-modules#1248]). In games the memory and graphics clocks move
constantly, and the stalls add up to audio crackle and frame hitches. Locking both (`nvidia-smi -lmc` and `-lgc`)
stops the clock changes. On the test laptop the share of seconds with stall storms dropped from 84 % to about 1 %.
The lock raises idle power, so the tray shows it with a gold border and it's meant for gaming sessions only.

**Battery safety net, and leaving Extreme.** Extreme and the clock lock draw more than the battery should deliver. `legion-ctl` refuses
both on battery. If you unplug while they're on, the power service switches Extreme to Balanced and unlocks the clocks
within about 2 seconds, whether or not the tray is running. On AC it also unlocks the clocks whenever the profile
leaves Extreme, so Fn+Q (which the tray can't see) ends a gaming session completely. It knows the clocks are locked from a marker file,
`/run/legion-power/clocks-locked`, written before a lock and removed only after a successful unlock (by `legion-ctl`
or the service). The two take turns through a lock file (`flock`), so an unlock can't land in the middle of a lock.

## Design

- **Nothing polls the GPU.** Because any GPU query stalls the machine (and can wake a sleeping GPU, costing battery),
  the icon is built only from sysfs files: the GPU's PCI power state, the profile, the lock marker, AC, the CPU limit,
  coretemp and the Lenovo WMI fan sensors, every 2 seconds. The display refresh rate comes from `kscreen-doctor` every
  5 seconds. The GPU is asked for its power draw only when you click "Check GPU power draw now". A test fails if
  anything on a timer, or opening the menu, runs `nvidia-smi`.
- **Gaming mode isn't stored.** It's derived from the hardware (Extreme and clocks locked), so the icon can't disagree
  with the machine. The tray remembers only your previous profile, in `~/.local/state/legion-power-tray/`.
- **Failure handling.** Gaming mode stops at the first failed step and puts the profile back if the clock lock
  failed (a stopped AI server stays stopped). A half-done clock lock is rolled back. Every failure shows a desktop
  notification with the reason.

More in [docs/DESIGN.md](docs/DESIGN.md).

## Security

The tray runs as your user. Everything that needs root goes through `legion-ctl`:

- The sudoers rule lists six exact command lines (`profile low-power|balanced|performance|max-power`,
  `clocks lock|unlock`), with no wildcards, so sudo itself refuses any other arguments. It also sets `env_reset`,
  `NOSETENV` and a fixed `secure_path`, so the rule stays safe even if your global sudoers defaults are relaxed.
- `legion-ctl` runs as `bash -p` with a fixed `PATH` and `umask`, checks every argument again, and refuses symlinks
  for its marker file. Its test hooks only work when it runs as a normal user, never as root.
- `/etc/default/legion-power` is root-owned and is parsed for digits, never sourced, so its contents can't run code.
- The power service runs with systemd sandboxing: `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`,
  `PrivateNetwork`, `NoNewPrivileges`.

## Tests

No root and no hardware needed: the tests use fake sysfs trees and a fake `nvidia-smi`.

```bash
tests/run.sh       # the shell suites (power service, legion-ctl), then pytest for the tray
```

The Python tests need PyQt6 and pytest; a venv created with `--system-site-packages` (to reuse the system PyQt6)
plus `pip install pytest` works. Set `PYTHON=/path/to/venv/bin/python` if it isn't `python3`.

## Tested hardware

| Laptop | CPU / GPU | BIOS | Kernel / driver | Distro |
|---|---|---|---|---|
| Legion Pro 7 16IAX10H (83F5) | Core Ultra 9 275HX / RTX 5080 Laptop | Q7CN77WW | 7.3.6 / NVIDIA open 620.73.04 | CachyOS |

Tried it on another Legion? Please open an issue or PR with your model, the output of the two checks in
[Will it work on my laptop?](#will-it-work-on-my-laptop), and what worked.

## Troubleshooting

**Grey `?` icon:** the profile can't be read. Check `/sys/firmware/acpi/platform_profile` exists (it needs the
`lenovo_wmi_gamezone` driver).

**The tray exits with "could not find an NVIDIA GPU":** find the GPU's address with `lspci -D -d 10de:` (the VGA or
3D controller line, not the Audio one) and pass it to the tray. Run `systemctl --user edit legion-power-tray` and add:

```ini
[Service]
ExecStart=
ExecStart=%h/.local/bin/legion-power-tray --pci-address 0000:01:00.0
```

(The empty `ExecStart=` clears the original line; add `--llm-unit ...` here too if you use it.)

**A menu action fails with a sudoers hint:** the root side isn't installed, or was installed for another user. Run
`sudo ./install-root.sh` from your own account.

**The tooltip says 30 W on AC:** the power service isn't running. `systemctl status legion-power-profile`, and
`journalctl -u legion-power-profile` for why.

**The journal shows the limit being reset over and over:** another tool is writing the same limit. `thermald`
(enabled by default on Ubuntu and Fedora) can do this: `systemctl status thermald`, and stop it if the two fight.

**Green dot when idle:** something keeps the GPU awake. Check that runtime power management is on
(`grep DynamicPowerManagement /proc/driver/nvidia/params` should show 2 or 3). On the Legion Pro 7, an external monitor on
the USB-C power-delivery port is driven by the NVIDIA GPU and keeps it awake; the Thunderbolt port uses the Intel GPU.

**Another tool changes the profile:** fine. `power-profiles-daemon`, `tuned` or Fn+Q can all change it; the service
follows whatever the profile is.

**The tray doesn't appear:** `journalctl --user -u legion-power-tray`. Check PyQt6 with `python3 -c "import PyQt6"`.

## License

MIT, see [LICENSE](LICENSE). Changing power limits makes the laptop run hotter and louder; the defaults were measured
on one machine. Use it at your own risk.

[open-gpu-kernel-modules#1248]: https://github.com/NVIDIA/open-gpu-kernel-modules/issues/1248
