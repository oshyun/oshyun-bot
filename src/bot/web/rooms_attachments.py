"""web_rooms_attachments — 첨부파일 업로드·다운로드 REST API 모듈."""

from __future__ import annotations

import base64
import os
import re
import time
import uuid
from typing import Any

from aiohttp import web

from bot.core.bot_logger import vault_log
from bot.core.paths import ATTACHED_FILES_DIR

_FORCE_DOWNLOAD_EXTS = frozenset({".html", ".htm", ".svg", ".xml", ".xhtml", ".js", ".mjs"})
_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")


def _build_safe_attachment_path(raw_filename: str) -> tuple[str, str, str]:
    """업로드 파일의 안전한 저장명과 절대 경로를 생성한다."""
    clean_name = os.path.basename(str(raw_filename or "image.png").strip()) or "image.png"
    raw_ext = os.path.splitext(clean_name)[1].lower()
    ext = raw_ext if _SAFE_EXT_RE.match(raw_ext) else ".png"
    safe_name = f"{int(time.time())}_{uuid.uuid4().hex[:12]}{ext}"
    return clean_name, safe_name, os.path.join(ATTACHED_FILES_DIR, safe_name)


def _attachment_record(raw_name: str, safe_name: str, file_path: str, size: int, content_type: str) -> dict[str, Any]:
    return {
        "name": raw_name,
        "savedName": safe_name,
        "path": file_path,
        "url": f"/api/attachments/{safe_name}",
        "size": size,
        "type": content_type,
    }


async def handle_get_attachment(request: web.Request) -> web.Response:
    """GET /api/attachments/{filename} — 업로드된 첨부파일(사진/이미지 등)을 서빙한다."""
    filename = request.match_info.get("filename", "").strip()
    if not filename:
        return web.Response(status=400, text="파일명이 필요합니다.")
    safe_name = os.path.basename(filename)
    if safe_name != filename or ".." in filename:
        return web.Response(status=400, text="잘못된 파일 경로입니다.")
    file_path = os.path.join(ATTACHED_FILES_DIR, safe_name)
    if not os.path.isfile(file_path):
        return web.Response(status=404, text="파일을 찾을 수 없습니다.")
    headers = {"X-Content-Type-Options": "nosniff"}
    ext = os.path.splitext(safe_name)[1].lower()
    if ext in _FORCE_DOWNLOAD_EXTS:
        headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    return web.FileResponse(file_path, headers=headers)


async def handle_api_upload(request: web.Request) -> web.Response:
    """POST /api/upload (및 /api/attachments/upload) — 사진/파일을 업로드하여 data/attached_files 에 저장한다."""
    os.makedirs(ATTACHED_FILES_DIR, exist_ok=True)
    uploaded_files: list[dict[str, Any]] = []

    content_type = request.content_type or ""
    if "multipart" in content_type:
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.filename:
                raw_name, safe_name, file_path = _build_safe_attachment_path(part.filename)
                size = 0
                with open(file_path, "wb") as f:
                    while True:
                        chunk = await part.read_chunk(65536)
                        if not chunk:
                            break
                        size += len(chunk)
                        f.write(chunk)
                uploaded_files.append(
                    _attachment_record(raw_name, safe_name, file_path, size, part.headers.get("Content-Type", ""))
                )
    elif "json" in content_type:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        raw_files = payload.get("files") if isinstance(payload, dict) else None
        if isinstance(raw_files, list):
            for item in raw_files:
                if not isinstance(item, dict):
                    continue
                b64_data = str(item.get("data") or "").strip()
                if not b64_data:
                    continue
                if "," in b64_data:
                    b64_data = b64_data.split(",", 1)[1]
                try:
                    file_bytes = base64.b64decode(b64_data)
                except Exception:
                    continue
                raw_name, safe_name, file_path = _build_safe_attachment_path(item.get("name") or "image.png")
                with open(file_path, "wb") as f:
                    f.write(file_bytes)
                uploaded_files.append(
                    _attachment_record(raw_name, safe_name, file_path, len(file_bytes), item.get("type", "image/png"))
                )
    else:
        return web.json_response(
            {"ok": False, "error": "지원되지 않는 요청 형식입니다. (multipart/form-data 또는 JSON 권장)"},
            status=400,
        )

    if not uploaded_files:
        return web.json_response({"ok": False, "error": "업로드된 파일이 없습니다."}, status=400)

    vault_log(
        "📎 파일 업로드",
        f"[사진/파일 업로드 완료] {len(uploaded_files)}개 파일 ({', '.join(f['name'] for f in uploaded_files)})",
    )
    return web.json_response({"ok": True, "files": uploaded_files})
