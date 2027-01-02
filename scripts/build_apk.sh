#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANDROID_DIR="$ROOT_DIR/android"
BUILD_TYPE="${1:-debug}"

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
  echo "[build_apk] 실행 가능한 gradlew를 찾을 수 없습니다: $ANDROID_DIR/gradlew" >&2
  exit 1
fi

if [[ -f "$ANDROID_DIR/app/google-services.json" ]]; then
  echo "[build_apk] google-services.json 감지 — FCM 활성 상태로 빌드합니다."
else
  echo "[build_apk] google-services.json 없음 — WebView + 로컬 알림 채널 테스트 APK로 빌드합니다."
fi

case "$BUILD_TYPE" in
  debug)
    TASK="assembleDebug"
    APK_PATH="$ANDROID_DIR/app/build/outputs/apk/debug/app-debug.apk"
    ;;
  release)
    TASK="assembleRelease"
    APK_PATH="$ANDROID_DIR/app/build/outputs/apk/release/app-release.apk"
    ;;
  *)
    echo "사용법: $0 [debug|release]" >&2
    exit 1
    ;;
esac

cd "$ANDROID_DIR"
./gradlew "$TASK" --no-daemon

if [[ "$BUILD_TYPE" == "release" && ! -f "$APK_PATH" && -f "$ANDROID_DIR/app/build/outputs/apk/release/app-release-unsigned.apk" ]]; then
  APK_PATH="$ANDROID_DIR/app/build/outputs/apk/release/app-release-unsigned.apk"
fi

if [[ -f "$APK_PATH" ]]; then
  echo "[build_apk] 빌드 완료: $APK_PATH"
  ls -lh "$APK_PATH"
else
  echo "[build_apk] 빌드는 종료되었으나 APK를 찾지 못했습니다: $APK_PATH" >&2
  find "$ANDROID_DIR/app/build/outputs/apk" -name "*.apk" 2>/dev/null || true
  exit 1
fi
