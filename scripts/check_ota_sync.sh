#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GIT_COMMON_DIR="$(git -C "$ROOT_DIR" rev-parse --git-common-dir 2>/dev/null || true)"
if [[ -n "$GIT_COMMON_DIR" ]]; then
  if [[ "$GIT_COMMON_DIR" != /* ]]; then
    GIT_COMMON_DIR="$(cd "$ROOT_DIR/$GIT_COMMON_DIR" && pwd)"
  fi
  MAIN_REPO_DIR="$(dirname "$GIT_COMMON_DIR")"
else
  MAIN_REPO_DIR="$ROOT_DIR"
fi

VERSION_FILE="${OTA_VERSION_FILE:-$ROOT_DIR/android/version.properties}"
RELEASES_DIR="${DATA_DIR:-$MAIN_REPO_DIR/data}/releases"
LATEST_FILE="$RELEASES_DIR/latest.json"
PY_BIN="$ROOT_DIR/.venv/bin/python3"
if [[ ! -x "$PY_BIN" ]]; then
  PY_BIN="$MAIN_REPO_DIR/.venv/bin/python3"
fi
if [[ ! -x "$PY_BIN" ]]; then
  PY_BIN="$(command -v python3)"
fi

CHECK_GIT=1
if [[ "${1:-}" == "--no-git" ]]; then
  CHECK_GIT=0
fi

"$PY_BIN" - "$ROOT_DIR" "$VERSION_FILE" "$RELEASES_DIR" "$LATEST_FILE" "$CHECK_GIT" <<'PY'
import json
import pathlib
import subprocess
import sys

root_dir = pathlib.Path(sys.argv[1])
version_file = pathlib.Path(sys.argv[2])
releases_dir = pathlib.Path(sys.argv[3])
latest_file = pathlib.Path(sys.argv[4])
check_git = sys.argv[5] == "1"

if not version_file.is_file():
    print(f"[check_ota_sync] version.properties 없음: {version_file}", file=sys.stderr)
    sys.exit(1)

props = {}
for line in version_file.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    props[k.strip()] = v.strip()

prop_code = int(props.get("VERSION_CODE", "0"))
prop_name = props.get("VERSION_NAME", "").strip()
if prop_code <= 0 or not prop_name:
    print(f"[check_ota_sync] version.properties 값 비정상: {props}", file=sys.stderr)
    sys.exit(1)

if not latest_file.is_file():
    print(f"[check_ota_sync] latest.json 없음: {latest_file}", file=sys.stderr)
    sys.exit(1)

meta = json.loads(latest_file.read_text(encoding="utf-8"))
meta_code = int(meta.get("versionCode") or 0)
meta_name = str(meta.get("versionName") or "").strip()
meta_file = str(meta.get("filename") or "").strip()
published_at = float(meta.get("publishedAt") or 0.0)

errors = []
if prop_code != meta_code or prop_name != meta_name:
    errors.append(
        f"버전 불일치: version.properties=v{prop_name}(c{prop_code}) != latest.json=v{meta_name}(c{meta_code})"
    )

apk_path = releases_dir / meta_file if meta_file else None
if not meta_file or not apk_path or not apk_path.is_file() or apk_path.stat().st_size <= 0:
    errors.append(f"APK 파일 없음 또는 빈 파일: {apk_path}")

if check_git:
    dirty = subprocess.run(
        ["git", "-C", str(root_dir), "status", "--porcelain", "--", "android", ":!android/version.properties"],
        capture_output=True,
        text=True,
    )
    if dirty.returncode == 0 and dirty.stdout.strip():
        lines = [ln for ln in dirty.stdout.splitlines() if ln.strip()]
        errors.append(f"미커밋 android/ 변경 {len(lines)}건 존재 — 커밋 후 publish_apk.sh 필요")

    last_android = subprocess.run(
        [
            "git",
            "-C",
            str(root_dir),
            "log",
            "-1",
            "--format=%ct %h %s",
            "--",
            "android",
            ":!android/version.properties",
        ],
        capture_output=True,
        text=True,
    )
    if last_android.returncode == 0 and last_android.stdout.strip():
        parts = last_android.stdout.strip().split(" ", 2)
        commit_ts = float(parts[0])
        if commit_ts > published_at:
            errors.append(
                f"최신 android/ 커밋({parts[1]})이 latest.json 배포 시각보다 최신 — publish_apk.sh 재배포 필요"
            )

if errors:
    for err in errors:
        print(f"[check_ota_sync] FAIL: {err}", file=sys.stderr)
    sys.exit(1)

print(
    f"[check_ota_sync] OK: v{meta_name} (c{meta_code}) | {meta_file} | {releases_dir}"
)
PY
