#!/bin/bash
# Merge the Mac store (~/apw-data/raw-en) with the archive of the release raw-data (raw.tar.enc, decrypted with RAW_STORE_KEY; the old plain raw.tar if there is no .enc) by tid (a duplicate: the fresher one wins),
# check the result and upload it to the release. Nothing is changed in either source.
# The key: export RAW_STORE_KEY=... first (the same value as the GitHub secret). Needed also for --no-upload when the release holds raw.tar.enc.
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
[ "$UPLOAD" = 0 ] || [ -n "${RAW_STORE_KEY:-}" ] || { echo "RAW_STORE_KEY is not set: the upload would be encrypted with it (export the same value as the GitHub secret)"; exit 1; }
got=""
for name in raw.tar.enc raw-next.tar.enc raw.tar raw-next.tar; do   # encrypted first; the plain ones only until the first encrypted save
  if curl -fsSL -o "$W/$name" "$BASE/$name"; then got="$name"; break; fi
done
[ -n "$got" ] || { echo "no archive in the release raw-data"; exit 1; }
if [ "${got%.enc}" != "$got" ]; then
  [ -n "${RAW_STORE_KEY:-}" ] || { echo "the release holds $got: export RAW_STORE_KEY (the GitHub secret value) and run again"; exit 1; }
  # 600 000 PBKDF2 iterations (store.sh since Dec 2026); an older archive used the default 10 000
  { openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:RAW_STORE_KEY -in "$W/$got" -out "$W/raw.tar" 2>/dev/null && tar -tf "$W/raw.tar" >/dev/null 2>&1; } \
    || openssl enc -d -aes-256-cbc -pbkdf2 -pass env:RAW_STORE_KEY -in "$W/$got" -out "$W/raw.tar" 2>/dev/null \
    || { echo "cannot decrypt $got: wrong RAW_STORE_KEY?"; exit 1; }
  rm -f "$W/$got"
elif [ "$got" != raw.tar ]; then mv "$W/$got" "$W/raw.tar"; fi
tar -tf "$W/raw.tar" >/dev/null
tar -xf "$W/raw.tar" -C "$W/release"
echo "release store: $(find "$W/release" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ') pages; local store: $(find "$DATA/raw-en" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ') pages"

PYTHONPATH="$REPO/src" "$PY" -m apw.merge "$W/data/raw" "$W/release" "$DATA/raw-en" | tee "$W/merge_report.txt"
[ "$UPLOAD" = 1 ] || { echo "no upload (--no-upload). Merged store: $W/data/raw"; exit 0; }

MAXP="$(PYTHONPATH="$REPO/src" "$PY" -c "import json;print(json.load(open('$W/data/raw_report.json'))['max_source_pages'])")"
echo "$MAXP" > "$W/restored_pages.txt"          # store.sh refuses to upload fewer pages than any source had
( cd "$W" && GH_REPO="$SLUG" GITHUB_REPOSITORY="$SLUG" bash "$REPO/scripts/store.sh" save )
echo "uploaded to the release raw-data (raw.tar.enc, encrypted)"
