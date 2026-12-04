#!/bin/bash
# Merge the Mac store (~/apw-data/raw-en) with raw.tar from the release raw-data by tid (a duplicate: the fresher one wins),
# check the result and upload it to the release. Nothing is changed in either source.
#   scripts/merge_store.sh --no-upload   build + check only (report in ~/apw-data/merge-work/<time>/data/raw_report.json)
#   scripts/merge_store.sh               build + check + upload (needs `gh auth login`; no crawl/daily run may be active)
# Best run when the Mac crawls are finished and the cloud crawl is cancelled.
set -euo pipefail
if [ $# -gt 1 ] || { [ $# -eq 1 ] && [ "$1" != "--no-upload" ]; }; then echo "usage: $0 [--no-upload]"; exit 2; fi

DATA="$HOME/apw-data"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SLUG="$(git -C "$REPO" remote get-url origin | sed -E 's#(git@github.com:|https://github.com/)##; s#\.git$##')"
PY="$DATA/venv/bin/python"; [ -x "$PY" ] || PY="$(command -v python3)"
UPLOAD=1; [ "${1:-}" = "--no-upload" ] && UPLOAD=0
W="$DATA/merge-work/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$W/release" "$W/data"
echo "repo: $SLUG   work dir: $W"

if [ "$UPLOAD" = 1 ]; then  # fail early, before the long steps
  command -v gh >/dev/null || { echo "gh is not installed: use --no-upload, or install gh and run 'gh auth login'"; exit 1; }
  gh auth status >/dev/null 2>&1 || { echo "gh is not logged in: run 'gh auth login' (or use --no-upload)"; exit 1; }
  for wf in crawl.yml daily.yml; do
    for st in in_progress queued; do
      n="$(gh run list -R "$SLUG" --workflow "$wf" --status "$st" --json databaseId --jq length)"
      [ "$n" = 0 ] || { echo "workflow $wf has $n run(s) $st: cancel/wait first, otherwise it would overwrite the merged store"; exit 1; }
    done
  done
fi

BASE="https://github.com/$SLUG/releases/download/raw-data"
curl -fsSL -o "$W/raw.tar" "$BASE/raw.tar" || curl -fsSL -o "$W/raw.tar" "$BASE/raw-next.tar"
tar -tf "$W/raw.tar" >/dev/null
tar -xf "$W/raw.tar" -C "$W/release"
echo "release store: $(find "$W/release" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ') pages; local store: $(find "$DATA/raw-en" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ') pages"

PYTHONPATH="$REPO/src" "$PY" -m apw.merge "$W/data/raw" "$W/release" "$DATA/raw-en" | tee "$W/merge_report.txt"
[ "$UPLOAD" = 1 ] || { echo "no upload (--no-upload). Merged store: $W/data/raw"; exit 0; }

MAXP="$(PYTHONPATH="$REPO/src" "$PY" -c "import json;print(json.load(open('$W/data/raw_report.json'))['max_source_pages'])")"
echo "$MAXP" > "$W/restored_pages.txt"          # store.sh refuses to upload fewer pages than any source had
( cd "$W" && GH_REPO="$SLUG" GITHUB_REPOSITORY="$SLUG" bash "$REPO/scripts/store.sh" save )
echo "uploaded to the release raw-data (raw.tar)"
