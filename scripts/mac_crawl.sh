#!/bin/bash
# Overnight crawl of the OLD tid range on the Mac, as a launchd agent. No upload to any release.
#   scripts/mac_crawl.sh start    install + start (or resume: the index in ~/apw-data/raw is the resume point)
#   scripts/mac_crawl.sh status   is it running, how many pages, last progress lines
#   scripts/mac_crawl.sh stop     stop and remove the agent (start again later to resume)
#
# Everything the agent touches lives in ~/apw-data (outside iCloud/Desktop): raw pages, a code copy, a venv, the log.
# The repo itself is only read by `start`, so macOS Desktop privacy rules do not get in the way of the background job.
set -euo pipefail

DATA="$HOME/apw-data"
LABEL="am.armeps.procurementwatch.oldcrawl"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
FIRST_TID=1
LAST_TID=32999   # the cloud crawl does 33000-49200

case "${1:-}" in
start)
  REPO="$(cd "$(dirname "$0")/.." && pwd)"
  if [ -x "$REPO/.venv/bin/python" ]; then
    BASE_PY="$("$REPO/.venv/bin/python" -c 'import sys; print(sys._base_executable)')"
  else
    BASE_PY="$(command -v python3)"
  fi
  mkdir -p "$DATA/raw" "$DATA/app" "$HOME/Library/LaunchAgents"
  [ -x "$DATA/venv/bin/python" ] || "$BASE_PY" -m venv "$DATA/venv"
  "$DATA/venv/bin/pip" install -q -r "$REPO/requirements.txt"
  rsync -a --delete --exclude __pycache__ "$REPO/src/apw/" "$DATA/app/apw/"
  cp "$REPO/scripts/mac_crawl.sh" "$DATA/app/mac_crawl.sh"
  rm -f "$DATA/STOP_FATAL"
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DATA/app/mac_crawl.sh</string><string>run</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>$DATA/launchd.out</string>
  <key>StandardErrorPath</key><string>$DATA/launchd.err</string>
</dict>
</plist>
PLIST
  launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$UID" "$PLIST"
  echo "started: tids $FIRST_TID-$LAST_TID -> $DATA/raw, log: $DATA/crawl.log (resumes by itself after a restart or an error)"
  ;;

run)  # executed by launchd, from the copy in ~/apw-data/app
  export PYTHONPATH="$DATA/app" PYTHONUNBUFFERED=1
  PY="${PYBIN:-$DATA/venv/bin/python}"
  [ -f "$DATA/DONE" ] && { echo "$(date '+%F %T') already finished" >> "$DATA/crawl.log"; exit 0; }
  [ -f "$DATA/STOP_FATAL" ] && { echo "$(date '+%F %T') not started: the site asked us to stop earlier; delete $DATA/STOP_FATAL to retry" >> "$DATA/crawl.log"; exit 0; }
  echo "$(date '+%F %T') crawl start/resume: tids $FIRST_TID-$LAST_TID" >> "$DATA/crawl.log"
  set +e
  /usr/bin/caffeinate -i "$PY" -m apw.collect --start "$FIRST_TID" --end "$LAST_TID" --out "$DATA/raw" --workers 2 >> "$DATA/crawl.log" 2>&1
  rc=$?
  echo "$(date '+%F %T') collector exit code $rc" >> "$DATA/crawl.log"
  case "$rc" in
    0) touch "$DATA/DONE"; exit 0 ;;                 # finished everything: do not restart
    3) touch "$DATA/STOP_FATAL"; exit 0 ;;           # 401/403/429...: never retry automatically
    *) exit "$rc" ;;                                 # errors / killed: launchd restarts after 5 minutes
  esac
  ;;

status)
  echo "== agent"; launchctl print "gui/$UID/$LABEL" 2>/dev/null | grep -E "^\s*(state|pid|last exit code) =" || echo "not loaded (stopped or never started)"
  [ -f "$DATA/DONE" ] && echo "FINISHED (marker $DATA/DONE)"
  [ -f "$DATA/STOP_FATAL" ] && echo "STOPPED: site asked us to stop (delete $DATA/STOP_FATAL, then start)"
  if [ -f "$DATA/raw/_index.jsonl" ]; then
    echo "== data"; echo "tids processed: $(wc -l < "$DATA/raw/_index.jsonl" | tr -d ' ') of $((LAST_TID - FIRST_TID + 1)); pages saved: $(find "$DATA/raw" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ')"
  fi
  echo "== last progress lines"; grep -E "progress:|throttle|STOPPED|collector exit" "$DATA/crawl.log" 2>/dev/null | tail -4 || true
  ;;

stop)
  launchctl bootout "gui/$UID/$LABEL" 2>/dev/null && echo "stopped" || echo "was not running"
  rm -f "$PLIST"
  echo "progress is kept in $DATA/raw; 'scripts/mac_crawl.sh start' resumes"
  ;;

*) echo "usage: $0 start|status|stop"; exit 2 ;;
esac
