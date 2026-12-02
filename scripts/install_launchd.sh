#!/usr/bin/env bash
# Installs (or removes) the daily update as a launchd agent on this Mac.
#   ./scripts/install_launchd.sh            install, runs daily at 06:40 local time
#   ./scripts/install_launchd.sh 22 15      install at 22:15
#   ./scripts/install_launchd.sh --remove   uninstall
# If the Mac is asleep at that time, launchd runs the job when it wakes up.
set -eu
cd "$(dirname "$0")/.."
REPO="$(pwd)"
LABEL="am.armeps.procurementwatch.daily"
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
UIDN="$(id -u)"
if [ "${1:-}" = "--remove" ]; then
  launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
  rm -f "$DEST"; echo "removed"; exit 0
fi
HOUR="${1:-6}"; MINUTE="${2:-40}"
mkdir -p "$HOME/Library/LaunchAgents" logs
sed -e "s#__REPO__#$REPO#g" -e "s#__HOUR__#$HOUR#" -e "s#__MINUTE__#$MINUTE#" \
  scripts/launchd/$LABEL.plist.template > "$DEST"
plutil -lint "$DEST"
launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UIDN" "$DEST"
echo "installed: daily at $(printf '%02d:%02d' "$HOUR" "$MINUTE") local time. Log: $REPO/logs/daily.log"
echo "run it right now to test:  launchctl kickstart gui/$UIDN/$LABEL"
