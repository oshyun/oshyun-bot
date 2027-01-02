"""chat_db_rooms — 대화방(rooms) CRUD, 상태 동기화, 아카이브 및 일괄 정리."""

from __future__ import annotations

import json
import time
from typing import Any

from bot.core.chat_db_schema import (
    PROTECTED_ROOM_IDS,
    _UNSET,
    _is_protected_room_id,
    _normalize_room_rows,
    _parse_timestamp,
    _row_to_room_dict,
    _serialize_add_dirs,
    _serialize_json_meta,
    get_connection,
    sanitize_session_id,
)

_ROOM_SELECT_COLS = """
    r.id,
    r.id AS roomId,
    r.session_id AS sessionId,
    r.title,
    r.preview,
    r.created_at AS createdAt,
    r.updated_at AS updatedAt,
    r.last_channel AS lastChannel,
    r.is_hidden AS isHidden,
    COALESCE(r.is_archived, 0) AS isArchived,
    r.model,
    r.effort,
    r.workdir,
    r.parent_agent_id AS parentAgentId,
    r.add_dirs AS addDirs,
    COALESCE(r.status, 'idle') AS status,
    r.active_job_id AS activeJobId,
    r.run_updated_at AS runUpdatedAt,
    r.container_id AS containerId,
    r.container_title AS containerTitle,
    r.container_meta AS containerMeta,
    (SELECT COUNT(*) FROM messages m WHERE m.room_id = r.id) AS messageCount,
    (SELECT MAX(m.created_at) FROM messages m WHERE m.room_id = r.id) AS lastMessageAt,
    (r.parent_agent_id IS NOT NULL OR EXISTS(SELECT 1 FROM messages m WHERE m.room_id = r.id AND m.channel = 'orchestrator')) AS isOrchestratorChild
"""


def get_or_create_room(
    room_id: str,
    session_id: str | None = None,
    title: str | None = None,
    channel: str = "web",
    model: str | None = None,
    effort: str | None = None,
    workdir: str | None = None,
    parent_agent_id: str | None = None,
    add_dirs: list[str] | str | None = None,
    container_id: str | None = None,
    container_title: str | None = None,
    container_meta: dict | str | None = None,
    db_path: str | None = None,
) -> dict:
    """방 ID 또는 세션 ID로 대화방을 조회하고, 없으면 생성하여 반환한다."""
    now = time.time()
    clean_rid = str(room_id).strip()
    clean_sid = sanitize_session_id(session_id, room_id=clean_rid)
    clean_model = str(model).strip() if model else None
    clean_effort = str(effort).strip() if effort else None
    clean_workdir = str(workdir).strip() if workdir else None
    clean_parent = str(parent_agent_id).strip() if parent_agent_id else None
    clean_container_id = str(container_id).strip() if container_id else None
    clean_container_title = str(container_title).strip() if container_title else None
    clean_container_meta = _serialize_json_meta(container_meta)
    clean_add_dirs = _serialize_add_dirs(add_dirs)

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM rooms WHERE id = ? OR (session_id IS NOT NULL AND session_id = ?) ORDER BY (id = ?) DESC LIMIT 1;",
            (clean_rid, clean_sid or "", clean_rid),
        )
        row = cur.fetchone()
        if row:
            updates: list[str] = []
            params: list[Any] = []
            if clean_sid and row["session_id"] != clean_sid:
                updates.append("session_id = ?")
                params.append(clean_sid)
            if title and title not in ("새 대화", "대화방") and row["title"] in ("새 대화", "대화방", ""):
                updates.append("title = ?")
                params.append(title)
            for col, val in (
                ("model", clean_model),
                ("effort", clean_effort),
                ("workdir", clean_workdir),
                ("parent_agent_id", clean_parent),
                ("add_dirs", clean_add_dirs),
                ("container_id", clean_container_id),
                ("container_title", clean_container_title),
                ("container_meta", clean_container_meta),
            ):
                if val is not None:
                    updates.append(f"{col} = ?")
                    params.append(val)
            if updates:
                params.append(row["id"])
                conn.execute(f"UPDATE rooms SET {', '.join(updates)} WHERE id = ?;", params)
                conn.commit()
            cur.execute("SELECT * FROM rooms WHERE id = ?;", (row["id"],))
            updated_row = cur.fetchone()
            return dict(updated_row) if updated_row else dict(row)

        init_title = title or "새 대화"
        conn.execute(
            """
            INSERT INTO rooms (id, session_id, title, preview, created_at, updated_at, last_channel, is_hidden, is_archived, model, effort, workdir, parent_agent_id, add_dirs, container_id, container_title, container_meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (clean_rid, clean_sid, init_title, "", now, now, channel, clean_model, clean_effort, clean_workdir, clean_parent, clean_add_dirs, clean_container_id, clean_container_title, clean_container_meta),
        )
        conn.commit()
        cur.execute("SELECT * FROM rooms WHERE id = ?;", (clean_rid,))
        new_row = cur.fetchone()
        return dict(new_row) if new_row else {
            "id": clean_rid,
            "session_id": clean_sid,
            "title": init_title,
            "preview": "",
            "created_at": now,
            "updated_at": now,
            "last_channel": channel,
            "is_hidden": 0,
            "is_archived": 0,
            "model": clean_model,
            "effort": clean_effort,
            "workdir": clean_workdir,
            "parent_agent_id": clean_parent,
            "add_dirs": clean_add_dirs,
            "container_id": clean_container_id,
            "container_title": clean_container_title,
            "container_meta": clean_container_meta,
        }


def update_room(
    room_id: str,
    title: str | None = None,
    preview: str | None = None,
    session_id: str | None = None,
    channel: str | None = None,
    model: Any = _UNSET,
    effort: Any = _UNSET,
    workdir: Any = _UNSET,
    parent_agent_id: Any = _UNSET,
    add_dirs: Any = _UNSET,
    status: Any = _UNSET,
    active_job_id: Any = _UNSET,
    run_updated_at: Any = _UNSET,
    container_id: Any = _UNSET,
    container_title: Any = _UNSET,
    container_meta: Any = _UNSET,
    is_archived: bool | None = None,
    updated_at: float | None = None,
    force_title: bool = True,
    clear_session_id: bool = False,
    db_path: str | None = None,
) -> bool:
    """방 메타데이터를 갱신하고 실제 갱신 여부를 반환한다."""
    if not room_id:
        return False
    now = _parse_timestamp(updated_at, default=time.time())
    clean_target = str(room_id).strip()
    clean_sid = sanitize_session_id(session_id, room_id=clean_target)

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, title, session_id FROM rooms WHERE id = ? OR session_id = ? LIMIT 1;",
            (clean_target, clean_target),
        )
        row = cur.fetchone()
        if not row:
            return False

        actual_id = row["id"]
        updates = ["updated_at = ?"]
        params: list[Any] = [now]

        if title:
            existing_title = (row["title"] or "").strip()
            if force_title or existing_title in ("새 대화", "대화방", "") or actual_id == "__core__":
                updates.append("title = ?")
                params.append(title)
        if preview is not None:
            updates.append("preview = ?")
            params.append(preview)
        if clear_session_id:
            updates.append("session_id = NULL")
        elif clean_sid:
            updates.append("session_id = ?")
            params.append(clean_sid)
        if channel:
            updates.append("last_channel = ?")
            params.append(channel)
        for col, raw_val in (
            ("model", model),
            ("effort", effort),
            ("workdir", workdir),
            ("parent_agent_id", parent_agent_id),
            ("active_job_id", active_job_id),
            ("container_id", container_id),
            ("container_title", container_title),
        ):
            if raw_val is not _UNSET:
                updates.append(f"{col} = ?")
                params.append(str(raw_val).strip() if (raw_val and str(raw_val).strip()) else None)
        if add_dirs is not _UNSET:
            updates.append("add_dirs = ?")
            params.append(_serialize_add_dirs(add_dirs))
        if status is not _UNSET:
            updates.append("status = ?")
            params.append(str(status).strip().lower() if status else "idle")
        if run_updated_at is not _UNSET:
            updates.append("run_updated_at = ?")
            params.append(_parse_timestamp(run_updated_at, default=now) if run_updated_at is not None else None)
        if container_meta is not _UNSET:
            updates.append("container_meta = ?")
            params.append(_serialize_json_meta(container_meta))
        if is_archived is not None:
            updates.append("is_archived = ?")
            params.append(1 if is_archived else 0)

        params.append(actual_id)
        cur.execute(f"UPDATE rooms SET {', '.join(updates)} WHERE id = ?;", params)
        updated = bool(cur.rowcount and cur.rowcount > 0)

        if clean_sid and clean_sid != actual_id:
            cur.execute(
                "SELECT id FROM rooms WHERE (id = ? OR session_id = ?) AND id != ?;",
                (clean_sid, clean_sid, actual_id),
            )
            for dup in cur.fetchall():
                dup_id = dup["id"]
                conn.execute("UPDATE messages SET room_id = ? WHERE room_id = ?;", (actual_id, dup_id))
                conn.execute("DELETE FROM rooms WHERE id = ?;", (dup_id,))

        conn.commit()
        return updated


def _extract_match_snippet(text: str, query: str, radius: int = 32) -> str:
    """검색어 주변 컨텍스트 스니펫을 추출한다."""
    clean = " ".join((text or "").split())
    if not clean:
        return ""
    idx = clean.lower().find(query.lower())
    if idx < 0:
        return clean[:80]
    start = max(0, idx - radius)
    end = min(len(clean), idx + len(query) + radius)
    snippet = clean[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(clean):
        snippet = snippet + "…"
    return snippet


def get_rooms(
    limit: int = 50,
    include_hidden: bool = False,
    include_archived: bool = True,
    archived_only: bool = False,
    db_path: str | None = None,
) -> list[dict]:
    """최신 갱신순으로 대화방 목록을 반환한다 (sessionId 중복 방지 및 0건 빈방 필터링)."""
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        where_clauses: list[str] = []
        if not include_hidden:
            where_clauses.append("r.is_hidden = 0")
        if archived_only:
            where_clauses.append("r.is_archived = 1")
        elif not include_archived:
            where_clauses.append("r.is_archived = 0")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        query = f"""
            SELECT
                {_ROOM_SELECT_COLS}
            FROM rooms r
            {where_sql}
            ORDER BY r.updated_at DESC
            LIMIT ?;
        """
        cur.execute(query, (limit * 2,))
        return _normalize_room_rows(cur.fetchall(), limit)


def search_rooms(
    query_text: str,
    limit: int = 100,
    include_hidden: bool = False,
    include_archived: bool = True,
    db_path: str | None = None,
) -> list[dict]:
    """대화방 제목·미리보기·메시지 본문 전체를 검색해 매칭된 대화방 목록을 반환한다."""
    q = (query_text or "").strip()
    if not q:
        return get_rooms(
            limit=limit,
            include_hidden=include_hidden,
            include_archived=include_archived,
            db_path=db_path,
        )

    q_lower = q.lower()
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        where_clauses: list[str] = [
            "("
            "INSTR(LOWER(COALESCE(r.title, '')), ?) > 0 "
            "OR INSTR(LOWER(COALESCE(r.preview, '')), ?) > 0 "
            "OR EXISTS (SELECT 1 FROM messages m WHERE m.room_id = r.id AND INSTR(LOWER(COALESCE(m.text, '')), ?) > 0)"
            ")"
        ]
        params: list[Any] = [q_lower, q_lower, q_lower, q_lower]
        if not include_hidden:
            where_clauses.append("r.is_hidden = 0")
        if not include_archived:
            where_clauses.append("r.is_archived = 0")

        where_sql = f"WHERE {' AND '.join(where_clauses)}"
        sql = f"""
            SELECT
                {_ROOM_SELECT_COLS},
                (
                    SELECT m.text
                    FROM messages m
                    WHERE m.room_id = r.id AND INSTR(LOWER(COALESCE(m.text, '')), ?) > 0
                    ORDER BY m.id DESC
                    LIMIT 1
                ) AS matchedText
            FROM rooms r
            {where_sql}
            ORDER BY r.updated_at DESC
            LIMIT ?;
        """
        params.append(limit * 2)
        cur.execute(sql, tuple(params))
        rooms = _normalize_room_rows(cur.fetchall(), limit)
        for room in rooms:
            matched_text = room.pop("matchedText", None)
            room["matchSnippet"] = _extract_match_snippet(matched_text or "", q) if matched_text else ""
        return rooms


def get_room(room_id_or_session_id: str, db_path: str | None = None) -> dict | None:
    """방 ID 또는 세션 ID로 단일 대화방 메타데이터를 조회한다."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return None
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT {_ROOM_SELECT_COLS}
            FROM rooms r
            WHERE r.id = ? OR r.session_id = ?
            LIMIT 1;
            """,
            (target, target),
        )
        return _row_to_room_dict(cur.fetchone())


def update_room_status(
    room_id: str,
    status: str,
    *,
    active_job_id: str | None = None,
    run_updated_at: float | None = None,
    db_path: str | None = None,
) -> bool:
    """대화방의 실행 상태(idle, running, completed, failed) 및 관련 job ID를 원자적으로 갱신한다."""
    rid = str(room_id or "").strip()
    if not rid:
        return False
    clean_st = str(status).strip().lower() if status else "idle"
    ts = run_updated_at if run_updated_at is not None else time.time()
    clean_jid = str(active_job_id).strip() if (active_job_id and str(active_job_id).strip()) else None

    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE rooms
            SET status = ?,
                active_job_id = ?,
                run_updated_at = ?
            WHERE id = ? OR session_id = ?;
            """,
            (clean_st, clean_jid, ts, rid, rid),
        )
        conn.commit()
        return cur.rowcount > 0


def cleanup_stale_running_rooms(
    active_job_ids: set[str] | list[str],
    db_path: str | None = None,
) -> int:
    """서버 기동 또는 복구 시, 활성 job_id가 없는 running 룸들을 failed 로 일괄 정리한다."""
    valid_jids = {str(j).strip() for j in active_job_ids if j and str(j).strip()}
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, active_job_id FROM rooms WHERE status = 'running';")
        stale_ids = [
            r["id"]
            for r in cur.fetchall()
            if not r["active_job_id"] or r["active_job_id"] not in valid_jids
        ]
        if stale_ids:
            now = time.time()
            placeholders = ",".join("?" for _ in stale_ids)
            cur.execute(
                f"""
                UPDATE rooms
                SET status = 'failed',
                    active_job_id = NULL,
                    run_updated_at = ?
                WHERE id IN ({placeholders});
                """,
                [now, *stale_ids],
            )
            conn.commit()
            return len(stale_ids)
        return 0


def cleanup_stale_slot_messages(
    active_room_ids: set[str] | list[str] | None = None,
    db_path: str | None = None,
    *,
    max_age_sec: float | None = 30.0,
) -> int:
    """서버 기동 또는 복구 시, 비어있거나 중단된 채 방치된 thread_bypass 슬롯 메시지들을 안전하게 정리한다."""
    active_rids = {str(r).strip() for r in (active_room_ids or []) if r and str(r).strip()}
    fixed_count = 0
    now = time.time()
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        if max_age_sec is not None and float(max_age_sec) > 0:
            cur.execute("""
                SELECT id, room_id, steps_json, created_at
                FROM messages
                WHERE channel = 'thread_bypass'
                  AND (text IS NULL OR trim(text) = '')
                  AND created_at < ?;
            """, (now - float(max_age_sec),))
        else:
            cur.execute("""
                SELECT id, room_id, steps_json, created_at
                FROM messages
                WHERE channel = 'thread_bypass'
                  AND (text IS NULL OR trim(text) = '');
            """)
        for row in cur.fetchall():
            mid = row["id"]
            rid = row["room_id"]
            raw_steps = row["steps_json"]
            try:
                steps = json.loads(raw_steps) if raw_steps else []
            except Exception:
                steps = []

            has_slot_structure = False
            child_rid = None
            task_title = "하위 작업"
            task_id = None
            if isinstance(steps, list):
                for s in steps:
                    if isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass"):
                        has_slot_structure = True
                        child_rid = s.get("roomId") or s.get("bypassedFromRoomId")
                        if s.get("title"):
                            task_title = s.get("title")
                        if s.get("taskId"):
                            task_id = s.get("taskId")
                        break

            if not has_slot_structure or rid in active_rids or (child_rid and child_rid in active_rids):
                continue

            cur.execute("SELECT count(*) AS cnt FROM messages WHERE room_id = ?;", (child_rid or "",))
            child_cnt_row = cur.fetchone()
            child_msg_cnt = child_cnt_row["cnt"] if child_cnt_row else 0

            if child_msg_cnt == 0:
                cur.execute("DELETE FROM messages WHERE id = ?;", (mid,))
                if child_rid and not _is_protected_room_id(child_rid):
                    cur.execute("DELETE FROM rooms WHERE id = ?;", (child_rid,))
                fixed_count += 1
            else:
                child_room_row = cur.execute(
                    "SELECT status FROM rooms WHERE id = ?;",
                    (child_rid or "",),
                ).fetchone()
                child_status = str(child_room_row["status"] or "").strip() if child_room_row else ""
                child_reply_row = cur.execute(
                    """
                    SELECT text, model, effort, created_at
                    FROM messages
                    WHERE room_id = ?
                      AND role = 'assistant'
                      AND trim(coalesce(text, '')) != ''
                    ORDER BY id DESC
                    LIMIT 1;
                    """,
                    (child_rid or "",),
                ).fetchone()
                child_reply_text = str(child_reply_row["text"] or "").strip() if child_reply_row else ""

                is_child_completed = (
                    child_status == "completed"
                    and bool(child_reply_text)
                    and not child_reply_text.startswith(("⚠️", "🛑"))
                )
                target_status = "done" if is_child_completed else "failed"
                target_reason = (
                    "정상 완료"
                    if is_child_completed
                    else "서버 재시작 또는 비정상 종료로 작업이 중단되었습니다."
                )

                updated_steps = []
                if isinstance(steps, list) and steps:
                    for s in steps:
                        if isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass"):
                            s_copy = dict(s)
                            s_copy["isSlotPlaceholder"] = False
                            s_copy["status"] = target_status
                            s_copy["reason"] = target_reason
                            updated_steps.append(s_copy)
                        else:
                            updated_steps.append(s)
                else:
                    updated_steps = [{
                        "kind": "subagent_bypass",
                        "tool": "bypass",
                        "isSlotPlaceholder": False,
                        "title": task_title,
                        "roomId": child_rid or rid,
                        "taskId": task_id,
                        "status": target_status,
                        "reason": target_reason,
                    }]

                if is_child_completed:
                    cur.execute(
                        """
                        UPDATE messages
                        SET text = ?, steps_json = ?, model = COALESCE(?, model),
                            effort = COALESCE(?, effort), created_at = COALESCE(?, created_at)
                        WHERE id = ?;
                        """,
                        (
                            child_reply_text,
                            json.dumps(updated_steps, ensure_ascii=False),
                            child_reply_row["model"] if child_reply_row else None,
                            child_reply_row["effort"] if child_reply_row else None,
                            child_reply_row["created_at"] if child_reply_row else None,
                            mid,
                        ),
                    )
                else:
                    fail_text = f"⚠️ **[{task_title}]** 하위 작업이 중단되었습니다 (서버 재시작/비정상 종료)."
                    cur.execute(
                        "UPDATE messages SET text = ?, steps_json = ? WHERE id = ?;",
                        (fail_text, json.dumps(updated_steps, ensure_ascii=False), mid),
                    )
                fixed_count += 1

        if fixed_count > 0:
            conn.commit()
    return fixed_count


def find_unhydrated_slot_msg(
    child_room_id: str,
    task_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any] | None:
    """하위 방(또는 task_id)에 대응하는 미하이드레이션(빈 텍스트) thread_bypass 슬롯 메시지를 조회한다."""
    cid = str(child_room_id or "").strip()
    tid = str(task_id or "").strip()
    if not cid and not tid:
        return None
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, room_id, steps_json, group_id, created_at
            FROM messages
            WHERE channel = 'thread_bypass'
              AND (text IS NULL OR trim(text) = '')
            ORDER BY id DESC
            LIMIT 50;
            """
        ).fetchall()
        for row in rows:
            try:
                steps = json.loads(row["steps_json"]) if row["steps_json"] else []
            except Exception:
                steps = []
            if not isinstance(steps, list):
                continue
            for s in steps:
                if not isinstance(s, dict):
                    continue
                if s.get("kind") != "subagent_bypass" and s.get("tool") != "bypass":
                    continue
                s_rid = str(s.get("roomId") or s.get("bypassedFromRoomId") or "").strip()
                s_tid = str(s.get("taskId") or "").strip()
                if (tid and s_tid == tid) or (cid and s_rid == cid):
                    return {
                        "id": row["id"],
                        "roomId": row["room_id"],
                        "groupId": row["group_id"],
                    }
    return None


def _filter_unprotected_targets(targets: list[str], db_path: str | None = None) -> list[str]:
    """일괄 보관/삭제 대상 목록에서 보호 대상 오케스트레이터 ID와 그 세션 ID를 제외한다."""
    cleaned = list(dict.fromkeys(str(t).strip() for t in targets if t and str(t).strip() and not _is_protected_room_id(str(t).strip())))
    if not cleaned:
        return []
    protected_sids: set[str] = set()
    all_protected = set(PROTECTED_ROOM_IDS)
    try:
        import bot.core.agent_configs as agent_configs
        all_protected.update(agent_configs.get_orchestrator_room_ids())
    except Exception:
        pass
    for pid in all_protected:
        try:
            p_room = get_room(pid, db_path=db_path)
            if p_room and p_room.get("sessionId"):
                protected_sids.add(str(p_room["sessionId"]).strip())
        except Exception:
            pass
    if protected_sids:
        cleaned = [t for t in cleaned if t not in protected_sids]
    return cleaned


def archive_room(
    room_id_or_session_id: str,
    is_archived: bool = True,
    db_path: str | None = None,
) -> bool:
    """대화방을 아카이브(보관)하거나 보관 해제한다 (마스터 및 전문가 에이전트는 보관 불가)."""
    target = str(room_id_or_session_id).strip()
    if not target:
        return False
    if is_archived:
        if _is_protected_room_id(target):
            return False
        if not _filter_unprotected_targets([target], db_path=db_path):
            return False

    archived_val = 1 if is_archived else 0
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE rooms SET is_archived = ? WHERE id = ? OR session_id = ?;",
            (archived_val, target, target),
        )
        conn.commit()
        return cur.rowcount > 0


def archive_rooms_bulk(
    targets: list[str],
    is_archived: bool = True,
    db_path: str | None = None,
) -> int:
    """여러 대화방(방 ID 또는 세션 ID 목록)을 단일 트랜잭션으로 일괄 아카이브(보관) 또는 해제 처리한다 (마스터/전문가는 자동 제외)."""
    if is_archived:
        cleaned = _filter_unprotected_targets(targets, db_path=db_path)
    else:
        cleaned = list(dict.fromkeys(str(t).strip() for t in targets if t and str(t).strip()))
    if not cleaned:
        return 0

    archived_val = 1 if is_archived else 0
    placeholders = ", ".join("?" for _ in cleaned)
    params = [archived_val] + cleaned + cleaned
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE rooms SET is_archived = ? WHERE id IN ({placeholders}) OR session_id IN ({placeholders});",
            params,
        )
        updated_count = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
        return updated_count


def archive_stale_rooms(
    max_age_days: float = 7.0,
    *,
    exclude_room_ids: set[str] | frozenset[str] | None = None,
    dry_run: bool = False,
    now_ts: float | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """일정 기간(max_age_days) 이상 대화가 없는 유휴 대화방을 안전하게 일괄 보관(아카이브)한다.

    상설/커스텀 에이전트, 실행/대기 중 방, exclude_room_ids는 항상 보호한다.
    실제 마지막 메시지 시각(lastMessageAt)을 우선 기준으로 판정한다.
    """
    age_days = max(0.0, float(max_age_days))
    now = float(now_ts) if now_ts is not None else time.time()
    cutoff_ts = now - age_days * 86400.0
    empty_cutoff_ts = now - min(age_days, 1.0) * 86400.0
    excluded = {str(x).strip() for x in (exclude_room_ids or set()) if x and str(x).strip()}

    stale_ids: list[str] = []
    stale_titles: list[str] = []
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT {_ROOM_SELECT_COLS}
            FROM rooms r
            WHERE COALESCE(r.is_archived, 0) = 0
              AND COALESCE(r.is_hidden, 0) = 0
            ORDER BY COALESCE(r.updated_at, r.created_at) ASC;
            """
        ).fetchall()

    for row in rows:
        rid = str(row["id"] or "").strip()
        if not rid or _is_protected_room_id(rid) or rid in excluded:
            continue
        status = str(row["status"] or "idle").strip().lower()
        if status in ("running", "queued") or row["activeJobId"]:
            continue
        msg_count = int(row["messageCount"] or 0)
        last_activity = _parse_timestamp(
            row["lastMessageAt"] if msg_count > 0 else (row["updatedAt"] or row["createdAt"])
        )
        if last_activity <= 0:
            last_activity = _parse_timestamp(row["updatedAt"] or row["createdAt"])
        threshold_ts = empty_cutoff_ts if msg_count <= 0 else cutoff_ts
        if last_activity > 0 and last_activity <= threshold_ts:
            stale_ids.append(rid)
            stale_titles.append(str(row["title"] or rid))

    archived_count = 0
    if stale_ids and not dry_run:
        archived_count = archive_rooms_bulk(stale_ids, is_archived=True, db_path=db_path)
    elif dry_run:
        archived_count = len(stale_ids)

    return {
        "archivedCount": archived_count,
        "roomIds": stale_ids,
        "titles": stale_titles,
        "maxAgeDays": age_days,
        "cutoffTs": cutoff_ts,
        "dryRun": dry_run,
    }


def delete_room(
    room_id_or_session_id: str,
    hard_delete: bool = True,
    db_path: str | None = None,
    allow_custom_agent: bool = False,
) -> bool:
    """대화방을 삭제(기본: 완전 삭제, 외래키로 메시지도 함께 삭제) 처리한다 (마스터 및 전문가 에이전트는 삭제 불가)."""
    target = str(room_id_or_session_id).strip()
    if not target or target in PROTECTED_ROOM_IDS or (not allow_custom_agent and _is_protected_room_id(target)):
        return False

    room = get_room(target, db_path=db_path)
    if not room:
        return False
    actual_room_id = room["id"]
    if actual_room_id in PROTECTED_ROOM_IDS or (not allow_custom_agent and _is_protected_room_id(actual_room_id)):
        return False

    with get_connection(db_path) as conn:
        if hard_delete:
            conn.execute("DELETE FROM rooms WHERE id = ?;", (actual_room_id,))
        else:
            conn.execute("UPDATE rooms SET is_hidden = 1 WHERE id = ?;", (actual_room_id,))
        conn.commit()
        return True


def delete_rooms_bulk(
    targets: list[str],
    hard_delete: bool = True,
    db_path: str | None = None,
) -> int:
    """여러 대화방(방 ID 또는 세션 ID 목록)을 단일 트랜잭션으로 일괄 삭제 처리한다 (마스터 및 전문가 에이전트는 삭제 불가)."""
    cleaned = _filter_unprotected_targets(targets, db_path=db_path)
    if not cleaned:
        return 0

    placeholders = ", ".join("?" for _ in cleaned)
    params = cleaned + cleaned
    with get_connection(db_path) as conn:
        cur = conn.cursor()
        if hard_delete:
            cur.execute(
                f"DELETE FROM rooms WHERE id IN ({placeholders}) OR session_id IN ({placeholders});",
                params,
            )
        else:
            cur.execute(
                f"UPDATE rooms SET is_hidden = 1 WHERE id IN ({placeholders}) OR session_id IN ({placeholders});",
                params,
            )
        deleted_count = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
        return deleted_count
