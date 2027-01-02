"""web_rooms_storage — 대화방 목록(SSOT)·메시지 영속화·숨김 목록 관리 모듈."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import threading
from datetime import datetime
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger
from bot.core.paths import CHATS_DIR, STATE_DIR, child_default_workdir
import bot.core.paths as paths
from bot.engine.engine_settings import get_effort, get_model
from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    CORE_ORCHESTRATOR_TITLE,
    EXPERT_CODING_ROOM_ID,
    EXPERT_CODING_TITLE,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_VAULT_TITLE,
    ORCHESTRATOR_ROOM_IDS,
    _all_orchestrator_room_ids,
    _get_mod_attr,
    _is_orchestrator_room_id,
)

HIDDEN_ROOMS_FILE = os.path.join(STATE_DIR, "hidden_chat_rooms.json")
SLOW_API_THRESHOLD_SECONDS = 0.8

_BUILTIN_TITLES: dict[str, str] = {
    CORE_ORCHESTRATOR_ROOM_ID: CORE_ORCHESTRATOR_TITLE,
    EXPERT_GENERAL_ROOM_ID: EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID: EXPERT_VAULT_TITLE,
    EXPERT_CODING_ROOM_ID: EXPERT_CODING_TITLE,
}


_hidden_rooms_lock = threading.RLock()

_ROOM_STATUS_PRIORITY: dict[str, int] = {
    "idle": 0,
    "done": 1,
    "completed": 1,
    "cancelled": 2,
    "error": 3,
    "pending": 4,
    "queued": 5,
    "running": 6,
}


def _get_hidden_file() -> str:
    return _get_mod_attr("HIDDEN_ROOMS_FILE", HIDDEN_ROOMS_FILE)


def _write_hidden_rooms_atomic(hidden_file: str, hidden: set[str]) -> bool:
    """숨김 대화방 목록을 고유 임시 파일+fsync+os.replace로 원자적 저장한다."""
    parent_dir = os.path.dirname(os.path.abspath(hidden_file))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir,
            prefix=".hidden_rooms.",
            suffix=".tmp",
            delete=False,
        ) as tmp_f:
            tmp_path = tmp_f.name
            json.dump(sorted(hidden), tmp_f, ensure_ascii=False, indent=2)
            tmp_f.flush()
            try:
                os.fsync(tmp_f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, hidden_file)
        return True
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("숨김 대화방 원자적 저장 실패 (%s): %s", hidden_file, exc)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False


def _load_hidden_rooms() -> set[str]:
    """사용자가 삭제(숨김) 처리한 대화방/세션 ID 집합을 반환한다 (마스터 및 전문가 ID는 자동 자정 정화)."""
    with _hidden_rooms_lock:
        hidden_file = _get_hidden_file()
        hidden: set[str] = set()
        if os.path.isfile(hidden_file):
            try:
                with open(hidden_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for x in data:
                        if x is not None:
                            cleaned_id = str(x).strip()
                            if cleaned_id:
                                hidden.add(cleaned_id)
                else:
                    logger.warning("숨김 대화방 파일 형식 오류(리스트 아님): %s", hidden_file)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("숨김 대화방 파일 로드 실패 (%s): %s", hidden_file, exc)

        all_orch_ids = _all_orchestrator_room_ids()
        if any(orch_id in hidden for orch_id in all_orch_ids):
            for orch_id in all_orch_ids:
                hidden.discard(orch_id)
            _write_hidden_rooms_atomic(hidden_file, hidden)
        return hidden


def _save_hidden_rooms(room_ids: list[str] | set[str]) -> None:
    """하나 이상의 대화방/세션 ID를 숨김 목록에 원자적으로 추가 저장한다 (ORCHESTRATOR_ROOM_IDS는 원천 차단)."""
    all_orch_ids = set(_all_orchestrator_room_ids())
    cleaned = [str(r).strip() for r in room_ids if r and str(r).strip() and str(r).strip() not in all_orch_ids]
    if not cleaned:
        return
    with _hidden_rooms_lock:
        hidden = _load_hidden_rooms()
        hidden.update(cleaned)
        for orch_id in all_orch_ids:
            hidden.discard(orch_id)
        hidden_file = _get_hidden_file()
        _write_hidden_rooms_atomic(hidden_file, hidden)


def _save_hidden_room(room_id: str) -> None:
    """대화방/세션 ID를 숨김 목록에 원자적으로 추가 저장한다."""
    if not room_id:
        return
    _save_hidden_rooms([room_id])


def _get_room_chat_file(room_id: str) -> str:
    """레거시 호환용 경로 헬퍼."""
    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(room_id).strip()) or "default"
    return os.path.join(CHATS_DIR, f"{safe_id}.jsonl")


def _append_room_message(room_id: str, msg_record: dict) -> int | None:
    """대화방 전용 SQLite DB(chat_db)에 메시지 레코드를 추가하고 생성된 메시지 ID를 반환한다 (단일 SSOT)."""
    clean_rid = str(room_id or "").strip()
    if not clean_rid or not isinstance(msg_record, dict):
        return None
    sid = str(msg_record.get("sessionId") or "").strip() or None
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)

    if not _is_orchestrator_room_id(clean_rid):
        hidden = current_load_hidden()
        if clean_rid in hidden or (sid and sid in hidden):
            return None
    try:
        role = msg_record.get("role") or msg_record.get("type") or "user"
        text = msg_record.get("text") or ""
        channel = msg_record.get("channel") or "web"
        steps = msg_record.get("steps")
        attachments = msg_record.get("attachments") or msg_record.get("attachedFiles")
        model = msg_record.get("model")
        effort = msg_record.get("effort")
        cost = msg_record.get("cost")
        gid = str(msg_record.get("groupId") or msg_record.get("group_id") or "").strip() or None
        raw_prompt = msg_record.get("rawPrompt") or msg_record.get("raw_prompt")
        group_locked = msg_record.get("groupLocked")
        cls_meta = msg_record.get("classificationMeta")
        msg_id = current_chat_db.add_message(
            room_id=clean_rid,
            role=role,
            text=text,
            channel=channel,
            steps=steps,
            attachments=attachments,
            model=model,
            effort=effort,
            cost=cost,
            session_id=sid,
            group_id=gid,
            group_locked=group_locked,
            classification_meta=cls_meta,
            raw_prompt=raw_prompt,
            created_at=msg_record.get("createdAt"),
        )
        return msg_id if isinstance(msg_id, int) and not isinstance(msg_id, bool) and msg_id > 0 else None
    except Exception as exc:
        logger.warning("[chat_db] SQLite 메시지 저장 실패 (%s): %s", clean_rid, exc)
        return None


def _attach_delegated_subagents(room_id: str, msgs: list[dict], current_chat_db: Any) -> None:
    """오케스트레이터 방의 어시스턴트 메시지에 위임 하위 에이전트(delegatedRooms) 칩 정보를 부착한다."""
    if not msgs or not _is_orchestrator_room_id(room_id):
        return
    try:
        import bot.web.orchestrator as web_orchestrator
        for m in msgs:
            if not isinstance(m, dict):
                continue
            if m.get("role") == "assistant" or m.get("sender") == "assistant":
                chips = web_orchestrator.extract_delegated_subagents(
                    m.get("steps"),
                    m.get("text") or "",
                    chat_db_module=current_chat_db,
                )
                if chips:
                    m["delegatedRooms"] = chips
    except Exception as orch_err:
        logger.debug("[web_rooms] 위임 하위 에이전트 추출 오류: %s", orch_err)


def _load_room_messages(room_id: str) -> list[dict]:
    """특정 대화방의 메시지 히스토리를 오직 SQLite DB(chat_db)에서만 반환한다 (단일 SSOT)."""
    clean_rid = str(room_id or "").strip()
    if not clean_rid:
        return []
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)

    if not _is_orchestrator_room_id(clean_rid) and clean_rid in current_load_hidden():
        return []
    try:
        msgs = current_chat_db.get_messages(clean_rid)
        if not isinstance(msgs, list):
            return []
        _attach_delegated_subagents(clean_rid, msgs, current_chat_db)
        return msgs
    except Exception as exc:
        logger.warning("[chat_db] SQLite 메시지 로드 실패 (%s): %s", clean_rid, exc)
        return []


def _normalize_room_ts(ts: Any) -> float:
    """타임스탬프(초/밀리초/마이크로초/ISO 문자열/datetime)를 유효한 초 단위 float로 정규화한다."""
    if ts is None or isinstance(ts, bool):
        return 0.0
    if isinstance(ts, datetime):
        val = ts.timestamp()
        return val if math.isfinite(val) and val >= 0 else 0.0
    try:
        val = float(ts)
    except (ValueError, TypeError):
        if isinstance(ts, str):
            raw = ts.strip()
            if not raw:
                return 0.0
            try:
                val = datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return 0.0
        else:
            return 0.0
    if not math.isfinite(val) or val < 0:
        return 0.0
    if val > 1e17:
        val = val / 1e9
    elif val > 1e14:
        val = val / 1e6
    elif val > 1e11:
        val = val / 1000.0
    return val


def _cluster_raw_rooms(
    raw_rooms: list[dict],
    hidden: set[str],
    all_orch_ids: tuple[str, ...],
) -> dict[str, list[tuple[dict, str, str | None]]]:
    """Disjoint-Set Union으로 동일 roomId/sessionId 레코드를 단일 클러스터로 병합하고 숨김 클러스터를 일괄 제외한다."""
    parsed_records: list[tuple[dict, str, str | None]] = []
    parent: dict[str, str] = {}
    all_orch_ids_set = set(all_orch_ids)

    def find(k: str) -> str:
        if parent.setdefault(k, k) != k:
            parent[k] = find(parent[k])
        return parent[k]

    def union(k1: str, k2: str) -> None:
        r1, r2 = find(k1), find(k2)
        if r1 != r2:
            parent[r1] = r2

    for r in raw_rooms:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        sid = str(r.get("sessionId") or "").strip() or None
        primary_k = rid or sid
        if not primary_k:
            continue
        find(primary_k)
        if rid and sid:
            union(rid, sid)
        if rid in all_orch_ids_set:
            union(primary_k, rid)
        if sid and sid in all_orch_ids_set:
            union(primary_k, sid)
        parsed_records.append((r, rid, sid))

    groups: dict[str, list[tuple[dict, str, str | None]]] = {}
    for r, rid, sid in parsed_records:
        k = rid or sid
        if k:
            groups.setdefault(find(k), []).append((r, rid, sid))

    if not hidden:
        return groups

    # 비오케스트레이터 클러스터 중 roomId 또는 연결된 sessionId 어느 하나라도 숨김 목록에 있으면
    # 클러스터 전체를 제외해 숨김 방의 별칭(sessionId) 레코드가 좀비 방으로 노출되는 것을 차단한다.
    visible_groups: dict[str, list[tuple[dict, str, str | None]]] = {}
    for root, recs in groups.items():
        cluster_keys = {k for _, rid, sid in recs for k in (rid, sid) if k}
        if cluster_keys & all_orch_ids_set:
            visible_groups[root] = recs
            continue
        if cluster_keys & hidden:
            continue
        visible_groups[root] = recs
    return visible_groups


def _resolve_canonical_id_and_title(
    root: str,
    recs: list[tuple[dict, str, str | None]],
    all_orch_ids: tuple[str, ...],
    current_chat_db: Any = None,
) -> tuple[str, str | None, dict[str, Any] | None]:
    """클러스터에서 정규 방 ID·최신 유효 세션 ID·에이전트 설정을 결정론적으로 선택한다."""
    group_rids = {r[1] for r in recs if r[1]}
    group_sids = {r[2] for r in recs if r[2]}

    orch_match = next((oid for oid in all_orch_ids if oid in group_rids or oid in group_sids), None)
    if orch_match:
        canonical_id = orch_match
    else:
        room_prefix_ids = [k for k in group_rids if k.startswith("room-")]
        if room_prefix_ids:
            canonical_id = sorted(room_prefix_ids)[0]
        elif group_rids:
            canonical_id = sorted(group_rids)[0]
        elif group_sids:
            canonical_id = sorted(group_sids)[0]
        else:
            canonical_id = root

    db_mod = current_chat_db if current_chat_db is not None else _get_mod_attr("chat_db", chat_db)
    valid_sid_candidates: list[tuple[float, str]] = []
    for rec, _, sid in recs:
        if sid and db_mod.is_valid_session_id(sid, canonical_id):
            ts = _normalize_room_ts(rec.get("updatedAt") or rec.get("createdAt"))
            valid_sid_candidates.append((ts, sid))
    if valid_sid_candidates:
        # 최신 updatedAt 우선, 동률 시 사전순으로 결정론적 선택
        valid_sid_candidates.sort(key=lambda item: (-item[0], item[1]))
        canonical_sid = valid_sid_candidates[0][1]
    else:
        canonical_sid = None

    agent_cfg = agent_configs.get_agent_config(canonical_id) if canonical_id in set(all_orch_ids) else None
    return canonical_id, canonical_sid, agent_cfg


def _resolve_room_defaults(merged: dict, canonical_id: str, all_orch_ids_set: set[str], agent_cfg: dict[str, Any] | None) -> None:
    """병합된 방 레코드의 제목·workdir·기본 모델/Effort·isNewSession을 확정한다."""
    if not merged["title"]:
        if canonical_id in _BUILTIN_TITLES:
            merged["title"] = _BUILTIN_TITLES[canonical_id]
        elif agent_cfg:
            merged["title"] = agent_cfg.get("title") or agent_cfg.get("name") or canonical_id
        else:
            merged["title"] = "새 대화"

    if not merged.get("workdir"):
        curr_workdir = _get_mod_attr("WORKDIR", paths.WORKDIR)
        curr_codedir = _get_mod_attr("CODEDIR", paths.CODEDIR)
        child_wd = child_default_workdir(merged.get("parentAgentId"))
        if agent_cfg and agent_cfg.get("workdir"):
            merged["workdir"] = str(agent_cfg["workdir"]).strip()
        elif canonical_id == EXPERT_CODING_ROOM_ID:
            merged["workdir"] = curr_codedir or curr_workdir
        elif canonical_id in (CORE_ORCHESTRATOR_ROOM_ID, EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID):
            merged["workdir"] = curr_workdir
        elif child_wd:
            merged["workdir"] = child_wd
        else:
            merged["workdir"] = curr_workdir

    if merged.get("isOrchestratorChild") and not merged.get("parentAgentId"):
        merged["parentAgentId"] = CORE_ORCHESTRATOR_ROOM_ID

    parent_aid = merged.get("parentAgentId")
    parent_cfg = agent_configs.get_agent_config(parent_aid) if parent_aid else None
    if canonical_id in all_orch_ids_set and agent_cfg:
        merged["defaultModel"] = agent_cfg.get("model") or get_model()
        merged["defaultEffort"] = agent_cfg.get("effort") or get_effort()
    elif parent_cfg:
        merged["defaultModel"] = parent_cfg.get("childModel") or parent_cfg.get("model") or get_model()
        merged["defaultEffort"] = parent_cfg.get("childEffort") or parent_cfg.get("effort") or get_effort()
    else:
        merged["defaultModel"] = get_model()
        merged["defaultEffort"] = get_effort()

    if merged["messages"] and len(merged["messages"]) > merged["messageCount"]:
        merged["messageCount"] = len(merged["messages"])

    merged["isNewSession"] = not bool(
        merged.get("sessionId") or merged["messageCount"] > 0 or len(merged["messages"]) > 0
    )


def _merge_room_cluster(
    root: str,
    recs: list[tuple[dict, str, str | None]],
    all_orch_ids: tuple[str, ...],
    all_orch_ids_set: set[str],
    current_chat_db: Any = None,
) -> dict:
    """동일 클러스터의 방 레코드들을 최신 레코드 우선으로 단일 방 딕셔너리에 병합한다."""
    canonical_id, canonical_sid, agent_cfg = _resolve_canonical_id_and_title(
        root, recs, all_orch_ids, current_chat_db=current_chat_db
    )
    merged: dict = {
        "id": canonical_id,
        "roomId": canonical_id,
        "sessionId": canonical_sid,
        "title": "",
        "preview": "",
        "messageCount": 0,
        "messages": [],
        "updatedAt": 0.0,
        "lastMessageAt": None,
        "isNewSession": not bool(canonical_sid),
        "isArchived": False,
        "isOrchestratorChild": False,
        "parentAgentId": None,
        "lastChannel": "",
        "model": None,
        "effort": None,
        "workdir": None,
        "status": "idle",
        "activeJobId": None,
        "runUpdatedAt": None,
        "containerId": None,
        "containerTitle": None,
        "containerMeta": None,
    }

    if canonical_id in _BUILTIN_TITLES:
        merged["title"] = (agent_cfg.get("title") if agent_cfg else None) or _BUILTIN_TITLES[canonical_id]
    elif agent_cfg:
        merged["title"] = agent_cfg.get("title") or agent_cfg.get("name") or canonical_id

    # 최신 updatedAt/createdAt 레코드를 먼저 순회해 스칼라 필드(model/workdir/title/preview 등)에서
    # 오래된 중복 행이 최신 값을 덮어쓰지 않도록 보장한다.
    ordered_recs = sorted(
        recs,
        key=lambda item: _normalize_room_ts(item[0].get("updatedAt") or item[0].get("createdAt")),
        reverse=True,
    )

    for r, _, _ in ordered_recs:
        if r.get("isArchived"):
            merged["isArchived"] = True
        if r.get("parentAgentId") and not merged.get("parentAgentId"):
            merged["parentAgentId"] = str(r["parentAgentId"]).strip()
        if r.get("isOrchestratorChild") or r.get("lastChannel") == "orchestrator":
            merged["isOrchestratorChild"] = True
        for field in ("lastChannel", "workdir", "activeJobId", "containerId", "containerTitle"):
            if r.get(field) and not merged.get(field):
                val = str(r[field]).strip() if field != "lastChannel" else str(r[field])
                if val:
                    merged[field] = val
        for field in ("model", "effort", "containerMeta"):
            if r.get(field) and not merged.get(field):
                merged[field] = r[field]

        r_status = str(r.get("status") or "").strip().lower()
        if r_status:
            cur_prio = _ROOM_STATUS_PRIORITY.get(merged["status"], 2)
            new_prio = _ROOM_STATUS_PRIORITY.get(r_status, 2)
            if new_prio > cur_prio:
                merged["status"] = r_status

        run_ts = _normalize_room_ts(r.get("runUpdatedAt"))
        if run_ts > 0 and (merged["runUpdatedAt"] is None or run_ts > merged["runUpdatedAt"]):
            merged["runUpdatedAt"] = run_ts

        rtitle = str(r.get("title") or "").strip()
        if rtitle and rtitle not in ("새 대화", "대화방") and canonical_id not in all_orch_ids_set:
            if not merged["title"] or merged["title"] in ("새 대화", "대화방"):
                merged["title"] = rtitle

        rpreview = str(r.get("preview") or "").strip()
        if rpreview and not merged["preview"]:
            merged["preview"] = rpreview

        rmsgs = r.get("messages")
        if isinstance(rmsgs, list) and len(rmsgs) > len(merged["messages"]):
            merged["messages"] = rmsgs

        mc = r.get("messageCount")
        if isinstance(mc, int) and not isinstance(mc, bool) and mc > merged["messageCount"]:
            merged["messageCount"] = mc

        ru = _normalize_room_ts(r.get("updatedAt") or r.get("createdAt"))
        if ru > merged["updatedAt"]:
            merged["updatedAt"] = ru

        rma_raw = r.get("lastMessageAt")
        if rma_raw is not None:
            rma = _normalize_room_ts(rma_raw)
            if rma > 0 and (merged["lastMessageAt"] is None or rma > merged["lastMessageAt"]):
                merged["lastMessageAt"] = rma

    _resolve_room_defaults(merged, canonical_id, all_orch_ids_set, agent_cfg)
    return merged


def _load_chat_rooms_index() -> list[dict]:
    """서버에 저장된 대화방 목록을 최근 사용순으로 정렬하여 반환한다 (단일 진실 원천: 오직 SQLite chat.db 만 참조)."""
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)
    hidden = current_load_hidden()
    raw_rooms: list[dict] = []

    try:
        fetched = current_chat_db.get_rooms(limit=100, include_hidden=False)
        if isinstance(fetched, list):
            raw_rooms.extend(fetched)
    except Exception as exc:
        logger.warning("[chat_db] SQLite 대화방 목록 로드 실패: %s", exc)

    all_orch_ids = _all_orchestrator_room_ids()
    all_orch_ids_set = set(all_orch_ids)
    groups = _cluster_raw_rooms(raw_rooms, hidden, all_orch_ids)
    merged_rooms_list = [
        _merge_room_cluster(root, recs, all_orch_ids, all_orch_ids_set, current_chat_db=current_chat_db)
        for root, recs in groups.items()
    ]

    active_keys: set[str] = set()
    mod = sys.modules.get("bot.web.server")
    if mod:
        for attr in ("_active_watch_tasks", "_active_agent_pids", "_room_queues", "_room_live_snapshots"):
            d = getattr(mod, attr, None)
            if isinstance(d, dict):
                active_keys.update(d.keys())

    valid_rooms = [
        r for r in merged_rooms_list
        if (
            r.get("id") in all_orch_ids_set
            or r.get("messageCount", 0) > 0
            or (r.get("messages") and len(r["messages"]) > 0)
            or (r.get("title") and r.get("title") not in ("새 대화", "대화방", ""))
            or str(r.get("id") or "") in active_keys
            or str(r.get("sessionId") or "") in active_keys
        )
    ]
    valid_rooms.sort(
        key=lambda x: _normalize_room_ts(x.get("updatedAt") or x.get("createdAt")),
        reverse=True,
    )
    return valid_rooms


def _update_room_metadata(
    room_id: str,
    title: str | None = None,
    preview: str | None = None,
    delta_msgs: int = 1,
    session_id: str | None = None,
    channel: str | None = None,
) -> None:
    """대화방 메타데이터를 오직 SQLite DB(chat_db)에만 갱신한다 (단일 SSOT)."""
    clean_rid = str(room_id or "").strip()
    if not clean_rid:
        return
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)
    raw_sid = str(session_id or "").strip()
    clean_sid = current_chat_db.sanitize_session_id(raw_sid, clean_rid) if raw_sid else None

    is_orch = _is_orchestrator_room_id(clean_rid)
    if not is_orch:
        hidden = current_load_hidden()
        if clean_rid in hidden or (clean_sid and clean_sid in hidden):
            return
    if clean_rid in _BUILTIN_TITLES:
        title = _BUILTIN_TITLES[clean_rid]
    elif is_orch:
        cfg = agent_configs.get_agent_config(clean_rid)
        if cfg:
            title = cfg.get("title") or cfg.get("name") or title
    try:
        current_chat_db.get_or_create_room(clean_rid, session_id=clean_sid, title=title, channel=channel or "web")
        current_chat_db.update_room(
            room_id=clean_rid,
            title=title,
            preview=preview,
            session_id=clean_sid,
            channel=channel,
            force_title=is_orch,
        )
    except Exception as exc:
        logger.warning("[chat_db] SQLite 방 메타데이터 갱신 실패: %s", exc)
