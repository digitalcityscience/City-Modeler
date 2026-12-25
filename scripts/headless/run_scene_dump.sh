#!/bin/bash
# scene_dump.py in a Blender of its own (throwaway profile, own TMP). Usage: run_scene_dump.sh <out_dir> [case ...]
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BL="${BLENDER:-/c/Program Files/Blender Foundation/Blender 5.2/blender.exe}"
BS="$(cygpath -u "$TEMP")/cgbs_$(basename "$REPO")"   # the add-on junction of run_regression.sh
if [ ! -e "$BS/addons/city_modeler/__init__.py" ]; then
  mkdir -p "$BS/addons"
  powershell -NoProfile -Command "New-Item -ItemType Junction -Path '$(cygpath -w "$BS/addons/city_modeler")' -Target '$(cygpath -w "$REPO")'" > /dev/null
fi
export BLENDER_USER_SCRIPTS="$(cygpath -w "$BS")" PYTHONPATH="$(cygpath -w "$REPO/scripts/headless/pydeps")"
export CITY_MODELER_PERF_DATA="$(cygpath -w "${CITY_MODELER_PERF_DATA:-$REPO/../perf-data}")" PYTHONHASHSEED=0 PYTHONIOENCODING=utf-8
mkdir -p "$1"; OUT=$(cygpath -w "$(cd "$1" && pwd)"); shift
p=$(mktemp -d "$(cygpath -u "$TEMP")/cgd.XXXXXX") || exit 2
mkdir -p "$p/tmp" "$p/config"
export TMP="$(cygpath -w "$p/tmp")"; export TEMP="$TMP" TMPDIR="$TMP"
export BLENDER_USER_RESOURCES="$(cygpath -w "$p")" BLENDER_USER_CONFIG="$(cygpath -w "$p/config")"
"$BL" -b --factory-startup --python-use-system-env --python-exit-code 1 \
  --python "$(cygpath -w "$REPO/scripts/headless/scene_dump.py")" -- "$OUT" "$@"
code=$?
rm -rf "${p:?}"
exit $code
