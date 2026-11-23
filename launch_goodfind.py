#!/usr/bin/env python3
"""Install or remove Goodfind's per-user macOS launch agent."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PLIST = Path.home() / "Library" / "LaunchAgents" / "com.goodfind.local.plist"
DOMAIN = "gui/" + str(os.getuid())

def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "install"
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    if action == "uninstall":
        subprocess.run(["launchctl", "bootout", DOMAIN, str(PLIST)], check=False)
        PLIST.unlink(missing_ok=True)
        return
    subprocess.run([str(APP_DIR / "build-notifier.command")], check=True)
    definition = {
        "Label": "com.goodfind.local",
        "ProgramArguments": [str(APP_DIR / ".venv" / "bin" / "python"), str(APP_DIR / "app.py")],
        "WorkingDirectory": str(APP_DIR),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(APP_DIR / "data" / "app.log"),
        "StandardErrorPath": str(APP_DIR / "data" / "app.log"),
    }
    PLIST.write_bytes(plistlib.dumps(definition))
    subprocess.run(["launchctl", "bootout", DOMAIN, str(PLIST)], check=False, capture_output=True)
    subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)
    subprocess.run(["launchctl", "enable", DOMAIN + "/com.goodfind.local"], check=False)
    print("Goodfind will run in the background when you sign in.")
    print("Open http://127.0.0.1:8765 to use the app.")

if __name__ == "__main__":
    main()
