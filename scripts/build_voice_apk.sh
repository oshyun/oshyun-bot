#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANDROID_DIR="$ROOT_DIR/android"
PUBLISH_FLAG="${1:-}"

# JAVA_HOME 자동 탐색
if [[ -z "${JAVA_HOME:-}" ]]; then
  if [[ -d "/Users/user/tools/temurin-17" ]]; then
    export JAVA_HOME="/Users/user/tools/temurin-17"
  elif command -v /usr/libexec/java_home >/dev/null 2>&1; then
    export JAVA_HOME="$(/usr/libexec/java_home -v 17 2>/dev/null || /usr/libexec/java_home)"
  fi
fi

# ANDROID_HOME 자동 탐색
if [[ -z "${ANDROID_HOME:-}" ]]; then
  if [[ -d "$HOME/Library/Android/sdk" ]]; then
    export ANDROID_HOME="$HOME/Library/Android/sdk"
  elif [[ -d "/opt/homebrew/share/android-commandlinetools" ]]; then
    export ANDROID_HOME="/opt/homebrew/share/android-commandlinetools"
  fi
fi

if [[ ! -x "$ANDROID_DIR/gradlew" ]]; then
  echo "[build_voice_apk] 실행 가능한 gradlew를 찾을 수 없습니다: $ANDROID_DIR/gradlew" >&2
  exit 1
fi

cd "$ANDROID_DIR"
./gradlew :voice-shortcut:assembleDebug --no-daemon

APK_PATH="$ANDROID_DIR/voice-shortcut/build/outputs/apk/debug/voice-shortcut-debug.apk"
if [[ ! -f "$APK_PATH" ]]; then
  echo "[build_voice_apk] APK를 찾지 못했습니다: $APK_PATH" >&2
  exit 1
fi

echo "[build_voice_apk] 빌드 완료: $APK_PATH"
ls -lh "$APK_PATH"

if [[ "$PUBLISH_FLAG" == "--publish" ]]; then
  RELEASES_DIR="${DATA_DIR:-$ROOT_DIR/data}/releases"
  mkdir -p "$RELEASES_DIR"
  DEST_PATH="$RELEASES_DIR/second-bot-voice-shortcut.apk"
  cp "$APK_PATH" "$DEST_PATH"
  echo "[build_voice_apk] 배포 완료: $DEST_PATH"
  ls -lh "$DEST_PATH"
fi
