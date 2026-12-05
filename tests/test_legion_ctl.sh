#!/usr/bin/env bash
# Self-check for legion-ctl against fake sysfs and a fake nvidia-smi (no root; test hooks only work unprivileged).
set -u
here=$(cd "$(dirname "$0")/../root" && pwd); t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
mkdir -p "$t/supply/ADP0"; echo Mains > "$t/supply/ADP0/type"; echo 1 > "$t/supply/ADP0/online"
echo balanced > "$t/profile"; echo "low-power balanced performance max-power custom" > "$t/profile_choices"
printf '#!/bin/sh\necho "$*" >> %s/smi.log\n[ "$1" = "$(cat %s/smi.unplugon 2>/dev/null)" ] && echo 0 > %s/supply/ADP0/online\ngrep -qx -- "$1" %s/smi.failon 2>/dev/null && exit 1\nexit 0\n' "$t" "$t" "$t" "$t" > "$t/smi"; chmod +x "$t/smi"
export LEGION_TEST_PROFILE=$t/profile LEGION_TEST_SUPPLY=$t/supply LEGION_TEST_STATE=$t/run LEGION_TEST_SMI=$t/smi LEGION_TEST_CONF=$t/conf
ctl() { "$here/legion-ctl" "$@" 2>>"$t/err"; }
ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; cat "$t/err"; exit 1; }

ctl profile max-power && [ "$(cat "$t/profile")" = max-power ] && ok "profile max-power on AC" || bad "max-power AC"
ctl profile low-power && [ "$(cat "$t/profile")" = low-power ] && ok "profile low-power" || bad "low-power"
! ctl profile custom && ! ctl profile '../../etc/x' && ! ctl profile && ! ctl profile balanced extra && ok "bad arguments refused" || bad "arg check"
[ "$(cat "$t/profile")" = low-power ] && ok "refused calls changed nothing" || bad "refused call wrote"
(umask 077; ctl clocks lock) && [ -e "$t/run/clocks-locked" ] && [ "$(stat -c %a "$t/run")" = 755 ] && grep -q -- '-lmc 14001,14001' "$t/smi.log" && grep -q -- '-lgc 2400,2400' "$t/smi.log" && ok "clocks lock (dir 755 despite umask 077)" || bad "lock"
ctl clocks unlock && [ ! -e "$t/run/clocks-locked" ] && ok "clocks unlock" || bad "unlock"
printf -- "-lgc\n" > "$t/smi.failon"; : > "$t/smi.log"
! ctl clocks lock && [ ! -e "$t/run/clocks-locked" ] && grep -q -- '-rmc' "$t/smi.log" && ok "half-failed lock rolled back, no marker" || bad "rollback"
printf -- "-rgc\n" > "$t/smi.failon"; : > "$t/run/clocks-locked"
! ctl clocks unlock && [ -e "$t/run/clocks-locked" ] && ok "failed unlock keeps the marker" || bad "unlock fail marker"
printf -- "-rmc\n" > "$t/smi.failon"; : > "$t/smi.log"
! ctl clocks unlock && grep -q -- '-rgc' "$t/smi.log" && [ -e "$t/run/clocks-locked" ] && ok "unlock: -rgc runs even when -rmc fails" || bad "rmc fail"
printf -- "-lgc\n-rmc\n" > "$t/smi.failon"; rm -f "$t/run/clocks-locked"
! ctl clocks lock && [ -e "$t/run/clocks-locked" ] && grep -q 'rollback failed' "$t/err" && ok "lock + rollback both fail: marker kept, said so" || bad "rollback fail"
rm -f "$t/smi.failon"; ctl clocks unlock && [ ! -e "$t/run/clocks-locked" ] && ok "config: unlock after configured lock" || bad "unlock after config lock"
for v in 0800 99 60000; do printf 'GPU_LOCK_MEM_MHZ=%s\n' "$v" > "$t/conf"; : > "$t/smi.log"; ctl clocks lock
  grep -q -- '-lmc 14001,14001' "$t/smi.log" && ok "config: bad clock $v -> default" || bad "config clock $v: $(cat "$t/smi.log")"; ctl clocks unlock; done
rm -f "$t/conf"; ln -s "$t/elsewhere" "$t/run/clocks-locked"; ctl clocks lock && bad "symlinked marker accepted" || ok "symlinked marker refused"; rm -f "$t/run/clocks-locked"
printf -- "-lmc\n-rmc\n-rgc\n" > "$t/smi.failon"; rm -f "$t/run/clocks-locked"
! ctl clocks lock && [ ! -e "$t/run/clocks-locked" ] && grep -q 'nothing locked' "$t/err" && ok "nvidia-smi broken: no phantom marker" || bad "phantom marker"
: > "$t/run/clocks-locked"
! ctl clocks lock && [ -e "$t/run/clocks-locked" ] && ok "nvidia-smi broken: an existing marker is kept" || bad "kept marker"
rm -f "$t/smi.failon" "$t/run/clocks-locked"
printf -- "-rmc\n" > "$t/smi.failon"; printf -- "-lgc" > "$t/smi.unplugon"; rm -f "$t/run/clocks-locked"
! ctl clocks lock && [ -e "$t/run/clocks-locked" ] && grep -q 'unplugged during lock; unlock failed' "$t/err" && ok "unplugged mid-lock + failed unlock: marker kept" || bad "mid-lock fail marker"
rm -f "$t/smi.failon" "$t/smi.unplugon"; echo 1 > "$t/supply/ADP0/online"; ctl clocks unlock && [ ! -e "$t/run/clocks-locked" ] && ok "config: unlock after configured lock" || bad "unlock after config lock"
for v in 0800 99 60000; do printf 'GPU_LOCK_MEM_MHZ=%s\n' "$v" > "$t/conf"; : > "$t/smi.log"; ctl clocks lock
  grep -q -- '-lmc 14001,14001' "$t/smi.log" && ok "config: bad clock $v -> default" || bad "config clock $v: $(cat "$t/smi.log")"; ctl clocks unlock; done
rm -f "$t/conf"; ln -s "$t/elsewhere" "$t/run/clocks-locked"; ctl clocks lock && bad "symlinked marker accepted" || ok "symlinked marker refused"; rm -f "$t/run/clocks-locked"
printf -- "-lgc" > "$t/smi.unplugon"; : > "$t/smi.log"
! ctl clocks lock && [ ! -e "$t/run/clocks-locked" ] && grep -q -- '-rmc' "$t/smi.log" && grep -q 'unplugged during lock' "$t/err" && ok "unplugged mid-lock: unlocked again" || bad "mid-lock unplug"
rm -f "$t/smi.unplugon"; echo 1 > "$t/supply/ADP0/online"
echo "low-power balanced performance" > "$t/profile_choices"
! ctl profile max-power && grep -q 'not offered' "$t/err" && ok "profile not offered by firmware refused" || bad "choices"
rm "$t/profile_choices"; ctl profile balanced && ok "no choices file: allowed" || bad "no choices"
rm -f "$t/smi.failon" "$t/run/clocks-locked"; echo 0 > "$t/supply/ADP0/online"
! ctl profile max-power && ! ctl clocks lock && [ "$(cat "$t/profile")" = balanced ] && [ ! -e "$t/run/clocks-locked" ] && ok "battery: max-power and lock refused" || bad "battery refusals"
ctl profile balanced && ctl clocks unlock && ok "battery: other profiles and unlock allowed" || bad "battery allowed"
echo 1 > "$t/supply/ADP0/online"; printf 'GPU_LOCK_MEM_MHZ="12001"  # GDDR6\nGPU_LOCK_GFX_MHZ=$(touch %s/pwned)\n' "$t" > "$t/conf"; : > "$t/smi.log"
ctl clocks lock && grep -q -- '-lmc 12001,12001' "$t/smi.log" && grep -q -- '-lgc 2400,2400' "$t/smi.log" && [ ! -e "$t/pwned" ] && ok "config: clocks from file, bad line ignored, never executed" || bad "config clocks: $(cat "$t/smi.log")"
ctl clocks unlock && [ ! -e "$t/run/clocks-locked" ] && ok "config: unlock after configured lock" || bad "unlock after config lock"
for v in 0800 99 60000; do printf 'GPU_LOCK_MEM_MHZ=%s\n' "$v" > "$t/conf"; : > "$t/smi.log"; ctl clocks lock
  grep -q -- '-lmc 14001,14001' "$t/smi.log" && ok "config: bad clock $v -> default" || bad "config clock $v: $(cat "$t/smi.log")"; ctl clocks unlock; done
rm -f "$t/conf"; ln -s "$t/elsewhere" "$t/run/clocks-locked"; ctl clocks lock && bad "symlinked marker accepted" || ok "symlinked marker refused"; rm -f "$t/run/clocks-locked"
ctl clocks lock; [ "$(stat -c %a "$t/run/lock")" = 600 ] && ok "lock file is 0600" || bad "lock file mode $(stat -c %a "$t/run/lock")"
ctl clocks unlock
