#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION_FILE="$ROOT_DIR/android/version.properties"
RELEASES_DIR="${DATA_DIR:-$ROOT_DIR/data}/releases"
PY_BIN="$ROOT_DIR/.venv/bin/python3"
if [[ ! -x "$PY_BIN" ]]; then
  PY_BIN="$(command -v python3)"
fi

BUMP="none"
CUSTOM_VERSION_NAME=""
NOTES=""
SEND_NOTIFY=0
MANDATORY="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bump)
      BUMP="${2:-none}"
      shift 2
      ;;
    --version-name)
      CUSTOM_VERSION_NAME="${2:-}"
      shift 2
      ;;
    --notes)
      NOTES="${2:-}"
      shift 2
      ;;
    --notify)
      SEND_NOTIFY=1
      shift
      ;;
    --mandatory)
      MANDATORY="true"
      shift
      ;;
    *)
      echo "사용법: $0 [--bump patch|minor|major|none] [--version-name X.Y.Z] [--notes \"변경사항\"] [--notify] [--mandatory]" >&2
      exit 1
      ;;
  esac
done

# 1. version.properties 로드 및 선택적 bump
read -r NEW_CODE NEW_NAME < <("$PY_BIN" - "$VERSION_FILE" "$BUMP" "$CUSTOM_VERSION_NAME" <<'PY'
import pathlib, re, sys

vpath = pathlib.Path(sys.argv[1])
bump = sys.argv[2].strip().lower()
custom_name = sys.argv[3].strip()

props = {}
if vpath.exists():
    for line in vpath.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()

code = int(props.get("VERSION_CODE", "1"))
name = props.get("VERSION_NAME", "1.0.0")

if bump not in ("none", ""):
    code += 1
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", name)
    if m:
        maj, mn, pat = map(int, m.groups())
        if bump == "major":
            name = f"{maj + 1}.0.0"
        elif bump == "minor":
            name = f"{maj}.{mn + 1}.0"
        elif bump == "patch":
            name = f"{maj}.{mn}.{pat + 1}"
        else:
            print(f"알 수 없는 bump 옵션: {bump}", file=sys.stderr)
            sys.exit(1)

if custom_name:
    if bump == "none":
        code += 1
    name = custom_name

vpath.write_text(f"VERSION_CODE={code}\nVERSION_NAME={name}\n", encoding="utf-8")
print(f"{code} {name}")
PY
)

echo "[publish_apk] 배포 버전: v${NEW_NAME} (versionCode=${NEW_CODE})"

# 2. APK 빌드 (기존 debug keystore 고정 서명으로 기기 원터치 덮어쓰기 업그레이드 보장)
"$ROOT_DIR/scripts/build_apk.sh" debug

BUILT_APK="$ROOT_DIR/android/app/build/outputs/apk/debug/app-debug.apk"
if [[ ! -f "$BUILT_APK" ]]; then
  echo "[publish_apk] 빌드된 APK가 없습니다: $BUILT_APK" >&2
  exit 1
fi

# 3. releases 디렉토리 복사 및 SHA-256 / 파일 크기 계산 + latest.json 원자적 기록
mkdir -p "$RELEASES_DIR"
DEST_NAME="second-bot-v${NEW_NAME}-c${NEW_CODE}.apk"
DEST_PATH="$RELEASES_DIR/$DEST_NAME"
cp "$BUILT_APK" "$DEST_PATH"

"$PY_BIN" - "$DEST_PATH" "$DEST_NAME" "$NEW_CODE" "$NEW_NAME" "$NOTES" "$MANDATORY" "$RELEASES_DIR/latest.json" <<'PY'
import hashlib, json, os, pathlib, sys, time

apk_path, filename, code_s, name, notes, mandatory_s, latest_path = sys.argv[1:8]
h = hashlib.sha256()
with open(apk_path, "rb") as fh:
    for chunk in iter(lambda: fh.read(65536), b""):
        h.update(chunk)

meta = {
    "versionCode": int(code_s),
    "versionName": name,
    "filename": filename,
    "sha256": h.hexdigest(),
    "fileSize": os.path.getsize(apk_path),
    "changelog": notes,
    "publishedAt": time.time(),
    "mandatory": mandatory_s.lower() == "true",
}
tmp_path = f"{latest_path}.tmp.{os.getpid()}"
pathlib.Path(tmp_path).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.replace(tmp_path, latest_path)
print(f"[publish_apk] 메타데이터 저장 완료: {latest_path} (sha256={meta['sha256'][:16]}..., size={meta['fileSize']})")
PY

# 4. 선택적 FCM 업데이트 푸시 발송
if [[ "$SEND_NOTIFY" -eq 1 ]]; then
  echo "[publish_apk] 등록된 모든 기기에 업데이트 FCM 알림 발송 중…"
  PYTHONPATH="$ROOT_DIR/src" "$PY_BIN" - <<'PY'
import asyncio
from bot.web.app_update import build_update_fcm_notification, get_latest_release
from bot.web.fcm import is_fcm_configured, send_fcm_notification

rel = get_latest_release()
if not rel:
    print("[publish_apk] latest.json 로드 실패 — 알림 생략")
elif not is_fcm_configured():
    print("[publish_apk] FCM 미설정 — 알림 생략")
else:
    res = asyncio.run(send_fcm_notification(build_update_fcm_notification(rel)))
    print(f"[publish_apk] FCM 업데이트 알림 발송 결과: {res}")
PY
fi

echo "[publish_apk] 배포 완료: $DEST_PATH"
