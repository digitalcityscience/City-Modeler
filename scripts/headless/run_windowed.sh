#!/bin/bash
# Tests that need a window and an event loop (background jobs, Esc, clicks). Git Bash on Windows.
# Usage: bash scripts/headless/run_windowed.sh <out_dir> [test_xxx.py ...]   (default: all of scripts/headless/windowed)
# One visible Blender after the other: keep the mouse out of it. Prints "<exit> <test>" and "FAILED: n of m".
# Its own TMP too, not only its own profile: a Blender that quits writes %TEMP%\quit.blend, the user's "Recover Last Session".
REPO=$(cd "$(dirname "$0")/../.." && pwd)
W=$REPO/scripts/headless/windowed
BL="${BLENDER:-/c/Program Files/Blender Foundation/Blender 5.2/blender.exe}"
[ -n "$1" ] || { sed -n 3p "$0"; exit 2; }
mkdir -p "$1"; OUT=$(cd "$1" && pwd); shift
[ $# -gt 0 ] || set -- $(cd "$W" && ls test_*.py)
# the same add-on junction as run_regression.sh; it stays, and is never inside a folder this script removes
BS="$(cygpath -u "$TEMP")/cgbs_$(basename "$REPO")"
if [ ! -e "$BS/addons/city_modeler/__init__.py" ]; then
  mkdir -p "$BS/addons"
  powershell -NoProfile -Command "New-Item -ItemType Junction -Path '$(cygpath -w "$BS/addons/city_modeler")' -Target '$(cygpath -w "$REPO")'" > /dev/null
fi
[ -e "$BS/addons/city_modeler/__init__.py" ] || { echo "no add-on junction in $BS"; exit 2; }
export BLENDER_USER_SCRIPTS="$(cygpath -w "$BS")"
export CITY_MODELER_PERF_DATA="$(cygpath -w "${CITY_MODELER_PERF_DATA:-$REPO/../perf-data}")"
export PYTHONPATH="$(cygpath -w "$REPO/scripts/headless/pydeps")" PYTHONIOENCODING=utf-8
BASE=$(cygpath -u "$TEMP")
failed=0
for t in "$@"; do
  n=${t%.py}; p=$(mktemp -d "$BASE/cgw.XXXXXX") || exit 2
  mkdir -p "$p/tmp" "$p/config"
  export TMP="$(cygpath -w "$p/tmp")"; export TEMP="$TMP" TMPDIR="$TMP"
  export BLENDER_USER_RESOURCES="$(cygpath -w "$p")" BLENDER_USER_CONFIG="$(cygpath -w "$p/config")"
  # the test writes this file as its last act: Blender exits with 0 whatever a timer raised
  timeout -k 5 600 "$BL" --factory-startup --enable-event-simulate --window-geometry 50 50 1600 900 \
    --python-use-system-env --python "$(cygpath -w "$W/$t")" -- "$(cygpath -w "$p/passed")" > "$OUT/$n.log" 2>&1
  code=$?
  [ $code = 0 ] && [ ! -e "$p/passed" ] && code=1
  left=$(ls "$p/tmp" | grep '^cgml_job_')
  [ $code = 0 ] && [ -n "$left" ] && { echo "left behind: $left" >> "$OUT/$n.log"; code=1; }
  rm -rf "${p:?}"
  [ $code = 0 ] || failed=$((failed+1))
  echo "$code $n"; [ $code = 0 ] || grep '^FAIL\|Error: \|left behind' "$OUT/$n.log" | head -20
done
echo "FAILED: $failed of $#"
exit $failed
