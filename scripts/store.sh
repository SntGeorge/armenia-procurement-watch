#!/usr/bin/env bash
# Raw-store helpers for GitHub Actions. Usage: store.sh restore | save | fresh
# The store is an ENCRYPTED tar of data/raw in the release "raw-data" (the repository, and so the release, is public):
#   asset raw.tar.enc = openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt, password from the environment variable RAW_STORE_KEY
#   (archives saved before the -iter change used openssl's default of 10 000 iterations: restore still reads them, the next save
#   writes 600 000)
#   (a GitHub Actions secret; without it the archive cannot be restored, so keep a copy of the key somewhere safe).
# Saves are crash-safe: the new archive is uploaded as raw-next.tar.enc first; only then is the old raw.tar.enc removed
# and raw-next.tar.enc renamed. Restore takes raw.tar.enc, or raw-next.tar.enc if a run died between delete and rename.
# Transition: if there is no usable .enc asset, restore takes the OLD plain raw.tar (or raw-next.tar) once; the first
# successful encrypted save then deletes the plain archives from the release.
set -euo pipefail
case "${1:-}" in restore|save|fresh) [ $# -eq 1 ] || { echo "usage: $0 restore | save | fresh"; exit 2; } ;; *) echo "usage: $0 restore | save | fresh"; exit 2 ;; esac
REPO="${GITHUB_REPOSITORY:?}"
TAG=raw-data
TITLE="raw-data (encrypted crawl store)"

pages_in() { find "$1" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' '; }
need_key() { [ -n "${RAW_STORE_KEY:-}" ] || { echo "::error::RAW_STORE_KEY is not set (GitHub Actions secret): cannot handle the encrypted store"; return 1; }; }
ITER=600000   # PBKDF2 iterations; the key stays the same
encrypt() { openssl enc -aes-256-cbc -pbkdf2 -iter "$ITER" -salt -pass env:RAW_STORE_KEY -in "$1" -out "$2"; }   # plain -> encrypted
decrypt() {   # encrypted -> plain; an archive written with the old default (10 000 iterations) is read by the second try
  { openssl enc -d -aes-256-cbc -pbkdf2 -iter "$ITER" -pass env:RAW_STORE_KEY -in "$1" -out "$2" 2>/dev/null && tar -tf "$2" >/dev/null 2>&1; } \
    || openssl enc -d -aes-256-cbc -pbkdf2 -pass env:RAW_STORE_KEY -in "$1" -out "$2" 2>/dev/null
}

unpack() {  # $1 = verified plain tar, $2 = name for the log
  tar -xf "$1" -C data/raw
  pages_in data/raw > restored_pages.txt
  echo "restored $2: $(wc -l < data/raw/_index.jsonl) indexed tids, $(cat restored_pages.txt) pages"
}

restore() {
  mkdir -p data/raw
  gh release view "$TAG" >/dev/null 2>&1 || { echo "no raw store yet"; return 1; }
  for name in raw.tar.enc raw-next.tar.enc; do
    rm -f "$name" store-plain.tar
    if gh release download "$TAG" -p "$name" -D . 2>/dev/null; then
      need_key || return 1
      if decrypt "$name" store-plain.tar && tar -tf store-plain.tar >/dev/null 2>&1; then
        unpack store-plain.tar "$name (decrypted)"; rm -f "$name" store-plain.tar; return 0
      fi
      rm -f "$name" store-plain.tar
      echo "::error::$name is in the release but cannot be decrypted with RAW_STORE_KEY (wrong key?)"; return 1
    fi
  done
  for name in raw.tar raw-next.tar; do   # transition: the old plain archive, used until the first encrypted save
    rm -f "$name"
    if gh release download "$TAG" -p "$name" -D . 2>/dev/null && tar -tf "$name" >/dev/null 2>&1; then
      unpack "$name" "$name (OLD, not encrypted: the next save encrypts it)"; rm -f "$name"; return 0
    fi
  done
  echo "no usable archive in the release"; return 1
}

save() {
  [ -f data/raw/_index.jsonl ] || { echo "nothing to save"; return 0; }
  need_key || return 1
  # Safety: never replace the stored archive with one that has fewer pages than what this run restored.
  before=$(cat restored_pages.txt 2>/dev/null || echo "")
  [ -n "$before" ] || { echo "::error::restore did not run (or was a fresh start), refusing to overwrite the store"; return 1; }
  now=$(pages_in data/raw)
  if [ "$now" -lt "$before" ]; then
    echo "::error::new archive has $now pages but $before were restored - not uploading"; return 1
  fi
  echo "pages: restored $before, now $now"
  tar -cf store-plain.tar -C data/raw .
  encrypt store-plain.tar raw-next.tar.enc
  rm -f store-plain.tar
  decrypt raw-next.tar.enc store-check.tar && tar -tf store-check.tar >/dev/null 2>&1 || { rm -f store-check.tar; echo "::error::the encrypted archive does not decrypt back: not uploading"; return 1; }
  rm -f store-check.tar
  gh release view "$TAG" >/dev/null 2>&1 || gh release create "$TAG" --title "$TITLE" --notes "Encrypted gzipped raw HTML of public tender pages, used by the crawl workflows."
  gh release edit "$TAG" --title "$TITLE" --notes "Encrypted (openssl aes-256-cbc, pbkdf2 with $ITER iterations) tar of the raw HTML pages, used by the crawl workflows. Not readable without the key."
  gh release upload "$TAG" raw-next.tar.enc --clobber
  gh release delete-asset "$TAG" raw.tar.enc -y 2>/dev/null || true
  id=$(gh api "repos/$REPO/releases/tags/$TAG" --jq '.assets[] | select(.name=="raw-next.tar.enc") | .id')
  gh api -X PATCH "repos/$REPO/releases/assets/$id" -f name=raw.tar.enc >/dev/null
  # the encrypted archive is in place: the old PLAIN archives (public) are removed now, once
  gh release delete-asset "$TAG" raw.tar -y 2>/dev/null || true
  gh release delete-asset "$TAG" raw-next.tar -y 2>/dev/null || true
  echo "saved raw.tar.enc ($(du -h raw-next.tar.enc | cut -f1)); plain raw.tar removed from the release if it was there"
}

# fresh start (first ever run): the workflow calls "store.sh fresh" explicitly
fresh() {
  # a store that exists but could not be restored (missing or wrong key, a broken download) must never be overwritten by a fresh one
  if gh release view "$TAG" --json assets --jq '.assets[].name' 2>/dev/null | grep -qE '^raw(-next)?\.tar(\.enc)?$'; then
    echo "::error::the release $TAG already holds a store: refusing a fresh start (fix the restore, or delete the assets by hand if you really want to start over)"; return 1
  fi
  mkdir -p data/raw; echo 0 > restored_pages.txt; echo "fresh start confirmed"
}

"$@"
