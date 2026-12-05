#!/usr/bin/env bash
# Self-check against a fake sysfs tree (no root). Each state change is set up atomically (mv) so the 0.1 s loop
# never sees half of it.
set -eu
here=$(cd "$(dirname "$0")/../root" && pwd); t=$(mktemp -d); pid=""
trap 'kill ${pid:-} 2>/dev/null; kill -CONT ${pid:-} 2>/dev/null; rm -rf "$t"' EXIT
m=$t/mmio; mkdir "$m"
mkdir -p "$t/supply/ADP0" "$t/supply/BAT0"; echo Mains > "$t/supply/ADP0/type"; echo Battery > "$t/supply/BAT0/type"
mkdir -p "$t/run"; smi=$t/smi; printf '#!/bin/sh\necho "$*" >> %s/smi.log\n[ -e %s/smi.fail ] && grep -q -- "$1" %s/smi.fail && { echo "fake failure $1" >&2; exit 1; }\nexit 0\n' "$t" "$t" "$t" > "$smi"; chmod +x "$smi"
ac() { echo "$1" > "$t/.ac"; mv "$t/.ac" "$t/supply/ADP0/online"; }; ac 1
put() { echo "$2" > "$m/.$1"; mv "$m/.$1" "$m/$1"; }   # atomic file replace
state() { put constraint_0_power_limit_uw "$1"; put constraint_1_power_limit_uw "$2"; put enabled "$3"; }
prof() { echo "$1" > "$t/.p"; mv "$t/.p" "$t/profile"; }
got() { echo "$(cat "$m/constraint_0_power_limit_uw" 2>/dev/null)/$(cat "$m/constraint_1_power_limit_uw" 2>/dev/null)/$(cat "$m/enabled" 2>/dev/null)"; }
ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; cat "$t/log"; exit 1; }
# poll up to 3 s instead of one fixed sleep, so a busy machine can't fail a correct run
check() { local i; for i in $(seq 30); do [ "$(got)" = "$1" ] && break; sleep 0.1; done
  [ "$(got)" = "$1" ] && ok "$2" || bad "$2: got $(got) want $1"; }
# for "must NOT change": give the 0.1 s loop time to (wrongly) act, then compare
check_stays() { sleep 0.8; [ "$(got)" = "$1" ] && ok "$2" || bad "$2: got $(got) want $1"; }
# stop the service only while it sleeps between ticks: a stop mid-tick could act on a profile read before the change
pause() { local i; for i in $(seq 200); do kill -STOP "$pid"; pgrep -P "$pid" -x sleep >/dev/null && return
  kill -CONT "$pid"; sleep 0.01; done; bad "pause: service never idle"; }; resume() { kill -CONT "$pid"; }
# fresh daemon on a prepared state: a paused daemon can resume mid-check with stale reads
restart() { kill "$pid"; kill -CONT "$pid"; wait "$pid" 2>/dev/null || true
  PROFILE_FILE=$t/profile MMIO_DIR=$m SUPPLY_DIR=$t/supply STATE_DIR=$t/run SMI_BIN=$smi CONF_FILE=$t/conf INTERVAL=0.1 "$here/legion-power-profile" >> "$t/log" 2>&1 & pid=$!; }

# early boot: neither profile nor MMIO exists yet
rmdir "$m"
PROFILE_FILE=$t/profile MMIO_DIR=$m SUPPLY_DIR=$t/supply STATE_DIR=$t/run SMI_BIN=$smi CONF_FILE=$t/conf INTERVAL=0.1 "$here/legion-power-profile" > "$t/log" 2>&1 & pid=$!
sleep 0.5; [ "$(grep -vc '^limits W:' "$t/log")" = 0 ] && kill -0 "$pid" && ok "missing sysfs: alive and silent" || bad "missing sysfs"
grep -q '^limits W: low-power 35 45, balanced 65 90, performance 90 110, max-power 90 110, battery 35 45' "$t/log" && ok "no config: default limits" || bad "default limits"
pause; mkdir "$m"; state 30000000 30000000 1; prof performance; resume
check 90000000/110000000/1 "boot 30 W -> performance"
prof low-power;   check 35000000/45000000/1 "Fn+Q -> low-power"
prof balanced;    check 65000000/90000000/1 "Fn+Q -> balanced"
pause; state 30000000 30000000 0; resume
check 65000000/90000000/1 "resume-style reset to 30 W, disabled"
pause; state 30000000 30000000 0; resume
check 65000000/90000000/1 "second identical reset restored"
[ "$(grep -c 'balanced: 65/90 W (was 30/30 W, enabled=0)' "$t/log")" -eq 2 ] && ok "identical resets each logged" || bad "reset log"
pause; prof custom; put constraint_0_power_limit_uw 50000000; resume
check_stays 50000000/90000000/1 "custom left alone"
prof max-power;   check 90000000/110000000/1 "max-power"
prof performance; sleep 0.3   # same limits as max-power, so no log line
ac 0;             check 35000000/45000000/1 "unplugged: low-power limits whatever the profile"
grep -q 'performance (battery): 35/45' "$t/log" && ok "battery logged" || bad "battery log"
ac 1;             check 90000000/110000000/1 "plugged back in: performance again"
[ "$(grep -c ' W (was' "$t/log")" -eq 8 ] && ok "logs only on change" || bad "log count"

[ ! -s "$t/smi.log" ] && ok "no nvidia-smi calls on AC or on a plain unplug" || bad "unexpected nvidia-smi: $(cat "$t/smi.log")"

# unplug guard: gaming setup left on, then unplugged
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.4
ac 0; sleep 0.5
[ "$(cat "$t/profile")" = balanced ] && ok "unplugged: max-power -> balanced" || bad "guard profile: $(cat "$t/profile")"
[ ! -e "$t/run/clocks-locked" ] && grep -q -- '-rmc' "$t/smi.log" && grep -q -- '-rgc' "$t/smi.log" && ok "unplugged: clocks unlocked" || bad "guard clocks"
check 35000000/45000000/1 "unplugged: battery limits"
# a failing unlock: both resets still run, at most 3 tries per unplug, marker kept, reason logged
ac 1; sleep 0.3; printf -- '-rmc\n' > "$t/smi.fail"; : > "$t/run/clocks-locked"; : > "$t/smi.log"; ac 0; sleep 1
[ "$(grep -c -- '-rmc' "$t/smi.log")" -eq 3 ] && [ "$(grep -c -- '-rgc' "$t/smi.log")" -eq 3 ] && [ -e "$t/run/clocks-locked" ] && ok "failed unlock: both resets, 3 tries, marker kept" || bad "unlock tries: $(cat "$t/smi.log" | tr '\n' ' ')"
grep -q 'unlock failed (try 3/3): fake failure -rmc' "$t/log" && ok "failed unlock logged with reason" || bad "unlock fail log"
# back on AC the counter resets; the next unplug tries again and succeeds
rm -f "$t/smi.fail"; ac 1; sleep 0.3; ac 0; sleep 0.5
[ ! -e "$t/run/clocks-locked" ] && ok "replug resets the tries; next unplug unlocks" || bad "retry after replug"
ac 1; prof max-power; sleep 0.3
n=$(wc -l < "$t/log"); pause; put constraint_0_power_limit_uw 90100000; resume; sleep 0.4
[ "$(wc -l < "$t/log")" -eq "$n" ] && [ "$(got)" = "90100000/110000000/1" ] && ok "rounding within 250 mW not rewritten" || bad "rounding"

# write order: raising writes short-term first, so a failed short-term write must leave long-term untouched
kill -STOP "$pid"; prof balanced; state 30000000 30000000 1; chmod 444 "$m/constraint_1_power_limit_uw"; restart
check_stays 30000000/30000000/1 "raise: short-term write fails -> long-term not raised"
# lowering writes long-term first, so a failed long-term write must leave short-term untouched
kill -STOP "$pid"; chmod 644 "$m/constraint_1_power_limit_uw"; state 90000000 110000000 1
chmod 444 "$m/constraint_0_power_limit_uw"; prof low-power; restart
check_stays 90000000/110000000/1 "lower: long-term write fails -> short-term not lowered"
sleep 0.5; [ "$(grep -c 'write failed' "$t/log")" -eq 2 ] && ok "repeated failure logged once each" || bad "failure log count"
! grep -qiE 'no such file|integer expected|unbound|denied|line [0-9]+:' "$t/log" && ok "no bash errors in log" || bad "bash errors"

# config: valid lines are used, malformed or unsafe ones fall back to the default, and nothing in it is executed
kill -STOP "$pid"; chmod 644 "$m"/*; state 30000000 30000000 1; prof performance
printf 'LIMIT_PERFORMANCE="80  100"   # comment\nLIMIT_BALANCED="90 60"\nLIMIT_LOW_POWER=$(touch %s/pwned)\nLIMIT_BATTERY="2 3"\nLIMIT_MAX_POWER="080 110"\n' "$t" > "$t/conf"; restart
check 80000000/100000000/1 "config: performance 80/100 W used"
last=$(grep '^limits W:' "$t/log" | tail -n 1)
[ "$last" = "limits W: low-power 35 45, balanced 65 90, performance 80 100, max-power 90 110, battery 35 45" ] \
  && ok "config: comment allowed; PL2 < PL1, out of range, leading zero and code all fall back" || bad "config validation: $last"
kill -0 "$pid" && ok "config: leading zero doesn't crash the service" || bad "service died on leading zero"
[ ! -e "$t/pwned" ] && ok "config: never executed" || bad "config executed"

# leaving max-power on AC (Fn+Q mid-game) unlocks the clocks; a lock taken in another profile is left alone
rm -f "$t/smi.fail"; ac 1; pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5; : > "$t/smi.log"
[ -e "$t/run/clocks-locked" ] && ok "max-power + lock on AC: stays locked" || bad "unlocked while still in max-power"
prof balanced; for i in $(seq 30); do [ -e "$t/run/clocks-locked" ] || break; sleep 0.1; done
[ ! -e "$t/run/clocks-locked" ] && grep -q -- '-rmc' "$t/smi.log" && grep -q -- '-rgc' "$t/smi.log" && grep -q 'left max-power (balanced): GPU clocks unlocked' "$t/log" \
  && ok "Fn+Q out of max-power: clocks unlocked" || bad "leave max-power: $(cat "$t/smi.log" | tr '\n' ' ')"
: > "$t/run/clocks-locked"; : > "$t/smi.log"; prof performance; sleep 0.8
[ -e "$t/run/clocks-locked" ] && [ ! -s "$t/smi.log" ] && ok "lock outside max-power: left alone" || bad "manual lock was undone"
rm -f "$t/run/clocks-locked"; prof max-power; sleep 0.5; prof low-power; sleep 0.8
[ ! -s "$t/smi.log" ] && ok "leaving max-power unlocked: no nvidia-smi" || bad "nvidia-smi without a lock: $(cat "$t/smi.log")"

# the AC rule doesn't add a 4th try to a failing unplug unlock from max-power
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5
n0=$(wc -l < "$t/log"); printf -- '-rmc\n' > "$t/smi.fail"; : > "$t/smi.log"; ac 0; sleep 1.2
[ "$(grep -c -- '-rmc' "$t/smi.log")" -eq 3 ] && ! tail -n +$((n0 + 1)) "$t/log" | grep -q 'left max-power' && ok "unplug from max-power: still 3 tries, no AC rule on battery" \
  || bad "battery tries: $(grep -c -- '-rmc' "$t/smi.log") rmc calls"
ac 1; rm -f "$t/smi.fail" "$t/run/clocks-locked"; sleep 0.5

# a failed unlock on AC: logged once, marker kept, not retried every tick
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5
printf -- '-rmc\n' > "$t/smi.fail"; : > "$t/smi.log"; prof balanced; sleep 1
[ "$(grep -c -- '-rmc' "$t/smi.log")" -eq 1 ] && [ -e "$t/run/clocks-locked" ] && grep -q 'left max-power (balanced): GPU clock unlock failed: fake failure -rmc' "$t/log" \
  && ok "failed AC unlock: one try, marker kept, logged" || bad "AC failure: $(grep -c -- '-rmc' "$t/smi.log") tries"
rm -f "$t/smi.fail" "$t/run/clocks-locked"

# max-power -> custom unlocks; an unreadable tick in between doesn't lose track of max-power
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5; prof custom; sleep 0.8
[ ! -e "$t/run/clocks-locked" ] && ok "max-power -> custom: unlocked" || bad "custom kept lock"
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5
pause; rm -f "$t/profile"; resume; sleep 0.5; prof balanced; sleep 0.8
[ ! -e "$t/run/clocks-locked" ] && ok "unreadable tick between max-power and balanced: still unlocked" || bad "PREV lost on unreadable tick"

# serialized with legion-ctl: while another holder has the lock (a lock in progress) the service waits, then unlocks
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5; : > "$t/smi.log"
flock "$t/run/lock" sleep 2.5 & holder=$!; sleep 0.2; prof balanced; sleep 0.8
[ -e "$t/run/clocks-locked" ] && [ ! -s "$t/smi.log" ] && ok "flock: service waits for a lock in progress" || bad "service didn't wait for the lock"
wait "$holder"; sleep 0.5
[ ! -e "$t/run/clocks-locked" ] && grep -q -- '-rmc' "$t/smi.log" && grep -q -- '-rgc' "$t/smi.log" && ok "flock: then unlocks (both resets)" || bad "no unlock after the lock was released"

# marker removed by someone else while the service waited for the lock: no nvidia-smi calls
pause; prof max-power; : > "$t/run/clocks-locked"; resume; sleep 0.5; : > "$t/smi.log"
flock "$t/run/lock" sh -c "sleep 0.8; rm -f '$t/run/clocks-locked'" & holder=$!; sleep 0.2; prof balanced; wait "$holder"; sleep 0.6
[ ! -s "$t/smi.log" ] && ok "marker gone while waiting: no unlock calls" || bad "unlocked an already-unlocked GPU"
# a restart forgets the previous profile: an existing lock in balanced is a manual one and is kept
pause; prof balanced; : > "$t/run/clocks-locked"; restart; sleep 0.8
[ -e "$t/run/clocks-locked" ] && ok "restart in balanced: manual lock kept" || bad "restart dropped a manual lock"
rm -f "$t/run/clocks-locked"
[ "$(stat -c %a "$t/run/lock")" = 600 ] && ok "service lock file is 0600" || bad "lock mode $(stat -c %a "$t/run/lock")"
! grep -qiE 'line [0-9]+:|command not found|unbound variable|syntax error|no such file|integer expected|denied' "$t/log" && ok "no bash errors anywhere in the log" || bad "bash error: $(grep -E 'line [0-9]+:' "$t/log" | head -2)"
