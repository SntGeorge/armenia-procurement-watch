#!/bin/bash
# Crawl a tid range on the Mac as a launchd agent. No upload to any release.
#   scripts/mac_crawl.sh start [from to]   install + start (or resume). No range = 1 32999 (the first night crawl)
#   scripts/mac_crawl.sh status            every installed range: state, progress, last log lines
#   scripts/mac_crawl.sh stop  [from to]   stop + remove that agent (no range = 1 32999); start again later to resume
#   scripts/mac_crawl.sh start-lang hy|ru  collect the Armenian / Russian version of every tid that is HTTP 200 in the English
#                                          index (~/apw-data/raw-en); own store ~/apw-data/raw-hy|raw-ru, own log crawl-lang-hy|ru.log
#                                          --index-from DIR takes the English index from another store (default ~/apw-data/raw-en)
#   scripts/mac_crawl.sh stop-lang  hy|ru  stop + remove that agent (progress is kept; start-lang resumes and picks up new English tids)
#
# Everything lives in ~/apw-data (outside iCloud/Desktop): pages ~/apw-data/raw-en (shared by all ranges, resume = the index),
# a code copy, a venv, logs. The repo is only read by `start`, so macOS Desktop privacy rules do not block the background job.
# Ranges must not overlap. Each running range is its own process (its own rate limit and slow-site governor).
set -euo pipefail

DATA="$HOME/apw-data"
RAW="$DATA/raw-en"   # the main English store (the merged one; the older Mac-only copy is raw-old-mac)
PREFIX="am.armeps.procurementwatch"
LEGACY_FROM=1; LEGACY_TO=32999   # the first agent: label ...oldcrawl, log crawl.log, markers DONE / STOP_FATAL

USAGE="usage: $0 start [from to] | status | stop [from to] | start-lang hy|ru [--index-from DIR] | stop-lang hy|ru"
cmd="${1:-}"; FROM="${2:-$LEGACY_FROM}"; TO="${3:-$LEGACY_TO}"
LANG_CODE=""
case "$cmd" in
  start-lang|stop-lang|run-lang)
    LANG_CODE="${2:-}"
    case "$LANG_CODE" in hy|ru) ;; *) echo "language must be hy or ru"; echo "$USAGE"; exit 2 ;; esac
    FROM=1; TO=1   # unused: a language crawl takes its tids from the English index
    INDEX_FROM="$RAW"   # --index-from DIR: another English store (default ~/apw-data/raw-en)
    if [ "${3:-}" = "--index-from" ]; then
      [ -n "${4:-}" ] || { echo "--index-from needs a folder"; echo "$USAGE"; exit 2; }
      INDEX_FROM="$4"
    elif [ -n "${3:-}" ]; then echo "$USAGE"; exit 2; fi ;;
esac
if [ "$cmd" = start ] || [ "$cmd" = stop ] || [ "$cmd" = run ]; then
  case "$FROM$TO" in *[!0-9]*|"") echo "from/to must be numbers"; echo "$USAGE"; exit 2 ;; esac
  [ "$FROM" -le "$TO" ] || { echo "from must be <= to"; echo "$USAGE"; exit 2; }
fi
if [ -n "$LANG_CODE" ]; then
  LABEL="$PREFIX.lang-$LANG_CODE"; LOG="$DATA/crawl-lang-$LANG_CODE.log"; DONE="$DATA/DONE-lang-$LANG_CODE"; FATAL="$DATA/STOP_FATAL-lang-$LANG_CODE"
elif [ "$FROM" = "$LEGACY_FROM" ] && [ "$TO" = "$LEGACY_TO" ]; then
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
start|start-lang)
  REPO="$(cd "$(dirname "$0")/.." && pwd)"
  if [ -z "$LANG_CODE" ]; then
    while read -r f t; do   # refuse overlaps with OTHER installed ranges
      [ -n "${f:-}" ] || continue
      [ "$f $t" = "$FROM $TO" ] && continue
      if [ "$FROM" -le "$t" ] && [ "$f" -le "$TO" ]; then echo "range $FROM-$TO overlaps the installed range $f-$t"; exit 1; fi
    done < <(installed_ranges)
  elif [ ! -s "$INDEX_FROM/_index.jsonl" ]; then
    echo "no English index in $INDEX_FROM/_index.jsonl: collect the English pages first"; exit 1
  fi
  if [ -x "$REPO/.venv/bin/python" ]; then
    BASE_PY="$("$REPO/.venv/bin/python" -c 'import sys; print(sys._base_executable)')"
  else
    BASE_PY="$(command -v python3)"
  fi
  mkdir -p "$RAW" "$DATA/app" "$HOME/Library/LaunchAgents"
  [ -z "$LANG_CODE" ] || mkdir -p "$DATA/raw-$LANG_CODE"
  [ -x "$DATA/venv/bin/python" ] || "$BASE_PY" -m venv "$DATA/venv"
  "$DATA/venv/bin/pip" install -q -r "$REPO/requirements.txt"
  rsync -a --delete --exclude __pycache__ "$REPO/src/apw/" "$DATA/app/apw/"
  # replace the script atomically (rename): a bash that is running the old copy keeps reading the old file
  cp "$REPO/scripts/mac_crawl.sh" "$DATA/app/.mac_crawl.sh.new" && mv -f "$DATA/app/.mac_crawl.sh.new" "$DATA/app/mac_crawl.sh"
  rm -f "$FATAL" "$DONE"
  if [ -n "$LANG_CODE" ]; then RUNARGS="<string>run-lang</string><string>$LANG_CODE</string><string>--index-from</string><string>$INDEX_FROM</string>"; else RUNARGS="<string>run</string><string>$FROM</string><string>$TO</string>"; fi
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DATA/app/mac_crawl.sh</string>$RUNARGS</array>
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
  if [ -n "$LANG_CODE" ]; then
    echo "started: $LANG_CODE version of the English-200 tids -> $DATA/raw-$LANG_CODE, log: $LOG (resumes by itself after a restart or an error)"
  else
    echo "started: tids $FROM-$TO -> $RAW, log: $LOG (resumes by itself after a restart or an error)"
  fi
  ;;

run)  # executed by launchd, from the copy in ~/apw-data/app
  export PYTHONPATH="$DATA/app" PYTHONUNBUFFERED=1
  PY="${PYBIN:-$DATA/venv/bin/python}"
  [ -f "$DONE" ] && { echo "$(date '+%F %T') already finished" >> "$LOG"; exit 0; }
  [ -f "$FATAL" ] && { echo "$(date '+%F %T') not started: the site asked us to stop earlier; delete $FATAL to retry" >> "$LOG"; exit 0; }
  echo "$(date '+%F %T') crawl start/resume: tids $FROM-$TO" >> "$LOG"
  set +e
  /usr/bin/caffeinate -i "$PY" -m apw.collect --start "$FROM" --end "$TO" --out "$RAW" --workers 2 >> "$LOG" 2>&1
  rc=$?
  echo "$(date '+%F %T') collector exit code $rc" >> "$LOG"
  case "$rc" in
    0) touch "$DONE"; exit 0 ;;                 # finished everything: do not restart
    3) touch "$FATAL"; exit 0 ;;                # 401/403/429...: never retry automatically
    *) exit "$rc" ;;                            # errors / killed: launchd restarts after 5 minutes
  esac
  ;;

run-lang)  # executed by launchd, from the copy in ~/apw-data/app: same pace (1.5 s, 2 workers) and slow-site governor as the main crawl
  export PYTHONPATH="$DATA/app" PYTHONUNBUFFERED=1
  PY="${PYBIN:-$DATA/venv/bin/python}"
  [ -f "$DONE" ] && { echo "$(date '+%F %T') already finished" >> "$LOG"; exit 0; }
  [ -f "$FATAL" ] && { echo "$(date '+%F %T') not started: the site asked us to stop earlier; delete $FATAL to retry" >> "$LOG"; exit 0; }
  echo "$(date '+%F %T') $LANG_CODE crawl start/resume" >> "$LOG"
  set +e
  /usr/bin/caffeinate -i "$PY" -m apw.collect --lang "$LANG_CODE" --index-from "$INDEX_FROM" --out "$DATA/raw-$LANG_CODE" --workers 2 >> "$LOG" 2>&1
  rc=$?
  echo "$(date '+%F %T') collector exit code $rc" >> "$LOG"
  case "$rc" in
    0) touch "$DONE"; exit 0 ;;
    3) touch "$FATAL"; exit 0 ;;
    *) exit "$rc" ;;
  esac
  ;;

status)
  ranges="$(installed_ranges || true)"
  lang_agents=""
  for lc in hy ru; do [ -e "$HOME/Library/LaunchAgents/$PREFIX.lang-$lc.plist" ] && lang_agents="$lang_agents $lc"; done
  [ -n "$ranges" ] || [ -n "$lang_agents" ] || echo "no crawl agent installed"
  while read -r f t; do
    [ -n "${f:-}" ] || continue
    if [ "$f" = "$LEGACY_FROM" ] && [ "$t" = "$LEGACY_TO" ]; then L="$PREFIX.oldcrawl"; G="$DATA/crawl.log"; D="$DATA/DONE"; X="$DATA/STOP_FATAL"
    else L="$PREFIX.crawl-$f-$t"; G="$DATA/crawl-$f-$t.log"; D="$DATA/DONE-$f-$t"; X="$DATA/STOP_FATAL-$f-$t"; fi
    echo "== tids $f-$t"
    launchctl print "gui/$UID/$L" 2>/dev/null | grep -E "^\s*(state|pid|last exit code) =" || echo "  not loaded"
    [ -f "$D" ] && echo "  FINISHED"
    [ -f "$X" ] && echo "  STOPPED: the site asked us to stop (delete $X, then start)"
    if [ -f "$RAW/_index.jsonl" ]; then
      n="$(awk -F'[:,]' -v a="$f" -v b="$t" '{x=$2+0; if (x>=a && x<=b) n++} END {print n+0}' "$RAW/_index.jsonl")"
      echo "  tids processed: $n of $((t - f + 1))"
    fi
    grep -E "progress:|governor|STOPPED|collector exit" "$G" 2>/dev/null | tail -3 | sed 's/^/  /' || true
  done <<< "$ranges"
  for lc in $lang_agents; do
    L="$PREFIX.lang-$lc"; G="$DATA/crawl-lang-$lc.log"; D="$DATA/DONE-lang-$lc"; X="$DATA/STOP_FATAL-lang-$lc"
    echo "== language $lc (English-200 tids -> $DATA/raw-$lc)"
    launchctl print "gui/$UID/$L" 2>/dev/null | grep -E "^\s*(state|pid|last exit code) =" || echo "  not loaded"
    [ -f "$D" ] && echo "  FINISHED (start-lang $lc again after more English pages arrive)"
    [ -f "$X" ] && echo "  STOPPED: the site asked us to stop (delete $X, then start-lang $lc)"
    total="$(grep -c '"status": 200,' "$RAW/_index.jsonl" 2>/dev/null || true)"
    done_n="$({ wc -l < "$DATA/raw-$lc/_index.jsonl"; } 2>/dev/null | tr -d ' ' || true)"
    echo "  tids processed: ${done_n:-0} of ${total:-0} (English pages)"
    grep -E "progress:|governor|STOPPED|collector exit" "$G" 2>/dev/null | tail -3 | sed 's/^/  /' || true
  done
  [ -d "$RAW" ] && echo "== pages saved in total: $(find "$RAW" -maxdepth 1 -name '*.html.gz' | wc -l | tr -d ' ')"
  ;;

stop|stop-lang)
  if [ -n "$LANG_CODE" ]; then
    launchctl bootout "gui/$UID/$LABEL" 2>/dev/null && echo "stopped $LANG_CODE" || echo "$LANG_CODE was not running"
    rm -f "$PLIST"
    echo "progress is kept in $DATA/raw-$LANG_CODE; 'scripts/mac_crawl.sh start-lang $LANG_CODE' resumes"
  else
    launchctl bootout "gui/$UID/$LABEL" 2>/dev/null && echo "stopped $FROM-$TO" || echo "$FROM-$TO was not running"
    rm -f "$PLIST"
    echo "progress is kept in $RAW; 'scripts/mac_crawl.sh start $FROM $TO' resumes"
  fi
  ;;

*) echo "$USAGE"; exit 2 ;;
esac
