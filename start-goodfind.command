#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p data
if [ ! -x notifications/GoodfindNotify.app/Contents/MacOS/GoodfindNotify ] || [ notifications/GoodfindNotify.swift -nt notifications/GoodfindNotify.app/Contents/MacOS/GoodfindNotify ]; then
  ./build-notifier.command
fi
if ! curl -fsS http://127.0.0.1:8765/api/state >/dev/null 2>&1; then
  if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
  fi
  nohup .venv/bin/python app.py >>data/app.log 2>&1 </dev/null &
  echo $! > data/app.pid
  sleep 1
fi
open http://127.0.0.1:8765
