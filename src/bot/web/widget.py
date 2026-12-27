"""widget — 안드로이드 홈 화면 위젯용 경량 데이터 API 모듈."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from aiohttp import web

from bot.core import chat_db
from bot.core.a2ui_parser import parse_a2ui_components
from bot.web import runtime_state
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
DEFAULT_WIDGET_ITEM_LIMIT = 5
MAX_WIDGET_ITEM_LIMIT = 10
MAX_WIDGET_BODY_LEN = 4000
MAX_WIDGET_A2UI_ITEMS = 20
MAX_WIDGET_BLOCKS = 60


def _clamp_percent(raw_p: Any) -> int | None:
    if raw_p is None or raw_p == "":
        return None
    try:
        val = float(raw_p)
    except (TypeError, ValueError):
        return None
    return max(0, min(100, int(round(val))))


def _normalize_callout_tone(raw_tone: Any) -> str:
    tone = str(raw_tone or "tip").strip().lower()
    if tone in ("info", "warn", "warning", "danger", "error", "tip"):
        if tone == "warning":
            return "warn"
        if tone == "error":
            return "danger"
        return tone
    return "tip"


def _normalize_action_style(raw_style: Any) -> str:
    style = str(raw_style or "default").strip().lower()
    return style if style in ("accent", "danger") else "default"


def _a2ui_component_to_blocks(block: dict[str, Any], idx_prefix: str) -> list[dict[str, Any]]:
    """단일 A2UI 컴포넌트를 Android RemoteViews용 flat blocks 목록으로 변환한다."""
    comp = str(block.get("c") or "").strip().lower()
    data = block.get("d")
    if not isinstance(data, dict):
        return []

    out: list[dict[str, Any]] = []
    title = str(data.get("title") or "").strip()

    if comp == "callout":
        body = str(data.get("m") or "").strip()
        tags_raw = data.get("tags")
        tags = [str(t).strip() for t in tags_raw if str(t).strip()][:5] if isinstance(tags_raw, list) else []
        if title or body or tags:
            out.append({
                "type": "callout",
                "tone": _normalize_callout_tone(data.get("t")),
                "title": title,
                "body": body,
                "tags": tags,
            })
        return out

    if comp == "accordion":
        content = str(data.get("content") or "").strip()
        if title or content:
            out.append({
                "type": "accordion",
                "id": str(data.get("id") or f"{idx_prefix}_acc"),
                "title": title or "상세 내용",
                "content": content,
            })
        return out

    if comp == "actions":
        btns_raw = data.get("btns")
        if not isinstance(btns_raw, list):
            return []
        btns: list[dict[str, str]] = []
        for b in btns_raw[:3]:
            if not isinstance(b, dict):
                continue
            lbl = str(b.get("lbl") or "").strip()
            payload = str(b.get("payload") or "").strip()
            if lbl and payload and "{{selected}}" not in payload:
                btns.append({
                    "lbl": lbl,
                    "payload": payload,
                    "style": _normalize_action_style(b.get("style")),
                })
        if btns:
            out.append({"type": "actions", "btns": btns})
        return out

    if comp in ("kv", "metrics", "steps"):
        items = data.get("items")
        if not isinstance(items, list) or not items:
            return []
        if title:
            out.append({"type": "header", "title": title, "comp": comp})

        checkable = bool(data.get("checkable") or data.get("selectable"))
        for i, item in enumerate(items[:MAX_WIDGET_A2UI_ITEMS]):
            if not isinstance(item, dict):
                continue
            k = str(item.get("k") or "").strip()
            v = str(item.get("v") or "").strip()
            badge = str(item.get("badge") or "").strip()
            sub = str(item.get("sub") or "").strip()
            if not (k or v):
                continue

            if comp == "kv":
                out.append({"type": "kv", "k": k, "v": v, "badge": badge})
            elif comp == "metrics":
                out.append({
                    "type": "metric",
                    "k": k,
                    "v": v,
                    "p": _clamp_percent(item.get("p")),
                    "sub": sub,
                })
            else:
                step_id = str(item.get("id") or f"{idx_prefix}_s{i}")
                out.append({
                    "type": "step",
                    "id": step_id,
                    "k": k,
                    "v": v,
                    "badge": badge,
                    "sub": sub,
                    "checkable": checkable,
                })
        return out

    return []


def _format_a2ui_block_for_widget(block: dict[str, Any]) -> list[str]:
    """단일 A2UI 컴포넌트를 위젯 평문 폴백용 가독성 줄 목록으로 변환한다."""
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
        for item in parse_a2ui_components(match.group(1)):
            block_lines = _format_a2ui_block_for_widget(item)
            if block_lines:
                if lines:
                    lines.append("")
                lines.extend(block_lines)
    return lines


def _clean_markdown_prose_lines(raw_text: str, *, filter_interim: bool = True) -> list[str]:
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

    if not filter_interim:
        return cleaned
    non_interim = [line for line in cleaned if not _INTERIM_LINE_RE.search(line)]
    return non_interim if non_interim else cleaned


def extract_widget_blocks(raw: str | None, max_blocks: int = MAX_WIDGET_BLOCKS) -> list[dict[str, Any]]:
    """응답 원문을 Android RemoteViews 멀티 뷰타입 렌더링용 flat blocks 배열로 파싱한다."""
    if not raw:
        return []
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")

    blocks: list[dict[str, Any]] = []
    prose_lines = _clean_markdown_prose_lines(text)
    for line in prose_lines:
        blocks.append({"type": "text", "text": line})

    block_seq = 0
    for match in _A2UI_BLOCK_RE.finditer(text):
        for item in parse_a2ui_components(match.group(1)):
            blocks.extend(_a2ui_component_to_blocks(item, f"b{block_seq}"))
            block_seq += 1
            if len(blocks) >= max_blocks:
                return blocks[:max_blocks]

    return blocks[:max_blocks]


def clean_widget_body(
    raw: str | None,
    max_len: int = MAX_WIDGET_BODY_LEN,
    *,
    filter_interim: bool = True,
) -> str:
    """위젯 본문 표시용으로 A2UI 핵심 텍스트와 일반 본문을 줄바꿈 보존 형태로 정제한다."""
    if not raw:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")

    a2ui_lines = _extract_widget_a2ui_lines(text)
    prose_lines = _clean_markdown_prose_lines(text, filter_interim=filter_interim)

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


def _clamp_item_limit(raw_limit: Any) -> int:
    try:
        val = int(raw_limit)
    except (TypeError, ValueError):
        return DEFAULT_WIDGET_ITEM_LIMIT
    return max(1, min(MAX_WIDGET_ITEM_LIMIT, val))


_SUBAGENT_ROOM_ID_RE = re.compile(r"^room-[a-zA-Z0-9_\-]+$")


def _extract_slot_meta(msg: dict[str, Any]) -> dict[str, Any] | None:
    """assistant 슬롯 플레이스홀더 메시지에서 활성 하위 에이전트 위임 메타데이터를 추출한다."""
    steps = msg.get("steps")
    if not isinstance(steps, list):
        return None
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("kind") != "subagent_bypass":
            continue
        room_id = str(step.get("roomId") or step.get("bypassedFromRoomId") or "").strip()
        if not room_id:
            continue
        status = str(step.get("status") or "").strip().lower()
        is_placeholder = bool(step.get("isSlotPlaceholder"))
        if not (is_placeholder or status in ("running", "queued")):
            continue
        return {
            "roomId": room_id,
            "title": str(step.get("title") or "").strip(),
            "agentName": str(step.get("agentName") or "").strip() or "하위 에이전트",
            "status": status or "running",
            "reason": str(step.get("reason") or "").strip(),
            "taskId": str(step.get("taskId") or "").strip(),
            "createdAt": msg.get("createdAt"),
            "messageId": msg.get("id"),
            "groupId": str(msg.get("groupId") or msg.get("containerId") or "").strip(),
        }
    return None


def _get_live_child_snapshot(child_room_id: str) -> dict[str, Any] | None:
    """실행 중인 하위 에이전트 방의 실시간 스냅샷을 안전하게 조회한다."""
    if not child_room_id:
        return None
    try:
        snap = runtime_state.get_live_run_for_room(child_room_id)
    except Exception:
        return None
    if isinstance(snap, dict) and snap.get("isRunning"):
        return snap
    return None


def _build_live_child_block(slot: dict[str, Any], live_snap: dict[str, Any] | None) -> dict[str, Any]:
    """진행 중 하위 채팅 슬롯을 기존 Android RemoteViews callout 호환 블록으로 변환한다."""
    agent_name = slot["agentName"] or "하위 에이전트"
    sub_title = slot["title"]
    is_queued = slot["status"] == "queued" and not live_snap
    stream_raw = str((live_snap or {}).get("streamText") or "").strip()
    feed = str(
        (live_snap or {}).get("feed")
        or slot["reason"]
        or ("대기열 대기 중…" if is_queued else "하위 에이전트가 작업을 실행하고 있습니다…")
    ).strip()

    if stream_raw:
        title = f"{agent_name} · 실시간 응답 중"
        body = clean_widget_body(stream_raw, filter_interim=False) or feed
        live_state = "streaming"
    else:
        title = f"{agent_name} · {'대기 중' if is_queued else '작업 중'}"
        body = feed
        live_state = "queued" if is_queued else "running"

    tags = (
        [sub_title]
        if sub_title and sub_title != agent_name and not _SUBAGENT_ROOM_ID_RE.match(sub_title)
        else []
    )
    return {
        "type": "callout",
        "tone": "info",
        "title": title,
        "body": body,
        "tags": tags,
        "isLive": True,
        "liveState": live_state,
        "childRoomId": slot["roomId"],
    }


def _append_live_child_blocks(item: dict[str, Any], slots: list[tuple[dict[str, Any], dict[str, Any] | None]]) -> None:
    """위젯 응답 아이템에 활성 하위 채팅 실시간 callout 블록과 평문 요약을 부착한다."""
    if not slots:
        return
    blocks = list(item.get("blocks") or [])
    body_sections = [item["body"]] if item.get("body") else []
    for slot, live_snap in slots:
        live_block = _build_live_child_block(slot, live_snap)
        blocks.append(live_block)
        section_text = f"[{live_block['title']}]\n{live_block['body']}" if live_block["body"] else f"[{live_block['title']}]"
        body_sections.append(section_text)
    item["blocks"] = blocks[:MAX_WIDGET_BLOCKS]
    merged_body = "\n\n".join(body_sections).strip()
    if len(merged_body) > MAX_WIDGET_BODY_LEN:
        merged_body = merged_body[: MAX_WIDGET_BODY_LEN - 1].rstrip() + "…"
    item["body"] = merged_body
    item["isLive"] = True
    item["hasLiveChild"] = True


def _is_subagent_response_message(msg: dict[str, Any]) -> bool:
    """메시지가 하위 에이전트(2차) 응답(thread_bypass / subagent_bypass)인지 판별한다."""
    if str(msg.get("channel") or "").strip().lower() == "thread_bypass":
        return True
    steps = msg.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict) and (step.get("kind") == "subagent_bypass" or step.get("tool") == "bypass"):
                return True
    return False


def _build_standalone_live_item(
    slot: dict[str, Any],
    live_snap: dict[str, Any] | None,
    question: str = "",
) -> dict[str, Any]:
    """착수 안내 본문이 없는 단독 활성 슬롯을 위젯 아이템으로 구성한다."""
    live_block = _build_live_child_block(slot, live_snap)
    body = f"[{live_block['title']}]\n{live_block['body']}" if live_block["body"] else f"[{live_block['title']}]"
    created_at = slot.get("createdAt")
    return {
        "messageId": slot.get("messageId"),
        "role": "assistant",
        "question": question,
        "summary": live_block["body"][:180] if live_block["body"] else live_block["title"],
        "body": body,
        "blocks": [live_block],
        "createdAt": created_at,
        "createdAtLabel": _format_timestamp_label(created_at),
        "isLive": True,
        "hasLiveChild": True,
    }


def _extract_user_question(raw_text: str | None, max_len: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if not text:
        return ""
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _build_widget_message_item(msg: dict[str, Any], question: str = "") -> dict[str, Any]:
    raw_text = str(msg.get("text") or "")
    body = clean_widget_body(raw_text)
    summary = clean_push_body(raw_text, max_len=180)
    blocks = extract_widget_blocks(raw_text)
    created_at = msg.get("createdAt")
    return {
        "messageId": msg.get("id"),
        "role": "assistant",
        "question": question,
        "summary": summary or body[:180],
        "body": body or summary,
        "blocks": blocks,
        "createdAt": created_at,
        "createdAtLabel": _format_timestamp_label(created_at),
    }


def get_master_latest_payload(
    room_id: str = DEFAULT_MASTER_ROOM_ID,
    limit: int = DEFAULT_WIDGET_ITEM_LIMIT,
) -> dict[str, Any]:
    """지정 방(기본: 마스터 `__core__`)의 최근 assistant 응답 목록(기본 5건) 위젯 페이로드를 생성한다."""
    target_room_id = str(room_id or DEFAULT_MASTER_ROOM_ID).strip() or DEFAULT_MASTER_ROOM_ID
    clamped_limit = _clamp_item_limit(limit)
    room = chat_db.get_room(target_room_id)
    room_title = str(
        (room or {}).get("title") or ("마스터" if target_room_id == DEFAULT_MASTER_ROOM_ID else target_room_id)
    ).strip()

    page = chat_db.get_messages_page(target_room_id, limit=max(40, clamped_limit * 10))
    messages = page.get("messages") or []

    # 각 메시지에 대응하는 직전 사용자 질문 텍스트를 선행 스캔으로 매핑한다.
    last_user_question = ""
    preceding_question_by_idx: dict[int, str] = {}
    question_by_group: dict[str, str] = {}
    for idx, msg in enumerate(messages):
        role = str(msg.get("role") or "").strip().lower()
        group_id = str(msg.get("groupId") or msg.get("containerId") or "").strip()
        if role == "user":
            q = _extract_user_question(msg.get("text"))
            if q:
                last_user_question = q
                if group_id:
                    question_by_group[group_id] = q
        elif role == "assistant":
            q = question_by_group.get(group_id, "") if group_id else ""
            preceding_question_by_idx[idx] = q or last_user_question

    # 빈 text를 가진 활성 하위 에이전트 슬롯 플레이스홀더와 2차 응답 존재 groupId를 수집한다.
    live_slots_by_group: dict[str, list[tuple[dict[str, Any], dict[str, Any] | None]]] = {}
    orphan_live_slots: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    groups_with_secondary: set[str] = set()
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if str(msg.get("role") or "").strip().lower() != "assistant":
            continue
        raw_text = str(msg.get("text") or "").strip()
        group_id = str(msg.get("groupId") or msg.get("containerId") or "").strip()
        if raw_text:
            if group_id and _is_subagent_response_message(msg):
                groups_with_secondary.add(group_id)
            continue
        slot = _extract_slot_meta(msg)
        if not slot:
            continue
        live_snap = _get_live_child_snapshot(slot["roomId"])
        if not live_snap and slot["status"] not in ("running", "queued"):
            continue
        slot["question"] = preceding_question_by_idx.get(idx, "")
        if group_id:
            groups_with_secondary.add(group_id)
            live_slots_by_group.setdefault(group_id, []).append((slot, live_snap))
        else:
            orphan_live_slots.append((slot, live_snap))

    items: list[dict[str, Any]] = []
    consumed_groups: set[str] = set()
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if str(msg.get("role") or "").strip().lower() != "assistant":
            continue
        raw_text = str(msg.get("text") or "").strip()
        if not raw_text:
            continue
        group_id = str(msg.get("groupId") or msg.get("containerId") or "").strip()
        # 동일 질문(groupId)에 2차 하위 응답(진행 중/완료)이 존재하면 1차 마스터 착수 안내는 제외한다.
        if group_id and group_id in groups_with_secondary and not _is_subagent_response_message(msg):
            continue
        item = _build_widget_message_item(msg, question=preceding_question_by_idx.get(idx, ""))
        if group_id and group_id in live_slots_by_group and group_id not in consumed_groups:
            _append_live_child_blocks(item, live_slots_by_group[group_id])
            consumed_groups.add(group_id)
        items.append(item)
        if len(items) >= clamped_limit:
            break

    # 착수 안내가 제외되었거나 본문이 없는 활성 2차 슬롯을 위젯 상단에 노출한다.
    unconsumed: list[tuple[dict[str, Any], dict[str, Any] | None]] = list(orphan_live_slots)
    for group_id, slot_list in live_slots_by_group.items():
        if group_id not in consumed_groups:
            unconsumed.extend(slot_list)
    if unconsumed:
        live_items = [
            _build_standalone_live_item(slot, live_snap, question=str(slot.get("question") or ""))
            for slot, live_snap in unconsumed
        ]
        items = (live_items + items)[:clamped_limit]

    now_ts = time.time()
    if not items:
        return {
            "ok": True,
            "available": False,
            "roomId": target_room_id,
            "roomTitle": room_title,
            "messageId": None,
            "role": "assistant",
            "question": "",
            "summary": "아직 마스터 응답이 없습니다.",
            "body": "아직 마스터 응답이 없습니다.",
            "blocks": [],
            "createdAt": None,
            "createdAtLabel": "",
            "items": [],
            "count": 0,
            "isLive": False,
            "hasLiveChild": False,
            "updatedAt": now_ts,
        }

    latest = items[0]
    return {
        "ok": True,
        "available": True,
        "roomId": target_room_id,
        "roomTitle": room_title,
        "messageId": latest["messageId"],
        "role": "assistant",
        "question": str(latest.get("question") or ""),
        "summary": latest["summary"],
        "body": latest["body"],
        "blocks": latest["blocks"],
        "createdAt": latest["createdAt"],
        "createdAtLabel": latest["createdAtLabel"],
        "items": items,
        "count": len(items),
        "isLive": bool(latest.get("isLive")),
        "hasLiveChild": bool(latest.get("hasLiveChild")),
        "updatedAt": now_ts,
    }


def register_widget_routes(web_app: web.Application) -> None:
    """안드로이드 홈 위젯 조회 REST 엔드포인트를 등록한다."""

    async def handle_widget_master_latest(request: web.Request) -> web.Response:
        room_id = request.query.get("roomId", DEFAULT_MASTER_ROOM_ID).strip() or DEFAULT_MASTER_ROOM_ID
        limit = _clamp_item_limit(request.query.get("limit"))
        payload = get_master_latest_payload(room_id=room_id, limit=limit)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    web_app.router.add_get("/api/widget/master-latest", handle_widget_master_latest)
