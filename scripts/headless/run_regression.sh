#!/bin/bash
# Headless regression (building regression set), Git Bash on Windows. The 3DCityDB tests join the whole set when
# CITYDB_PASSWORD or CGML3_TEST_DB_PASSWORD is set (local dev server, tickets/README.md); they use their own schemas.
# Usage: run_regression.sh <out_dir> [--cac] [test_xxx.py ...]   (no tests = whole set; --cac adds the CAC suite)
# Runs 4 Blenders in parallel (--factory-startup, own throwaway profile each); each test gets
# the arguments its docstring asks for. Prints "<exit> <test>" lines and "FAILED: n of m".
# Paths come from the environment: BLENDER, CITY_MODELER_SAMPLES (sample buildings folder),
# CITY_MODELER_PERF_DATA (default <repo>/../perf-data), CITYDOCTOR_VALIDATE_SH (optional),
# CITY_MODELER_CITYDB_COMPOSE (folder of docker-compose.yml, default <repo>/../citydb-v5).
REPO=$(cd "$(dirname "$0")/../.." && pwd)
H=$REPO/scripts/headless
BL="${BLENDER:-/c/Program Files/Blender Foundation/Blender 5.2/blender.exe}"
BD=$(cygpath -w "${CITY_MODELER_SAMPLES:-$HOME/Desktop/blender_test_files/buildings}")
PERF=$(cygpath -w "${CITY_MODELER_PERF_DATA:-$REPO/../perf-data}")
TILE="$PERF\real\hh2026\tiles\LoD2_32_564_5934_1_HH.gml"
TF=$(cygpath -m "$REPO")/test_files/Building
R2=Railway_Scene_LoD3_CityGML2_Building_only.gml
R3=Railway_Scene_LoD3_CityGML3_Building_only.gml
OUT=$1; shift
mkdir -p "$OUT"
WOUT=$(cygpath -w "$OUT")
export PATH="/c/ProgramData/anaconda3/Library/bin:$PATH"
# Add-on = this checkout (works from a git worktree too): bscripts/addons/<name> junction.
BS="$(cygpath -u "$TEMP")/cgbs_$(basename "$REPO")"
if [ ! -e "$BS/addons/city_modeler/__init__.py" ]; then
  mkdir -p "$BS/addons"
  powershell -NoProfile -Command "New-Item -ItemType Junction -Path '$(cygpath -w "$BS/addons/city_modeler")' -Target '$(cygpath -w "$REPO")'" > /dev/null
fi
[ -e "$BS/addons/city_modeler/__init__.py" ] || { echo "no add-on junction in $BS"; exit 2; }
export BLENDER_USER_SCRIPTS="$(cygpath -w "$BS")"
export PYTHONPATH="$(cygpath -w $H/pydeps)"
export CITYDOCTOR_VALIDATE_SH="${CITYDOCTOR_VALIDATE_SH:-}"
COMPOSE=$(cygpath -w "${CITY_MODELER_CITYDB_COMPOSE:-$REPO/../citydb-v5}")
export CGML3_TEST_DB_PASSWORD="${CGML3_TEST_DB_PASSWORD:-$CITYDB_PASSWORD}"
DB=
if [ -n "$CGML3_TEST_DB_PASSWORD" ]; then
  DB="test_t02_db_connection.py test_t06_db_dialog_args.py test_t09_db_browse.py test_t10_db_update.py test_b10_db_insert.py test_b84_db_commit.py test_cj04_db_roundtrip.py"
  # the driver only, no keyring: a test never reaches the user's keychain
  for w in "$REPO"/wheels/psycopg-*.whl "$REPO"/wheels/psycopg_binary-*cp313-win_amd64.whl; do
    python -m zipfile -e "$(cygpath -w "$w")" "$(cygpath -w "$OUT/pydb")"
  done
  PYTHONPATH="$PYTHONPATH;$(cygpath -w "$OUT/pydb")"
fi
CAC=0
if [ "$1" = "--cac" ]; then CAC=1; shift; fi  # also run run_cac_suite.py afterwards
if [ $# -gt 0 ]; then TESTS="$*"; else
TESTS=$(cd $H && ls test_b0[124-9]_*.py test_b1[2-9]_*.py test_b2*_*.py test_b3*_*.py test_b4*_*.py test_b5*_*.py test_b6*_*.py test_b7*_*.py test_b8*_*.py test_facade0*.py test_ticket*.py test_t01_landing.py test_t08_browse.py test_t11d_builder.py test_t11d_cleanup.py test_t14_*.py test_wdu02_*.py test_export_error0[235]_*.py test_semantic_explode.py test_code_reload.py test_3dt01_tiles3d_load.py test_3dt02_texture_export.py test_3dt03_adopt_export.py test_cj08_3dbag_export.py test_cityjson_url_load.py test_agent_prompt.py test_agent_api_headless.py test_agent_call.py test_api_building_part.py test_export_semantics.py test_ui_dump.py test_blender_own_panels.py test_open_sources.py test_check_tab.py test_save_speed.py test_panel_facts.py test_scenario_bugs.py test_jobs_db_writes.py test_plain_surface.py test_texture_roundtrip.py test_text_attributes.py 2>/dev/null | grep -Ev "b10_|b84_")" $DB"
fi
run() {
  t=$1; n=${t%.py}; o="$WOUT\\$n"; mkdir -p "$OUT/$n"
  case $n in
    test_t02_db*) a="$o";;
    test_t06_db*) a="$BD --write $o\\commands.json";;
    test_t09_db*) a="$PERF\\S.gml $BD $COMPOSE";;
    test_t10_db*|test_b84*) a="$BD $COMPOSE";;
    test_b10_db*) a="";;
    test_cj04*) a="$o $COMPOSE";;
    ui_dump|test_ui_dump|test_b10[0-9]_*|test_cj0*|test_3dt03*|test_b0*|test_b20*|test_b22*|test_b23*|test_b25*|test_b28*|test_b5*|test_b6*|test_b81*|test_b88*|test_t14*|test_agent_api_headless|test_agent_call) a="$o";;
    test_b14*) a="$BD $TILE";;
    test_b1*|test_b2*) a="$BD";;
    test_t01*) a="$BD $o";;
    test_t08_browse) a="$PERF $BD $o --skip-large";;
    test_semantic_explode|test_ticket19*) a="$TF/$( [ $n = test_ticket19_alt_opening_spelling ] && echo AltOpeningSpelling_LoD3_CityGML3.gml || echo $R3)";;
    test_ticket07*|test_ticket09*|test_ticket14*) a="$TF/$R3 $o";;
    test_ticket10*) a="$TF/$R2";;
    test_ticket11*) a="$TF/$R2 $o";;
    test_ticket12*) a="$TF/$R2 $TF/$R3 $o";;
    test_ticket13_legacy*) a="$TF/$R2 2.0 $o\cand.gml";;
    *) a="";;
  esac
  # Own short profile per run: --factory-startup must never see the user's extensions
  # (Blender's wheel sync strips pyproj/lxml there). The add-on comes from BLENDER_USER_SCRIPTS.
  local prof="$(cygpath -w "$TEMP")\\cgr$RANDOM$RANDOM"
  export BLENDER_USER_RESOURCES="$prof" BLENDER_USER_CONFIG="$prof\\config"
  "$BL" -b --factory-startup --python-use-system-env --python-exit-code 1 --python "$(cygpath -w $H/$t)" -- $a > "$OUT/$n.log" 2>&1
  echo "$? $n" >> "$OUT/summary.txt"
  rm -rf "$(cygpath -u "$prof")"
}
export -f run; export OUT WOUT BL BD TILE PERF H TF R2 R3 COMPOSE
: > "$OUT/summary.txt"
echo $TESTS | tr ' ' '\n' | xargs -P 4 -I{} bash -c 'run {}'
sort -k2 "$OUT/summary.txt" | awk '{print} $1!=0{f++} END{print "FAILED:", f+0, "of", NR}'
if [ $CAC = 1 ]; then
  prof="$(cygpath -w "$TEMP")\cgrcac$RANDOM"
  BLENDER_USER_RESOURCES="$prof" BLENDER_USER_CONFIG="$prof\config" "$BL" --background --factory-startup \
    --python-use-system-env --python "$(cygpath -w $H/run_cac_suite.py)" -- "$WOUT\cac" > "$OUT/cac.log" 2>&1
  echo "CAC exit $?"; grep "^\[cac\] {" "$OUT/cac.log"
  rm -rf "$(cygpath -u "$prof")"
fi
