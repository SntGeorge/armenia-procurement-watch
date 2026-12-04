#!/usr/bin/env bash
# Saves sample tender detail pages (EN) as gzipped fixtures in tests/fixtures/ for parser tests, anonymized (scripts/anonymize_fixtures.py).
# Usage: ./scripts/fetch_samples.sh              # the default 20 samples
#        ./scripts/fetch_samples.sh 39432 41000  # only the given tids
# Polite: 1 request per 2 s, clear User-Agent, follows <= 3 redirects, stops on first non-200.
# Output name: tests/fixtures/tid_<tid>_<Status>.html.gz  (status read from the page itself)
set -euo pipefail
for a in "$@"; do case "$a" in ''|*[!0-9]*) echo "usage: $0 [tid ...]   (tids are numbers; no tids = the default samples)"; exit 2 ;; esac; done
cd "$(dirname "$0")/.."
UA="armenia-procurement-watch/0.1 (research; https://github.com/SntGeorge)"
DEFAULT="1 100 500 3000 34000 35500 37000 38000 40000 40500 42000 43500 44000 45000 46000 47000 48500 48800 48900 49000"
TIDS="${*:-$DEFAULT}"
mkdir -p tests/fixtures
for tid in $TIDS; do
  tmp="$(mktemp)"
  res=$(curl -sS -L --max-redirs 3 -m 60 -A "$UA" -o "$tmp" -w "%{http_code} %{url_effective}" \
    "https://eauction.armeps.am/en/public/tender_details/by_title/1/tid/${tid}/")
  code="${res%% *}"
  [ "$code" = "200" ] || { echo "tid $tid: HTTP $res - stop"; rm -f "$tmp"; exit 1; }
  # status = text of the div following <div class="de_t">Status</div>
  st=$(tr -d '\r\n' < "$tmp" | sed -n 's/.*<div class="de_t">Status<\/div>[[:space:]]*<div class="de_v">[[:space:]]*\([A-Za-z]*\).*/\1/p')
  st="${st:-Unknown}"
  out="tests/fixtures/tid_${tid}_${st}.html.gz"
  gzip -9n < "$tmp" > "$out"; rm -f "$tmp"
  echo "$tid $st -> $out ($res)"
  sleep 2
done
# no participant name and no supplier id may reach git: anonymize the saved pages right away (see CLAUDE.md)
python3 scripts/anonymize_fixtures.py tests/fixtures/tid_*.html.gz
