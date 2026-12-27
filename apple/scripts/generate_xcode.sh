#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if ! command -v xcodegen >/dev/null 2>&1; then
  echo "xcodegen이 설치되어 있지 않습니다. 'brew install xcodegen' 후 다시 실행하세요." >&2
  exit 1
fi

if ! command -v xcodebuild >/dev/null 2>&1; then
  echo "Xcode가 설치되어 있지 않습니다. App Store에서 Xcode 설치 및 xcode-select 설정 후 다시 실행하세요." >&2
  exit 1
fi

cd "$APPLE_DIR"
xcodegen generate
echo "Generated SecondBotApple.xcodeproj in $APPLE_DIR"
