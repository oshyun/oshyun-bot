"""chat_db_containers — 턴/주제 컨테이너(containers, turn_titles) CRUD 및 분류 배정."""

from __future__ import annotations

import time
from typing import Any

from bot.core.chat_db_rooms import get_room, update_room
from bot.core.chat_db_schema import (
    _serialize_json_meta,
    get_connection,
)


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
