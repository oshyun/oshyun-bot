"""chat_db_messages — 메시지(messages) 및 턴/주제 컨테이너(containers, turn_titles) CRUD."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from bot.core.chat_db_rooms import get_or_create_room, get_room, update_room
from bot.core.chat_db_schema import (
    _parse_json_meta,
    _parse_timestamp,
    _resolve_message_role,
    _serialize_json_meta,
    get_connection,
    init_db,  # noqa: F401 — 테스트 patch 호환 유지
    sanitize_session_id,
)

_MESSAGE_SELECT_COLS = (
    "id, room_id, role, channel, text, steps_json, attachments_json, model, effort, cost, "
    "session_id, group_id, container_id, group_locked, classification_meta, created_at, raw_prompt"
)


def add_message(
    room_id: str,
    role: str,
    text: str,
    channel: str = "web",
    steps: list | None = None,
    attachments: list | None = None,
    model: str | None = None,
    effort: str | None = None,
    cost: float | None = None,
    session_id: str | None = None,
    group_id: str | None = None,
    container_id: str | None = None,
    group_locked: bool | int | None = None,
    classification_meta: dict | str | None = None,
    raw_prompt: str | None = None,
    created_at: float | None = None,
    db_path: str | None = None,
) -> int:
    """메시지를 추가하고 해당 대화방의 메타데이터(갱신시각, 미리보기, 채널 등)를 자동 갱신한다."""
    clean_rid = str(room_id).strip()
    if not clean_rid:
        return -1
    now = _parse_timestamp(created_at, default=time.time())
    steps_json = json.dumps(steps, ensure_ascii=False) if isinstance(steps, list) else "[]"
    attachments_json = json.dumps(attachments, ensure_ascii=False) if isinstance(attachments, list) else "[]"
    clean_sid = sanitize_session_id(session_id, room_id=clean_rid)
    raw_cid = container_id if container_id is not None else group_id
    clean_gid = str(raw_cid).strip() if raw_cid else None
    clean_locked = 1 if group_locked else 0
    clean_cls_meta = _serialize_json_meta(classification_meta)
    clean_raw_prompt = str(raw_prompt) if raw_prompt is not None else None
    resolved_role = _resolve_message_role(role, channel, text)

    room = get_or_create_room(clean_rid, session_id=clean_sid, channel=channel, db_path=db_path)
    actual_rid = room["id"] if room else clean_rid

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO messages (room_id, role, channel, text, steps_json, attachments_json, model, effort, cost, session_id, group_id, container_id, group_locked, classification_meta, created_at, raw_prompt)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (actual_rid, resolved_role, channel, text, steps_json, attachments_json, model, effort, cost, clean_sid, clean_gid, clean_gid, clean_locked, clean_cls_meta, now, clean_raw_prompt),
        )
        msg_id = cur.lastrowid

        if resolved_role == "assistant":
            preview = text.strip()[:60] or None
            conn.execute(
                """
                UPDATE rooms
                SET preview = COALESCE(?, preview), updated_at = ?, last_channel = ?, session_id = COALESCE(?, session_id)
                WHERE id = ?;
                """,
                (preview, now, channel, clean_sid, actual_rid),
            )
        else:
            cur.execute("SELECT title FROM rooms WHERE id = ?;", (actual_rid,))
            r = cur.fetchone()
            new_title = None
            if r and (r["title"] in ("새 대화", "대화방") or not r["title"]):
                new_title = text.strip().replace("\n", " ")[:24]

            if new_title:
                conn.execute(
                    """
                    UPDATE rooms
                    SET title = ?, updated_at = ?, last_channel = ?, session_id = COALESCE(?, session_id)
                    WHERE id = ?;
                    """,
                    (new_title, now, channel, clean_sid, actual_rid),
                )
            else:
                conn.execute(
                    """
                    UPDATE rooms
                    SET updated_at = ?, last_channel = ?, session_id = COALESCE(?, session_id)
                    WHERE id = ?;
                    """,
                    (now, channel, clean_sid, actual_rid),
                )

        conn.commit()
        return msg_id or 0


def update_message(
    message_id: int,
    *,
    text: str | None = None,
    steps: list | None = None,
    model: str | None = None,
    effort: str | None = None,
    cost: float | None = None,
    session_id: str | None = None,
    group_id: str | None = None,
    container_id: str | None = None,
    group_locked: bool | int | None = None,
    classification_meta: dict | str | None = None,
    raw_prompt: str | None = None,
    created_at: float | None = None,
    update_preview: bool = True,
    db_path: str | None = None,
) -> bool:
    """진행 중인 메시지 레코드(도구 실행 단계 및 스트리밍 텍스트)를 실시간으로 부분 갱신한다."""
    if not message_id or int(message_id) <= 0:
        return False
    updates: list[str] = []
    params: list[Any] = []
    if text is not None:
        updates.append("text = ?")
        params.append(text)
    if steps is not None:
        updates.append("steps_json = ?")
        params.append(json.dumps(steps, ensure_ascii=False) if isinstance(steps, list) else "[]")
    if model is not None:
        updates.append("model = ?")
        params.append(model)
    if effort is not None:
        updates.append("effort = ?")
        params.append(effort)
    if cost is not None:
        updates.append("cost = ?")
        params.append(cost)
    if session_id is not None:
        updates.append("session_id = ?")
        params.append(sanitize_session_id(session_id))
    eff_cid_update = container_id if container_id is not None else group_id
    if eff_cid_update is not None:
        clean_cid_u = str(eff_cid_update).strip() if eff_cid_update else None
        updates.append("group_id = ?")
        params.append(clean_cid_u)
        updates.append("container_id = ?")
        params.append(clean_cid_u)
    if group_locked is not None:
        updates.append("group_locked = ?")
        params.append(1 if group_locked else 0)
    if classification_meta is not None:
        updates.append("classification_meta = ?")
        params.append(_serialize_json_meta(classification_meta))
    if raw_prompt is not None:
        updates.append("raw_prompt = ?")
        params.append(str(raw_prompt))
    if created_at is not None:
        updates.append("created_at = ?")
        params.append(_parse_timestamp(created_at, default=time.time()))
    if not updates:
        return False

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute("SELECT room_id FROM messages WHERE id = ?;", (int(message_id),))
        row = cur.fetchone()
        if not row:
            return False
        room_id = row["room_id"]

        params.append(int(message_id))
        conn.execute(f"UPDATE messages SET {', '.join(updates)} WHERE id = ?;", params)

        if update_preview and text:
            now = time.time()
            preview = text.strip()[:60]
            conn.execute(
                "UPDATE rooms SET preview = ?, updated_at = ? WHERE id = ?;",
                (preview, now, room_id),
            )
        conn.commit()
    return True


def _load_turn_titles_map(cur: sqlite3.Cursor, room_id: str) -> dict[str, str]:
    """대화방의 턴 컨테이너 제목 매핑(group_id -> title)을 조회한다."""
    title_rows = cur.execute(
        "SELECT group_id, title FROM turn_titles WHERE room_id = ?;",
        (room_id,),
    ).fetchall()
    turn_titles_map = {str(r["group_id"]): str(r["title"]) for r in title_rows if r["group_id"] and r["title"]}
    try:
        ctr_rows = cur.execute(
            "SELECT id, title FROM containers WHERE scope = 'turn' AND owner_id = ?;",
            (room_id,),
        ).fetchall()
        for r in ctr_rows:
            if r["id"] and r["title"]:
                turn_titles_map.setdefault(str(r["id"]), str(r["title"]))
    except sqlite3.OperationalError:
        pass
    return turn_titles_map


def _row_to_message_dict(
    row: sqlite3.Row,
    turn_titles_map: dict[str, str] | None = None,
    *,
    iso_created_at: bool = False,
) -> dict:
    """SQLite messages 행을 웹 응답용 메시지 dict 로 변환한다."""
    steps = []
    if row["steps_json"]:
        try:
            steps = json.loads(row["steps_json"])
        except Exception:
            steps = []
    attachments = []
    keys = row.keys()
    try:
        raw_att = row["attachments_json"] if "attachments_json" in keys else None
        if raw_att:
            attachments = json.loads(raw_att)
    except Exception:
        attachments = []
    resolved_role = _resolve_message_role(row["role"], row["channel"], row["text"])
    gid = (row["container_id"] if "container_id" in keys and row["container_id"] else None) or (
        row["group_id"] if "group_id" in keys else None
    )
    cls_meta = _parse_json_meta(row["classification_meta"]) if "classification_meta" in keys else None
    created_val = (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["created_at"]))
        if iso_created_at
        else row["created_at"]
    )
    msg_dict: dict[str, Any] = {
        "id": row["id"],
        "role": resolved_role,
        "sender": resolved_role,
        "channel": row["channel"],
        "text": (row["text"] or "") if iso_created_at else row["text"],
        "steps": steps,
        "attachments": attachments,
        "model": row["model"],
        "effort": row["effort"] if "effort" in keys else None,
        "cost": row["cost"],
        "sessionId": row["session_id"],
        "groupId": gid,
        "containerId": gid,
        "groupLocked": bool(row["group_locked"]) if "group_locked" in keys else False,
        "classificationMeta": cls_meta,
        "containerMeta": cls_meta,
        "rawPrompt": row["raw_prompt"] if "raw_prompt" in keys else None,
        "createdAt": created_val,
    }
    if iso_created_at:
        msg_dict["roomId"] = row["room_id"]
    if turn_titles_map and gid and gid in turn_titles_map:
        msg_dict["turnTitle"] = turn_titles_map[gid]
        msg_dict["containerTitle"] = turn_titles_map[gid]
    return msg_dict


def get_message(message_id: int, db_path: str | None = None) -> dict | None:
    """단일 메시지 ID로 메시지 레코드를 조회한다."""
    if not message_id or int(message_id) <= 0:
        return None
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_MESSAGE_SELECT_COLS} FROM messages WHERE id = ?;",
            (int(message_id),),
        )
        row = cur.fetchone()
        if not row:
            return None
        return _row_to_message_dict(row, None, iso_created_at=True)


def _clean_response_summary(raw_text: str | None, sub_agent_count: int = 0) -> str:
    """접힌 컨테이너 헤더에 표시할 1줄 답변 요약을 생성한다."""
    if raw_text:
        import re
        lines = [re.sub(r"^[#\s\-*`>]+", "", ln).strip() for ln in str(raw_text).splitlines()]
        clean = " ".join(ln for ln in lines if ln).strip()
        if clean and not clean.startswith("("):
            return (clean[:70] + "…") if len(clean) > 70 else clean
    if sub_agent_count > 0:
        return f"{sub_agent_count}건의 하위 작업 보고 완료"
    return "응답 완료"


def get_messages(
    room_id_or_session_id: str,
    limit: int | None = None,
    db_path: str | None = None,
) -> list[dict]:
    """특정 방(또는 세션)의 대화 메시지 전체를 시간순으로 반환한다."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return []

    room = get_room(target, db_path=db_path)
    if not room or room.get("isHidden") == 1:
        return []
    actual_room_id = room["id"]

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        limit_clause = f"LIMIT {int(limit)}" if limit and limit > 0 else ""
        cur.execute(
            f"""
            SELECT {_MESSAGE_SELECT_COLS}
            FROM messages
            WHERE room_id = ?
            ORDER BY id ASC
            {limit_clause};
            """,
            (actual_room_id,),
        )
        rows = cur.fetchall()
        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        return [_row_to_message_dict(row, turn_titles_map) for row in rows]


def get_recent_messages(
    room_id_or_session_id: str,
    limit: int = 5,
    db_path: str | None = None,
) -> list[dict]:
    """특정 방(또는 세션)의 최신 N건 메시지를 시간순(오래된 것 -> 최신 순)으로 반환한다."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return []

    room = get_room(target, db_path=db_path)
    if not room or room.get("isHidden") == 1:
        return []
    actual_room_id = room["id"]
    lim = max(1, int(limit or 5))

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT {_MESSAGE_SELECT_COLS}
            FROM messages
            WHERE room_id = ?
            ORDER BY id DESC
            LIMIT ?;
            """,
            (actual_room_id, lim),
        )
        rows = list(reversed(cur.fetchall()))
        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        return [_row_to_message_dict(row, turn_titles_map) for row in rows]


def get_messages_page(
    room_id_or_session_id: str,
    limit: int = 50,
    before_id: int | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """커서(before_id) 기반으로 최근 메시지부터 페이지 단위로 시간순(ASC) 반환한다."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return {"messages": [], "hasMore": False, "nextBeforeId": None, "totalCount": 0}

    room = get_room(target, db_path=db_path)
    if not room or room.get("isHidden") == 1:
        return {"messages": [], "hasMore": False, "nextBeforeId": None, "totalCount": 0}
    actual_room_id = room["id"]

    clean_limit = min(max(int(limit or 50), 1), 200)
    clean_before: int | None = None
    if before_id is not None:
        try:
            clean_before = int(before_id)
        except (TypeError, ValueError):
            clean_before = None

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        count_row = cur.execute(
            "SELECT COUNT(*) AS cnt FROM messages WHERE room_id = ?;",
            (actual_room_id,),
        ).fetchone()
        total_count = int(count_row["cnt"]) if count_row else 0

        if clean_before is not None:
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS}
                FROM messages
                WHERE room_id = ? AND id < ?
                ORDER BY id DESC
                LIMIT ?;
                """,
                (actual_room_id, clean_before, clean_limit + 1),
            )
        else:
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS}
                FROM messages
                WHERE room_id = ?
                ORDER BY id DESC
                LIMIT ?;
                """,
                (actual_room_id, clean_limit + 1),
            )
        rows = cur.fetchall()
        has_more = len(rows) > clean_limit
        page_rows = list(rows[:clean_limit])

        # 플랫 타임라인 버킷 경계 보정: 가장 오래된 메시지가 user가 아니면 직전 user 질문까지 포함(최대 20건)
        if page_rows and has_more and page_rows[-1]["role"] != "user":
            oldest_id = int(page_rows[-1]["id"])
            anchor_row = cur.execute(
                """
                SELECT id FROM messages
                WHERE room_id = ? AND id < ? AND role = 'user'
                ORDER BY id DESC
                LIMIT 1;
                """,
                (actual_room_id, oldest_id),
            ).fetchone()
            if anchor_row:
                anchor_id = int(anchor_row["id"])
                extra_rows = cur.execute(
                    f"""
                    SELECT {_MESSAGE_SELECT_COLS}
                    FROM messages
                    WHERE room_id = ? AND id >= ? AND id < ?
                    ORDER BY id DESC
                    LIMIT 20;
                    """,
                    (actual_room_id, anchor_id, oldest_id),
                ).fetchall()
                if extra_rows:
                    page_rows.extend(extra_rows)
                    new_oldest_id = int(page_rows[-1]["id"])
                    more_row = cur.execute(
                        "SELECT 1 FROM messages WHERE room_id = ? AND id < ? LIMIT 1;",
                        (actual_room_id, new_oldest_id),
                    ).fetchone()
                    has_more = more_row is not None

        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        msgs = [_row_to_message_dict(row, turn_titles_map) for row in reversed(page_rows)]
        next_before_id = msgs[0]["id"] if (msgs and has_more) else None
        return {
            "messages": msgs,
            "hasMore": has_more,
            "nextBeforeId": next_before_id,
            "totalCount": total_count,
        }


def get_container_messages(
    room_id: str,
    container_id: str,
    db_path: str | None = None,
) -> list[dict]:
    """특정 대화방 내 단일 턴 컨테이너(group_id/container_id)의 전체 메시지를 반환한다."""
    clean_cid = str(container_id or "").strip()
    if not clean_cid:
        return []
    room = get_room(room_id, db_path=db_path)
    if not room or room.get("isHidden") == 1:
        return []
    actual_room_id = room["id"]

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        if clean_cid == "__ungrouped__":
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS}
                FROM messages
                WHERE room_id = ?
                  AND (container_id IS NULL OR TRIM(container_id) = '')
                  AND (group_id IS NULL OR TRIM(group_id) = '')
                ORDER BY id ASC;
                """,
                (actual_room_id,),
            )
        else:
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS}
                FROM messages
                WHERE room_id = ?
                  AND (container_id = ? OR group_id = ?)
                ORDER BY id ASC;
                """,
                (actual_room_id, clean_cid, clean_cid),
            )
        rows = cur.fetchall()
        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        return [_row_to_message_dict(row, turn_titles_map) for row in rows]


def get_room_lazy_history(
    room_id: str,
    recent_seconds: int = 3600,
    active_group_id: str | None = None,
    db_path: str | None = None,
) -> dict:
    """초기 로딩용 컨테이너 요약 목록과 기본 펼침(최근 1시간 이내·가장 마지막·활성) 컨테이너의 메시지만 반환한다."""
    room = get_room(room_id, db_path=db_path)
    if not room or room.get("isHidden") == 1:
        return {"containers": [], "messages": []}
    actual_room_id = room["id"]
    now = time.time()
    cutoff = now - max(0, int(recent_seconds))
    clean_active_gid = str(active_group_id or "").strip() or None

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        cur.execute(
            """
            SELECT
                COALESCE(NULLIF(TRIM(m.container_id), ''), NULLIF(TRIM(m.group_id), '')) AS cid,
                COUNT(*) AS messageCount,
                SUM(CASE WHEN m.role = 'user' THEN 1 ELSE 0 END) AS userCount,
                SUM(CASE WHEN m.channel = 'thread_bypass' THEN 1 ELSE 0 END) AS subAgentCount,
                MIN(m.created_at) AS createdAt,
                MAX(m.created_at) AS lastCreatedAt,
                MAX(m.id) AS lastMsgId,
                (
                    SELECT m_u.text FROM messages m_u
                    WHERE m_u.room_id = m.room_id
                      AND COALESCE(NULLIF(TRIM(m_u.container_id), ''), NULLIF(TRIM(m_u.group_id), '')) = COALESCE(NULLIF(TRIM(m.container_id), ''), NULLIF(TRIM(m.group_id), ''))
                      AND m_u.role = 'user'
                      AND TRIM(COALESCE(m_u.text, '')) NOT LIKE '[정기 스케줄 실행 요청]%'
                      AND TRIM(COALESCE(m_u.text, '')) NOT LIKE '[System Event]%'
                    ORDER BY m_u.id ASC LIMIT 1
                ) AS primaryUserText,
                (
                    SELECT m_u0.text FROM messages m_u0
                    WHERE m_u0.room_id = m.room_id
                      AND COALESCE(NULLIF(TRIM(m_u0.container_id), ''), NULLIF(TRIM(m_u0.group_id), '')) = COALESCE(NULLIF(TRIM(m.container_id), ''), NULLIF(TRIM(m.group_id), ''))
                      AND m_u0.role = 'user'
                    ORDER BY m_u0.id ASC LIMIT 1
                ) AS firstUserText,
                (
                    SELECT m_a.text FROM messages m_a
                    WHERE m_a.room_id = m.room_id
                      AND COALESCE(NULLIF(TRIM(m_a.container_id), ''), NULLIF(TRIM(m_a.group_id), '')) = COALESCE(NULLIF(TRIM(m.container_id), ''), NULLIF(TRIM(m.group_id), ''))
                      AND m_a.role IN ('assistant', 'model')
                      AND TRIM(COALESCE(m_a.text, '')) != ''
                    ORDER BY m_a.id DESC LIMIT 1
                ) AS lastAssistantText,
                MAX(CASE WHEN m.classification_meta LIKE '%"source": "ai"%' OR m.classification_meta LIKE '%"source":"ai"%' THEN 1 ELSE 0 END) AS hasAiMeta
            FROM messages m
            WHERE m.room_id = ?
              AND COALESCE(NULLIF(TRIM(m.container_id), ''), NULLIF(TRIM(m.group_id), '')) IS NOT NULL
            GROUP BY cid
            ORDER BY lastCreatedAt ASC, lastMsgId ASC;
            """,
            (actual_room_id,),
        )
        group_rows = cur.fetchall()

        ungrouped_row = cur.execute(
            """
            SELECT
                COUNT(*) AS messageCount,
                SUM(CASE WHEN role = 'user' THEN 1 ELSE 0 END) AS userCount,
                SUM(CASE WHEN channel = 'thread_bypass' THEN 1 ELSE 0 END) AS subAgentCount,
                MIN(created_at) AS createdAt,
                MAX(created_at) AS lastCreatedAt,
                MAX(id) AS lastMsgId,
                (
                    SELECT m_u.text FROM messages m_u
                    WHERE m_u.room_id = ?
                      AND (m_u.container_id IS NULL OR TRIM(m_u.container_id) = '')
                      AND (m_u.group_id IS NULL OR TRIM(m_u.group_id) = '')
                      AND m_u.role = 'user'
                    ORDER BY m_u.id ASC LIMIT 1
                ) AS firstUserText,
                (
                    SELECT m_a.text FROM messages m_a
                    WHERE m_a.room_id = ?
                      AND (m_a.container_id IS NULL OR TRIM(m_a.container_id) = '')
                      AND (m_a.group_id IS NULL OR TRIM(m_a.group_id) = '')
                      AND m_a.role IN ('assistant', 'model')
                      AND TRIM(COALESCE(m_a.text, '')) != ''
                    ORDER BY m_a.id DESC LIMIT 1
                ) AS lastAssistantText
            FROM messages
            WHERE room_id = ?
              AND (container_id IS NULL OR TRIM(container_id) = '')
              AND (group_id IS NULL OR TRIM(group_id) = '');
            """,
            (actual_room_id, actual_room_id, actual_room_id),
        ).fetchone()

        containers: list[dict] = []
        for idx, row in enumerate(group_rows):
            cid = str(row["cid"] or "").strip()
            if not cid:
                continue
            raw_u = str(row["primaryUserText"] or row["firstUserText"] or "").strip()
            preview = (raw_u[:45] + "…") if len(raw_u) > 45 else (raw_u or f"대화 #{idx + 1}")
            saved_title = turn_titles_map.get(cid)
            sub_cnt = int(row["subAgentCount"] or 0)
            containers.append({
                "containerId": cid,
                "groupId": cid,
                "turnTitle": saved_title,
                "containerTitle": saved_title,
                "createdAt": row["createdAt"],
                "lastCreatedAt": row["lastCreatedAt"],
                "lastActivityAt": row["lastCreatedAt"],
                "lastMsgId": int(row["lastMsgId"] or 0),
                "messageCount": int(row["messageCount"] or 0),
                "userCount": int(row["userCount"] or 0),
                "subAgentCount": sub_cnt,
                "previewText": preview,
                "responseSummary": _clean_response_summary(row["lastAssistantText"], sub_cnt),
                "isAiReanchored": bool(row["hasAiMeta"]),
                "isExpandedDefault": False,
                "loaded": False,
            })

        include_ungrouped_inline = False
        if ungrouped_row and int(ungrouped_row["messageCount"] or 0) > 0:
            ug_last_ts = float(ungrouped_row["lastCreatedAt"] or 0)
            ug_last_id = int(ungrouped_row["lastMsgId"] or 0)
            max_grouped_id = max((c["lastMsgId"] for c in containers), default=0)
            if ug_last_ts >= cutoff or ug_last_id > max_grouped_id:
                include_ungrouped_inline = True
            else:
                ug_u = str(ungrouped_row["firstUserText"] or "").strip()
                ug_sub = int(ungrouped_row["subAgentCount"] or 0)
                containers.insert(0, {
                    "containerId": "__ungrouped__",
                    "groupId": "__ungrouped__",
                    "turnTitle": "이전 미분류 대화",
                    "containerTitle": "이전 미분류 대화",
                    "createdAt": ungrouped_row["createdAt"],
                    "lastCreatedAt": ungrouped_row["lastCreatedAt"],
                    "lastActivityAt": ungrouped_row["lastCreatedAt"],
                    "lastMsgId": ug_last_id,
                    "messageCount": int(ungrouped_row["messageCount"] or 0),
                    "userCount": int(ungrouped_row["userCount"] or 0),
                    "subAgentCount": ug_sub,
                    "previewText": (ug_u[:45] + "…") if len(ug_u) > 45 else (ug_u or "이전 미분류 대화"),
                    "responseSummary": _clean_response_summary(ungrouped_row["lastAssistantText"], ug_sub),
                    "isAiReanchored": False,
                    "isExpandedDefault": False,
                    "loaded": False,
                })

        last_cid = containers[-1]["containerId"] if containers else None
        expanded_cids: list[str] = []
        for c in containers:
            last_ts = float(c["lastCreatedAt"] or 0)
            is_recent = last_ts >= cutoff
            is_last = (c["containerId"] == last_cid) and not include_ungrouped_inline
            is_active = bool(clean_active_gid and c["containerId"] == clean_active_gid)
            if is_recent or is_last or is_active:
                c["isExpandedDefault"] = True
                c["loaded"] = True
                if c["containerId"] != "__ungrouped__":
                    expanded_cids.append(c["containerId"])

        messages: list[dict] = []
        where_clauses: list[str] = []
        params: list[Any] = [actual_room_id]
        if expanded_cids:
            placeholders = ",".join("?" for _ in expanded_cids)
            where_clauses.append(
                f"COALESCE(NULLIF(TRIM(container_id), ''), NULLIF(TRIM(group_id), '')) IN ({placeholders})"
            )
            params.extend(expanded_cids)
        if include_ungrouped_inline:
            where_clauses.append(
                "((container_id IS NULL OR TRIM(container_id) = '') AND (group_id IS NULL OR TRIM(group_id) = ''))"
            )

        if where_clauses:
            combined_where = " OR ".join(where_clauses)
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS}
                FROM messages
                WHERE room_id = ?
                  AND ({combined_where})
                ORDER BY id ASC;
                """,
                tuple(params),
            )
            for row in cur.fetchall():
                messages.append(_row_to_message_dict(row, turn_titles_map))

        return {"containers": containers, "messages": messages}


def upsert_container(
    container_id: str,
    scope: str,
    owner_id: str,
    title: str,
    meta: dict | str | None = None,
    db_path: str | None = None,
) -> None:
    """통합 컨테이너(turn / room_topic) 메타데이터를 생성하거나 갱신한다."""
    clean_cid = str(container_id or "").strip()
    clean_scope = str(scope or "").strip()
    clean_owner = str(owner_id or "").strip()
    clean_title = str(title or "").strip()
    if not clean_cid or not clean_scope or not clean_owner or not clean_title:
        return
    now = time.time()
    meta_json = _serialize_json_meta(meta)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO containers (id, scope, owner_id, title, meta_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                meta_json = COALESCE(excluded.meta_json, containers.meta_json),
                updated_at = excluded.updated_at;
            """,
            (clean_cid, clean_scope, clean_owner, clean_title, meta_json, now, now),
        )
        if clean_scope == "turn":
            conn.execute(
                """
                INSERT INTO turn_titles (group_id, room_id, title, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    title = excluded.title,
                    updated_at = excluded.updated_at;
                """,
                (clean_cid, clean_owner, clean_title, now),
            )
        conn.commit()


def set_turn_title(
    group_id: str,
    room_id: str,
    title: str,
    db_path: str | None = None,
) -> None:
    """대화 턴 그룹(group_id/container_id)의 요약 제목을 저장/갱신한다."""
    upsert_container(group_id, "turn", room_id, title, db_path=db_path)


def list_turn_groups(
    room_id: str,
    limit: int = 12,
    exclude_group_id: str | None = None,
    db_path: str | None = None,
) -> list[dict]:
    """대화방 내 기존 턴 컨테이너(group_id) 목록을 최신 활동순으로 요약 반환한다."""
    clean_rid = str(room_id or "").strip()
    if not clean_rid:
        return []
    room = get_room(clean_rid, db_path=db_path)
    actual_rid = room["id"] if room else clean_rid
    excl = str(exclude_group_id or "").strip() or None

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT
                m.group_id AS groupId,
                COUNT(*) AS messageCount,
                MIN(m.created_at) AS createdAt,
                MAX(m.created_at) AS lastCreatedAt,
                MAX(m.id) AS lastMsgId,
                (
                    SELECT m_u.text FROM messages m_u
                    WHERE m_u.room_id = m.room_id AND m_u.group_id = m.group_id AND m_u.role = 'user'
                    ORDER BY m_u.id ASC LIMIT 1
                ) AS firstUserText,
                (
                    SELECT GROUP_CONCAT(sub_u.text, ' | ')
                    FROM (
                        SELECT m_u2.text FROM messages m_u2
                        WHERE m_u2.room_id = m.room_id AND m_u2.group_id = m.group_id AND m_u2.role = 'user'
                        ORDER BY m_u2.id DESC LIMIT 3
                    ) sub_u
                ) AS recentUserTexts,
                (
                    SELECT m_l.text FROM messages m_l
                    WHERE m_l.room_id = m.room_id AND m_l.group_id = m.group_id AND TRIM(COALESCE(m_l.text, '')) != ''
                    ORDER BY m_l.id DESC LIMIT 1
                ) AS lastText,
                tt.title AS turnTitle
            FROM messages m
            LEFT JOIN turn_titles tt ON tt.group_id = m.group_id
            WHERE m.room_id = ?
              AND m.group_id IS NOT NULL
              AND TRIM(m.group_id) != ''
            GROUP BY m.group_id
            ORDER BY lastCreatedAt DESC, lastMsgId DESC
            LIMIT ?;
            """,
            (actual_rid, max(1, int(limit) + (1 if excl else 0))),
        )
        results: list[dict] = []
        for row in cur.fetchall():
            gid = str(row["groupId"] or "").strip()
            if not gid or (excl and gid == excl):
                continue
            first_u = str(row["firstUserText"] or "").strip()
            if first_u.startswith("[정기 스케줄 실행 요청]") or first_u.startswith("[System Event]"):
                continue
            results.append({
                "groupId": gid,
                "containerId": gid,
                "title": str(row["turnTitle"] or "").strip() or (first_u.splitlines()[0][:40] if first_u else gid),
                "turnTitle": str(row["turnTitle"] or "").strip() or None,
                "containerTitle": str(row["turnTitle"] or "").strip() or None,
                "firstUserText": first_u[:300],
                "recentUserTexts": str(row["recentUserTexts"] or "").strip()[:450],
                "lastText": str(row["lastText"] or "").strip()[:400],
                "messageCount": int(row["messageCount"] or 0),
                "createdAt": row["createdAt"],
                "lastCreatedAt": row["lastCreatedAt"],
                "lastActivityAt": row["lastCreatedAt"],
            })
            if len(results) >= limit:
                break
        return results


def reassign_messages_group(
    message_ids: list[int],
    new_group_id: str,
    *,
    classification_meta: dict | str | None = None,
    force_unlocked_only: bool = True,
    db_path: str | None = None,
) -> int:
    """지정된 메시지 ID들의 소속 턴 컨테이너(container_id/group_id)를 원자적으로 재배치한다."""
    clean_gid = str(new_group_id or "").strip()
    valid_ids = [int(mid) for mid in (message_ids or []) if isinstance(mid, int) and mid > 0]
    if not clean_gid or not valid_ids:
        return 0
    placeholders = ",".join("?" for _ in valid_ids)
    meta_json = _serialize_json_meta(classification_meta)
    lock_clause = " AND COALESCE(group_locked, 0) = 0" if force_unlocked_only else ""
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        if meta_json is not None:
            cur.execute(
                f"UPDATE messages SET group_id = ?, container_id = ?, classification_meta = ? WHERE id IN ({placeholders}){lock_clause};",
                [clean_gid, clean_gid, meta_json, *valid_ids],
            )
        else:
            cur.execute(
                f"UPDATE messages SET group_id = ?, container_id = ? WHERE id IN ({placeholders}){lock_clause};",
                [clean_gid, clean_gid, *valid_ids],
            )
        conn.commit()
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def list_containers(
    scope: str,
    owner_id: str | None = None,
    limit: int = 24,
    exclude_id: str | None = None,
    db_path: str | None = None,
) -> list[dict]:
    """통합 컨테이너 조회 API: scope('turn' | 'room_topic')별 기존 컨테이너 목록을 반환한다."""
    if scope == "turn":
        if not owner_id:
            return []
        return list_turn_groups(owner_id, limit=limit, exclude_group_id=exclude_id, db_path=db_path)
    return list_expert_containers(parent_agent_id=owner_id, limit=limit, db_path=db_path)


def assign_container(
    scope: str,
    target_ids: list[Any],
    container_id: str,
    *,
    owner_id: str | None = None,
    title: str | None = None,
    meta: dict | str | None = None,
    force_unlocked_only: bool = True,
    db_path: str | None = None,
) -> int:
    """통합 컨테이너 배정 API: 대상 메시지(turn) 또는 채팅방(room_topic)에 컨테이너를 원자적으로 저장한다."""
    clean_cid = str(container_id or "").strip()
    if not clean_cid or not target_ids:
        return 0
    if owner_id and title:
        upsert_container(clean_cid, scope, owner_id, title, meta=meta, db_path=db_path)
    if scope == "turn":
        msg_ids = [int(x) for x in target_ids if isinstance(x, int) and x > 0]
        return reassign_messages_group(
            msg_ids,
            clean_cid,
            classification_meta=meta,
            force_unlocked_only=force_unlocked_only,
            db_path=db_path,
        )
    updated = 0
    for rid in target_ids:
        clean_rid = str(rid or "").strip()
        if not clean_rid:
            continue
        ok = update_room(
            clean_rid,
            container_id=clean_cid,
            container_title=title,
            container_meta=meta,
            db_path=db_path,
        )
        if ok:
            updated += 1
    if title:
        clean_title = str(title).strip()
        clean_owner = str(owner_id or "").strip() or None
        if clean_title:
            with get_connection(db_path) as conn:
                if clean_owner:
                    conn.execute(
                        "UPDATE rooms SET container_title = ? WHERE container_id = ? AND parent_agent_id = ?;",
                        (clean_title, clean_cid, clean_owner),
                    )
                else:
                    conn.execute(
                        "UPDATE rooms SET container_title = ? WHERE container_id = ?;",
                        (clean_title, clean_cid),
                    )
                conn.commit()
    return updated


def list_expert_containers(
    parent_agent_id: str | None = None,
    limit: int = 24,
    db_path: str | None = None,
) -> list[dict]:
    """전문가 에이전트 산하 활성 채팅방의 주제 컨테이너(container_id) 목록을 최신순으로 반환한다."""
    clean_parent = str(parent_agent_id or "").strip() or None
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        where_parts = [
            "r.is_hidden = 0",
            "COALESCE(r.is_archived, 0) = 0",
            "r.container_id IS NOT NULL",
            "TRIM(r.container_id) != ''",
        ]
        params: list[Any] = []
        if clean_parent:
            where_parts.append("r.parent_agent_id = ?")
            params.append(clean_parent)
        params.append(max(1, int(limit)))
        cur.execute(
            f"""
            SELECT
                r.container_id AS containerId,
                COALESCE(MAX(ct.title), MAX(COALESCE(r.container_title, r.container_id))) AS containerTitle,
                r.parent_agent_id AS parentAgentId,
                COUNT(*) AS roomCount,
                MAX(r.updated_at) AS lastUpdatedAt,
                GROUP_CONCAT(r.title, ' | ') AS sampleTitles
            FROM rooms r
            LEFT JOIN containers ct
              ON ct.id = r.container_id
             AND ct.scope = 'room_topic'
            WHERE {' AND '.join(where_parts)}
            GROUP BY r.parent_agent_id, r.container_id
            ORDER BY lastUpdatedAt DESC
            LIMIT ?;
            """,
            tuple(params),
        )
        return [
            {
                "containerId": row["containerId"],
                "containerTitle": row["containerTitle"],
                "parentAgentId": row["parentAgentId"],
                "roomCount": int(row["roomCount"] or 0),
                "lastUpdatedAt": row["lastUpdatedAt"],
                "sampleTitles": str(row["sampleTitles"] or "")[:240],
            }
            for row in cur.fetchall()
        ]


def _recompute_room_after_message_delete(
    cur: sqlite3.Cursor,
    actual_room_id: str,
) -> tuple[int, str, float | None]:
    """메시지 삭제 후 잔여 메시지 수, preview, lastMessageAt 및 rooms 메타데이터를 재계산한다."""
    cur.execute(
        "SELECT COUNT(*) AS cnt, MAX(created_at) AS last_ts FROM messages WHERE room_id = ?;",
        (actual_room_id,),
    )
    cnt_row = cur.fetchone()
    remaining_count = int(cnt_row["cnt"] or 0) if cnt_row else 0
    last_msg_at = cnt_row["last_ts"] if cnt_row and remaining_count > 0 else None

    if remaining_count == 0:
        cur.execute("SELECT created_at FROM rooms WHERE id = ?;", (actual_room_id,))
        r_row = cur.fetchone()
        fallback_ts = float(r_row["created_at"]) if r_row and r_row["created_at"] else time.time()
        cur.execute(
            "UPDATE rooms SET preview = '', updated_at = ? WHERE id = ?;",
            (fallback_ts, actual_room_id),
        )
        return 0, "", None

    cur.execute(
        """
        SELECT text, created_at, channel
        FROM messages
        WHERE room_id = ? AND role IN ('assistant', 'model') AND TRIM(COALESCE(text, '')) != ''
        ORDER BY id DESC LIMIT 1;
        """,
        (actual_room_id,),
    )
    last_asst = cur.fetchone()
    cur.execute(
        "SELECT text, created_at, channel FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT 1;",
        (actual_room_id,),
    )
    last_any = cur.fetchone()

    preview_src = last_asst if last_asst else last_any
    new_preview = str(preview_src["text"] or "").strip()[:60] if preview_src else ""
    new_updated_at = float(last_any["created_at"]) if last_any and last_any["created_at"] else time.time()
    new_channel = str(last_any["channel"] or "web") if last_any else "web"
    cur.execute(
        "UPDATE rooms SET preview = ?, updated_at = ?, last_channel = ? WHERE id = ?;",
        (new_preview, new_updated_at, new_channel, actual_room_id),
    )
    return remaining_count, new_preview, last_msg_at


def delete_messages(
    room_id: str,
    *,
    message_ids: list[int] | None = None,
    group_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """대화방에서 지정된 메시지 ID 목록 또는 턴 컨테이너(group_id)의 메시지를 삭제하고 메타데이터를 복구한다."""
    target_rid = str(room_id or "").strip()
    if not target_rid:
        return {"ok": False, "deletedCount": 0, "deletedIds": [], "deletedMessages": [], "emptiedGroupIds": []}

    room = get_room(target_rid, db_path=db_path)
    if not room:
        return {"ok": False, "deletedCount": 0, "deletedIds": [], "deletedMessages": [], "emptiedGroupIds": []}
    actual_room_id = room["id"]

    clean_ids: list[int] = []
    for raw_id in (message_ids or []):
        try:
            num_id = int(raw_id)
            if num_id > 0 and num_id not in clean_ids:
                clean_ids.append(num_id)
        except (TypeError, ValueError):
            continue
    clean_gid = str(group_id or "").strip() or None
    if not clean_ids and not clean_gid:
        return {"ok": False, "deletedCount": 0, "deletedIds": [], "deletedMessages": [], "emptiedGroupIds": []}

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        turn_titles_map = _load_turn_titles_map(cur, actual_room_id)
        if clean_ids:
            placeholders = ",".join("?" for _ in clean_ids)
            cur.execute(
                f"SELECT {_MESSAGE_SELECT_COLS} FROM messages WHERE room_id = ? AND id IN ({placeholders}) ORDER BY id ASC;",
                [actual_room_id, *clean_ids],
            )
        elif clean_gid == "__ungrouped__":
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS} FROM messages
                WHERE room_id = ?
                  AND (container_id IS NULL OR TRIM(container_id) = '')
                  AND (group_id IS NULL OR TRIM(group_id) = '')
                ORDER BY id ASC;
                """,
                (actual_room_id,),
            )
        else:
            cur.execute(
                f"""
                SELECT {_MESSAGE_SELECT_COLS} FROM messages
                WHERE room_id = ?
                  AND (container_id = ? OR group_id = ?)
                ORDER BY id ASC;
                """,
                (actual_room_id, clean_gid, clean_gid),
            )
        rows = cur.fetchall()
        if not rows:
            return {
                "ok": True,
                "roomId": actual_room_id,
                "deletedCount": 0,
                "deletedIds": [],
                "deletedMessages": [],
                "emptiedGroupIds": [],
                "remainingCount": len(get_messages(actual_room_id, db_path=db_path)),
                "preview": room.get("preview") or "",
                "lastMessageAt": room.get("lastMessageAt"),
                "room": room,
            }

        deleted_msgs = [_row_to_message_dict(row, turn_titles_map) for row in rows]
        deleted_ids = [int(m["id"]) for m in deleted_msgs if isinstance(m.get("id"), int)]
        affected_gids = {
            str(m.get("containerId") or m.get("groupId") or "").strip()
            for m in deleted_msgs
            if str(m.get("containerId") or m.get("groupId") or "").strip()
        }

        del_placeholders = ",".join("?" for _ in deleted_ids)
        cur.execute(
            f"DELETE FROM messages WHERE room_id = ? AND id IN ({del_placeholders});",
            [actual_room_id, *deleted_ids],
        )

        emptied_gids: list[str] = []
        for gid in sorted(affected_gids):
            cur.execute(
                "SELECT 1 FROM messages WHERE room_id = ? AND (container_id = ? OR group_id = ?) LIMIT 1;",
                (actual_room_id, gid, gid),
            )
            if cur.fetchone() is None:
                emptied_gids.append(gid)
                cur.execute(
                    "DELETE FROM turn_titles WHERE room_id = ? AND group_id = ?;",
                    (actual_room_id, gid),
                )
                cur.execute(
                    "DELETE FROM containers WHERE scope = 'turn' AND owner_id = ? AND id = ?;",
                    (actual_room_id, gid),
                )

        remaining_count, new_preview, last_msg_at = _recompute_room_after_message_delete(cur, actual_room_id)
        conn.commit()

    updated_room = get_room(actual_room_id, db_path=db_path)
    return {
        "ok": True,
        "roomId": actual_room_id,
        "deletedCount": len(deleted_ids),
        "deletedIds": deleted_ids,
        "deletedMessages": deleted_msgs,
        "emptiedGroupIds": emptied_gids,
        "remainingCount": remaining_count,
        "preview": new_preview,
        "lastMessageAt": last_msg_at,
        "room": updated_room,
    }


def delete_message(
    message_id: int,
    room_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """단일 메시지 ID로 메시지를 삭제하고 방 메타데이터를 재계산한다."""
    if not message_id or int(message_id) <= 0:
        return {"ok": False, "deletedCount": 0, "deletedIds": [], "deletedMessages": [], "emptiedGroupIds": []}
    target_rid = str(room_id or "").strip()
    if not target_rid:
        msg = get_message(int(message_id), db_path=db_path)
        if not msg or not msg.get("roomId"):
            return {"ok": False, "deletedCount": 0, "deletedIds": [], "deletedMessages": [], "emptiedGroupIds": []}
        target_rid = str(msg["roomId"])
    return delete_messages(target_rid, message_ids=[int(message_id)], db_path=db_path)


def clear_room_messages(
    room_id_or_session_id: str,
    db_path: str | None = None,
) -> int:
    """대화방의 모든 메시지를 삭제하고 방의 session_id를 초기화한다 (방 자체는 보존)."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return 0
    room = get_room(target, db_path=db_path)
    if not room:
        return 0
    actual_room_id = room["id"]
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM messages WHERE room_id = ?;", (actual_room_id,))
        deleted_count = cursor.rowcount
        conn.execute("DELETE FROM turn_titles WHERE room_id = ?;", (actual_room_id,))
        conn.execute("DELETE FROM containers WHERE scope = 'turn' AND owner_id = ?;", (actual_room_id,))
        conn.execute(
            "UPDATE rooms SET session_id = NULL, preview = '', updated_at = ? WHERE id = ?;",
            (time.time(), actual_room_id),
        )
        conn.commit()
    return deleted_count
