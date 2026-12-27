#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_DIR="$APPLE_DIR/.build/release"
APP_BUNDLE="$APPLE_DIR/dist/Second Bot.app"
CONTENTS="$APP_BUNDLE/Contents"

cd "$APPLE_DIR"
swift build --disable-sandbox -c release --product SecondBotApp

rm -rf "$APP_BUNDLE"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources"

cp "$BUILD_DIR/SecondBotApp" "$CONTENTS/MacOS/SecondBotApp"
chmod +x "$CONTENTS/MacOS/SecondBotApp"

sed \
  -e 's/$(EXECUTABLE_NAME)/SecondBotApp/g' \
  -e 's/$(PRODUCT_BUNDLE_IDENTIFIER)/app.oshyun.secondbrain.macos/g' \
  "$APPLE_DIR/Config/Info-macOS.plist" > "$CONTENTS/Info.plist"

if command -v codesign >/dev/null 2>&1; then
  codesign --force --deep --sign - "$APP_BUNDLE"
fi

echo "Built: $APP_BUNDLE"
