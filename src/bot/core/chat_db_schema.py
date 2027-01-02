"""chat_db_schema — SQLite 연결, 스키마 초기화/마이그레이션, 중복 정리 및 행 정규화 유틸."""

from __future__ import annotations

from datetime import datetime
import json
import logging
import os
import sqlite3
import time
from typing import Any

from bot.core.paths import CHAT_DB_FILE, CHAT_ROOMS_FILE, CHATS_DIR, STATE_DIR

logger = logging.getLogger("oshyun-chat-db")
HIDDEN_ROOMS_FILE = os.path.join(STATE_DIR, "hidden_chat_rooms.json")
CORE_ORCHESTRATOR_ROOM_ID = "__core__"
EXPERT_GENERAL_ROOM_ID = "__expert_general__"
EXPERT_VAULT_ROOM_ID = "__expert_vault__"
EXPERT_CODING_ROOM_ID = "__expert_coding__"
PROTECTED_ROOM_IDS = {CORE_ORCHESTRATOR_ROOM_ID, EXPERT_VAULT_ROOM_ID, EXPERT_CODING_ROOM_ID}

_UNSET = object()

_SUB_AGENT_REPORT_PREFIXES = (
    "[하위 작업 완료 보고]",
    "[하위 작업 중단/오류 보고]",
    "[System Event] 서브 태스크",
)


def is_valid_session_id(session_id: Any, room_id: str | None = None) -> bool:
    """방 ID나 특수 예약어가 아닌 정상적인 엔진 세션 식별자인지 검증한다."""
    if not session_id or not isinstance(session_id, str):
        return False
    clean = session_id.strip()
    if not clean or clean == "__default__":
        return False
    if clean.startswith("room-") or (clean.startswith("__") and clean.endswith("__")):
        return False
    if room_id and clean == str(room_id).strip():
        return False
    return True


def sanitize_session_id(session_id: Any, room_id: str | None = None) -> str | None:
    """유효한 세션 ID만 반환하고 방 식별자나 오염된 값은 None으로 정제한다."""
    if is_valid_session_id(session_id, room_id=room_id):
        return str(session_id).strip()
    return None


def _is_protected_room_id(room_id: str | None) -> bool:
    clean = str(room_id or "").strip()
    if not clean:
        return False
    if clean in PROTECTED_ROOM_IDS:
        return True
    try:
        import bot.core.agent_configs as agent_configs
        return agent_configs.is_orchestrator_room(clean)
    except Exception:
        return False


def _resolve_message_role(role: str | None, channel: str | None = None, text: str | None = None) -> str:
    """메시지 역할·채널·본문 프리픽스를 바탕으로 하위 에이전트 보고(`sub-agent`) 여부를 판별한다."""
    clean_role = str(role or "user").strip() or "user"
    if clean_role == "sub-agent":
        return "sub-agent"
    if clean_role == "user":
        clean_channel = str(channel or "").strip()
        clean_text = str(text or "").lstrip()
        if clean_channel == "task_report" or any(clean_text.startswith(p) for p in _SUB_AGENT_REPORT_PREFIXES):
            return "sub-agent"
    return clean_role


def _parse_timestamp(val: Any, default: float | None = None) -> float:
    """타임스탬프(float/int 초/밀리초 또는 ISO 8601 문자열)를 안전하게 float 초로 변환한다."""
    if val is None:
        return default if default is not None else time.time()
    if isinstance(val, (int, float)):
        f_val = float(val)
        return (f_val / 1000.0) if f_val > 1e11 else f_val
    if isinstance(val, str):
        val = val.strip()
        if not val:
            return default if default is not None else time.time()
        try:
            f_val = float(val)
            return (f_val / 1000.0) if f_val > 1e11 else f_val
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            pass
    return default if default is not None else time.time()


def _serialize_json_meta(meta: Any) -> str | None:
    """딕셔너리/문자열 메타데이터를 JSON 문자열로 정규화한다."""
    if meta is None or meta is _UNSET:
        return None
    if isinstance(meta, dict):
        return json.dumps(meta, ensure_ascii=False)
    if isinstance(meta, str):
        clean = meta.strip()
        return clean or None
    return None


def _parse_json_meta(raw: Any) -> dict | None:
    """DB에 저장된 JSON 메타데이터 문자열을 안전하게 dict로 역직렬화한다."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _serialize_add_dirs(add_dirs: Any) -> str | None:
    """add_dirs 목록 또는 개행 문자열을 JSON 배열 문자열로 정규화한다."""
    if add_dirs is None or add_dirs is _UNSET:
        return None
    if isinstance(add_dirs, (list, tuple)):
        clean_list = [str(d).strip() for d in add_dirs if str(d).strip()]
        return json.dumps(clean_list, ensure_ascii=False) if clean_list else None
    if isinstance(add_dirs, str):
        parsed = [d.strip() for d in add_dirs.splitlines() if d.strip() and not d.strip().startswith("#")]
        return json.dumps(parsed, ensure_ascii=False) if parsed else None
    return None


def _normalize_room_dict_payload(d: dict) -> dict:
    d["status"] = d.get("status") or "idle"
    d["activeJobId"] = d.get("activeJobId") or d.get("active_job_id")
    d["runUpdatedAt"] = d.get("runUpdatedAt") or d.get("run_updated_at")
    has_msgs = bool(
        d.get("messageCount")
        or (isinstance(d.get("messages"), list) and len(d["messages"]) > 0)
    )
    d["isNewSession"] = not bool(d.get("sessionId") or has_msgs)
    d["isArchived"] = bool(d.get("isArchived"))
    d["isOrchestratorChild"] = bool(d.get("isOrchestratorChild"))
    if d["isOrchestratorChild"] and not d.get("parentAgentId"):
        d["parentAgentId"] = "__core__"
    raw_ad = d.get("addDirs")
    if isinstance(raw_ad, str) and raw_ad.strip():
        try:
            d["addDirs"] = json.loads(raw_ad)
        except Exception:
            d["addDirs"] = [p.strip() for p in raw_ad.splitlines() if p.strip()]
    elif not isinstance(raw_ad, list):
        d["addDirs"] = None
    d["containerId"] = d.get("containerId") or d.get("container_id") or None
    d["containerTitle"] = d.get("containerTitle") or d.get("container_title") or None
    d["containerMeta"] = _parse_json_meta(d.get("containerMeta") if "containerMeta" in d else d.get("container_meta"))
    return d


def _normalize_room_rows(rows: list[sqlite3.Row], limit: int) -> list[dict]:
    """SQLite rooms 조회 행을 정규화하고 빈 방 및 sessionId/id 중복을 제거한다."""
    result = []
    seen_keys = set()
    for row in rows:
        d = _normalize_room_dict_payload(dict(row))
        sid = (d.get("sessionId") or "").strip()
        rid = (d.get("id") or "").strip()

        if d.get("messageCount", 0) == 0 and d.get("title") in ("새 대화", "대화방"):
            continue
        if (sid and sid in seen_keys) or (rid and rid in seen_keys):
            continue

        if sid:
            seen_keys.add(sid)
        if rid:
            seen_keys.add(rid)

        result.append(d)
        if len(result) >= limit:
            break
    return result


def _row_to_room_dict(row: sqlite3.Row | None) -> dict | None:
    if not row:
        return None
    return _normalize_room_dict_payload(dict(row))


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """SQLite DB 커넥션을 생성하고 WAL 모드 및 외래키 제약을 활성화한다."""
    path = db_path or os.environ.get("CHAT_DB_FILE") or CHAT_DB_FILE
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: str | None = None, migrate_legacy: bool = True) -> None:
    """테이블 및 인덱스를 생성하고 필요한 경우 레거시 데이터를 마이그레이션한다."""
    with get_connection(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS rooms (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                title TEXT NOT NULL,
                preview TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                last_channel TEXT NOT NULL DEFAULT 'web',
                is_hidden INTEGER DEFAULT 0,
                is_archived INTEGER DEFAULT 0,
                model TEXT DEFAULT NULL,
                effort TEXT DEFAULT NULL,
                workdir TEXT DEFAULT NULL,
                parent_agent_id TEXT DEFAULT NULL,
                add_dirs TEXT DEFAULT NULL,
                status TEXT DEFAULT 'idle',
                active_job_id TEXT DEFAULT NULL,
                run_updated_at REAL DEFAULT NULL,
                container_id TEXT DEFAULT NULL,
                container_title TEXT DEFAULT NULL,
                container_meta TEXT DEFAULT NULL
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                role TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'web',
                text TEXT NOT NULL,
                steps_json TEXT DEFAULT '[]',
                attachments_json TEXT DEFAULT '[]',
                model TEXT,
                effort TEXT,
                cost REAL,
                session_id TEXT,
                group_id TEXT DEFAULT NULL,
                group_locked INTEGER DEFAULT 0,
                classification_meta TEXT DEFAULT NULL,
                created_at REAL NOT NULL,
                raw_prompt TEXT DEFAULT NULL,
                FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_updated ON rooms(updated_at DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_session ON rooms(session_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id ASC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_room_created ON messages(room_id, created_at DESC);")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS containers (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                title TEXT NOT NULL,
                meta_json TEXT DEFAULT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_containers_scope_owner ON containers(scope, owner_id, updated_at DESC);")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS turn_titles (
                group_id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                title TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_turn_titles_room ON turn_titles(room_id);")

        for alter_sql in (
            "ALTER TABLE messages ADD COLUMN attachments_json TEXT DEFAULT '[]';",
            "ALTER TABLE messages ADD COLUMN effort TEXT DEFAULT NULL;",
            "ALTER TABLE messages ADD COLUMN group_id TEXT DEFAULT NULL;",
            "ALTER TABLE messages ADD COLUMN raw_prompt TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN model TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN effort TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN is_archived INTEGER DEFAULT 0;",
            "ALTER TABLE rooms ADD COLUMN workdir TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN parent_agent_id TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN add_dirs TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN status TEXT DEFAULT 'idle';",
            "ALTER TABLE rooms ADD COLUMN active_job_id TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN run_updated_at REAL DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN container_id TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN container_title TEXT DEFAULT NULL;",
            "ALTER TABLE rooms ADD COLUMN container_meta TEXT DEFAULT NULL;",
            "ALTER TABLE messages ADD COLUMN container_id TEXT DEFAULT NULL;",
            "ALTER TABLE messages ADD COLUMN group_locked INTEGER DEFAULT 0;",
            "ALTER TABLE messages ADD COLUMN classification_meta TEXT DEFAULT NULL;",
        ):
            try:
                conn.execute(alter_sql)
                conn.commit()
            except sqlite3.OperationalError:
                pass

        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_group ON messages(group_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_archived ON rooms(is_archived, updated_at DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_parent_agent ON rooms(parent_agent_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_status ON rooms(status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_container ON rooms(parent_agent_id, container_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_container ON messages(room_id, container_id);")
        conn.execute("UPDATE messages SET container_id = group_id WHERE container_id IS NULL AND group_id IS NOT NULL;")

        conn.execute("UPDATE rooms SET updated_at = updated_at / 1000.0 WHERE updated_at > 10000000000;")
        conn.execute("UPDATE rooms SET created_at = created_at / 1000.0 WHERE created_at > 10000000000;")
        conn.execute("UPDATE messages SET created_at = created_at / 1000.0 WHERE created_at > 10000000000;")
        conn.execute("""
            UPDATE messages
            SET role = 'sub-agent'
            WHERE role = 'user'
              AND (
                  channel = 'task_report'
                  OR LTRIM(text) LIKE '[하위 작업 완료 보고]%'
                  OR LTRIM(text) LIKE '[하위 작업 중단/오류 보고]%'
                  OR LTRIM(text) LIKE '[System Event] 서브 태스크%'
              );
        """)
        conn.execute("""
            UPDATE rooms
            SET session_id = NULL
            WHERE session_id IS NOT NULL
              AND (
                  session_id = id
                  OR session_id LIKE 'room-%'
                  OR (session_id LIKE '\\_\\_%\\_\\_' ESCAPE '\\' AND session_id != '')
                  OR session_id = '__default__'
              );
        """)
        conn.execute("""
            UPDATE messages
            SET session_id = NULL
            WHERE session_id IS NOT NULL
              AND (
                  session_id = room_id
                  OR session_id LIKE 'room-%'
                  OR (session_id LIKE '\\_\\_%\\_\\_' ESCAPE '\\' AND session_id != '')
                  OR session_id = '__default__'
              );
        """)
        conn.commit()

    if migrate_legacy:
        migrate_legacy_files_if_needed(db_path)
    cleanup_duplicate_rooms(db_path)


def cleanup_duplicate_rooms(db_path: str | None = None) -> int:
    """동일한 session_id 를 갖는 중복 방들을 대표 방 1개로 통합하고, 메시지 없는 오래된 빈 방을 정리한다."""
    merged_count = 0
    try:
        with get_connection(db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT session_id, COUNT(*) as cnt
                FROM rooms
                WHERE session_id IS NOT NULL AND TRIM(session_id) != ''
                GROUP BY session_id
                HAVING cnt > 1;
            """)
            for d in cur.fetchall():
                sid = d["session_id"]
                cur.execute(
                    "SELECT * FROM rooms WHERE session_id = ? ORDER BY (id = '__core__') DESC, (id = session_id) DESC, updated_at DESC;",
                    (sid,),
                )
                matching = cur.fetchall()
                if len(matching) <= 1:
                    continue

                canonical = matching[0]
                canon_id = canonical["id"]
                for dup in matching[1:]:
                    dup_id = dup["id"]
                    cur.execute("UPDATE messages SET room_id = ? WHERE room_id = ?;", (canon_id, dup_id))
                    if (canonical["title"] in ("새 대화", "대화방") or not canonical["title"]) and dup["title"]:
                        cur.execute("UPDATE rooms SET title = ? WHERE id = ?;", (dup["title"], canon_id))
                    if not canonical["preview"] and dup["preview"]:
                        cur.execute("UPDATE rooms SET preview = ? WHERE id = ?;", (dup["preview"], canon_id))
                    cur.execute("DELETE FROM rooms WHERE id = ?;", (dup_id,))
                    merged_count += 1

            # 정상 반복 메시지("응", "확인" 등)를 보존하되, 동일 방·동일 초(1초 이내)에
            # steps 보유 어시스턴트 응답과 steps 없는 단순 복제 어시스턴트 행이 겹친 경우만 정리한다.
            cur.execute("""
                DELETE FROM messages
                WHERE role = 'assistant'
                  AND text IS NOT NULL
                  AND TRIM(text) != ''
                  AND (steps_json IS NULL OR steps_json = '' OR steps_json = '[]')
                  AND EXISTS (
                      SELECT 1 FROM messages m2
                      WHERE m2.room_id = messages.room_id
                        AND m2.role = 'assistant'
                        AND m2.text = messages.text
                        AND m2.id != messages.id
                        AND m2.steps_json IS NOT NULL
                        AND m2.steps_json != ''
                        AND m2.steps_json != '[]'
                        AND ABS(m2.created_at - messages.created_at) < 1.0
                  );
            """)
            cur.execute("""
                DELETE FROM rooms
                WHERE is_hidden = 0
                  AND (SELECT COUNT(*) FROM messages m WHERE m.room_id = rooms.id) = 0
                  AND title IN ('새 대화', '대화방', '')
                  AND (strftime('%s', 'now') - created_at) > 1800;
            """)

            if (db_path is None or db_path == CHAT_DB_FILE) and os.path.isfile(HIDDEN_ROOMS_FILE):
                try:
                    with open(HIDDEN_ROOMS_FILE, "r", encoding="utf-8") as f:
                        hidden_data = json.load(f)
                    if isinstance(hidden_data, list):
                        hidden_ids = [str(x).strip() for x in hidden_data if str(x).strip() and str(x).strip() != "__core__"]
                        if hidden_ids:
                            placeholders = ",".join("?" for _ in hidden_ids)
                            cur.execute(
                                f"SELECT id FROM rooms WHERE id IN ({placeholders}) OR session_id IN ({placeholders});",
                                hidden_ids + hidden_ids,
                            )
                            for hrow in cur.fetchall():
                                hid = hrow["id"]
                                cur.execute("DELETE FROM messages WHERE room_id = ?;", (hid,))
                                cur.execute("DELETE FROM rooms WHERE id = ?;", (hid,))
                except Exception:
                    pass

            conn.commit()
            if merged_count > 0:
                logger.info("SQLite 중복 대화방 정리 완료: %d개 병합", merged_count)
    except Exception as exc:
        logger.warning("대화방 중복 정리 중 오류: %s", exc)
    return merged_count


def migrate_legacy_files_if_needed(db_path: str | None = None) -> None:
    """기존 JSON/JSONL 파일에 저장된 대화 데이터가 있으면 chat.db 로 1회 자동 마이그레이션한다."""
    effective_path = os.path.abspath(db_path or CHAT_DB_FILE)
    if effective_path != os.path.abspath(CHAT_DB_FILE):
        return
    try:
        with get_connection(db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) AS cnt FROM rooms;")
            row = cur.fetchone()
            if row and row["cnt"] > 0:
                return

        hidden_rooms: set[str] = set()
        if os.path.isfile(HIDDEN_ROOMS_FILE):
            try:
                with open(HIDDEN_ROOMS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        hidden_rooms = set(str(x) for x in data if x)
            except Exception:
                pass

        legacy_rooms: list[dict] = []
        if os.path.isfile(CHAT_ROOMS_FILE):
            try:
                with open(CHAT_ROOMS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        legacy_rooms = [r for r in data if isinstance(r, dict)]
            except Exception as exc:
                logger.warning("레거시 chat_rooms.json 로드 실패: %s", exc)

        with get_connection(db_path) as conn:
            imported_ids = set()
            for r in legacy_rooms:
                rid = str(r.get("id") or r.get("roomId") or "").strip()
                if not rid:
                    continue
                sid = str(r.get("sessionId") or "").strip() or None
                title = str(r.get("title") or "새 대화")
                preview = str(r.get("preview") or "")
                updated_at = _parse_timestamp(r.get("updatedAt"), default=time.time())
                created_at = _parse_timestamp(r.get("createdAt"), default=updated_at)
                is_hidden = 1 if (rid in hidden_rooms or (sid and sid in hidden_rooms)) else 0
                conn.execute(
                    """
                    INSERT OR REPLACE INTO rooms (id, session_id, title, preview, created_at, updated_at, last_channel, is_hidden)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (rid, sid, title, preview, created_at, updated_at, "web", is_hidden),
                )
                imported_ids.add(rid)

            if os.path.isdir(CHATS_DIR):
                for fname in os.listdir(CHATS_DIR):
                    if not fname.endswith(".jsonl"):
                        continue
                    rid = fname[:-6]
                    chat_path = os.path.join(CHATS_DIR, fname)
                    if not os.path.isfile(chat_path):
                        continue
                    try:
                        mtime = os.path.getmtime(chat_path)
                    except OSError:
                        mtime = time.time()

                    msgs: list[dict] = []
                    try:
                        with open(chat_path, "r", encoding="utf-8", errors="replace") as f:
                            for line in f:
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    msgs.append(json.loads(line))
                                except Exception:
                                    pass
                    except Exception:
                        continue

                    if not msgs:
                        continue

                    first_user = next((m for m in msgs if m.get("type") == "user" or m.get("role") == "user"), None)
                    last_asst = next((m for m in reversed(msgs) if m.get("type") == "assistant" or m.get("role") == "assistant"), None)
                    title = first_user.get("text", "새 대화")[:24] if first_user else "새 대화"
                    preview = last_asst.get("text", "")[:60] if last_asst else ""
                    sid = (last_asst.get("sessionId") if last_asst else None) or (first_user.get("sessionId") if first_user else None)

                    if rid not in imported_ids:
                        is_hidden = 1 if (rid in hidden_rooms or (sid and sid in hidden_rooms)) else 0
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO rooms (id, session_id, title, preview, created_at, updated_at, last_channel, is_hidden)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (rid, sid, title, preview, mtime, mtime, "web", is_hidden),
                        )
                        imported_ids.add(rid)

                    for m in msgs:
                        role = m.get("role") or m.get("type") or "user"
                        text = m.get("text") or ""
                        steps = m.get("steps") or []
                        steps_json = json.dumps(steps, ensure_ascii=False) if isinstance(steps, list) else "[]"
                        model = m.get("model")
                        cost = float(m["cost"]) if m.get("cost") is not None else None
                        msg_sid = m.get("sessionId") or sid
                        created_at = _parse_timestamp(m.get("createdAt"), default=mtime)
                        conn.execute(
                            """
                            INSERT INTO messages (room_id, role, channel, text, steps_json, model, cost, session_id, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (rid, role, "web", text, steps_json, model, cost, msg_sid, created_at),
                        )

            conn.commit()
            logger.info("레거시 대화 데이터 SQLite 마이그레이션 완료 (방 %d개)", len(imported_ids))
    except Exception as exc:
        logger.warning("레거시 대화 데이터 마이그레이션 중 오류: %s", exc)
