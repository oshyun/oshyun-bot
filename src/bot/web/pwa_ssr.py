"""web_pwa_ssr — PWA 매니페스트 동적 생성, index.html 딥링크 SSR 및 정적 에셋 서빙 모듈."""

from __future__ import annotations

import gzip
import html
import json
import os
import re
from typing import Any, Callable

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger
from bot.master.master_supervisor import CORE_ROOM_ID


def _resolve_room_meta_for_pwa(room_id: str) -> dict[str, str]:
    """PWA 매니페스트 및 딥링크 SSR용 대화방 메타데이터 해석."""
    clean_id = str(room_id or "").strip()
    if not clean_id:
        return {"id": "", "title": "second-bot", "short_title": "second-bot"}

    special_titles = {
        CORE_ROOM_ID: "마스터 오케스트레이터",
        "__expert_general__": "일반 대화",
        "__expert_vault__": "세컨브레인 볼트",
        "__expert_coding__": "봇 개발",
    }
    if clean_id in special_titles:
        t = special_titles[clean_id]
        return {"id": clean_id, "title": t, "short_title": t[:12]}

    try:
        cfg = agent_configs.get_agent_config(clean_id)
        if cfg and cfg.get("name"):
            t = str(cfg["name"]).strip()
            return {"id": clean_id, "title": t, "short_title": t[:12]}
    except Exception:
        pass

    try:
        r = chat_db.get_room(clean_id)
        if r and r.get("title"):
            t = str(r["title"]).strip()
            return {"id": clean_id, "title": t, "short_title": t[:12]}
    except Exception:
        pass

    return {"id": clean_id, "title": "대화방", "short_title": "대화방"}


def _default_pwa_shortcuts() -> list[dict[str, Any]]:
    icons = [
        {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ]
    return [
        {
            "name": "봇개발 에이전트",
            "short_name": "봇개발",
            "description": "코드 개발, 버그 수정 및 시스템 배포",
            "url": "/?room=__expert_coding__",
            "icons": icons,
        },
        {
            "name": "세컨브레인 볼트",
            "short_name": "세컨브레인",
            "description": "옵시디언 볼트 개인 지식 및 노트 관리",
            "url": "/?room=__expert_vault__",
            "icons": icons,
        },
        {
            "name": "일반 대화 비서",
            "short_name": "일반 대화",
            "description": "자유로운 일상 질의응답 및 범용 비서",
            "url": "/?room=__expert_general__",
            "icons": icons,
        },
        {
            "name": "마스터 오케스트레이터",
            "short_name": "마스터",
            "description": "모든 하위 에이전트 총괄 조율 및 현황",
            "url": "/?room=__core__",
            "icons": icons,
        },
    ]


def register_static_and_pwa_routes(
    web_app: web.Application,
    resolved_static_dir: str,
    fallback_handler: Callable[[web.Request], Any],
) -> None:
    """정적 웹 앱(index.html, manifest.json, sw.js) 또는 폴백 대시보드 라우트를 등록한다."""
    index_html_path = os.path.join(resolved_static_dir, "index.html")
    sw_js_path = os.path.join(resolved_static_dir, "sw.js")
    manifest_json_path = os.path.join(resolved_static_dir, "manifest.json")

    if not (os.path.isdir(resolved_static_dir) and os.path.isfile(index_html_path)):
        web_app.router.add_get("/", fallback_handler)
        web_app.router.add_get("/voice", fallback_handler)
        web_app.router.add_get("/voice/", fallback_handler)
        return

    index_gz_cache: dict[str, Any] = {"mtime": None, "data": b""}

    async def serve_manifest(request: web.Request) -> web.Response:
        room_id = request.query.get("room", "").strip()
        base_manifest: dict[str, Any] = {}
        if os.path.isfile(manifest_json_path):
            try:
                with open(manifest_json_path, "r", encoding="utf-8") as f:
                    base_manifest = json.load(f)
            except Exception:
                pass
        if not base_manifest:
            base_manifest = {
                "name": "second-bot Hub",
                "short_name": "second-bot",
                "start_url": "/",
                "id": "/",
                "scope": "/",
                "display": "standalone",
                "launch_handler": {"client_mode": "focus-existing"},
                "background_color": "#FFFFFF",
                "theme_color": "#FFFFFF",
            }

        manifest_data = dict(base_manifest)
        manifest_data.setdefault("launch_handler", {"client_mode": "focus-existing"})
        if room_id:
            meta = _resolve_room_meta_for_pwa(room_id)
            manifest_data["name"] = f"{meta['title']} - second-bot"
            manifest_data["short_name"] = meta["short_title"]
            manifest_data["start_url"] = f"/?room={room_id}"
            manifest_data["id"] = f"/?room={room_id}"

        if not manifest_data.get("shortcuts"):
            manifest_data["shortcuts"] = _default_pwa_shortcuts()

        return web.json_response(
            manifest_data,
            content_type="application/manifest+json",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    async def serve_index(request: web.Request) -> web.StreamResponse:
        no_cache_headers = {
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Vary": "Accept-Encoding",
        }
        room_id = request.query.get("room", "").strip()
        accept_enc = request.headers.get("Accept-Encoding", "")

        if room_id:
            try:
                meta = _resolve_room_meta_for_pwa(room_id)
                with open(index_html_path, "r", encoding="utf-8") as f:
                    raw_html = f.read()

                title_esc = html.escape(meta["title"])
                short_title_esc = html.escape(meta["short_title"])
                room_id_esc = html.escape(room_id)

                raw_html = re.sub(
                    r"<title>.*?</title>",
                    f"<title>{title_esc} - second-bot</title>",
                    raw_html,
                    count=1,
                    flags=re.IGNORECASE,
                )
                raw_html = re.sub(
                    r'<meta\s+name=["\']apple-mobile-web-app-title["\']\s+content=["\'].*?["\']>',
                    f'<meta name="apple-mobile-web-app-title" content="{short_title_esc}">',
                    raw_html,
                    count=1,
                    flags=re.IGNORECASE,
                )
                raw_html = re.sub(
                    r'<link\s+([^>]*?)rel=["\']manifest["\']([^>]*?)>',
                    f'<link id="pwa-manifest-link" rel="manifest" href="/manifest.json?room={room_id_esc}">',
                    raw_html,
                    count=1,
                    flags=re.IGNORECASE,
                )

                body_bytes = raw_html.encode("utf-8")
                if "gzip" in accept_enc.lower():
                    return web.Response(
                        body=gzip.compress(body_bytes, compresslevel=6),
                        headers={
                            **no_cache_headers,
                            "Content-Type": "text/html; charset=utf-8",
                            "Content-Encoding": "gzip",
                        },
                    )
                return web.Response(
                    body=body_bytes,
                    headers={**no_cache_headers, "Content-Type": "text/html; charset=utf-8"},
                )
            except Exception as ex:
                logger.warning("PWA SSR index injection failed, falling back to static index: %s", ex)

        if "gzip" in accept_enc.lower():
            try:
                mtime = os.path.getmtime(index_html_path)
                if index_gz_cache["mtime"] != mtime:
                    with open(index_html_path, "rb") as f:
                        raw_bytes = f.read()
                    index_gz_cache["data"] = gzip.compress(raw_bytes, compresslevel=6)
                    index_gz_cache["mtime"] = mtime
                return web.Response(
                    body=index_gz_cache["data"],
                    headers={
                        **no_cache_headers,
                        "Content-Type": "text/html; charset=utf-8",
                        "Content-Encoding": "gzip",
                    },
                )
            except OSError:
                pass

        resp = web.FileResponse(index_html_path)
        for k, v in no_cache_headers.items():
            resp.headers[k] = v
        return resp

    web_app.router.add_get("/manifest.json", serve_manifest)
    web_app.router.add_get("/api/manifest", serve_manifest)

    if os.path.isfile(sw_js_path):
        async def serve_sw(_request: web.Request) -> web.FileResponse:
            resp = web.FileResponse(sw_js_path)
            resp.headers["Content-Type"] = "application/javascript"
            resp.headers["Service-Worker-Allowed"] = "/"
            resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            return resp

        web_app.router.add_get("/sw.js", serve_sw)

    web_app.router.add_get("/", serve_index)
    web_app.router.add_get("/voice", serve_index)
    web_app.router.add_get("/voice/", serve_index)
    web_app.router.add_static("/", resolved_static_dir, show_index=False)
