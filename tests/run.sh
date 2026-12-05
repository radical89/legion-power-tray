#!/usr/bin/env bash
# Run every test. No root, no hardware: fake sysfs trees and a fake nvidia-smi.
# The Python tests need PyQt6 and pytest (e.g. a venv made with --system-site-packages, plus pip install pytest).
set -u
here="$(cd "$(dirname "$0")" && pwd)"; rc=0
for t in test_power_profile.sh test_legion_ctl.sh; do
  echo "== $t"
  # a crash outside the suite's own checks prints no FAIL line, so trust the exit code too; show everything on failure
  if out=$(bash "$here/$t" 2>&1) && ! grep -q '^FAIL' <<< "$out"; then echo "$out" | tail -n 3; else echo "$out"; rc=1; fi
done
echo "== pytest"; (cd "$here/.." && QT_QPA_PLATFORM=offscreen "${PYTHON:-python3}" -m pytest -q tests) || rc=1
exit $rc
