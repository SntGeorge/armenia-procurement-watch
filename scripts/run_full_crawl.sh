#!/usr/bin/env bash
# Full-history crawl in the background (survives closing the terminal; resumes where it stopped).
#   ./scripts/run_full_crawl.sh            start in background, log in logs/full_crawl.log
#   ./scripts/run_full_crawl.sh --stop     stop it (progress is kept, run again to resume)
# Order: tids 1-4000, then 33000-49200 (pages known to exist), and the unverified middle 4001-32999 LAST,
# after a probe of tids that the site lists as existing. Rate: >= 1.5 s between request starts, 2 workers.
# While it runs, the Mac is kept from idle-sleeping (caffeinate); closing the lid still sleeps it.
set -u
case "${1:-}" in ''|--stop|--foreground) [ $# -le 1 ] || { echo "usage: $0 [--stop]"; exit 2; } ;; *) echo "usage: $0 [--stop]"; exit 2 ;; esac
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
cd "$(dirname "$SELF")/.."
mkdir -p logs data/raw
LOG=logs/full_crawl.log
PIDFILE=logs/full_crawl.pid
KNOWN="22061 14417 18033 23035 20501 25520"  # listed on the site's own tender lists

if [ "${1:-}" = "--stop" ]; then
  [ -f "$PIDFILE" ] && kill "$(cat "$PIDFILE")" 2>/dev/null && echo "stopped" || echo "not running"
  rm -f "$PIDFILE"; exit 0
fi

if [ "${1:-}" != "--foreground" ]; then
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "already running, pid $(cat "$PIDFILE")"; exit 1
  fi
  nohup "$SELF" --foreground >> "$LOG" 2>&1 &
  echo $! > "$PIDFILE"
  echo "started in background, pid $(cat "$PIDFILE"). Follow: tail -f $LOG"
  exit 0
fi

# ---- foreground part (runs under nohup) ----
say() { echo "[$(date '+%F %T')] $*"; }
[ -f .venv/bin/activate ] && . .venv/bin/activate
export PYTHONPATH=src
command -v caffeinate >/dev/null 2>&1 && caffeinate -i -w $$ &

run_segment() {  # run_segment START END
  local tries=0 rc
  while :; do
    say "segment $1-$2 (try $((tries + 1)))"
    python -m apw.collect --start "$1" --end "$2" --workers 2
    rc=$?
    case $rc in
      0) say "segment $1-$2 done"; return 0 ;;
      3) say "the site asked us to stop (403/429). NOT retrying. Wait a day, check the site, then run again."; exit 3 ;;
      1) tries=$((tries + 1))
         [ $tries -ge 6 ] && { say "giving up after $tries transient stops"; exit 1; }
         say "repeated errors (site down or no network?). Pausing 10 min, then resuming."; sleep 600 ;;
      *) say "stopped with exit code $rc"; exit "$rc" ;;
    esac
  done
}

say "full crawl started"
run_segment 1 4000
run_segment 33000 49200
say "probing tids that the site lists as existing, before the unverified middle part"
# shellcheck disable=SC2086
if python -m apw.collect --probe $KNOWN; then
  run_segment 4001 32999
else
  say "all probed tids returned non-200: the middle range may use another URL pattern. Skipped. Check by hand."
fi
python -m apw.quality data/raw reports/full >> "$LOG" 2>&1
say "full crawl finished"
rm -f "$PIDFILE"
