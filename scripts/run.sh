#!/bin/sh
# Harbor gate for #16970: structure -> empty fails -> reference -> mutation -> telemetry -> pytest -> ruff -> mypy -> audit
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "== [1/9] structure check =="
"$PY" scripts/validate_structure.py

echo "== [2/9] empty submission must fail =="
cp -r starter "$WORK/empty"
set +e
HARBOR_WORKDIR="$WORK/empty" "$PY" -m pytest tests/test_outputs.py --tb=no -p no:cacheprovider > "$WORK/empty.log" 2>&1
EMPTY_RC=$?
set -e
if [ "$EMPTY_RC" -eq 0 ]; then
  echo "FAIL: empty submission passed grading"
  cat "$WORK/empty.log"
  exit 1
fi
echo "empty submission failed as expected (exit=$EMPTY_RC): $(tail -1 "$WORK/empty.log")"

echo "== [3/9] apply reference solution =="
cp -r starter "$WORK/ref"
sh solution/solve.sh "$WORK/ref"

echo "== [4/9] mutation testing =="
HARBOR_WORKDIR="$WORK/ref" "$PY" scripts/mutation_check.py "$WORK/ref"

echo "== [5/9] milestone telemetry =="
"$PY" scripts/run_telemetry.py "$WORK/ref"

echo "== [6/9] reference pytest -v =="
HARBOR_WORKDIR="$WORK/ref" "$PY" -m pytest tests/test_outputs.py -v -p no:cacheprovider

echo "== [7/9] ruff =="
"$PY" -m ruff check --force-exclude .

echo "== [8/9] mypy =="
"$PY" -m mypy solution/app

echo "== [9/9] anti-cheat audit =="
"$PY" scripts/audit_check.py

echo "ALL GATES PASSED"
