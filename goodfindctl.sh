#!/bin/sh
set -eu

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
LABEL="com.goodfind.local"
DOMAIN="gui/$(id -u)"
SERVICE="$DOMAIN/$LABEL"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
URL="http://127.0.0.1:8765"

usage() {
  echo "Usage: sh $ROOT/goodfindctl.sh {start|stop|restart|status}"
}

loaded() {
  launchctl print "$SERVICE" >/dev/null 2>&1
}

start_service() {
  if loaded; then
    if curl -fsS "$URL/api/state" >/dev/null 2>&1; then
      echo "Goodfind is already running at $URL"
    else
      launchctl kickstart "$SERVICE"
      echo "Started Goodfind background service."
    fi
    return
  fi

  if [ ! -f "$PLIST" ]; then
    if [ ! -x "$ROOT/.venv/bin/python" ]; then
      python3 -m venv "$ROOT/.venv"
      "$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
    fi
    mkdir -p "$ROOT/data"
    "$ROOT/.venv/bin/python" "$ROOT/launch_goodfind.py" install
    return
  fi

  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "Started Goodfind background service."
}

stop_service() {
  if loaded; then
    launchctl bootout "$DOMAIN" "$PLIST"
  fi

  # Also stop an instance started by the older start-goodfind.command script.
  PID_FILE="$ROOT/data/app.pid"
  if [ -f "$PID_FILE" ]; then
    PID="$(cat "$PID_FILE")"
    case "$PID" in
      ''|*[!0-9]*) ;;
      *)
        PROCESS="$(ps -p "$PID" -o command= 2>/dev/null || true)"
        case "$PROCESS" in
          *"$ROOT/app.py"*) kill "$PID" 2>/dev/null || true ;;
        esac
        ;;
    esac
    rm -f "$PID_FILE"
  fi
  echo "Goodfind is stopped."
}

case "${1:-}" in
  start)
    start_service
    ;;
  stop)
    stop_service
    ;;
  restart)
    if loaded; then
      launchctl kickstart -k "$SERVICE"
      echo "Restarted Goodfind background service."
    else
      start_service
      if loaded; then
        launchctl kickstart -k "$SERVICE"
        echo "Restarted Goodfind background service."
      fi
    fi
    ;;
  status)
    if loaded; then
      if curl -fsS "$URL/api/state" >/dev/null 2>&1; then
        echo "Goodfind is running at $URL (managed by launchd)."
      else
        echo "Goodfind background service is loaded but the web app is not responding yet."
      fi
    elif curl -fsS "$URL/api/state" >/dev/null 2>&1; then
      echo "Goodfind is running at $URL (started outside launchd)."
    else
      echo "Goodfind is stopped."
    fi
    ;;
  *)
    usage
    exit 2
    ;;
esac
