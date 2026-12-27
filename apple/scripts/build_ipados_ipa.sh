#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$APPLE_DIR/.." && pwd)"
DIST_DIR="$APPLE_DIR/dist"
RELEASES_DIR="${RELEASES_DIR:-$REPO_ROOT/data/releases}"

if ! command -v xcodebuild >/dev/null 2>&1 || ! xcodebuild -version >/dev/null 2>&1; then
  echo "ERROR: Full Xcode가 활성화되어 있지 않습니다. App Store에서 Xcode 설치 후 실행하세요:" >&2
  echo "  sudo xcode-select -s /Applications/Xcode.app/Contents/Developer" >&2
  exit 1
fi

if ! xcodebuild -showsdks 2>/dev/null | grep -q "iphoneos"; then
  echo "ERROR: iOS SDK(iphoneos)가 설치되어 있지 않습니다. Xcode → Settings → Platforms에서 iOS 플랫폼을 설치하세요." >&2
  exit 1
fi

if ! command -v xcodegen >/dev/null 2>&1; then
  echo "ERROR: xcodegen이 설치되어 있지 않습니다. 'brew install xcodegen' 후 다시 실행하세요." >&2
  exit 1
fi

if [ -z "${DEVELOPMENT_TEAM:-}" ]; then
  echo "ERROR: DEVELOPMENT_TEAM 환경변수가 필요합니다. (예: DEVELOPMENT_TEAM=ABCDE12345 $0)" >&2
  exit 1
fi

EXPORT_METHOD="${EXPORT_METHOD:-ad-hoc}"
PUBLISH="${PUBLISH:-0}"

VERSION="$(grep -A1 'CFBundleShortVersionString' "$APPLE_DIR/Config/Info-iPadOS.plist" | tail -n1 | sed -E 's/.*<string>([^<]+)<\/string>.*/\1/')"
VERSION="${VERSION:-1.0.0}"
BUILD_NO="$(grep -A1 'CFBundleVersion' "$APPLE_DIR/Config/Info-iPadOS.plist" | tail -n1 | sed -E 's/.*<string>([^<]+)<\/string>.*/\1/')"
BUILD_NO="${BUILD_NO:-1}"

cd "$APPLE_DIR"
xcodegen generate

ARCHIVE_PATH="$DIST_DIR/SecondBot-iPadOS.xcarchive"
EXPORT_DIR="$DIST_DIR/ipa"
EXPORT_PLIST="$DIST_DIR/ExportOptions.plist"
IPA_NAME="second-bot-ipados-v${VERSION}-b${BUILD_NO}.ipa"

rm -rf "$ARCHIVE_PATH" "$EXPORT_DIR"
mkdir -p "$DIST_DIR" "$EXPORT_DIR"

cat > "$EXPORT_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>method</key>
    <string>${EXPORT_METHOD}</string>
    <key>teamID</key>
    <string>${DEVELOPMENT_TEAM}</string>
    <key>signingStyle</key>
    <string>automatic</string>
</dict>
</plist>
EOF

xcodebuild archive \
  -project "$APPLE_DIR/SecondBotApple.xcodeproj" \
  -scheme "SecondBot-iPadOS" \
  -configuration Release \
  -destination "generic/platform=iOS" \
  -archivePath "$ARCHIVE_PATH" \
  DEVELOPMENT_TEAM="$DEVELOPMENT_TEAM" \
  -allowProvisioningUpdates

xcodebuild -exportArchive \
  -archivePath "$ARCHIVE_PATH" \
  -exportPath "$EXPORT_DIR" \
  -exportOptionsPlist "$EXPORT_PLIST" \
  -allowProvisioningUpdates

EXPORTED_IPA="$(find "$EXPORT_DIR" -maxdepth 1 -name "*.ipa" | head -n 1)"
if [ -z "$EXPORTED_IPA" ]; then
  echo "ERROR: Export된 .ipa 파일을 찾지 못했습니다." >&2
  exit 1
fi

cp -f "$EXPORTED_IPA" "$DIST_DIR/$IPA_NAME"
echo "Created IPA: $DIST_DIR/$IPA_NAME"

if [ "$PUBLISH" = "1" ]; then
  mkdir -p "$RELEASES_DIR"
  cp -f "$DIST_DIR/$IPA_NAME" "$RELEASES_DIR/$IPA_NAME"
  echo "Published: $RELEASES_DIR/$IPA_NAME"
fi
