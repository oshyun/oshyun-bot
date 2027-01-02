"""web_rooms_lifecycle — 대화방 삭제·아카이브·취소 및 메시지/컨텍스트 정리 REST API 모듈."""

from __future__ import annotations

import math
import os
import re
import sys
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger, vault_log
from bot.engine.agent_engine import clear_session, delete_session_files, kill_job
from bot.web.jobs import remove_job_files
from bot.web.rooms_storage import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _get_room_chat_file,
    _is_orchestrator_room_id,
    _save_hidden_rooms,
)
from bot.web.runtime_state import (
    _get_mod_attr,
    _room_group_ids,
    _room_last_turn_times,
    _room_session_ids,
    clear_room_live_runtime,
    get_master_supervisor,
)

_RE_DELETED_TASK_ID = re.compile(r"\b(mt-[0-9a-f]{6,12}|task_[0-9a-zA-Z_]+)\b")
_RE_DELETED_ROOM_ID = re.compile(r"\b(room-\d+-[0-9a-f]+)\b")

_TRUE_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})


def _parse_positive_int(raw_val: Any) -> int | None:
    """불리언·비정수 실수를 배제하고 양의 정수만 안전하게 파싱한다."""
    if isinstance(raw_val, bool) or raw_val is None:
        return None
    if isinstance(raw_val, float):
        if not math.isfinite(raw_val) or not raw_val.is_integer():
            return None
        n = int(raw_val)
    else:
        try:
            n = int(raw_val)
        except (TypeError, ValueError):
            return None
    return n if n > 0 else None


def _parse_int_list(raw_val: Any) -> list[int]:
    out: list[int] = []
    if not isinstance(raw_val, list):
        return out
    for x in raw_val:
        n = _parse_positive_int(x)
        if n is not None and n not in out:
            out.append(n)
    return out


def _parse_bool_flag(raw_val: Any, *, default: bool | None = None) -> bool | None:
    """JSON/쿼리 불리언 값을 안전하게 파싱한다 ('false'/'0' 문자열 오판 방지)."""
    if raw_val is None:
        return default
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, (int, float)):
        if isinstance(raw_val, float) and not math.isfinite(raw_val):
            return default
        return bool(raw_val)
    if isinstance(raw_val, str):
        norm = raw_val.strip().lower()
        if norm in _TRUE_STRINGS:
            return True
        if norm in _FALSE_STRINGS:
            return False
        return default
    return bool(raw_val)


async def _read_optional_json_dict(request: web.Request) -> dict[str, Any]:
    """선택적 JSON 본문을 dict로 파싱한다(빈 본문·비객체·파싱 오류 시 빈 dict 반환)."""
    try:
        raw_payload = await request.json()
    except Exception as exc:
        logger.debug("[rooms_lifecycle] 선택적 JSON 본문 파싱 생략: %s", exc)
        return {}
    return raw_payload if isinstance(raw_payload, dict) else {}


def _poke_supervisor_safe() -> Any:
    """마스터 슈퍼바이저가 활성 상태면 상태 갱신을 안전하게 알리고 인스턴스를 반환한다."""
    try:
        supervisor = get_master_supervisor()
        if supervisor is not None:
            supervisor.poke()
        return supervisor
    except Exception as exc:
        logger.debug("[rooms_lifecycle] 마스터 슈퍼바이저 poke 생략: %s", exc)
        return None


def _resolve_archive_flag(payload: dict[str, Any], *, default: bool) -> bool:
    """아카이브 요청 payload에서 isArchived/archive 플래그를 일관 파싱한다."""
    for key in ("isArchived", "archive"):
        if key in payload:
            parsed = _parse_bool_flag(payload[key], default=default)
            return default if parsed is None else parsed
    return default


def _is_protected_orchestrator_room_id(room_id: str | None) -> bool:
    """마스터·전문가·등록 커스텀 에이전트 및 `__custom_*__` 패턴 방 여부를 일관 판별한다."""
    clean = str(room_id or "").strip()
    if not clean:
        return False
    return _is_orchestrator_room_id(clean) or (clean.startswith("__custom_") and clean.endswith("__"))


def _collect_memory_agent_scopes(actual_room_id: str, room_rec: dict[str, Any] | None) -> list[str]:
    """메시지 삭제 시 정리 대상이 되는 에이전트 메모리 스코프 목록을 수집한다."""
    scopes: list[str] = []
    if _is_protected_orchestrator_room_id(actual_room_id):
        scopes.append(actual_room_id)
    parent_aid = str((room_rec or {}).get("parentAgentId") or "").strip()
    if not parent_aid and (room_rec or {}).get("isOrchestratorChild"):
        parent_aid = CORE_ORCHESTRATOR_ROOM_ID
    visited = {actual_room_id}
    cur = parent_aid
    for _ in range(10):
        if not cur or cur in visited:
            break
        visited.add(cur)
        scopes.append(cur)
        cfg = agent_configs.get_agent_config(cur)
        cur = str((cfg or {}).get("parentAgentId") or "").strip() if isinstance(cfg, dict) else ""
    origin_aid = str((room_rec or {}).get("originRoomId") or "").strip()
    if origin_aid and origin_aid not in visited and _is_protected_orchestrator_room_id(origin_aid):
        scopes.append(origin_aid)
    if "master" not in scopes:
        scopes.append("master")
    return scopes


def _collect_delete_targets(request: web.Request, payload: dict[str, Any]) -> tuple[list[str], list[str], str | None, str | None]:
    """삭제 요청에서 target roomIds·sessionIds 및 primary room_id/session_id 를 추출한다."""
    session_id = str(payload.get("sessionId") or request.query.get("sessionId") or request.query.get("session_id") or "").strip() or None
    room_id = str(payload.get("roomId") or request.query.get("roomId") or request.query.get("room_id") or "").strip() or None

    target_room_ids: list[str] = [room_id] if room_id else []
    target_session_ids: list[str] = [session_id] if session_id else []

    for rid in (payload.get("roomIds") or []) if isinstance(payload.get("roomIds"), list) else []:
        clean_rid = str(rid or "").strip()
        if clean_rid and clean_rid not in target_room_ids:
            target_room_ids.append(clean_rid)

    for sid in (payload.get("sessionIds") or []) if isinstance(payload.get("sessionIds"), list) else []:
        clean_sid = str(sid or "").strip()
        if clean_sid and clean_sid not in target_session_ids:
            target_session_ids.append(clean_sid)

    raw_items = payload.get("items") or payload.get("rooms")
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict):
                irid = str(item.get("roomId") or item.get("id") or "").strip()
                isid = str(item.get("sessionId") or "").strip()
                if irid and irid not in target_room_ids:
                    target_room_ids.append(irid)
                if isid and isid not in target_session_ids:
                    target_session_ids.append(isid)
            elif isinstance(item, str) and item.strip():
                clean_item = item.strip()
                if clean_item not in target_room_ids:
                    target_room_ids.append(clean_item)

    return target_room_ids, target_session_ids, room_id, session_id


def _resolve_delete_targets(
    current_chat_db: Any,
    norm_rids: list[str],
    norm_sids: list[str],
) -> tuple[list[str], list[str], list[str]]:
    """삭제 대상 키를 DB와 대조해 전체 키, 보호 오케스트레이터 방 ID, 실제 삭제 가능 키로 분류한다.

    오케스트레이터 방에 귀속된 sessionId가 hidden_rooms / delete_room / master_tasks.deleted_rooms 로
    새어나가지 않도록 함께 보호 집합에 포함한다.
    """
    protected_orch_rids: list[str] = []
    protected_keys: set[str] = set()

    def _mark_protected_orch(orch_rid: str, *associated_keys: str) -> None:
        if orch_rid and orch_rid not in protected_orch_rids:
            protected_orch_rids.append(orch_rid)
        if orch_rid:
            protected_keys.add(orch_rid)
        for ak in associated_keys:
            if ak:
                protected_keys.add(ak)

    for key in list(dict.fromkeys(norm_rids + norm_sids)):
        key_is_orch = _is_protected_orchestrator_room_id(key)
        if key_is_orch:
            _mark_protected_orch(key)
        try:
            row = current_chat_db.get_room(key)
        except Exception as exc:
            logger.debug("[rooms_lifecycle] 삭제 대상 방 DB 조회 실패 (%s): %s", key, exc)
            row = None
        if not row:
            continue
        db_rid = str(row.get("id") or "").strip()
        db_sid = str(row.get("sessionId") or "").strip()
        if db_rid and db_rid not in norm_rids:
            norm_rids.append(db_rid)
        if db_sid and db_sid not in norm_sids:
            norm_sids.append(db_sid)
        if key_is_orch or (db_rid and _is_protected_orchestrator_room_id(db_rid)):
            _mark_protected_orch(db_rid or key, key, db_sid)

    all_target_keys = list(dict.fromkeys(norm_rids + norm_sids))
    for key in all_target_keys:
        if _is_protected_orchestrator_room_id(key):
            _mark_protected_orch(key)
    deletable_keys = [k for k in all_target_keys if k not in protected_keys]
    return all_target_keys, protected_orch_rids, deletable_keys


def _stop_jobs_for_deleted_targets(
    target_set: set[str],
    load_jobs_fn: Any,
    remove_job_fn: Any,
) -> None:
    """삭제 대상 방·세션에 연결된 활성 job 프로세스·임시파일·레코드를 안전하게 종료/제거한다."""
    if not (load_jobs_fn and remove_job_fn and target_set):
        return
    try:
        jobs_data = load_jobs_fn()
    except Exception as exc:
        logger.warning("[rooms_lifecycle] web_jobs 로드 실패: %s", exc)
        return
    if not isinstance(jobs_data, dict):
        return

    kill_job_fn = _get_mod_attr("kill_job", kill_job)
    for jid, jrec in list(jobs_data.items()):
        if not isinstance(jrec, dict):
            continue
        j_rid = str(jrec.get("room_id") or "").strip()
        j_sid = str(jrec.get("session_id") or "").strip()
        if not ((j_rid and j_rid in target_set) or (j_sid and j_sid in target_set)):
            continue
        j_pid = jrec.get("pid")
        if j_pid:
            try:
                kill_job_fn(j_pid)
            except Exception as exc:
                logger.warning("[rooms_lifecycle] 삭제 대상 job PID 종료 실패 (job=%s, pid=%s): %s", jid, j_pid, exc)
        remove_job_files(jrec.get("out_file"), jrec.get("err_file"))
        try:
            remove_job_fn(jid)
        except Exception as exc:
            logger.warning("[rooms_lifecycle] web_jobs 레코드 제거 실패 (job=%s): %s", jid, exc)


def _cleanup_deleted_room_storage(
    *,
    current_chat_db: Any,
    deletable_keys: list[str],
    protected_orch_rids: list[str],
    active_clear_fn: Any,
    server_mod: Any,
) -> None:
    """삭제 가능 방은 영구 삭제·숨김·원장/레거시 정리를, 보호 오케스트레이터 방은 세션 리셋만 수행한다."""
    from bot.web.orchestrator_state import _resolve_agent_reset_meta

    if deletable_keys:
        save_hidden_fn = _get_mod_attr("_save_hidden_rooms", _save_hidden_rooms)
        save_hidden_fn(deletable_keys)

    for orch_rid in protected_orch_rids:
        ns, _, _ = _resolve_agent_reset_meta(orch_rid)
        active_clear_fn(ns=ns)
        _room_session_ids.pop(orch_rid, None)
        if server_mod and hasattr(server_mod, "_room_session_ids"):
            server_mod._room_session_ids.pop(orch_rid, None)
        if hasattr(current_chat_db, "update_room"):
            try:
                current_chat_db.update_room(orch_rid, clear_session_id=True)
            except Exception as exc:
                logger.debug("[rooms_lifecycle] 오케스트레이터 방 sessionId 초기화 생략 (%s): %s", orch_rid, exc)

    if deletable_keys:
        try:
            if len(deletable_keys) == 1:
                current_chat_db.delete_room(deletable_keys[0], hard_delete=True)
            else:
                current_chat_db.delete_rooms_bulk(deletable_keys, hard_delete=True)
        except Exception as exc:
            logger.warning("[chat_db] 대화방 삭제 실패: %s", exc)

        try:
            import bot.master.master_tasks as master_tasks
            master_tasks.handle_rooms_deleted(deletable_keys)
        except Exception as exc:
            logger.warning("[rooms_lifecycle] 삭제 방 원장 정리 실패: %s", exc)

        get_chat_file_fn = _get_mod_attr("_get_room_chat_file", _get_room_chat_file)
        for rid in deletable_keys:
            chat_file = get_chat_file_fn(rid)
            if os.path.isfile(chat_file):
                try:
                    os.remove(chat_file)
                except OSError as exc:
                    logger.debug("[rooms_lifecycle] 레거시 채팅 파일 삭제 실패 (%s): %s", chat_file, exc)

    if deletable_keys or protected_orch_rids:
        _poke_supervisor_safe()


def _delete_session_files_safe(
    active_del_files_fn: Any,
    session_id: str | None,
    norm_sids: list[str],
) -> dict[str, Any]:
    """세션 파일 삭제 호출을 예외 안전하게 실행하고 기존 반환 계약 형식을 유지한다."""
    def _call_one(sid: str) -> Any:
        try:
            return active_del_files_fn(sid)
        except Exception as exc:
            logger.warning("[rooms_lifecycle] 세션 파일 삭제 실패 (sid=%s): %s", sid, exc)
            return {"deleted": False, "error": str(exc)}

    if len(norm_sids) > 1:
        del_results = [_call_one(sid) for sid in norm_sids if sid]
        all_ok = all(not (isinstance(r, dict) and r.get("deleted") is False) for r in del_results)
        return {"deleted": all_ok, "count": len(del_results), "details": del_results}
    if session_id:
        return _call_one(session_id)
    if norm_sids:
        return _call_one(norm_sids[0])
    return {"deleted": True}


async def delete_rooms_and_sessions(
    *,
    target_room_ids: list[str] | None = None,
    target_session_ids: list[str] | None = None,
    room_id: str | None = None,
    session_id: str | None = None,
    source_label: str = "REST API",
    cancel_run_fn: Any = None,
    clear_session_fn: Any = None,
    delete_session_files_fn: Any = None,
    broadcast_fn: Any = None,
    build_status_fn: Any = None,
    vault_log_fn: Any = None,
) -> dict[str, Any]:
    """REST / WebSocket 공용 대화방·세션 삭제 및 정리 로직."""
    norm_rids: list[str] = []
    for rid in ([room_id] if room_id else []) + list(target_room_ids or []):
        crid = str(rid or "").strip()
        if crid and crid not in norm_rids:
            norm_rids.append(crid)
    norm_sids: list[str] = []
    for sid in ([session_id] if session_id else []) + list(target_session_ids or []):
        csid = str(sid or "").strip()
        if csid and csid not in norm_sids:
            norm_sids.append(csid)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    all_target_keys, protected_orch_rids, deletable_keys = _resolve_delete_targets(
        current_chat_db, norm_rids, norm_sids
    )
    target_set = set(all_target_keys)

    active_cancel_fn = cancel_run_fn or _get_mod_attr("cancel_active_run", None)
    active_clear_fn = clear_session_fn or _get_mod_attr("clear_session", clear_session)
    active_del_files_fn = delete_session_files_fn or _get_mod_attr("delete_session_files", delete_session_files)
    active_broadcast_fn = broadcast_fn or _get_mod_attr("broadcast_ws_json", None)
    active_status_fn = build_status_fn or _get_mod_attr("build_status_payload", None)
    active_vlog_fn = vault_log_fn or _get_mod_attr("vault_log", vault_log)
    load_jobs_fn = _get_mod_attr("_load_web_jobs", None)
    remove_job_fn = _get_mod_attr("_remove_web_job", None)
    server_mod = sys.modules.get("bot.web.server")

    for k in all_target_keys:
        if active_cancel_fn:
            try:
                active_cancel_fn(k)
            except Exception as exc:
                logger.warning("[rooms_lifecycle] 삭제 대상 실행 취소 실패 (%s): %s", k, exc)
        _room_session_ids.pop(k, None)
        _room_group_ids.pop(k, None)
        _room_last_turn_times.pop(k, None)
        clear_room_live_runtime(k)
        if server_mod and hasattr(server_mod, "_room_session_ids"):
            server_mod._room_session_ids.pop(k, None)

    _stop_jobs_for_deleted_targets(target_set, load_jobs_fn, remove_job_fn)
    _cleanup_deleted_room_storage(
        current_chat_db=current_chat_db,
        deletable_keys=deletable_keys,
        protected_orch_rids=protected_orch_rids,
        active_clear_fn=active_clear_fn,
        server_mod=server_mod,
    )
    if deletable_keys:
        try:
            from bot.web.fanout_coordinator import trigger_ready_batch_aggregations
            await trigger_ready_batch_aggregations()
        except Exception as batch_exc:
            logger.debug("[rooms_lifecycle] 삭제 후 배치 집계 Wake-up 생략: %s", batch_exc)

    del_result = _delete_session_files_safe(active_del_files_fn, session_id, norm_sids)

    deleted_count = max(len(norm_rids), len(norm_sids), len(all_target_keys))
    if active_vlog_fn:
        active_vlog_fn(
            "🗑️ 대화방 삭제",
            f"[{source_label}] count={deleted_count}, roomIds={norm_rids}, sessionIds={norm_sids} (대화방 및 메시지 영구 삭제 완료)",
        )

    primary_rid = room_id or (norm_rids[0] if norm_rids else None)
    primary_sid = session_id or (norm_sids[0] if norm_sids else None)

    if active_broadcast_fn:
        await active_broadcast_fn({
            "type": "session_deleted",
            "roomId": primary_rid,
            "sessionId": primary_sid,
            "roomIds": norm_rids,
            "sessionIds": norm_sids,
            "ok": True,
            "result": del_result,
        })
        if active_status_fn:
            await active_broadcast_fn(active_status_fn())

    return {
        "ok": True,
        "roomId": primary_rid,
        "sessionId": primary_sid,
        "roomIds": norm_rids,
        "sessionIds": norm_sids,
        "deletedCount": deleted_count,
        "hidden": bool(deletable_keys),
        "result": del_result,
    }


async def handle_api_delete_session(request: web.Request) -> web.Response:
    """POST /api/session/delete (및 /api/session/batch-delete) — 대화방 삭제 후 SQLite 영구 삭제 및 브로드캐스트."""
    payload = await _read_optional_json_dict(request)
    target_room_ids, target_session_ids, room_id, session_id = _collect_delete_targets(request, payload)
    result = await delete_rooms_and_sessions(
        target_room_ids=target_room_ids,
        target_session_ids=target_session_ids,
        room_id=room_id,
        session_id=session_id,
        source_label="REST API",
    )
    return web.json_response(result)


async def handle_archive_chat_room(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/{room_id}/archive — 대화방 아카이브(보관) 또는 복원."""
    room_id = request.match_info.get("room_id", "").strip()
    payload = await _read_optional_json_dict(request)
    if not room_id:
        room_id = str(payload.get("roomId") or "").strip()
    if not room_id:
        return web.json_response({"ok": False, "error": "roomId 가 필요합니다."}, status=400)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    existing = current_chat_db.get_room(room_id) if hasattr(current_chat_db, "get_room") else None
    resolved_room_id = str(existing.get("id") or room_id).strip() if isinstance(existing, dict) else room_id

    if _is_protected_orchestrator_room_id(room_id) or _is_protected_orchestrator_room_id(resolved_room_id):
        return web.json_response({"ok": False, "error": "마스터 및 전문가 에이전트 방은 아카이브할 수 없습니다."}, status=400)

    default_archived = not bool(existing.get("isArchived")) if isinstance(existing, dict) else True
    is_archived = _resolve_archive_flag(payload, default=default_archived)

    ok = current_chat_db.archive_room(resolved_room_id, is_archived=is_archived)
    if not ok:
        return web.json_response({"ok": False, "error": "방을 찾을 수 없거나 아카이브 갱신 실패(보호 대상 방 등)"}, status=404)

    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn:
        await broadcast_fn({
            "type": "room_archived",
            "roomId": resolved_room_id,
            "isArchived": is_archived,
        })

    _poke_supervisor_safe()
    return web.json_response({"ok": True, "roomId": resolved_room_id, "isArchived": is_archived})


async def handle_batch_archive_chat_rooms(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/batch-archive (및 /api/session/batch-archive) — 대화방 일괄 아카이브(보관) 또는 복원."""
    payload = await _read_optional_json_dict(request)

    raw_targets = payload.get("targets") or payload.get("roomIds") or payload.get("sessionIds") or payload.get("rooms") or []
    target_ids: list[str] = []
    if isinstance(raw_targets, list):
        for t in raw_targets:
            if isinstance(t, dict):
                tid = str(t.get("roomId") or t.get("id") or t.get("sessionId") or "").strip()
                if tid and tid not in target_ids:
                    target_ids.append(tid)
            elif isinstance(t, str) and t.strip():
                clean_t = t.strip()
                if clean_t not in target_ids:
                    target_ids.append(clean_t)
    single_target = str(payload.get("roomId") or payload.get("sessionId") or "").strip()
    if single_target and single_target not in target_ids:
        target_ids.append(single_target)

    if not target_ids:
        return web.json_response({"ok": False, "error": "보관 대상(targets 또는 roomIds)이 필요합니다."}, status=400)

    is_archived = _resolve_archive_flag(payload, default=True)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    eligible_ids: list[str] = []
    for tid in target_ids:
        if _is_protected_orchestrator_room_id(tid):
            continue
        existing = current_chat_db.get_room(tid) if hasattr(current_chat_db, "get_room") else {"id": tid}
        if isinstance(existing, dict):
            resolved_id = str(existing.get("id") or tid).strip()
            if resolved_id and not _is_protected_orchestrator_room_id(resolved_id) and resolved_id not in eligible_ids:
                eligible_ids.append(resolved_id)

    archived_count = current_chat_db.archive_rooms_bulk(eligible_ids, is_archived=is_archived) if eligible_ids else 0

    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn and archived_count > 0:
        for tid in eligible_ids:
            try:
                await broadcast_fn({
                    "type": "room_archived",
                    "roomId": tid,
                    "isArchived": is_archived,
                })
            except Exception as exc:
                logger.warning("[rooms_lifecycle] 일괄 아카이브 WS 브로드캐스트 실패 (%s): %s", tid, exc)

    _poke_supervisor_safe()
    return web.json_response({
        "ok": True,
        "archivedCount": archived_count,
        "isArchived": is_archived,
        "targets": target_ids,
        "roomIds": eligible_ids,
    })


async def handle_archive_stale_chat_rooms(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/archive-stale — 일정 기간 이상 미사용 유휴 대화방 안전 일괄 보관."""
    payload = await _read_optional_json_dict(request)

    raw_max_age = payload.get("maxAgeDays", payload.get("olderThanDays", 7.0))
    if isinstance(raw_max_age, bool):
        return web.json_response({"ok": False, "error": "maxAgeDays는 숫자여야 합니다."}, status=400)
    try:
        max_age_days = float(raw_max_age)
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "maxAgeDays는 숫자여야 합니다."}, status=400)
    if not math.isfinite(max_age_days) or max_age_days < 0:
        return web.json_response({"ok": False, "error": "maxAgeDays는 0 이상의 유한한 숫자여야 합니다."}, status=400)

    dry_run = bool(_parse_bool_flag(payload.get("dryRun"), default=False))

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    live_ids: set[str] = set()
    try:
        from bot.web.room_queue import is_room_busy
        for r in current_chat_db.get_rooms(limit=500, include_archived=False):
            rid = str(r.get("id") or "").strip()
            if rid and is_room_busy(rid):
                live_ids.add(rid)
    except Exception as exc:
        logger.warning("[rooms_lifecycle] 유휴 보관 대상 스캔 중 활성 방 조회 실패: %s", exc)

    res = current_chat_db.archive_stale_rooms(
        max_age_days=max_age_days,
        exclude_room_ids=live_ids,
        dry_run=dry_run,
    )

    if not dry_run and res.get("roomIds"):
        broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
        if broadcast_fn:
            for tid in res["roomIds"]:
                try:
                    await broadcast_fn({
                        "type": "room_archived",
                        "roomId": tid,
                        "isArchived": True,
                    })
                except Exception as exc:
                    logger.warning("[rooms_lifecycle] 유휴 아카이브 WS 브로드캐스트 실패 (%s): %s", tid, exc)
        _poke_supervisor_safe()

    return web.json_response({"ok": True, **res})


async def handle_api_cancel_room(request: web.Request) -> web.Response:
    """POST /api/chat/room/cancel (및 /api/chat/rooms/{room_id}/cancel) — 실행 중인 응답 취소 REST 폴백 엔드포인트."""
    room_id = request.match_info.get("room_id", "").strip()
    payload = await _read_optional_json_dict(request)

    from bot.web.room_queue import execute_cancel_request

    raw_cancel_all = payload.get("all") if "all" in payload else payload.get("cancelAll")
    res = await execute_cancel_request(
        raw_room_id=room_id or payload.get("roomId") or payload.get("sessionId") or "",
        cancel_all=bool(_parse_bool_flag(raw_cancel_all, default=False)),
        terminate_session=bool(_parse_bool_flag(payload.get("terminateSession"), default=False)),
    )
    return web.json_response(res)


def _extract_deleted_context_signals(
    deleted_ids: list[int],
    deleted_msgs: list[dict[str, Any]],
    all_msgs_before: list[dict[str, Any]],
) -> tuple[list[str], list[float], set[str], set[str], set[str]]:
    """삭제된 메시지 목록에서 메모리/원장 정리용 텍스트·타임스탬프·태스크/자식방/세션 ID 신호를 추출한다."""
    deleted_texts: list[str] = []
    timestamps: list[float] = []
    extracted_task_ids: set[str] = set()
    child_room_ids: set[str] = set()
    deleted_sids: set[str] = set()

    for m in deleted_msgs:
        txt = str(m.get("text") or "").strip()
        if txt:
            deleted_texts.append(txt)
            extracted_task_ids.update(_RE_DELETED_TASK_ID.findall(txt))
            child_room_ids.update(_RE_DELETED_ROOM_ID.findall(txt))
        if m.get("sessionId"):
            deleted_sids.add(str(m["sessionId"]).strip())
        if m.get("createdAt") is not None:
            try:
                ts_val = float(m["createdAt"])
                if math.isfinite(ts_val):
                    timestamps.append(ts_val)
            except (TypeError, ValueError) as exc:
                logger.debug("[rooms_lifecycle] 삭제 메시지 타임스탬프 파싱 생략: %s", exc)
        for st in (m.get("steps") or []):
            if not isinstance(st, dict):
                continue
            if st.get("taskId"):
                extracted_task_ids.add(str(st["taskId"]).strip())
            for rk in ("roomId", "bypassedFromRoomId"):
                if st.get(rk):
                    child_room_ids.add(str(st[rk]).strip())

    # 단일 어시스턴트 응답만 삭제한 경우에도 메모리 매칭(Q: ... → A: ...)을 위해 직전 질문 컨텍스트를 보조 포함
    if len(deleted_ids) == 1 and deleted_msgs and deleted_msgs[0].get("role") in ("assistant", "model"):
        del_id = deleted_ids[0]
        del_gid = deleted_msgs[0].get("containerId") or deleted_msgs[0].get("groupId")
        idx_in_before = next((i for i, x in enumerate(all_msgs_before) if x.get("id") == del_id), -1)
        for j in range(idx_in_before - 1, -1, -1):
            prev_m = all_msgs_before[j]
            if prev_m.get("role") == "user":
                prev_gid = prev_m.get("containerId") or prev_m.get("groupId")
                if not del_gid or not prev_gid or del_gid == prev_gid:
                    prev_txt = str(prev_m.get("text") or "").strip()
                    if prev_txt and prev_txt not in deleted_texts:
                        deleted_texts.append(prev_txt)
                    break

    return deleted_texts, timestamps, extracted_task_ids, child_room_ids, deleted_sids


def _check_running_delete_conflict(
    *,
    actual_room_id: str,
    clean_rid: str,
    clean_ids: list[int],
    clean_gid: str | None,
    reset_session: bool | None,
    msg_by_id: dict[Any, dict[str, Any]],
) -> tuple[bool, str | None]:
    """실행 중인 대화방의 활성 메시지·턴·세션과 삭제 요청이 충돌하는지 판별한다."""
    from bot.web.runtime_state import (
        _active_agent_pids,
        _active_watch_tasks,
        _room_live_snapshots,
    )

    active_task = _active_watch_tasks.get(actual_room_id) or _active_watch_tasks.get(clean_rid)
    snap = _room_live_snapshots.get(actual_room_id) or _room_live_snapshots.get(clean_rid)
    is_room_running = bool(
        (active_task is not None and not active_task.done())
        or (actual_room_id in _active_agent_pids)
        or (clean_rid in _active_agent_pids)
        or isinstance(snap, dict)
    )
    if not is_room_running:
        return False, None

    active_msg_ids: set[int] = set()
    snap_gid: str | None = None
    if isinstance(snap, dict):
        for k in ("asstMsgId", "userMsgId"):
            val = _parse_positive_int(snap.get(k))
            if val is not None:
                active_msg_ids.add(val)
        snap_gid = str(snap.get("groupId") or "").strip() or None

    if (
        not active_msg_ids
        or (clean_ids and active_msg_ids.intersection(clean_ids))
        or (clean_gid and (not snap_gid or clean_gid == snap_gid))
    ):
        return True, "실행 중인 응답은 삭제할 수 없습니다. 먼저 실행을 중단해 주세요."

    if snap_gid and clean_ids:
        for mid in clean_ids:
            msg = msg_by_id.get(mid)
            msg_gid = str((msg or {}).get("containerId") or (msg or {}).get("groupId") or "").strip() or None
            if msg_gid and msg_gid == snap_gid:
                return True, "실행 중인 응답은 삭제할 수 없습니다. 먼저 실행을 중단해 주세요."

    if reset_session is True:
        return True, "실행 중인 응답이 있어 세션을 초기화할 수 없습니다. 먼저 실행을 중단해 주세요."

    return True, None


def _cleanup_deleted_message_side_effects(
    *,
    actual_room_id: str,
    room_rec: dict[str, Any] | None,
    deleted_ids: list[int],
    extracted_task_ids: set[str],
    child_room_ids: set[str],
    deleted_texts: list[str],
    timestamps: list[float],
    remaining_count: int,
    remaining_msgs: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """DB 커밋 후 원장(master_tasks)·메모리(master_memory) 후처리를 예외 격리해 실행한다."""
    latest_remaining_asst_text: str | None = None
    for rm in reversed(remaining_msgs):
        if rm.get("role") in ("assistant", "model") and str(rm.get("text") or "").strip():
            latest_remaining_asst_text = str(rm["text"]).strip()
            break
    latest_remaining_msg_id = max(
        (int(rm["id"]) for rm in remaining_msgs if _parse_positive_int(rm.get("id")) is not None),
        default=None,
    )

    tasks_res: dict[str, Any] = {}
    try:
        import bot.master.master_tasks as master_tasks
        tasks_res = master_tasks.cleanup_tasks_for_deleted_messages(
            actual_room_id,
            deleted_msg_ids=deleted_ids,
            task_ids=list(extracted_task_ids),
            deleted_texts=deleted_texts,
            remaining_count=remaining_count,
            latest_remaining_asst_text=latest_remaining_asst_text,
            latest_remaining_msg_id=latest_remaining_msg_id,
        ) or {}
        extracted_task_ids.update(tasks_res.get("removedTaskIds") or [])
    except Exception as exc:
        logger.warning("[rooms_lifecycle] 메시지 삭제 후 원장 정리 실패 (room=%s): %s", actual_room_id, exc)

    mem_res: dict[str, Any] = {}
    try:
        import bot.master.master_memory as master_memory
        agent_scopes = _collect_memory_agent_scopes(actual_room_id, room_rec)
        mem_res = master_memory.remove_memories_for_deleted_messages(
            room_id=actual_room_id,
            agent_ids=agent_scopes,
            task_ids=list(extracted_task_ids),
            child_room_ids=list(child_room_ids),
            deleted_texts=deleted_texts,
            timestamps=timestamps,
            all_messages_deleted=(remaining_count == 0),
        ) or {}
    except Exception as exc:
        logger.warning("[rooms_lifecycle] 메시지 삭제 후 메모리 정리 실패 (room=%s): %s", actual_room_id, exc)

    return tasks_res, mem_res


def _apply_message_delete_session_policy(
    *,
    current_chat_db: Any,
    actual_room_id: str,
    is_orch: bool,
    session_ns: str,
    is_room_running: bool,
    active_sid_before: str | None,
    deleted_ids: list[int],
    deleted_sids: set[str],
    msg_by_id: dict[Any, dict[str, Any]],
    remaining_count: int,
    reset_session: bool | None,
    ws_session_map: dict[str, Any] | None,
    get_session_fn: Any,
) -> tuple[bool, str | None]:
    """메시지 삭제 후 세션 리셋 여부 또는 오염 경고를 결정·적용한다(실행 중 라이브 세션 보호)."""
    last_before_id = max(
        (int(m["id"]) for m in msg_by_id.values() if _parse_positive_int(m.get("id")) is not None),
        default=0,
    )
    deleted_latest = bool(last_before_id and last_before_id in deleted_ids)
    session_affected = bool(active_sid_before) and (
        remaining_count == 0
        or deleted_latest
        or (active_sid_before in deleted_sids)
        or bool(deleted_ids)
    )

    if is_room_running:
        should_reset_session = False
    elif remaining_count == 0:
        should_reset_session = True
    elif reset_session is True:
        should_reset_session = True
    elif reset_session is False:
        should_reset_session = False
    else:
        should_reset_session = session_affected

    if should_reset_session:
        current_chat_db.update_room(actual_room_id, clear_session_id=True)
        _room_session_ids.pop(actual_room_id, None)
        if isinstance(ws_session_map, dict):
            ws_session_map.pop(actual_room_id, None)
        global_sid = get_session_fn(ns=session_ns)
        if is_orch or (active_sid_before and global_sid and active_sid_before == global_sid):
            clear_session_fn = _get_mod_attr("clear_session", clear_session)
            clear_session_fn(ns=session_ns)
        return True, None

    if session_affected:
        if is_room_running:
            return False, (
                "현재 응답이 실행 중이어서 기존 AI 세션을 유지했습니다. "
                "오염 방지를 위해 완료 후 필요 시 새 대화로 전환해 주세요."
            )
        return False, (
            "기존 AI 세션이 유지되어 다음 답변에 삭제된 대화 맥락이 남아 있을 수 있습니다. "
            "오염 방지를 위해 필요 시 새 대화로 전환해 주세요."
        )
    return False, None


async def _broadcast_message_deleted_events(
    *,
    event_payload: dict[str, Any],
    supervisor: Any,
    mem_res: dict[str, Any],
    tasks_res: dict[str, Any],
    session_reset: bool,
) -> None:
    """메시지 삭제 이벤트·마스터 그래프·상태 페이로드를 WS 구독자에게 브로드캐스트한다."""
    from bot.web.runtime_state import broadcast_ws_json

    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    if not broadcast_fn:
        return
    await broadcast_fn(event_payload)
    if supervisor is not None and (mem_res.get("removedCount") or tasks_res.get("removedTasksCount")):
        try:
            from bot.master.master_supervisor import compact_graph_for_ws
            ws_graph = compact_graph_for_ws(
                supervisor.current_graph(),
                include_memory=bool(mem_res.get("removedCount")),
            )
            await broadcast_fn({"type": "master_graph", "graph": ws_graph})
        except Exception as exc:
            logger.debug("[rooms_lifecycle] 메시지 삭제 후 master_graph 브로드캐스트 생략: %s", exc)
    if session_reset:
        build_status_fn = _get_mod_attr("build_status_payload", None)
        if build_status_fn:
            await broadcast_fn(build_status_fn())


async def delete_room_messages_and_context(
    *,
    room_id: str,
    message_id: int | None = None,
    message_ids: list[int] | None = None,
    group_id: str | None = None,
    reset_session: bool | None = None,
) -> tuple[int, dict[str, Any]]:
    """완료된 메시지/턴을 chat.db·마스터 메모리·작업 원장에서 함께 제거하고 세션 오염을 방지한다."""
    clean_rid = str(room_id or "").strip()
    if not clean_rid:
        return 400, {"ok": False, "error": "roomId 가 필요합니다."}

    clean_ids: list[int] = []
    parsed_single = _parse_positive_int(message_id)
    if parsed_single is not None:
        clean_ids.append(parsed_single)
    for raw_mid in (message_ids or []):
        parsed_mid = _parse_positive_int(raw_mid)
        if parsed_mid is not None and parsed_mid not in clean_ids:
            clean_ids.append(parsed_mid)
    clean_gid = str(group_id or "").strip() or None
    if not clean_ids and not clean_gid:
        return 400, {"ok": False, "error": "삭제할 messageId/messageIds 또는 groupId 가 필요합니다."}

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    room_rec = current_chat_db.get_room(clean_rid)
    actual_room_id = str(room_rec["id"]) if (room_rec and room_rec.get("id")) else clean_rid

    all_msgs_before = current_chat_db.get_messages(actual_room_id)
    msg_by_id = {m.get("id"): m for m in all_msgs_before if isinstance(m, dict) and m.get("id") is not None}

    is_room_running, conflict_error = _check_running_delete_conflict(
        actual_room_id=actual_room_id,
        clean_rid=clean_rid,
        clean_ids=clean_ids,
        clean_gid=clean_gid,
        reset_session=reset_session,
        msg_by_id=msg_by_id,
    )
    if conflict_error is not None:
        return 409, {"ok": False, "error": conflict_error}

    is_orch = _is_protected_orchestrator_room_id(actual_room_id)
    if is_orch:
        from bot.web.orchestrator_state import _resolve_agent_reset_meta
        session_ns, _, _ = _resolve_agent_reset_meta(actual_room_id)
    else:
        session_ns = ""

    server_mod = sys.modules.get("bot.web.server")
    ws_session_map = getattr(server_mod, "_room_session_ids", None) if server_mod else None
    get_session_fn = _get_mod_attr("get_session", None)
    if get_session_fn is None:
        from bot.engine.agent_engine import get_session as _default_get_session
        get_session_fn = _default_get_session

    active_sid_before = (
        (room_rec.get("sessionId") if room_rec else None)
        or _room_session_ids.get(actual_room_id)
        or (ws_session_map.get(actual_room_id) if isinstance(ws_session_map, dict) else None)
        or (get_session_fn(ns=session_ns) if is_orch else None)
    )

    del_res = current_chat_db.delete_messages(
        actual_room_id,
        message_ids=clean_ids or None,
        group_id=clean_gid,
    )
    if not del_res.get("ok") or int(del_res.get("deletedCount") or 0) == 0:
        return 404, {"ok": False, "error": "삭제할 메시지를 찾을 수 없습니다."}

    deleted_ids: list[int] = list(del_res.get("deletedIds") or [])
    deleted_msgs: list[dict[str, Any]] = list(del_res.get("deletedMessages") or [])
    remaining_count = int(del_res.get("remainingCount") or 0)
    emptied_gids: list[str] = list(del_res.get("emptiedGroupIds") or [])

    deleted_texts, timestamps, extracted_task_ids, child_room_ids, deleted_sids = (
        _extract_deleted_context_signals(deleted_ids, deleted_msgs, all_msgs_before)
    )
    remaining_msgs = current_chat_db.get_messages(actual_room_id)

    tasks_res, mem_res = _cleanup_deleted_message_side_effects(
        actual_room_id=actual_room_id,
        room_rec=room_rec,
        deleted_ids=deleted_ids,
        extracted_task_ids=extracted_task_ids,
        child_room_ids=child_room_ids,
        deleted_texts=deleted_texts,
        timestamps=timestamps,
        remaining_count=remaining_count,
        remaining_msgs=remaining_msgs,
    )

    session_reset, session_pollution_warning = _apply_message_delete_session_policy(
        current_chat_db=current_chat_db,
        actual_room_id=actual_room_id,
        is_orch=is_orch,
        session_ns=session_ns,
        is_room_running=is_room_running,
        active_sid_before=active_sid_before,
        deleted_ids=deleted_ids,
        deleted_sids=deleted_sids,
        msg_by_id=msg_by_id,
        remaining_count=remaining_count,
        reset_session=reset_session,
        ws_session_map=ws_session_map if isinstance(ws_session_map, dict) else None,
        get_session_fn=get_session_fn,
    )

    vault_log(
        "🗑️ 메시지 삭제",
        f"[메시지/턴 삭제] roomId={actual_room_id}, deletedIds={deleted_ids}, "
        f"memRemoved={mem_res.get('removedCount', 0)}, tasksRemoved={tasks_res.get('removedTasksCount', 0)}, sessionReset={session_reset}",
    )

    supervisor = _poke_supervisor_safe()
    event_payload: dict[str, Any] = {
        "type": "message_deleted",
        "ok": True,
        "roomId": actual_room_id,
        "deletedIds": deleted_ids,
        "deletedCount": len(deleted_ids),
        "groupId": clean_gid,
        "emptiedGroupIds": emptied_gids,
        "remainingCount": remaining_count,
        "preview": del_res.get("preview") or "",
        "lastMessageAt": del_res.get("lastMessageAt"),
        "sessionReset": session_reset,
        "sessionPollutionWarning": session_pollution_warning,
        "memoryRemovedCount": int(mem_res.get("removedCount") or 0),
        "tasksRemovedCount": int(tasks_res.get("removedTasksCount") or 0),
    }
    await _broadcast_message_deleted_events(
        event_payload=event_payload,
        supervisor=supervisor,
        mem_res=mem_res,
        tasks_res=tasks_res,
        session_reset=session_reset,
    )

    return 200, {
        **event_payload,
        "room": current_chat_db.get_room(actual_room_id),
    }


async def handle_api_delete_message(request: web.Request) -> web.Response:
    """POST /api/chat/message/delete (및 /api/chat/turn/delete) — 완료된 메시지/턴 삭제 REST API."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "유효하지 않은 JSON 요청입니다."}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)

    room_id = str(payload.get("roomId") or payload.get("id") or "").strip()
    raw_msg_id = payload.get("messageId")
    parsed_id: int | None = None
    if raw_msg_id is not None and str(raw_msg_id).strip():
        parsed_id = _parse_positive_int(raw_msg_id)
        if parsed_id is None:
            return web.json_response({"ok": False, "error": "messageId 는 양의 정수여야 합니다."}, status=400)
    parsed_ids = _parse_int_list(payload.get("messageIds"))
    group_id = str(payload.get("groupId") or payload.get("containerId") or "").strip() or None
    reset_opt = _parse_bool_flag(payload.get("resetSession"), default=None)

    status_code, body = await delete_room_messages_and_context(
        room_id=room_id,
        message_id=parsed_id,
        message_ids=parsed_ids or None,
        group_id=group_id,
        reset_session=reset_opt,
    )
    return web.json_response(body, status=status_code)
