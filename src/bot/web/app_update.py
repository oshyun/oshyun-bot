"""app_update — Android APK 자체 호스팅 OTA 업데이트 메타데이터·다운로드·알림 API."""

from __future__ import annotations

import os
from typing import Any

from aiohttp import web

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import DATA_DIR

RELEASES_DIR = os.path.join(DATA_DIR, "releases")
LATEST_RELEASE_FILE = os.path.join(RELEASES_DIR, "latest.json")


def _is_safe_filename(filename: str) -> bool:
    if not filename or filename in (".", ".."):
        return False
    if "/" in filename or "\\" in filename or ".." in filename:
        return False
    return filename.endswith(".apk")


def resolve_release_apk_path(filename: str | None = None) -> tuple[str, str] | None:
    """배포 디렉토리 내 안전한 APK 절대 경로와 파일명을 반환한다."""
    target = str(filename or "").strip()
    if not target:
        meta = read_json(LATEST_RELEASE_FILE, {}, expect_type=dict)
        target = str(meta.get("filename") or "").strip()
    if not _is_safe_filename(target):
        return None
    releases_root = os.path.realpath(RELEASES_DIR)
    candidate = os.path.realpath(os.path.join(releases_root, target))
    if not candidate.startswith(releases_root + os.sep):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate, target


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
        "title": "second-bot 업데이트",
        "body": body,
        "roomId": "",
        "tag": f"app-update-{version_code}",
        "url": "/",
        "channel": CHANNEL_CHAT,
        "versionCode": version_code,
        "versionName": version_name,
    }


def register_app_update_routes(web_app: web.Application) -> None:
    """Android OTA 업데이트 조회·다운로드·푸시 알림 REST 엔드포인트를 등록한다."""

    async def handle_app_version(_request: web.Request) -> web.Response:
        release = get_latest_release()
        if release is None:
            return web.json_response({"ok": True, "available": False})
        return web.json_response({"ok": True, "available": True, **release})

    async def handle_app_download(request: web.Request) -> web.StreamResponse:
        req_filename = request.match_info.get("filename")
        resolved = resolve_release_apk_path(req_filename)
        if resolved is None:
            return web.json_response({"ok": False, "error": "배포된 APK 파일을 찾을 수 없습니다."}, status=404)
        abs_path, safe_name = resolved
        return web.FileResponse(
            path=abs_path,
            headers={
                "Content-Type": "application/vnd.android.package-archive",
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "Cache-Control": "no-store",
            },
        )

    async def handle_notify_update(_request: web.Request) -> web.Response:
        release = get_latest_release()
        if release is None:
            return web.json_response({"ok": False, "error": "배포된 최신 릴리즈가 없습니다."}, status=404)
        from bot.web.fcm import is_fcm_configured, send_fcm_notification

        res = await send_fcm_notification(build_update_fcm_notification(release))
        return web.json_response({
            "ok": True,
            "configured": is_fcm_configured(),
            "versionCode": release["versionCode"],
            "versionName": release["versionName"],
            **res,
        })

    web_app.router.add_get("/api/app/version", handle_app_version)
    web_app.router.add_get("/api/app/download", handle_app_download)
    web_app.router.add_get("/api/app/download/{filename}", handle_app_download)
    web_app.router.add_post("/api/app/notify-update", handle_notify_update)
