#!/usr/bin/env bash
# Raw-store helpers for GitHub Actions. Usage: store.sh restore | save
# The store is a tar of data/raw in the release "raw-data". Saves are crash-safe: the new archive is uploaded
# as raw-next.tar first; only then is the old raw.tar removed and raw-next.tar renamed. Restore takes raw.tar,
# or raw-next.tar if a run died between delete and rename.
set -euo pipefail
REPO="${GITHUB_REPOSITORY:?}"
TAG=raw-data

restore() {
  mkdir -p data/raw
  gh release view "$TAG" >/dev/null 2>&1 || { echo "no raw store yet"; return 1; }
  for name in raw.tar raw-next.tar; do
    rm -f "$name"
    if gh release download "$TAG" -p "$name" -D . 2>/dev/null && tar -tf "$name" >/dev/null 2>&1; then
      tar -xf "$name" -C data/raw
      echo "restored $name: $(wc -l < data/raw/_index.jsonl) indexed tids"
      return 0
    fi
  done
  echo "no usable archive in the release"; return 1
}

save() {
  [ -f data/raw/_index.jsonl ] || { echo "nothing to save"; return 0; }
  tar -cf raw-next.tar -C data/raw .
  gh release view "$TAG" >/dev/null 2>&1 || gh release create "$TAG" --title "raw-data (crawl store)" --notes "Gzipped raw HTML of public tender pages, used by the crawl workflows."
  gh release upload "$TAG" raw-next.tar --clobber
  gh release delete-asset "$TAG" raw.tar -y 2>/dev/null || true
  id=$(gh api "repos/$REPO/releases/tags/$TAG" --jq '.assets[] | select(.name=="raw-next.tar") | .id')
  gh api -X PATCH "repos/$REPO/releases/assets/$id" -f name=raw.tar >/dev/null
  echo "saved raw.tar ($(du -h raw-next.tar | cut -f1))"
}

"$@"
