#!/bin/sh
# Place one Bookshelf design with Cypress on CPU:  scripts/run_cypress.sh path/to/design.aux [config.json]
# Writes results/cypress/<design>/ and results/<design>.log. Exits 2 if Cypress's global placement failed.
set -eu
cd "$(dirname "$0")/.."
ROOT=$PWD
AUX=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
NAME=$(basename "$AUX" .aux)
BASE=${2:-configs/cypress-cpu.json}
mkdir -p results
.venv-cypress/bin/python - "$AUX" "$BASE" "results/$NAME.json" "$ROOT/results/cypress" <<'PY'
import json, sys
aux, base, out, res = sys.argv[1:]
c = json.load(open(base))
c.update(aux_input=aux, result_dir=res)
json.dump(c, open(out, "w"), indent=1)
PY
cd third_party/Cypress/install
# macOS: Homebrew's cairo for the drawer. Bytecode caching on, or every run recompiles some 2,350 modules (2.7 s).
env -u PYTHONDONTWRITEBYTECODE DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib OMP_NUM_THREADS=${OMP_NUM_THREADS:-8} \
  "$ROOT/.venv-cypress/bin/python" dreamplace/Placer.py "$ROOT/results/$NAME.json" > "$ROOT/results/$NAME.log" 2>&1
# Cypress exits 0 when global placement ends above stop_overflow, skipping legalization and writing the design's own
# placement as its result. Say so, and fail.
DLOG="$ROOT/results/cypress/$NAME/DREAMPlace.log"
if grep -q "placement failed" "$DLOG"; then
  OVF=$(grep -o "overflow is significant [0-9.]*" "$DLOG" | tail -1 | awk '{print $4}')
  echo "FAILED $NAME: overflow $OVF stayed above stop_overflow, so $NAME.gp.pl is the design's own placement" >&2
  exit 2
fi
echo "placed $NAME: results/cypress/$NAME, log results/$NAME.log"
