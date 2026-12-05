# Design notes

What the tray is for: getting into and out of a gaming session cleanly, and answering "why is the laptop slow, hot
or loud right now" at a glance, on Legion laptops where the useful controls are spread over sysfs, nvidia-smi and a
firmware profile that Fn+Q can't reach.

Decisions:
- Icon colour = platform profile, matching the power-button LED; gold border = GPU clocks locked; green dot = dGPU awake.
- Only sysfs on the 2 s timer. Any nvidia-smi/NVML call stalls the machine 4-5 ms on current drivers
  (open-gpu-kernel-modules#1248) and can wake a sleeping GPU, so the GPU is queried only on an explicit menu click.
  A test enforces this.
- Root actions go through `legion-ctl` (an exact-line sudoers rule for six commands), never raw nvidia-smi sudo rules.
  Its config is parsed for digits, never sourced, so editing it can't run code as root.
- Gaming mode is derived (clocks locked AND max-power), not stored, so the icon can't disagree with the hardware.
- The unplug safety net lives in the root `legion-power-profile` service so it works without the tray.
- The CPU limit service polls every 2 s instead of reacting to events: firmware resets the RAPL MMIO limit silently
  (boot, resume) and sysfs gives no uevent or inotify for that.

Rejected: LenovoLegionLinux (out-of-tree modules, breaks on new kernels), LACT (polls NVML), power-profiles-daemon /
tuned-ppd (can't reach max-power), GameMode as the main switch (game launchers outlive the game). GameMode hooks
calling legion-ctl remain an option.
