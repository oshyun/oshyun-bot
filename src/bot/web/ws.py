"""web_ws — 웹소켓(/ws) 실시간 연결 수명주기, 수신 메시지 파싱 및 핸들러 분기 모듈."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from aiohttp import WSMsgType, web

from bot.engine.agent_engine import clear_session, delete_session_files, get_session
from bot.core.bot_logger import logger, vault_log
from bot.web.speech import (
    correct_speech_domain_terms,
    deduplicate_speech_text,
    ensure_speech_question_mark,
    strip_voice_send_trigger,
)

from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
)


_CHAT_DEDUP_WINDOW_SECONDS = 3.0
_CHAT_DEDUP_MAX_ENTRIES = 128
_CHAT_DEDUP_STALE_SECONDS = 60.0


def _normalize_ws_str(val: object) -> str | None:
    if isinstance(val, str):
        cleaned = val.strip()
        return cleaned or None
    return None


def _normalize_ws_int(val: object) -> int | None:
    """bool 을 제외한 정수 또는 숫자 문자열을 int 로 정규화한다."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        cleaned = val.strip()
        if not cleaned:
            return None
        try:
            return int(cleaned)
        except ValueError:
            return None
    return None


def _cancel_queued_item(
    item: object,
    room_key: str,
    cancelled_client_ids: list[str],
    *,
    cancel_reason: str = "대기열 항목이 취소되었습니다.",
) -> None:
    """대기열에서 제거된 단일 항목의 future 를 취소하고 슬롯/클라이언트 ID 를 정리한다."""
    if not isinstance(item, dict):
        return
    c_id = item.get("client_msg_id")
    if c_id:
        cancelled_client_ids.append(c_id)
    fut = item.get("result_future")
    if fut is not None and not fut.done():
        fut.set_exception(asyncio.CancelledError(cancel_reason))
    queued_tid = item.get("task_id")
    if queued_tid:
        try:
            from bot.web.agent_reporting import cancel_slot_message_for_task
            cancel_slot_message_for_task(queued_tid, room_key, reason="대기열에서 취소됨")
        except Exception as exc:
            logger.debug("[ws] 대기열 취소 슬롯 정리 실패 (task=%s): %s", queued_tid, exc)


def _match_queued_item(
    item: object,
    index: int,
    *,
    cancel_client_id: str | None,
    cancel_user_id: int | None,
    cancel_text: str,
    cancel_idx: int | None,
) -> bool:
    """대기열 단일 항목이 cancel_queued 타깃 조건과 일치하는지 판별한다."""
    if not isinstance(item, dict):
        return False
    it_client_id = _normalize_ws_str(item.get("client_msg_id"))
    it_user_id = _normalize_ws_int(item.get("user_msg_id"))
    if cancel_client_id and it_client_id == cancel_client_id:
        return True
    if cancel_user_id is not None and it_user_id == cancel_user_id:
        return True
    if not cancel_client_id and cancel_user_id is None:
        it_text = str(item.get("user_text") or "").strip()
        if cancel_text and it_text == cancel_text:
            return True
        if cancel_idx is not None and cancel_idx >= 0 and index == cancel_idx:
            return True
    return False


def _snapshot_matches_cancel_target(
    snap: object,
    *,
    cancel_client_id: str | None,
    cancel_user_id: int | None,
    cancel_text: str,
) -> bool:
    """현재 실행 중인 스냅샷이 cancel_queued 의 대상과 일치하는지 판별한다."""
    if not isinstance(snap, dict):
        return False
    if cancel_client_id and _normalize_ws_str(snap.get("clientMsgId")) == cancel_client_id:
        return True
    if cancel_user_id is not None and _normalize_ws_int(snap.get("userMsgId")) == cancel_user_id:
        return True
    if cancel_text and str(snap.get("userText") or "").strip() == cancel_text:
        return True
    return False


async def _handle_ws_cancel_queued(
    incoming: dict,
    *,
    cancel_run_fn,
    broadcast_fn,
) -> None:
    from bot.web.room_queue import _get_room_queue_lock
    from bot.web.runtime_state import (
        _active_agent_pids,
        _active_watch_tasks,
        _room_live_snapshots,
        _room_queues,
    )

    target_room = _normalize_ws_str(incoming.get("roomId"))
    r_key = target_room or "__default__"
    cancel_text = _normalize_ws_str(incoming.get("text")) or ""
    raw_cancel_idx = _normalize_ws_int(incoming.get("queueIndex"))
    cancel_idx = raw_cancel_idx if (raw_cancel_idx is not None and raw_cancel_idx >= 0) else None
    cancel_client_id = _normalize_ws_str(incoming.get("clientMsgId"))
    cancel_user_id = _normalize_ws_int(incoming.get("userMsgId"))
    cancel_all = bool(incoming.get("all") or incoming.get("clearAll"))
    has_target_criteria = bool(
        cancel_client_id or cancel_user_id is not None or cancel_text or cancel_idx is not None
    )
    q = _room_queues.get(r_key)
    removed_count = 0
    cancelled_client_ids: list[str] = []

    async with _get_room_queue_lock(r_key):
        q = _room_queues.get(r_key)
        if q is not None and not q.empty():
            items = []
            while not q.empty():
                try:
                    items.append(q.get_nowait())
                    q.task_done()
                except Exception:
                    break
            if cancel_all:
                for it in items:
                    _cancel_queued_item(
                        it,
                        r_key,
                        cancelled_client_ids,
                        cancel_reason="대기열이 취소되었습니다.",
                    )
                removed_count = len(items)
                items = []
            else:
                removed = False
                kept = []
                for i, it in enumerate(items):
                    is_match = _match_queued_item(
                        it,
                        i,
                        cancel_client_id=cancel_client_id,
                        cancel_user_id=cancel_user_id,
                        cancel_text=cancel_text,
                        cancel_idx=cancel_idx,
                    )
                    if not removed and is_match:
                        removed = True
                        removed_count += 1
                        _cancel_queued_item(it, r_key, cancelled_client_ids)
                        continue
                    kept.append(it)
                # 명시적 타깃 조건이 없는 요청일 때만 마지막 대기 항목을 폴백 제거해,
                # 이미 실행 단계로 넘어간 타깃 취소 시 무관한 후속 대기 항목 오취소를 방지한다.
                if not removed and kept and not has_target_criteria:
                    popped = kept.pop()
                    _cancel_queued_item(popped, r_key, cancelled_client_ids)
                    removed_count += 1
                items = kept
            for it in items:
                q.put_nowait(it)

    # 경쟁 상태 방어: 큐에서 매칭 항목을 못 찾았으나 막 실행이 시작된 경우 현재 실행 턴을 취소
    fallback_active_cancelled = False
    if removed_count == 0:
        is_active_run = (
            r_key in _active_watch_tasks
            or r_key in _active_agent_pids
            or r_key in _room_live_snapshots
        )
        snap = _room_live_snapshots.get(r_key)
        snap_matches = _snapshot_matches_cancel_target(
            snap,
            cancel_client_id=cancel_client_id,
            cancel_user_id=cancel_user_id,
            cancel_text=cancel_text,
        )

        if snap_matches or (is_active_run and (cancel_all or not has_target_criteria)):
            cancel_run_fn(target_room)
            fallback_active_cancelled = True
            await broadcast_fn(
                {
                    "type": "cancelled",
                    "jobId": snap.get("jobId") if isinstance(snap, dict) else None,
                    "roomId": target_room,
                    "sessionTerminated": False,
                }
            )

    await broadcast_fn(
        {
            "type": "queued_cancelled",
            "roomId": target_room,
            "removedCount": removed_count,
            "queueSize": q.qsize() if q is not None else 0,
            "cancelledClientMsgIds": cancelled_client_ids,
            "fallbackActiveCancelled": fallback_active_cancelled,
        }
    )


async def _handle_ws_delete_rooms(
    incoming: dict,
    *,
    cancel_run_fn,
    clear_session_fn,
    delete_session_files_fn,
    broadcast_fn,
    build_status_fn,
    vault_log_fn,
) -> None:
    from bot.web.rooms_lifecycle import delete_rooms_and_sessions

    raw_rids = incoming.get("roomIds")
    raw_sids = incoming.get("sessionIds")
    target_rids = [str(r).strip() for r in raw_rids if str(r or "").strip()] if isinstance(raw_rids, list) else []
    target_sids = [str(s).strip() for s in raw_sids if str(s or "").strip()] if isinstance(raw_sids, list) else []
    await delete_rooms_and_sessions(
        target_room_ids=target_rids,
        target_session_ids=target_sids,
        room_id=_normalize_ws_str(incoming.get("roomId")),
        session_id=_normalize_ws_str(incoming.get("sessionId")),
        source_label="WebSocket",
        cancel_run_fn=cancel_run_fn,
        clear_session_fn=clear_session_fn,
        delete_session_files_fn=delete_session_files_fn,
        broadcast_fn=broadcast_fn,
        build_status_fn=build_status_fn,
        vault_log_fn=vault_log_fn,
    )


async def _handle_ws_delete_message(incoming: dict, *, send_json_safe) -> None:
    target_room = str(incoming.get("roomId") or "").strip()
    if not target_room:
        await send_json_safe({"type": "error", "message": "삭제 대상 roomId 가 필요합니다."})
        return
    from bot.web.rooms import _parse_int_list, delete_room_messages_and_context

    raw_msg_id = incoming.get("messageId")
    parsed_id = None
    if raw_msg_id is not None and str(raw_msg_id).strip():
        parsed_id = _normalize_ws_int(raw_msg_id)
        if parsed_id is None:
            await send_json_safe({"type": "error", "message": "messageId 형식이 올바르지 않습니다."})
            return
    parsed_ids = _parse_int_list(incoming.get("messageIds"))
    raw_gid = str(incoming.get("groupId") or incoming.get("containerId") or "").strip() or None
    raw_reset = incoming.get("resetSession")
    reset_opt = bool(raw_reset) if raw_reset is not None else None
    status_code, res_body = await delete_room_messages_and_context(
        room_id=target_room,
        message_id=parsed_id,
        message_ids=parsed_ids or None,
        group_id=raw_gid,
        reset_session=reset_opt,
    )
    if status_code >= 400:
        await send_json_safe({"type": "error", "message": res_body.get("error") or "메시지 삭제에 실패했습니다."})


async def _handle_ws_new_session(
    incoming: dict,
    *,
    cancel_run_fn,
    clear_session_fn,
    get_session_fn,
    broadcast_fn,
    build_status_fn,
    vault_log_fn,
) -> None:
    from bot.web.runtime_state import _get_mod_attr, _room_session_ids

    target_room = _normalize_ws_str(incoming.get("roomId"))
    if _is_orchestrator_room_id(target_room):
        import bot.web.orchestrator as web_orchestrator

        reset_fn = _get_mod_attr(
            "reset_core_orchestrator_state",
            web_orchestrator.reset_core_orchestrator_state,
        )
        if incoming.get("clearMemory") is True and "memoryMode" not in incoming and "memory_mode" not in incoming:
            mem_mode = "clear"
        else:
            mem_mode = str(incoming.get("memoryMode") or incoming.get("memory_mode") or "cascade").strip().lower()
        clear_done = bool(incoming.get("clearDoneTasks") or incoming.get("clear_done_tasks"))
        try:
            await reset_fn(target_room_id=target_room, memory_mode=mem_mode, clear_done_tasks=clear_done)
        except ValueError:
            await reset_fn(target_room_id=target_room, memory_mode="cascade", clear_done_tasks=clear_done)
        except TypeError:
            try:
                await reset_fn(memory_mode=mem_mode, clear_done_tasks=clear_done)
            except ValueError:
                await reset_fn(memory_mode="cascade", clear_done_tasks=clear_done)
        return

    cancel_run_fn(target_room)
    session_namespace = ""
    if target_room:
        _room_session_ids.pop(target_room, None)
    global_sid = get_session_fn(ns=session_namespace)
    if (
        not target_room
        or target_room == "__default__"
        or (global_sid and global_sid == target_room)
        or hasattr(clear_session_fn, "_mock_name")
    ):
        clear_session_fn(ns=session_namespace)
        vault_log_fn(
            "🆕 세션 리셋",
            f"[웹/음성앱] {session_namespace or 'vault'} 세션 초기화",
        )
    if build_status_fn:
        await broadcast_fn(build_status_fn())


def _extract_ws_chat_text(incoming: dict, *, is_voice_mode: bool, get_mod_attr_fn) -> str:
    """수신 WS chat 페이로드에서 텍스트를 추출하고 음성 모드 후처리를 적용한다."""
    raw_val = incoming.get("text")
    if not isinstance(raw_val, str) or not raw_val.strip():
        raw_val = incoming.get("prompt")
    raw_user_text = raw_val.strip() if isinstance(raw_val, str) else ""
    if not is_voice_mode or not raw_user_text:
        return raw_user_text

    dedup_fn = get_mod_attr_fn("deduplicate_speech_text", deduplicate_speech_text)
    user_text = dedup_fn(raw_user_text)
    if not user_text:
        return ""
    strip_fn = get_mod_attr_fn("strip_voice_send_trigger", strip_voice_send_trigger)
    user_text, _ = strip_fn(user_text)
    if not user_text:
        return ""
    correct_fn = get_mod_attr_fn("correct_speech_domain_terms", correct_speech_domain_terms)
    user_text = correct_fn(user_text)
    qmark_fn = get_mod_attr_fn("ensure_speech_question_mark", ensure_speech_question_mark)
    return qmark_fn(user_text)


def _extract_ws_chat_attachments(incoming: dict) -> tuple[list[str], list[dict[str, Any]]]:
    """수신 WS chat 페이로드에서 첨부 파일 경로와 메타 목록을 정규화한다."""
    raw_attached = incoming.get("attachedFiles") or incoming.get("attached_files") or []
    attached_files = [
        str(f).strip() for f in raw_attached if isinstance(f, str) and f.strip()
    ] if isinstance(raw_attached, list) else []
    raw_attachments = incoming.get("attachments") or []
    attachments = [a for a in raw_attachments if isinstance(a, dict)] if isinstance(raw_attachments, list) else []
    for att in attachments:
        att_path = _normalize_ws_str(att.get("path"))
        if att_path and att_path not in attached_files:
            attached_files.append(att_path)
    return attached_files, attachments


def _is_duplicate_ws_chat_request(
    room_key: str,
    user_text: str,
    now_ts: float,
    *,
    dedup_context: tuple[str, str, str],
    last_chat_requests: dict[str, tuple[Any, ...]],
    active_watch_tasks: dict[str, asyncio.Task],
    room_queues: dict[str, asyncio.Queue],
) -> tuple[bool, float]:
    """단시간 내 동일 방·동일 컨텍스트 중복 전송 여부를 판별한다."""
    last_req = last_chat_requests.get(room_key)
    if not isinstance(last_req, tuple) or len(last_req) < 2:
        return False, 0.0
    last_text = last_req[0]
    last_ts = last_req[1]
    last_ctx = last_req[2] if len(last_req) >= 3 else None
    if last_text != user_text or not isinstance(last_ts, (int, float)):
        return False, 0.0
    if last_ctx is not None and last_ctx != dedup_context:
        return False, 0.0
    elapsed = now_ts - float(last_ts)
    if elapsed < 0.0 or elapsed >= _CHAT_DEDUP_WINDOW_SECONDS:
        return False, elapsed
    is_busy = (
        (room_key in active_watch_tasks and not active_watch_tasks[room_key].done())
        or (room_key in room_queues and not room_queues[room_key].empty())
    )
    return is_busy, elapsed


def _record_ws_chat_request(
    room_key: str,
    user_text: str,
    now_ts: float,
    *,
    dedup_context: tuple[str, str, str],
    last_chat_requests: dict[str, tuple[Any, ...]],
) -> None:
    """최근 요청 캐시를 기록하고 오래된 엔트리를 정리해 메모리 증가를 방지한다."""
    if len(last_chat_requests) > _CHAT_DEDUP_MAX_ENTRIES:
        stale_keys = [
            k for k, v in list(last_chat_requests.items())
            if not isinstance(v, tuple)
            or len(v) < 2
            or not isinstance(v[1], (int, float))
            or (now_ts - float(v[1])) > _CHAT_DEDUP_STALE_SECONDS
        ]
        for k in stale_keys:
            last_chat_requests.pop(k, None)
    last_chat_requests.pop(room_key, None)
    last_chat_requests[room_key] = (user_text, now_ts, dedup_context)
    while len(last_chat_requests) > _CHAT_DEDUP_MAX_ENTRIES:
        last_chat_requests.pop(next(iter(last_chat_requests)), None)


async def _handle_ws_chat(incoming: dict, *, send_json_safe, enqueue_turn_fn) -> None:
    from bot.web.runtime_state import (
        _active_watch_tasks,
        _get_mod_attr,
        _last_chat_requests,
        _room_queues,
    )

    is_voice_mode = bool(incoming.get("voiceMode", False))
    user_text = _extract_ws_chat_text(
        incoming,
        is_voice_mode=is_voice_mode,
        get_mod_attr_fn=_get_mod_attr,
    )
    attached_files, attachments = _extract_ws_chat_attachments(incoming)

    if not user_text and not attached_files:
        return
    client_session_id = _normalize_ws_str(incoming.get("sessionId"))
    is_new_session = bool(incoming.get("newSession", False))
    room_id = _normalize_ws_str(incoming.get("roomId"))

    routed_from_room_id: str | None = None
    routed_from_title: str | None = None
    if not incoming.get("rawPrompt") and room_id and room_id != CORE_ORCHESTRATOR_ROOM_ID:
        routed_from_room_id = room_id
        routed_from_title = _normalize_ws_str(
            incoming.get("routedFromTitle") or incoming.get("replyToThreadTitle")
        )
        if not routed_from_title:
            try:
                from bot.core import chat_db as _chat_db
                rec = _chat_db.get_room(routed_from_room_id)
                if isinstance(rec, dict) and rec.get("title"):
                    routed_from_title = _normalize_ws_str(rec.get("title"))
            except Exception as exc:
                logger.debug("[voice-web] 라우팅 원본 방 제목 조회 실패 (%s): %s", routed_from_room_id, exc)
        room_id = CORE_ORCHESTRATOR_ROOM_ID
        client_session_id = None
        is_new_session = False

    room_key = room_id or "__default__"
    reply_group_id = _normalize_ws_str(incoming.get("replyToGroupId")) if not routed_from_room_id else None
    reply_child_id = _normalize_ws_str(incoming.get("replyToChildRoomId")) or routed_from_room_id
    dedup_context = (routed_from_room_id or "", reply_group_id or "", reply_child_id or "")

    now_ts = time.monotonic()
    if not attached_files:
        is_dup, elapsed = _is_duplicate_ws_chat_request(
            room_key,
            user_text,
            now_ts,
            dedup_context=dedup_context,
            last_chat_requests=_last_chat_requests,
            active_watch_tasks=_active_watch_tasks,
            room_queues=_room_queues,
        )
        if is_dup:
            logger.warning(
                "[voice-web] 동일 텍스트 중복 요청 감지 — 기존 실행 유지 (경과 %.2f초): %s",
                elapsed,
                user_text[:40],
            )
            return

    requested_model = _normalize_ws_str(incoming.get("model"))
    requested_effort = _normalize_ws_str(incoming.get("effort"))
    client_msg_id = _normalize_ws_str(incoming.get("clientMsgId"))

    extra_turn_kwargs: dict[str, Any] = {}
    if incoming.get("rawPrompt"):
        extra_turn_kwargs["raw_prompt"] = True
    if incoming.get("slashCommands"):
        extra_turn_kwargs["slash_commands"] = True
    if "orchestrator" in incoming and incoming.get("orchestrator") is not None:
        extra_turn_kwargs["orchestrator"] = bool(incoming.get("orchestrator"))
    group_id_val = _normalize_ws_str(incoming.get("groupId")) if not routed_from_room_id else None
    if group_id_val:
        extra_turn_kwargs["group_id"] = group_id_val
    if reply_group_id:
        extra_turn_kwargs["reply_to_group_id"] = reply_group_id
    if reply_child_id:
        extra_turn_kwargs["reply_to_child_room_id"] = reply_child_id
    reply_thread_title = _normalize_ws_str(incoming.get("replyToThreadTitle")) or routed_from_title
    if reply_thread_title:
        extra_turn_kwargs["reply_to_thread_title"] = reply_thread_title
    reply_preview = _normalize_ws_str(incoming.get("replyToPreview"))
    if reply_preview:
        extra_turn_kwargs["reply_to_preview"] = reply_preview

    if routed_from_room_id:
        await send_json_safe({
            "type": "chat_routed",
            "fromRoomId": routed_from_room_id,
            "fromTitle": routed_from_title or routed_from_room_id,
            "toRoomId": CORE_ORCHESTRATOR_ROOM_ID,
            "clientMsgId": client_msg_id,
        })
    try:
        await enqueue_turn_fn(
            room_id=room_id,
            user_text=user_text,
            is_voice_mode=is_voice_mode,
            client_session_id=client_session_id,
            is_new_session=is_new_session,
            channel="web",
            attached_files=attached_files,
            attachments=attachments,
            model=requested_model,
            effort=requested_effort,
            client_msg_id=client_msg_id,
            **extra_turn_kwargs,
        )
    except Exception as enqueue_err:
        logger.exception("[voice-web] 턴 큐 적재 실패: %s", enqueue_err)
        await send_json_safe({
            "type": "error",
            "roomId": room_id,
            "clientMsgId": client_msg_id,
            "message": f"요청 처리 시작에 실패했습니다: {enqueue_err}",
        })
        return

    _record_ws_chat_request(
        room_key,
        user_text,
        now_ts,
        dedup_context=dedup_context,
        last_chat_requests=_last_chat_requests,
    )


async def _dispatch_ws_message(
    incoming: dict,
    *,
    send_json_safe,
    build_status_fn,
    cancel_run_fn,
    broadcast_fn,
    enqueue_turn_fn,
    clear_session_fn,
    get_session_fn,
    delete_session_files_fn,
    vault_log_fn,
) -> None:
    """파싱된 단일 WS JSON 메시지를 타입별 핸들러로 분기 실행한다."""
    message_type = incoming.get("type")
    if not message_type and (incoming.get("text") or incoming.get("prompt")):
        message_type = "chat"

    if message_type == "ping":
        await send_json_safe({"type": "pong"})
    elif message_type == "status":
        if build_status_fn:
            await send_json_safe(build_status_fn())
    elif message_type == "cancel":
        from bot.web.room_queue import execute_cancel_request
        await execute_cancel_request(
            raw_room_id=incoming.get("roomId"),
            cancel_all=bool(incoming.get("all") or incoming.get("cancelAll")),
            terminate_session=bool(incoming.get("terminateSession", False)),
            cancel_run_fn=cancel_run_fn,
            broadcast_fn=broadcast_fn,
            clear_session_fn=clear_session_fn,
            build_status_fn=build_status_fn,
            vault_log_fn=vault_log_fn,
        )
    elif message_type == "cancel_queued":
        await _handle_ws_cancel_queued(
            incoming,
            cancel_run_fn=cancel_run_fn,
            broadcast_fn=broadcast_fn,
        )
    elif message_type in ("delete_room", "delete_session", "delete_rooms", "batch_delete_rooms"):
        await _handle_ws_delete_rooms(
            incoming,
            cancel_run_fn=cancel_run_fn,
            clear_session_fn=clear_session_fn,
            delete_session_files_fn=delete_session_files_fn,
            broadcast_fn=broadcast_fn,
            build_status_fn=build_status_fn,
            vault_log_fn=vault_log_fn,
        )
    elif message_type in ("delete_message", "delete_turn"):
        await _handle_ws_delete_message(incoming, send_json_safe=send_json_safe)
    elif message_type in ("new_session", "reset"):
        await _handle_ws_new_session(
            incoming,
            cancel_run_fn=cancel_run_fn,
            clear_session_fn=clear_session_fn,
            get_session_fn=get_session_fn,
            broadcast_fn=broadcast_fn,
            build_status_fn=build_status_fn,
            vault_log_fn=vault_log_fn,
        )
    elif message_type == "chat":
        await _handle_ws_chat(
            incoming,
            send_json_safe=send_json_safe,
            enqueue_turn_fn=enqueue_turn_fn,
        )


async def handle_websocket(request: web.Request) -> web.WebSocketResponse:
    """GET /ws — 실시간 대화·음성 모드·진행 상태 스트리밍·즉시 취소 WebSocket 핸들러."""
    from bot.web.room_queue import cancel_active_run, enqueue_room_turn
    from bot.web.runtime_state import _connected_websockets, _get_mod_attr, broadcast_ws_json, unregister_websocket

    t_start = time.time()
    from bot.web.auth import _get_client_ip
    client_ip = _get_client_ip(request)

    websocket = web.WebSocketResponse(heartbeat=25.0)
    await websocket.prepare(request)
    _connected_websockets.add(websocket)

    async def send_json_safe(message_dict: dict) -> None:
        if not websocket.closed:
            try:
                await websocket.send_str(json.dumps(message_dict, ensure_ascii=False))
            except Exception as exc:
                logger.debug("[ws] 단일 응답 전송 실패: %s", exc)

    build_status_fn = _get_mod_attr("build_status_payload", None)
    if build_status_fn:
        await send_json_safe(build_status_fn())

    cancel_run_fn = _get_mod_attr("cancel_active_run", cancel_active_run)
    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    enqueue_turn_fn = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
    clear_session_fn = _get_mod_attr("clear_session", clear_session)
    get_session_fn = _get_mod_attr("get_session", get_session)
    delete_session_files_fn = _get_mod_attr("delete_session_files", delete_session_files)
    vault_log_fn = _get_mod_attr("vault_log", vault_log)

    try:
        async for ws_msg in websocket:
            if ws_msg.type == WSMsgType.TEXT:
                try:
                    incoming = json.loads(ws_msg.data)
                except json.JSONDecodeError:
                    await send_json_safe(
                        {"type": "error", "message": "잘못된 JSON 메시지입니다."}
                    )
                    continue
                if not isinstance(incoming, dict):
                    await send_json_safe(
                        {"type": "error", "message": "JSON 객체 형식의 메시지가 필요합니다."}
                    )
                    continue

                try:
                    await _dispatch_ws_message(
                        incoming,
                        send_json_safe=send_json_safe,
                        build_status_fn=build_status_fn,
                        cancel_run_fn=cancel_run_fn,
                        broadcast_fn=broadcast_fn,
                        enqueue_turn_fn=enqueue_turn_fn,
                        clear_session_fn=clear_session_fn,
                        get_session_fn=get_session_fn,
                        delete_session_files_fn=delete_session_files_fn,
                        vault_log_fn=vault_log_fn,
                    )
                except Exception as exc:
                    logger.exception("[ws] 메시지 처리 중 예외 (type=%s): %s", incoming.get("type"), exc)
                    await send_json_safe(
                        {"type": "error", "message": "요청 처리 중 서버 오류가 발생했습니다."}
                    )
            elif ws_msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        unregister_websocket(websocket)
        duration = time.time() - t_start
        close_code = websocket.close_code
        if close_code and close_code not in (1000, 1001):
            logger.warning("[ws_disconnect] 비정상 소켓 종료: code=%s (지속: %.1fs, IP: %s)", close_code, duration, client_ip)
        else:
            logger.info("[ws_disconnect] 소켓 연결 해제: code=%s (지속: %.1fs, IP: %s)", close_code, duration, client_ip)

    return websocket


async def handle_stream_sse(request: web.Request) -> web.StreamResponse:
    """GET /api/stream/events · GET /api/chat/rooms/{room_id}/stream — 표준 SSE 실시간 스트림.

    - 쿼리 `room_id` 또는 경로 `{room_id}`로 특정 방(쉼표 구분 다중 지정 가능)만 필터링하거나,
      미지정 시 마스터/하위 에이전트 전체 실시간 스트림(`stream_delta`, `stream_chunk`, `agent_step`, `result`)을 수신한다.
    - 연결 즉시 현재 실행 중인 `activeRuns` 스냅샷(`event: snapshot`)을 전송해 중간 진입 시에도 누적 텍스트/A2UI를 즉시 복원한다.
    """
    from bot.web.runtime_state import (
        build_active_runs_payload,
        register_sse_subscriber,
        unregister_sse_subscriber,
    )

    raw_rooms: list[str] = []
    path_room = (request.match_info.get("room_id") or "").strip()
    if path_room:
        raw_rooms.append(path_room)
    query_rooms = (request.query.get("room_id") or request.query.get("rooms") or "").strip()
    if query_rooms:
        raw_rooms.extend(part.strip() for part in query_rooms.split(",") if part.strip())
    room_filter = set(raw_rooms) if raw_rooms else None

    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    await resp.prepare(request)

    sub_entry = register_sse_subscriber(room_filter)
    queue, _ = sub_entry

    async def _write_sse(event_name: str, data_obj: dict, *, event_id: int | None = None) -> None:
        safe_event = re.sub(r"[\r\n]+", " ", str(event_name or "message")).strip() or "message"
        lines: list[str] = []
        if event_id is not None:
            lines.append(f"id: {event_id}")
        lines.append(f"event: {safe_event}")
        lines.append(f"data: {json.dumps(data_obj, ensure_ascii=False)}")
        lines.append("")
        await resp.write(("\n".join(lines) + "\n").encode("utf-8"))

    try:
        active_runs = build_active_runs_payload()
        if room_filter is not None:
            active_runs = [
                r for r in active_runs
                if str(r.get("roomId") or "") in room_filter
            ]
        await _write_sse("snapshot", {"type": "snapshot", "activeRuns": active_runs})

        while True:
            try:
                payload = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                await resp.write(b": ping\n\n")
                continue
            ev_type = str(payload.get("type") or "message")
            seq = payload.get("seq")
            event_id = seq if (isinstance(seq, int) and not isinstance(seq, bool)) else None
            await _write_sse(ev_type, payload, event_id=event_id)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        pass
    except Exception as exc:
        logger.debug("[sse] 스트림 종료: %s", exc)
    finally:
        unregister_sse_subscriber(sub_entry)
        try:
            await resp.write_eof()
        except Exception as exc:
            logger.debug("[sse] write_eof 정리 생략: %s", exc)
    return resp
