"""web_rooms_lifecycle — 대화방 삭제·아카이브·취소 및 메시지/컨텍스트 정리 REST API 모듈."""

from __future__ import annotations

import os
import re
import sys
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger, vault_log
from bot.engine.agent_engine import clear_session, delete_session_files, kill_job
from bot.web.rooms_storage import (
    CORE_ORCHESTRATOR_ROOM_ID,
    ORCHESTRATOR_ROOM_IDS,
    _get_room_chat_file,
    _is_orchestrator_room_id,
    _save_hidden_rooms,
)
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor

_RE_DELETED_TASK_ID = re.compile(r"\b(mt-[0-9a-f]{6,12}|task_[0-9a-zA-Z_]+)\b")
_RE_DELETED_ROOM_ID = re.compile(r"\b(room-\d+-[0-9a-f]+)\b")


def _parse_int_list(raw_val: Any) -> list[int]:
    out: list[int] = []
    if not isinstance(raw_val, list):
        return out
    for x in raw_val:
        try:
            n = int(x)
            if n > 0 and n not in out:
                out.append(n)
        except (TypeError, ValueError):
            continue
    return out


def _collect_memory_agent_scopes(actual_room_id: str, room_rec: dict[str, Any] | None) -> list[str]:
    """메시지 삭제 시 정리 대상이 되는 에이전트 메모리 스코프 목록을 수집한다."""
    scopes: list[str] = []
    if _is_orchestrator_room_id(actual_room_id):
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
    if origin_aid and origin_aid not in visited and _is_orchestrator_room_id(origin_aid):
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
    from bot.web.orchestrator_state import _resolve_agent_reset_meta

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
    for key in list(dict.fromkeys(norm_rids + norm_sids)):
        try:
            row = current_chat_db.get_room(key)
            if row:
                db_rid = str(row.get("id") or "").strip()
                db_sid = str(row.get("sessionId") or "").strip()
                if db_rid and db_rid not in norm_rids:
                    norm_rids.append(db_rid)
                if db_sid and db_sid not in norm_sids:
                    norm_sids.append(db_sid)
        except Exception:
            pass

    all_target_keys = list(dict.fromkeys(norm_rids + norm_sids))
    target_set = set(all_target_keys)

    active_cancel_fn = cancel_run_fn or _get_mod_attr("cancel_active_run", None)
    active_clear_fn = clear_session_fn or _get_mod_attr("clear_session", clear_session)
    active_del_files_fn = delete_session_files_fn or _get_mod_attr("delete_session_files", delete_session_files)
    active_broadcast_fn = broadcast_fn or _get_mod_attr("broadcast_ws_json", None)
    active_status_fn = build_status_fn or _get_mod_attr("build_status_payload", None)
    active_vlog_fn = vault_log_fn or _get_mod_attr("vault_log", vault_log)
    load_jobs_fn = _get_mod_attr("_load_web_jobs", None)
    remove_job_fn = _get_mod_attr("_remove_web_job", None)
    mod = sys.modules.get("bot.web.server")

    for k in all_target_keys:
        if active_cancel_fn:
            active_cancel_fn(k)
        if mod and hasattr(mod, "_room_session_ids"):
            mod._room_session_ids.pop(k, None)

    if load_jobs_fn and remove_job_fn:
        jobs_data = load_jobs_fn()
        for jid, jrec in list(jobs_data.items()):
            if not isinstance(jrec, dict):
                continue
            j_rid = str(jrec.get("room_id") or "").strip()
            j_sid = str(jrec.get("session_id") or "").strip()
            if (j_rid and j_rid in target_set) or (j_sid and j_sid in target_set):
                j_pid = jrec.get("pid")
                if j_pid:
                    kill_job_fn = _get_mod_attr("kill_job", kill_job)
                    kill_job_fn(j_pid)
                remove_job_fn(jid)

    hideable_keys = [k for k in all_target_keys if not _is_orchestrator_room_id(k)]
    if hideable_keys:
        save_hidden_fn = _get_mod_attr("_save_hidden_rooms", _save_hidden_rooms)
        save_hidden_fn(hideable_keys)

    for k in all_target_keys:
        if _is_orchestrator_room_id(k):
            ns, _, _ = _resolve_agent_reset_meta(k)
            active_clear_fn(ns=ns)
            if mod and hasattr(mod, "_room_session_ids"):
                mod._room_session_ids.pop(k, None)

    deletable_keys = [k for k in all_target_keys if not _is_orchestrator_room_id(k)]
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
            master_tasks.handle_rooms_deleted(all_target_keys)
        except Exception:
            pass

        try:
            supervisor = get_master_supervisor()
            if supervisor:
                supervisor.poke()
        except Exception:
            pass

    get_chat_file_fn = _get_mod_attr("_get_room_chat_file", _get_room_chat_file)
    for rid in all_target_keys:
        chat_file = get_chat_file_fn(rid)
        if os.path.isfile(chat_file):
            try:
                os.remove(chat_file)
            except OSError:
                pass

    if len(norm_sids) > 1:
        del_results = [active_del_files_fn(sid) for sid in norm_sids if sid]
        del_result = {"deleted": True, "count": len(del_results), "details": del_results}
    elif session_id:
        del_result = active_del_files_fn(session_id)
    elif norm_sids:
        del_result = active_del_files_fn(norm_sids[0])
    else:
        del_result = {"deleted": True}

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
        "hidden": True,
        "result": del_result,
    }


async def handle_api_delete_session(request: web.Request) -> web.Response:
    """POST /api/session/delete (및 /api/session/batch-delete) — 대화방 삭제 후 SQLite 영구 삭제 및 브로드캐스트."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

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
    payload: dict = {}
    try:
        raw_payload = await request.json()
        if isinstance(raw_payload, dict):
            payload = raw_payload
    except Exception:
        pass
    if not room_id:
        room_id = str(payload.get("roomId") or "").strip()
    if not room_id:
        return web.json_response({"ok": False, "error": "roomId 가 필요합니다."}, status=400)

    if room_id in ORCHESTRATOR_ROOM_IDS or (room_id.startswith("__custom_") and room_id.endswith("__")):
        return web.json_response({"ok": False, "error": "마스터 및 전문가 에이전트 방은 아카이브할 수 없습니다."}, status=400)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    if "isArchived" in payload:
        is_archived = bool(payload["isArchived"])
    elif "archive" in payload:
        is_archived = bool(payload["archive"])
    else:
        existing = current_chat_db.get_room(room_id)
        is_archived = not bool(existing.get("isArchived")) if existing else True

    ok = current_chat_db.archive_room(room_id, is_archived=is_archived)
    if not ok:
        return web.json_response({"ok": False, "error": "방을 찾을 수 없거나 아카이브 갱신 실패(보호 대상 방 등)"}, status=404)

    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn:
        await broadcast_fn({
            "type": "room_archived",
            "roomId": room_id,
            "isArchived": is_archived,
        })

    supervisor = get_master_supervisor()
    if supervisor is not None:
        supervisor.poke()

    return web.json_response({"ok": True, "roomId": room_id, "isArchived": is_archived})


async def handle_batch_archive_chat_rooms(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/batch-archive (및 /api/session/batch-archive) — 대화방 일괄 아카이브(보관) 또는 복원."""
    payload: dict = {}
    try:
        raw_payload = await request.json()
        if isinstance(raw_payload, dict):
            payload = raw_payload
    except Exception:
        pass
    if not isinstance(payload, dict):
        payload = {}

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

    if "isArchived" in payload:
        is_archived = bool(payload["isArchived"])
    elif "archive" in payload:
        is_archived = bool(payload["archive"])
    else:
        is_archived = True

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    eligible_ids: list[str] = []
    for tid in target_ids:
        if tid in ORCHESTRATOR_ROOM_IDS or (tid.startswith("__custom_") and tid.endswith("__")):
            continue
        existing = current_chat_db.get_room(tid) if hasattr(current_chat_db, "get_room") else {"id": tid}
        if existing:
            resolved_id = str(existing.get("id") or tid)
            if resolved_id not in ORCHESTRATOR_ROOM_IDS and not (resolved_id.startswith("__custom_") and resolved_id.endswith("__")):
                if resolved_id not in eligible_ids:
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
            except Exception:
                pass

    supervisor = get_master_supervisor()
    if supervisor is not None:
        supervisor.poke()

    return web.json_response({
        "ok": True,
        "archivedCount": archived_count,
        "isArchived": is_archived,
        "targets": target_ids,
    })


async def handle_archive_stale_chat_rooms(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/archive-stale — 일정 기간 이상 미사용 유휴 대화방 안전 일괄 보관."""
    payload: dict = {}
    try:
        raw_payload = await request.json()
        if isinstance(raw_payload, dict):
            payload = raw_payload
    except Exception:
        pass
    if not isinstance(payload, dict):
        payload = {}

    try:
        max_age_days = float(payload.get("maxAgeDays", payload.get("olderThanDays", 7.0)))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "maxAgeDays는 숫자여야 합니다."}, status=400)
    if max_age_days < 0:
        return web.json_response({"ok": False, "error": "maxAgeDays는 0 이상이어야 합니다."}, status=400)

    dry_run = bool(payload.get("dryRun", False))

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    live_ids: set[str] = set()
    try:
        from bot.web.room_queue import is_room_busy
        for r in current_chat_db.get_rooms(limit=500, include_archived=False):
            rid = str(r.get("id") or "").strip()
            if rid and is_room_busy(rid):
                live_ids.add(rid)
    except Exception:
        pass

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
                except Exception:
                    pass
        supervisor = get_master_supervisor()
        if supervisor is not None:
            supervisor.poke()

    return web.json_response({"ok": True, **res})


async def handle_api_cancel_room(request: web.Request) -> web.Response:
    """POST /api/chat/room/cancel (및 /api/chat/rooms/{room_id}/cancel) — 실행 중인 응답 취소 REST 폴백 엔드포인트."""
    room_id = request.match_info.get("room_id", "").strip()
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    from bot.web.room_queue import execute_cancel_request

    res = await execute_cancel_request(
        raw_room_id=room_id or payload.get("roomId") or payload.get("sessionId") or "",
        cancel_all=bool(payload.get("all") or payload.get("cancelAll")),
        terminate_session=bool(payload.get("terminateSession", False)),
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
                timestamps.append(float(m["createdAt"]))
            except (TypeError, ValueError):
                pass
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
    if message_id is not None:
        try:
            mid = int(message_id)
            if mid > 0:
                clean_ids.append(mid)
        except (TypeError, ValueError):
            pass
    for mid in (message_ids or []):
        if isinstance(mid, int) and mid > 0 and mid not in clean_ids:
            clean_ids.append(mid)
    clean_gid = str(group_id or "").strip() or None
    if not clean_ids and not clean_gid:
        return 400, {"ok": False, "error": "삭제할 messageId/messageIds 또는 groupId 가 필요합니다."}

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    room_rec = current_chat_db.get_room(clean_rid)
    actual_room_id = str(room_rec["id"]) if (room_rec and room_rec.get("id")) else clean_rid

    from bot.web.runtime_state import (
        _active_agent_pids,
        _active_watch_tasks,
        _room_live_snapshots,
        _room_session_ids,
        broadcast_ws_json,
    )

    active_task = _active_watch_tasks.get(actual_room_id) or _active_watch_tasks.get(clean_rid)
    snap = _room_live_snapshots.get(actual_room_id) or _room_live_snapshots.get(clean_rid)
    is_room_running = bool(
        (active_task is not None and not active_task.done())
        or (actual_room_id in _active_agent_pids)
        or (clean_rid in _active_agent_pids)
        or isinstance(snap, dict)
    )
    if is_room_running:
        active_msg_ids = set()
        if isinstance(snap, dict):
            for k in ("asstMsgId", "userMsgId"):
                val = snap.get(k)
                if isinstance(val, int) and val > 0:
                    active_msg_ids.add(val)
            snap_gid = str(snap.get("groupId") or "").strip() or None
        else:
            snap_gid = None
        if (clean_ids and active_msg_ids.intersection(clean_ids)) or (clean_gid and (not snap_gid or clean_gid == snap_gid)) or not active_msg_ids:
            return 409, {
                "ok": False,
                "error": "실행 중인 응답은 삭제할 수 없습니다. 먼저 실행을 중단해 주세요.",
            }

    all_msgs_before = current_chat_db.get_messages(actual_room_id)
    msg_by_id = {m.get("id"): m for m in all_msgs_before if isinstance(m, dict) and m.get("id") is not None}

    is_orch = _is_orchestrator_room_id(actual_room_id)
    if is_orch:
        from bot.web.orchestrator_state import _resolve_agent_reset_meta
        session_ns, _, _ = _resolve_agent_reset_meta(actual_room_id)
    else:
        session_ns = ""

    mod = sys.modules.get("bot.web.server")
    ws_session_map = getattr(mod, "_room_session_ids", None) if mod else None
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
    latest_remaining_asst_text: str | None = None
    for rm in reversed(remaining_msgs):
        if rm.get("role") in ("assistant", "model") and str(rm.get("text") or "").strip():
            latest_remaining_asst_text = str(rm["text"]).strip()
            break
    latest_remaining_msg_id = max(
        (int(rm["id"]) for rm in remaining_msgs if isinstance(rm.get("id"), int)),
        default=None,
    )

    import bot.master.master_memory as master_memory
    import bot.master.master_tasks as master_tasks

    tasks_res = master_tasks.cleanup_tasks_for_deleted_messages(
        actual_room_id,
        deleted_msg_ids=deleted_ids,
        task_ids=list(extracted_task_ids),
        deleted_texts=deleted_texts,
        remaining_count=remaining_count,
        latest_remaining_asst_text=latest_remaining_asst_text,
        latest_remaining_msg_id=latest_remaining_msg_id,
    )
    extracted_task_ids.update(tasks_res.get("removedTaskIds") or [])

    agent_scopes = _collect_memory_agent_scopes(actual_room_id, room_rec)
    mem_res = master_memory.remove_memories_for_deleted_messages(
        room_id=actual_room_id,
        agent_ids=agent_scopes,
        task_ids=list(extracted_task_ids),
        child_room_ids=list(child_room_ids),
        deleted_texts=deleted_texts,
        timestamps=timestamps,
        all_messages_deleted=(remaining_count == 0),
    )

    last_before_id = max((int(m["id"]) for m in msg_by_id.values() if isinstance(m.get("id"), int)), default=0)
    deleted_latest = bool(last_before_id and last_before_id in deleted_ids)
    session_affected = bool(active_sid_before) and (
        remaining_count == 0
        or deleted_latest
        or (active_sid_before in deleted_sids)
        or bool(deleted_ids)
    )
    if remaining_count == 0:
        should_reset_session = True
    elif reset_session is True:
        should_reset_session = True
    elif reset_session is False:
        should_reset_session = False
    else:
        should_reset_session = session_affected

    session_reset = False
    session_pollution_warning: str | None = None
    if should_reset_session:
        current_chat_db.update_room(actual_room_id, clear_session_id=True)
        _room_session_ids.pop(actual_room_id, None)
        if isinstance(ws_session_map, dict):
            ws_session_map.pop(actual_room_id, None)
        global_sid = get_session_fn(ns=session_ns)
        if is_orch or (active_sid_before and global_sid and active_sid_before == global_sid):
            clear_session_fn = _get_mod_attr("clear_session", clear_session)
            clear_session_fn(ns=session_ns)
        session_reset = True
    elif session_affected:
        session_pollution_warning = (
            "기존 AI 세션이 유지되어 다음 답변에 삭제된 대화 맥락이 남아 있을 수 있습니다. "
            "오염 방지를 위해 필요 시 새 대화로 전환해 주세요."
        )

    vault_log(
        "🗑️ 메시지 삭제",
        f"[메시지/턴 삭제] roomId={actual_room_id}, deletedIds={deleted_ids}, "
        f"memRemoved={mem_res.get('removedCount', 0)}, tasksRemoved={tasks_res.get('removedTasksCount', 0)}, sessionReset={session_reset}",
    )

    supervisor = get_master_supervisor()
    if supervisor is not None:
        supervisor.poke()

    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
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
    if broadcast_fn:
        await broadcast_fn(event_payload)
        if supervisor is not None and (mem_res.get("removedCount") or tasks_res.get("removedTasksCount")):
            try:
                from bot.master.master_supervisor import compact_graph_for_ws
                ws_graph = compact_graph_for_ws(
                    supervisor.current_graph(),
                    include_memory=bool(mem_res.get("removedCount")),
                )
                await broadcast_fn({"type": "master_graph", "graph": ws_graph})
            except Exception:
                pass
        if session_reset:
            build_status_fn = _get_mod_attr("build_status_payload", None)
            if build_status_fn:
                await broadcast_fn(build_status_fn())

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
        try:
            parsed_id = int(raw_msg_id)
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "messageId 는 양의 정수여야 합니다."}, status=400)
    parsed_ids = _parse_int_list(payload.get("messageIds"))
    group_id = str(payload.get("groupId") or payload.get("containerId") or "").strip() or None
    raw_reset = payload.get("resetSession")
    if isinstance(raw_reset, str):
        norm_reset = raw_reset.strip().lower()
        reset_opt = True if norm_reset in ("1", "true", "yes") else (False if norm_reset in ("0", "false", "no") else None)
    elif raw_reset is None:
        reset_opt = None
    else:
        reset_opt = bool(raw_reset)

    status_code, body = await delete_room_messages_and_context(
        room_id=room_id,
        message_id=parsed_id,
        message_ids=parsed_ids or None,
        group_id=group_id,
        reset_session=reset_opt,
    )
    return web.json_response(body, status=status_code)
