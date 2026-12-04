#!/bin/bash
# Pilot of the language crawl: 30 tids (reports/lang_pilot_tids.txt) in hy and ru into temporary folders, then a report.
# ~60 polite requests (1.5 s apart, 1 worker, same governor as the main crawl); nothing is written to ~/apw-data.
#   scripts/lang_pilot.sh            run it (needs the English pages in ~/apw-data/raw-en)
# Result: reports/lang_pilot.md (git-ignored: it contains company names). Temporary pages: /tmp/apw-lang-pilot-{hy,ru}.
set -euo pipefail
[ "$#" -eq 0 ] || { echo "usage: $0"; exit 2; }
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$HOME/apw-data"
PY="$DATA/venv/bin/python"; [ -x "$PY" ] || PY="$(command -v python3)"
[ -s "$DATA/raw-en/_index.jsonl" ] || { echo "no English index in $DATA/raw-en/_index.jsonl"; exit 1; }
export PYTHONPATH="$REPO/src" PYTHONUNBUFFERED=1
for L in hy ru; do
  "$PY" -m apw.collect --lang "$L" --index-from "$DATA/raw-en" --out "/tmp/apw-lang-pilot-$L" \
    --tids-file "$REPO/reports/lang_pilot_tids.txt" --workers 1 --delay 1.5 || { echo "collector for $L stopped with $?"; exit 1; }
done
"$PY" -m apw.lang_pilot "$DATA/raw-en" /tmp/apw-lang-pilot-hy /tmp/apw-lang-pilot-ru "$REPO/reports/lang_pilot.md" "$REPO/reports/lang_pilot_tids.txt"
