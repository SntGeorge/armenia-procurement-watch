#!/bin/bash
# Crawl a tid range on the Mac as a launchd agent. No upload to any release.
#   scripts/mac_crawl.sh start [from to]   install + start (or resume). No range = 1 32999 (the first night crawl)
#   scripts/mac_crawl.sh status            every installed range: state, progress, last log lines
#   scripts/mac_crawl.sh stop  [from to]   stop + remove that agent (no range = 1 32999); start again later to resume
#
# Everything lives in ~/apw-data (outside iCloud/Desktop): pages ~/apw-data/raw (shared by all ranges, resume = the index),
# a code copy, a venv, logs. The repo is only read by `start`, so macOS Desktop privacy rules do not block the background job.
# Ranges must not overlap. Each running range is its own process (its own rate limit and slow-site governor).
set -euo pipefail

DATA="$HOME/apw-data"
PREFIX="am.armeps.procurementwatch"
LEGACY_FROM=1; LEGACY_TO=32999   # the first agent: label ...oldcrawl, log crawl.log, markers DONE / STOP_FATAL

USAGE="usage: $0 start [from to] | status | stop [from to]"
cmd="${1:-}"; FROM="${2:-$LEGACY_FROM}"; TO="${3:-$LEGACY_TO}"
if [ "$cmd" = start ] || [ "$cmd" = stop ] || [ "$cmd" = run ]; then
  case "$FROM$TO" in *[!0-9]*|"") echo "from/to must be numbers"; echo "$USAGE"; exit 2 ;; esac
  [ "$FROM" -le "$TO" ] || { echo "from must be <= to"; echo "$USAGE"; exit 2; }
fi
if [ "$FROM" = "$LEGACY_FROM" ] && [ "$TO" = "$LEGACY_TO" ]; then
  LABEL="$PREFIX.oldcrawl"; LOG="$DATA/crawl.log"; DONE="$DATA/DONE"; FATAL="$DATA/STOP_FATAL"
else
  LABEL="$PREFIX.crawl-$FROM-$TO"; LOG="$DATA/crawl-$FROM-$TO.log"; DONE="$DATA/DONE-$FROM-$TO"; FATAL="$DATA/STOP_FATAL-$FROM-$TO"
fi
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

installed_ranges() {  # "from to" of every installed agent
  for f in "$HOME/Library/LaunchAgents/$PREFIX".oldcrawl.plist "$HOME/Library/LaunchAgents/$PREFIX".crawl-*.plist; do
    [ -e "$f" ] || continue
    b="$(basename "$f" .plist)"; b="${b#$PREFIX.}"
    if [ "$b" = oldcrawl ]; then echo "$LEGACY_FROM $LEGACY_TO"; else r="${b#crawl-}"; echo "${r%-*} ${r#*-}"; fi
  done
}

case "$cmd" in
start)
  REPO="$(cd "$(dirname "$0")/.." && pwd)"
  while read -r f t; do   # refuse overlaps with OTHER installed ranges
    [ -n "${f:-}" ] || continue
    [ "$f $t" = "$FROM $TO" ] && continue
    if [ "$FROM" -le "$t" ] && [ "$f" -le "$TO" ]; then echo "range $FROM-$TO overlaps the installed range $f-$t"; exit 1; fi
  done < <(installed_ranges)
  if [ -x "$REPO/.venv/bin/python" ]; then
    BASE_PY="$("$REPO/.venv/bin/python" -c 'import sys; print(sys._base_executable)')"
  else
    BASE_PY="$(command -v python3)"
  fi
  mkdir -p "$DATA/raw" "$DATA/app" "$HOME/Library/LaunchAgents"
  [ -x "$DATA/venv/bin/python" ] || "$BASE_PY" -m venv "$DATA/venv"
  "$DATA/venv/bin/pip" install -q -r "$REPO/requirements.txt"
  rsync -a --delete --exclude __pycache__ "$REPO/src/apw/" "$DATA/app/apw/"
  # replace the script atomically (rename): a bash that is running the old copy keeps reading the old file
  cp "$REPO/scripts/mac_crawl.sh" "$DATA/app/.mac_crawl.sh.new" && mv -f "$DATA/app/.mac_crawl.sh.new" "$DATA/app/mac_crawl.sh"
  rm -f "$FATAL" "$DONE"
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DATA/app/mac_crawl.sh</string><string>run</string><string>$FROM</string><string>$TO</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>$LOG.launchd</string>
  <key>StandardErrorPath</key><string>$LOG.launchd</string>
</dict>
</plist>
PLIST
  launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$UID" "$PLIST"
  echo "started: tids $FROM-$TO -> $DATA/raw, log: $LOG (resumes by itself after a restart or an error)"
  ;;

run)  # executed by launchd, from the copy in ~/apw-data/app
  export PYTHONPATH="$DATA/app" PYTHONUNBUFFERED=1
  PY="${PYBIN:-$DATA/venv/bin/python}"
  [ -f "$DONE" ] && { echo "$(date '+%F %T') already finished" >> "$LOG"; exit 0; }
  [ -f "$FATAL" ] && { echo "$(date '+%F %T') not started: the site asked us to stop earlier; delete $FATAL to retry" >> "$LOG"; exit 0; }
  echo "$(date '+%F %T') crawl start/resume: tids $FROM-$TO" >> "$LOG"
  set +e
  /usr/bin/caffeinate -i "$PY" -m apw.collect --start "$FROM" --end "$TO" --out "$DATA/raw" --workers 2 >> "$LOG" 2>&1
  rc=$?
  echo "$(date '+%F %T') collector exit code $rc" >> "$LOG"
  case "$rc" in
    0) touch "$DONE"; exit 0 ;;                 # finished everything: do not restart
    3) touch "$FATAL"; exit 0 ;;                # 401/403/429...: never retry automatically
    *) exit "$rc" ;;                            # errors / killed: launchd restarts after 5 minutes
  esac
  ;;

status)
  ranges="$(installed_ranges || true)"
  [ -n "$ranges" ] || echo "no crawl agent installed"
  while read -r f t; do
    [ -n "${f:-}" ] || continue
    if [ "$f" = "$LEGACY_FROM" ] && [ "$t" = "$LEGACY_TO" ]; then L="$PREFIX.oldcrawl"; G="$DATA/crawl.log"; D="$DATA/DONE"; X="$DATA/STOP_FATAL"
    else L="$PREFIX.crawl-$f-$t"; G="$DATA/crawl-$f-$t.log"; D="$DATA/DONE-$f-$t"; X="$DATA/STOP_FATAL-$f-$t"; fi
    echo "== tids $f-$t"
    launchctl print "gui/$UID/$L" 2>/dev/null | grep -E "^\s*(state|pid|last exit code) =" || echo "  not loaded"
    [ -f "$D" ] && echo "  FINISHED"
    [ -f "$X" ] && echo "  STOPPED: the site asked us to stop (delete $X, then start)"
    if [ -f "$DATA/raw/_index.jsonl" ]; then
      n="$(awk -F'[:,]' -v a="$f" -v b="$t" '{x=$2+0; if (x>=a && x<=b) n++} END {print n+0}' "$DATA/raw/_index.jsonl")"
      echo "  tids processed: $n of $((t - f + 1))"
    fi
    grep -E "progress:|governor|STOPPED|collector exit" "$G" 2>/dev/null | tail -3 | sed 's/^/  /' || true
  done <<< "$ranges"
  [ -d "$DATA/raw" ] && echo "== pages saved in total: $(find "$DATA/raw" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ')"
  ;;

stop)
  launchctl bootout "gui/$UID/$LABEL" 2>/dev/null && echo "stopped $FROM-$TO" || echo "$FROM-$TO was not running"
  rm -f "$PLIST"
  echo "progress is kept in $DATA/raw; 'scripts/mac_crawl.sh start $FROM $TO' resumes"
  ;;

*) echo "$USAGE"; exit 2 ;;
esac
