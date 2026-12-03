#!/usr/bin/env bash
# Installs (or removes) the daily update as a launchd agent on this Mac.
#   ./scripts/install_launchd.sh            install, runs daily at 06:40 local time
#   ./scripts/install_launchd.sh 22 15      install at 22:15
#   ./scripts/install_launchd.sh --remove   uninstall
# If the Mac is asleep at that time, launchd runs the job when it wakes up.
set -eu
usage() { echo "usage: $0 [HOUR MINUTE | --remove]"; exit 2; }
case "$#" in
  0) ;;
  1) [ "$1" = "--remove" ] || usage ;;
  2) case "$1$2" in ''|*[!0-9]*) usage ;; esac; [ "$1" -le 23 ] && [ "$2" -le 59 ] || usage ;;
  *) usage ;;
esac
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
