#!/usr/bin/env bash
# Daily update: new tids + re-check tenders that can still change, then refresh the quality report.
# Meant to be run by launchd (see scripts/install_launchd.sh) but safe to run by hand.
set -u
[ $# -eq 0 ] || { echo "usage: $0   (no arguments; runs the daily update, log in logs/daily.log)"; exit 2; }
cd "$(dirname "$0")/.."
mkdir -p logs
LOG=logs/daily.log
[ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 5000000 ] && mv "$LOG" "$LOG.1"
exec >> "$LOG" 2>&1
say() { echo "[$(date '+%F %T')] $*"; }
if [ -f logs/full_crawl.pid ] && kill -0 "$(cat logs/full_crawl.pid)" 2>/dev/null; then
  say "full crawl is still running, skipping today's update"; exit 0
fi
[ -f .venv/bin/activate ] && . .venv/bin/activate
export PYTHONPATH=src
say "daily update started"
python -m apw.collect --update --workers 2
rc=$?
say "collect exit code $rc"
[ $rc -eq 3 ] && { say "the site asked us to stop; not generating reports"; exit 3; }
python -m apw.quality data/raw reports/latest
say "daily update finished"
