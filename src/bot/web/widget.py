"""widget — 안드로이드 홈 화면 위젯용 경량 데이터 API 모듈."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any

from aiohttp import web

from bot.core import chat_db
from bot.web.push import (
    _A2UI_BLOCK_RE,
    _CODE_BLOCK_RE,
    _ERR_FOOTER_RE,
    _ERR_HEADER_RE,
    _HR_RE,
    _INTERIM_LINE_RE,
    _clean_markdown_table_line,
    clean_push_body,
)

DEFAULT_MASTER_ROOM_ID = "__core__"
MAX_WIDGET_BODY_LEN = 4000
MAX_WIDGET_A2UI_ITEMS = 20


def _format_a2ui_block_for_widget(block: dict[str, Any]) -> list[str]:
    """단일 A2UI 컴포넌트를 위젯 본문용 가독성 줄 목록으로 변환한다."""
    comp = str(block.get("c") or "").strip().lower()
    data = block.get("d")
    if not isinstance(data, dict) or comp == "actions":
        return []

    lines: list[str] = []
    title = str(data.get("title") or "").strip()
    if title:
        lines.append(f"[{title}]")

    if comp == "callout":
        msg = str(data.get("m") or "").strip()
        if msg:
            lines.append(msg)
    elif comp == "accordion":
        content = str(data.get("content") or "").strip()
        if content:
            lines.append(content)
    elif comp in ("kv", "metrics", "steps"):
        items = data.get("items")
        if isinstance(items, list):
            for item in items[:MAX_WIDGET_A2UI_ITEMS]:
                if not isinstance(item, dict):
                    continue
                k = str(item.get("k") or "").strip()
                v = str(item.get("v") or "").strip()
                badge = str(item.get("badge") or "").strip()
                sub = str(item.get("sub") or "").strip()
                if k and v:
                    head = f"{k} ({badge})" if badge else k
                    line = f"• {head}: {v}"
                elif k:
                    line = f"• {k}" + (f" ({badge})" if badge else "")
                elif v:
                    line = f"• {v}"
                else:
                    continue
                if sub and sub not in line:
                    line = f"{line} — {sub}"
                lines.append(line)
    return lines


def _extract_widget_a2ui_lines(text: str) -> list[str]:
    """응답 내 모든 A2UI 블록(actions 제외)에서 본문 텍스트 줄을 순서대로 추출한다."""
    lines: list[str] = []
    for match in _A2UI_BLOCK_RE.finditer(text):
        raw_json = match.group(1).strip()
        try:
            parsed = json.loads(raw_json)
        except Exception:
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                continue
            block_lines = _format_a2ui_block_for_widget(item)
            if block_lines:
                if lines:
                    lines.append("")
                lines.extend(block_lines)
    return lines


def _clean_markdown_prose_lines(raw_text: str) -> list[str]:
    """A2UI 블록을 제거한 일반 마크다운 텍스트를 위젯용 평문 줄 목록으로 정제한다."""
    text = _A2UI_BLOCK_RE.sub("", raw_text)
    text = _CODE_BLOCK_RE.sub(" [코드] ", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[(?:link:)?([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)

    cleaned: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line or _HR_RE.match(line) or _ERR_HEADER_RE.match(line) or _ERR_FOOTER_RE.match(line):
            continue
        table_cleaned = _clean_markdown_table_line(line)
        if table_cleaned is None:
            continue
        line = table_cleaned
        line = re.sub(r"^(?:#{1,6}|>)\s+", "", line)
        line = re.sub(r"^[-*+]\s+", "• ", line)
        line = re.sub(r"[*_~]{1,3}([^*_~]+)[*_~]{1,3}", r"\1", line)
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            cleaned.append(line)

    non_interim = [line for line in cleaned if not _INTERIM_LINE_RE.search(line)]
    return non_interim if non_interim else cleaned


def clean_widget_body(raw: str | None, max_len: int = MAX_WIDGET_BODY_LEN) -> str:
    """위젯 본문 표시용으로 A2UI 핵심 텍스트와 일반 본문을 줄바꿈 보존 형태로 정제한다."""
    if not raw:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")

    a2ui_lines = _extract_widget_a2ui_lines(text)
    prose_lines = _clean_markdown_prose_lines(text)

    sections: list[str] = []
    if prose_lines:
        sections.append("\n".join(prose_lines))
    if a2ui_lines:
        sections.append("\n".join(a2ui_lines))

    result = "\n\n".join(sections).strip()
    if len(result) > max_len:
        return result[: max_len - 1].rstrip() + "…"
    return result


def _format_timestamp_label(created_at: Any) -> str:
    """epoch 초 타임스탬프를 위젯 헤더 표시용 시각 문자열로 변환한다."""
    try:
        ts = float(created_at)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    dt = datetime.fromtimestamp(ts)
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m/%d %H:%M")


def get_master_latest_payload(room_id: str = DEFAULT_MASTER_ROOM_ID) -> dict[str, Any]:
    """지정 방(기본: 마스터 `__core__`)의 최근 assistant 응답 위젯 페이로드를 생성한다."""
    target_room_id = str(room_id or DEFAULT_MASTER_ROOM_ID).strip() or DEFAULT_MASTER_ROOM_ID
    room = chat_db.get_room(target_room_id)
    room_title = str((room or {}).get("title") or ("마스터" if target_room_id == DEFAULT_MASTER_ROOM_ID else target_room_id)).strip()

    page = chat_db.get_messages_page(target_room_id, limit=40)
    messages = page.get("messages") or []

    latest_msg: dict[str, Any] | None = None
    for msg in reversed(messages):
        if str(msg.get("role") or "").strip().lower() != "assistant":
            continue
        raw_text = str(msg.get("text") or "").strip()
        if not raw_text:
            continue
        latest_msg = msg
        break

    now_ts = time.time()
    if not latest_msg:
        return {
            "ok": True,
            "available": False,
            "roomId": target_room_id,
            "roomTitle": room_title,
            "messageId": None,
            "role": "assistant",
            "summary": "아직 마스터 응답이 없습니다.",
            "body": "아직 마스터 응답이 없습니다.",
            "createdAt": None,
            "createdAtLabel": "",
            "updatedAt": now_ts,
        }

    raw_text = str(latest_msg.get("text") or "")
    body = clean_widget_body(raw_text)
    summary = clean_push_body(raw_text, max_len=180)
    created_at = latest_msg.get("createdAt")
    return {
        "ok": True,
        "available": True,
        "roomId": target_room_id,
        "roomTitle": room_title,
        "messageId": latest_msg.get("id"),
        "role": "assistant",
        "summary": summary or body[:180],
        "body": body or summary,
        "createdAt": created_at,
        "createdAtLabel": _format_timestamp_label(created_at),
        "updatedAt": now_ts,
    }


def register_widget_routes(web_app: web.Application) -> None:
    """안드로이드 홈 위젯 조회 REST 엔드포인트를 등록한다."""

    async def handle_widget_master_latest(request: web.Request) -> web.Response:
        room_id = request.query.get("roomId", DEFAULT_MASTER_ROOM_ID).strip() or DEFAULT_MASTER_ROOM_ID
        payload = get_master_latest_payload(room_id=room_id)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    web_app.router.add_get("/api/widget/master-latest", handle_widget_master_latest)
