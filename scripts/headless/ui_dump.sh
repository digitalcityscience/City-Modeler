#!/bin/bash
# The add-on's UI as text, one file per state (see ui_dump.py). Git Bash; safe while an interactive Blender is open.
# Usage: bash scripts/headless/ui_dump.sh <out_dir>
[ -n "$1" ] || { echo "usage: ui_dump.sh <out_dir>"; exit 2; }
mkdir -p "$1"
TMP_OUT=$(mktemp -d); failed=0
for s in S0 S1 S2 S3 S4; do  # one Blender per state, so nothing leaks from one into the next
  UI_DUMP_STATE=$s bash "$(dirname "$0")/run_regression.sh" "$TMP_OUT/$s" ui_dump.py > /dev/null
  if grep -q "^0 " "$TMP_OUT/$s/summary.txt"; then cp "$TMP_OUT/$s"/ui_dump/*.txt "$1"/ && echo "$s ok"
  else echo "$s FAILED"; tail -20 "$TMP_OUT/$s/ui_dump.log"; failed=1; fi
done
grep -n '!!.*:' "$1"/S?_*.txt  # controls or panels that did not draw
rm -rf "$TMP_OUT"
exit $failed
