#!/usr/bin/env bash
# Read-only CPU clock-cap check for Legion laptops (part of legion-power-tray): runs a stress-ng ladder and logs clocks, package watts,
# temps, the RAPL-MMIO limit and throttle counts. Changes no settings. Run as root for watts (energy_uj is 0400).
# Usage: sudo ./cpu-cap-check.sh <label> [threads ...]   e.g. sudo ./cpu-cap-check.sh before 1 8 24
# Each step runs STEP s (default 90) then cools COOL s (default 20): three steps take about 5.5 minutes.
set -u
command -v stress-ng >/dev/null || { echo "needs stress-ng (install it from your distro)" >&2; exit 1; }
LABEL=${1:?usage: cpu-cap-check.sh <label> [threads ...]}; shift; N=$(nproc); THREADS=${*:-1 $(( (N + 1) / 2 )) $N}
STEP=${STEP:-90}; COOL=${COOL:-20}   # 90 s > the ~56 s RAPL time window, so PL2 has expired by the end
MMIO=/sys/class/powercap/intel-rapl-mmio:0
[ -r $MMIO/constraint_0_power_limit_uw ] || { echo "no $MMIO on this machine: nothing to check" >&2; exit 1; }
# under sudo $HOME is /root; write to the invoking user's home instead
USER_HOME=$(getent passwd "${SUDO_USER:-$USER}" | cut -d: -f6)
OUT=${OUT:-$USER_HOME/cpu-cap-$LABEL-$(date +%Y%m%d-%H%M).csv}
# P-core and E-core lists come from the kernel on hybrid Intel CPUs; otherwise every CPU counts as P
cpus(){ local r out=(); [ -r "$1" ] || return 0; for r in $(tr , ' ' < "$1"); do out+=($(seq ${r%-*} ${r#*-})); done; echo "${out[@]}"; }
P_CPUS=$(cpus /sys/devices/cpu_core/cpus); E_CPUS=$(cpus /sys/devices/cpu_atom/cpus)
[ -n "$P_CPUS" ] || P_CPUS=$(seq 0 $((N - 1)))
avg(){ local s=0 n=0 c f; for c in "$@"; do f=$(cat /sys/devices/system/cpu/cpu$c/cpufreq/scaling_cur_freq 2>/dev/null) || continue
  s=$((s+f)); n=$((n+1)); done; [ $n -gt 0 ] && echo $((s/n/1000)) || echo NA; }
zone(){ for z in /sys/class/thermal/thermal_zone*; do [ "$(cat $z/type)" = "$1" ] && echo $(( $(cat $z/temp)/1000 )) && return; done; echo NA; }
fans(){ command -v sensors >/dev/null || { echo NA; return; }; sensors 2>/dev/null | awk '/^fan1:/{a=$2}/^fan2:/{b=$2}/^fan4:/{c=$2}END{print a"/"b"/"c}'; }
energy(){ cat $MMIO/energy_uj 2>/dev/null || echo NA; }
spid=""
trap '[ -n "$spid" ] && kill "$spid" 2>/dev/null; [ -n "${SUDO_USER:-}" ] && chown "$SUDO_USER:" "$OUT"; true' EXIT INT TERM

echo "# $LABEL $(date -Is) profile=$(cat /sys/firmware/acpi/platform_profile) mmio_en=$(cat $MMIO/enabled) mmio_pl1=$(cat $MMIO/constraint_0_power_limit_uw) mmio_pl2=$(cat $MMIO/constraint_1_power_limit_uw) cpu_cl=$(cat /sys/class/firmware-attributes/lenovo-wmi-other-0/attributes/ppt_cpu_cl/current_value 2>/dev/null || echo NA)" | tee "$OUT"
echo "threads,t_s,p_mhz,e_mhz,pkg_w,tcpu_c,sen2_c,mmio_pl1_w,pkg_throttle_delta,fans_rpm" | tee -a "$OUT"
for n in $THREADS; do
  stress-ng --cpu "$n" --cpu-method matrixprod --timeout "${STEP}s" >/dev/null 2>&1 & spid=$!
  thr0=$(cat /sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count)
  e0=$(energy); t0=$(date +%s%N); start=$(date +%s)
  while [ $(( $(date +%s) - start )) -lt "$STEP" ]; do
    sleep 5
    e1=$(energy); t1=$(date +%s%N)
    # shortcut: a counter wrap gives one negative sample, shown as NA
    if [ "$e0" = NA ] || [ "$e1" = NA ] || [ "$e1" -lt "$e0" ]; then w=NA; else w=$(( (e1-e0)*1000/(t1-t0) )); fi
    e0=$e1; t0=$t1
    echo "$n,$(( $(date +%s)-start )),$(avg $P_CPUS),$( [ -n "$E_CPUS" ] && avg $E_CPUS || echo NA ),$w,$(zone TCPU),$(zone SEN2),$(( $(cat $MMIO/constraint_0_power_limit_uw)/1000000 )),$(( $(cat /sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count)-thr0 )),$(fans)" | tee -a "$OUT"
  done
  wait "$spid"; spid=""; sleep "$COOL"
done
echo "LOG=$OUT"
