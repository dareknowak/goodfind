#!/bin/sh
set -eu
cd "$(dirname "$0")"
PLIST="$HOME/Library/LaunchAgents/com.goodfind.local.plist"
if [ -f "$PLIST" ]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" >/dev/null 2>&1 || true
fi
if [ -f data/app.pid ]; then
  kill "$(cat data/app.pid)" >/dev/null 2>&1 || true
  rm -f data/app.pid
fi
echo "Goodfind has been stopped."
