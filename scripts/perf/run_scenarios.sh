#!/bin/bash
# scenarios.py headless, one Blender with its own throwaway profile per scenario (as headless/run_regression.sh).
# Usage: run_scenarios.sh OUT_DIR [--network] [--steps N] [--timeout SECONDS] planner artist chaos:1 chaos:2 steps.json ...
#   name:SEED sets the seed. Writes OUT_DIR/<name>_<seed>.json + .log; a killed run names the step it hung in.
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BL="${BLENDER:-/c/Program Files/Blender Foundation/Blender 5.2/blender.exe}"
[ -n "$2" ] || { sed -n 2,5p "$0"; exit 2; }
OUT=$1; shift; mkdir -p "$OUT"
EXTRA=(); LIMIT=1800
while [[ "$1" == --* ]]; do case $1 in
  --network) EXTRA+=(--network); shift;;
  --steps) EXTRA+=(--steps "$2"); shift 2;;
  --timeout) LIMIT=$2; shift 2;;
  *) echo "unknown option $1"; exit 2;;
esac; done
# the same add-on junction as run_regression.sh
BS="$(cygpath -u "$TEMP")/cgbs_$(basename "$REPO")"
if [ ! -e "$BS/addons/city_modeler/__init__.py" ]; then
  mkdir -p "$BS/addons"
  powershell -NoProfile -Command "New-Item -ItemType Junction -Path '$(cygpath -w "$BS/addons/city_modeler")' -Target '$(cygpath -w "$REPO")'" > /dev/null
fi
export BLENDER_USER_SCRIPTS="$(cygpath -w "$BS")" PYTHONPATH="$(cygpath -w "$REPO/scripts/headless/pydeps")" PYTHONIOENCODING=utf-8
bad=0
for item in "$@"; do
  name=${item%:*}; seed=1; [[ "$item" =~ :([0-9]+)$ ]] && seed=${BASH_REMATCH[1]} || name=$item
  [[ "$name" == *.json ]] && arg=$(cygpath -w "$name") || arg=$name
  tag=$(basename "$name" .json)_$seed; json="$OUT/$tag.json"; rm -f "$json"
  prof="$(cygpath -w "$TEMP")\\cgr$RANDOM$RANDOM"
  BLENDER_USER_RESOURCES="$prof" BLENDER_USER_CONFIG="$prof\\config" timeout -k 5 "$LIMIT" "$BL" -b --factory-startup \
    --python-use-system-env --python-exit-code 1 --python "$(cygpath -w "$REPO/scripts/perf/scenarios.py")" -- \
    "$arg" --seed "$seed" "${EXTRA[@]}" --out "$(cygpath -w "$json")" > "$OUT/$tag.log" 2>&1
  code=$?
  rm -rf "$(cygpath -u "$prof")"
  grep -A40 "^SCENARIO " "$OUT/$tag.log" | grep -v "^$\|Blender quit"
  if grep -q '"state": "running"' "$json" 2>/dev/null; then
    [ $code = 124 ] && what=HANG || what=CRASH
    echo "$what $tag (exit $code) in step: $(grep -A8 '"started": {' "$json" | tr -d '\n ')"
  fi
  [ $code = 0 ] || { bad=$((bad+1)); echo "exit $code $tag: $OUT/$tag.log"; }
done
exit $bad
