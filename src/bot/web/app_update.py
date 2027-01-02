"""app_update — Android APK 자체 호스팅 OTA 업데이트 메타데이터·다운로드·자동 알림 API."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

from aiohttp import web

from bot.core.bot_logger import logger
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import DATA_DIR, STATE_DIR

RELEASES_DIR = os.path.join(DATA_DIR, "releases")
LATEST_RELEASE_FILE = os.path.join(RELEASES_DIR, "latest.json")
LAST_NOTIFIED_FILE = os.path.join(STATE_DIR, "app_update_notified.json")


_RELEASE_CONTENT_TYPES: dict[str, str] = {
    ".apk": "application/vnd.android.package-archive",
    ".dmg": "application/x-apple-diskimage",
    ".zip": "application/zip",
    ".ipa": "application/octet-stream",
}


def _get_release_content_type(filename: str) -> str | None:
    lower = filename.lower()
    for ext, mime in _RELEASE_CONTENT_TYPES.items():
        if lower.endswith(ext):
            return mime
    return None


def _is_safe_filename(filename: str, *, allow_non_apk: bool = False) -> bool:
    if not filename or filename in (".", ".."):
        return False
    if "/" in filename or "\\" in filename or ".." in filename:
        return False
    if allow_non_apk:
        return _get_release_content_type(filename) is not None
    return filename.lower().endswith(".apk")


def resolve_release_file_path(
    filename: str | None = None,
    *,
    allow_non_apk: bool = False,
) -> tuple[str, str] | None:
    """배포 디렉토리 내 안전한 릴리즈 파일(.apk/.dmg/.zip/.ipa) 절대 경로와 파일명을 반환한다."""
    target = str(filename or "").strip()
    if not target:
        meta = read_json(LATEST_RELEASE_FILE, {}, expect_type=dict)
        target = str(meta.get("filename") or "").strip()
    if not _is_safe_filename(target, allow_non_apk=allow_non_apk):
        return None
    releases_root = os.path.realpath(RELEASES_DIR)
    candidate = os.path.realpath(os.path.join(releases_root, target))
    if not candidate.startswith(releases_root + os.sep):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate, target


def resolve_release_apk_path(filename: str | None = None) -> tuple[str, str] | None:
    """배포 디렉토리 내 안전한 APK 절대 경로와 파일명을 반환한다."""
    return resolve_release_file_path(filename, allow_non_apk=False)


def get_latest_release() -> dict[str, Any] | None:
    """latest.json 메타데이터를 로드하고 실제 APK 파일 존재 여부를 검증한다."""
    meta = read_json(LATEST_RELEASE_FILE, {}, expect_type=dict)
    if not meta:
        return None
    try:
        version_code = int(meta.get("versionCode") or 0)
    except (TypeError, ValueError):
        return None
    version_name = str(meta.get("versionName") or "").strip()
    filename = str(meta.get("filename") or "").strip()
    if version_code <= 0 or not version_name:
        return None
    resolved = resolve_release_apk_path(filename)
    if resolved is None:
        return None
    abs_path, safe_name = resolved
    file_size = int(meta.get("fileSize") or os.path.getsize(abs_path))
    return {
        "versionCode": version_code,
        "versionName": version_name,
        "filename": safe_name,
        "sha256": str(meta.get("sha256") or "").strip().lower(),
        "fileSize": file_size,
        "changelog": str(meta.get("changelog") or "").strip(),
        "publishedAt": float(meta.get("publishedAt") or os.path.getmtime(abs_path)),
        "mandatory": bool(meta.get("mandatory", False)),
        "downloadUrl": "/api/app/download",
    }


def write_release_metadata(meta: dict[str, Any]) -> None:
    """최신 APK 릴리즈 메타데이터를 원자적으로 저장한다."""
    os.makedirs(RELEASES_DIR, exist_ok=True)
    write_json_atomic(LATEST_RELEASE_FILE, meta, indent=2)


def get_last_notified_release() -> dict[str, Any]:
    """마지막으로 자동/수동 업데이트 알림이 발송된 릴리즈 정보를 반환한다."""
    return read_json(LAST_NOTIFIED_FILE, {}, expect_type=dict)


def record_notified_release(release: dict[str, Any]) -> None:
    """알림 발송 완료된 릴리즈 정보를 영속 저장한다."""
    write_json_atomic(
        LAST_NOTIFIED_FILE,
        {
            "versionCode": int(release.get("versionCode") or 0),
            "versionName": str(release.get("versionName") or ""),
            "sha256": str(release.get("sha256") or "").strip().lower(),
            "notifiedAt": time.time(),
        },
        indent=2,
    )


def is_unnotified_release(release: dict[str, Any]) -> bool:
    """주어진 릴리즈가 아직 알림 발송되지 않은 새 버전/리빌드인지 판별한다."""
    last = get_last_notified_release()
    if not last:
        return True
    try:
        last_code = int(last.get("versionCode") or 0)
    except (TypeError, ValueError):
        last_code = 0
    curr_code = int(release.get("versionCode") or 0)
    if curr_code > last_code:
        return True
    curr_sha = str(release.get("sha256") or "").strip().lower()
    last_sha = str(last.get("sha256") or "").strip().lower()
    if curr_code == last_code and curr_sha and curr_sha != last_sha:
        return True
    return False


def build_update_fcm_notification(release: dict[str, Any]) -> dict[str, Any]:
    """OTA 업데이트 FCM 푸시 페이로드를 생성한다."""
    from bot.web.fcm import CHANNEL_CHAT

    version_name = str(release.get("versionName") or "")
    version_code = int(release.get("versionCode") or 0)
    changelog = str(release.get("changelog") or "").strip()
    body = f"새 버전 v{version_name}이 준비되었습니다. 탭하여 업데이트하세요."
    if changelog:
        body = f"v{version_name}: {changelog}"
    return {
        "eventType": "app_update",
        "title": "Second Bot 업데이트",
        "body": body,
        "roomId": "",
        "tag": f"app-update-{version_code}",
        "url": "/",
        "channel": CHANNEL_CHAT,
        "versionCode": version_code,
        "versionName": version_name,
    }


async def check_and_notify_new_release(*, force: bool = False) -> dict[str, Any]:
    """latest.json을 확인해 미발송 새 버전이면 FCM 업데이트 알림을 발송하고 기록한다."""
    release = get_latest_release()
    if release is None:
        return {"notified": False, "reason": "no_release", "sent": 0, "failed": 0, "removed": 0}

    if not force and not is_unnotified_release(release):
        return {
            "notified": False,
            "reason": "already_notified",
            "versionCode": release["versionCode"],
            "versionName": release["versionName"],
            "sent": 0,
            "failed": 0,
            "removed": 0,
        }

    from bot.web.fcm import is_fcm_configured, list_fcm_tokens, send_fcm_notification

    if not is_fcm_configured() or not list_fcm_tokens():
        return {
            "notified": False,
            "reason": "fcm_unavailable",
            "versionCode": release["versionCode"],
            "versionName": release["versionName"],
            "sent": 0,
            "failed": 0,
            "removed": 0,
        }

    res = await send_fcm_notification(build_update_fcm_notification(release))
    sent = int(res.get("sent") or 0)
    if sent > 0:
        record_notified_release(release)
        logger.info(
            "[app_update] 새 버전 FCM 업데이트 알림 자동 발송 완료: v%s (code=%s, sent=%d)",
            release["versionName"],
            release["versionCode"],
            sent,
        )
    return {
        "notified": sent > 0,
        "versionCode": release["versionCode"],
        "versionName": release["versionName"],
        **res,
    }


async def run_app_update_watch_loop(interval: float = 30.0) -> None:
    """data/releases/latest.json 변경을 주기적으로 감시해 새 버전 알림을 자동 발송한다."""
    poll_interval = max(5.0, float(interval))
    last_mtime: float | None = None
    await asyncio.sleep(2.0)
    while True:
        try:
            try:
                curr_mtime = os.path.getmtime(LATEST_RELEASE_FILE)
            except OSError:
                curr_mtime = None

            if curr_mtime is not None and (last_mtime is None or curr_mtime != last_mtime):
                res = await check_and_notify_new_release(force=False)
                if res.get("notified") or res.get("reason") == "already_notified":
                    last_mtime = curr_mtime
            elif curr_mtime is None:
                last_mtime = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[app_update] 업데이트 감시 루프 경고: %s", exc)
        await asyncio.sleep(poll_interval)


def register_app_update_routes(web_app: web.Application) -> None:
    """Android OTA 업데이트 조회·다운로드·푸시 알림 REST 엔드포인트를 등록한다."""

    async def handle_app_version(_request: web.Request) -> web.Response:
        release = get_latest_release()
        if release is None:
            return web.json_response({"ok": True, "available": False})
        return web.json_response({"ok": True, "available": True, **release})

    async def handle_app_download(request: web.Request) -> web.StreamResponse:
        req_filename = request.match_info.get("filename")
        resolved = resolve_release_file_path(req_filename, allow_non_apk=bool(req_filename))
        if resolved is None:
            return web.json_response({"ok": False, "error": "배포된 파일을 찾을 수 없습니다."}, status=404)
        abs_path, safe_name = resolved
        content_type = _get_release_content_type(safe_name) or "application/octet-stream"
        return web.FileResponse(
            path=abs_path,
            headers={
                "Content-Type": content_type,
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "Cache-Control": "no-store",
            },
        )

    async def handle_notify_update(_request: web.Request) -> web.Response:
        release = get_latest_release()
        if release is None:
            return web.json_response({"ok": False, "error": "배포된 최신 릴리즈가 없습니다."}, status=404)
        from bot.web.fcm import is_fcm_configured

        res = await check_and_notify_new_release(force=True)
        return web.json_response({
            "ok": True,
            "configured": is_fcm_configured(),
            **res,
        })

    web_app.router.add_get("/api/app/version", handle_app_version)
    web_app.router.add_get("/api/app/download", handle_app_download)
    web_app.router.add_get("/api/app/download/{filename}", handle_app_download)
    web_app.router.add_post("/api/app/notify-update", handle_notify_update)
