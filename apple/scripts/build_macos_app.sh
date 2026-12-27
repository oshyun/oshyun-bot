#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$APPLE_DIR/.." && pwd)"
BUILD_DIR="$APPLE_DIR/.build/release"
DIST_DIR="$APPLE_DIR/dist"
APP_BUNDLE="$DIST_DIR/Second Bot.app"
CONTENTS="$APP_BUNDLE/Contents"
RELEASES_DIR="${RELEASES_DIR:-$REPO_ROOT/data/releases}"

VERSION="$(grep -A1 'CFBundleShortVersionString' "$APPLE_DIR/Config/Info-macOS.plist" | tail -n1 | sed -E 's/.*<string>([^<]+)<\/string>.*/\1/')"
VERSION="${VERSION:-1.0.0}"
BUILD_NO="$(grep -A1 'CFBundleVersion' "$APPLE_DIR/Config/Info-macOS.plist" | tail -n1 | sed -E 's/.*<string>([^<]+)<\/string>.*/\1/')"
BUILD_NO="${BUILD_NO:-1}"

ARCHIVE=0
PUBLISH=0
for arg in "$@"; do
  case "$arg" in
    --archive) ARCHIVE=1 ;;
    --publish) ARCHIVE=1; PUBLISH=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: $0 [--archive] [--publish]" >&2
      exit 1
      ;;
  esac
done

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
  SIGN_ID="${CODESIGN_IDENTITY:--}"
  if [ -f "$APPLE_DIR/Config/SecondBot-macOS.entitlements" ] && [ "$SIGN_ID" != "-" ]; then
    codesign --force --deep --options runtime --entitlements "$APPLE_DIR/Config/SecondBot-macOS.entitlements" --sign "$SIGN_ID" "$APP_BUNDLE"
  else
    codesign --force --deep --sign "$SIGN_ID" "$APP_BUNDLE"
  fi
fi

echo "Built: $APP_BUNDLE"

if [ "$ARCHIVE" -eq 1 ]; then
  ZIP_NAME="second-bot-macos-v${VERSION}-b${BUILD_NO}.app.zip"
  DMG_NAME="second-bot-macos-v${VERSION}-b${BUILD_NO}.dmg"
  ZIP_PATH="$DIST_DIR/$ZIP_NAME"
  DMG_PATH="$DIST_DIR/$DMG_NAME"

  rm -f "$ZIP_PATH" "$DMG_PATH"
  ditto -c -k --sequesterRsrc --keepParent "$APP_BUNDLE" "$ZIP_PATH"
  echo "Created ZIP: $ZIP_PATH"

  if command -v hdiutil >/dev/null 2>&1; then
    STAGING_DIR="$DIST_DIR/.dmg-staging"
    rm -rf "$STAGING_DIR"
    mkdir -p "$STAGING_DIR"
    cp -R "$APP_BUNDLE" "$STAGING_DIR/"
    ln -s /Applications "$STAGING_DIR/Applications"
    if hdiutil create -volname "Second Bot" -srcfolder "$STAGING_DIR" -ov -format UDZO "$DMG_PATH" >/dev/null; then
      echo "Created DMG: $DMG_PATH"
    else
      echo "Warning: hdiutil DMG creation failed (falling back to ZIP only)." >&2
      rm -f "$DMG_PATH"
    fi
    rm -rf "$STAGING_DIR"
  fi

  if [ "$PUBLISH" -eq 1 ]; then
    mkdir -p "$RELEASES_DIR"
    cp -f "$ZIP_PATH" "$RELEASES_DIR/$ZIP_NAME"
    echo "Published: $RELEASES_DIR/$ZIP_NAME"
    if [ -f "$DMG_PATH" ]; then
      cp -f "$DMG_PATH" "$RELEASES_DIR/$DMG_NAME"
      echo "Published: $RELEASES_DIR/$DMG_NAME"
    fi
  fi
fi
