#!/bin/sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
APP="$ROOT/notifications/GoodfindNotify.app"
CONTENTS="$APP/Contents"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources"
cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>GoodfindNotify</string>
  <key>CFBundleIdentifier</key><string>local.goodfind.notifications</string>
  <key>CFBundleName</key><string>Goodfind</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
PLIST
GOODFIND_SWIFT_CACHE="${TMPDIR:-/private/tmp}/goodfind-swift-module-cache"
GOODFIND_CLANG_CACHE="${TMPDIR:-/private/tmp}/goodfind-clang-module-cache"
mkdir -p "$GOODFIND_SWIFT_CACHE" "$GOODFIND_CLANG_CACHE"
SWIFT_MODULE_CACHE_PATH="$GOODFIND_SWIFT_CACHE" \
CLANG_MODULE_CACHE_PATH="$GOODFIND_CLANG_CACHE" \
swiftc -parse-as-library -O -framework AppKit -framework UserNotifications \
  -o "$CONTENTS/MacOS/GoodfindNotify" "$ROOT/notifications/GoodfindNotify.swift"
codesign --force --deep --sign - "$APP" >/dev/null
echo "Built Goodfind notification helper."
