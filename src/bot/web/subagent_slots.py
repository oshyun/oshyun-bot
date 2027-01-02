"""web_subagent_slots — 하위 작업 사전 예약 슬롯 취소·취소 턴 확정·오케스트레이터 메모리 기록 모듈."""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any, Callable

import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.web.runtime_state import (
    _get_mod_attr,
    broadcast_ws_json,
    clear_room_live_runtime,
    poke_master_supervisor,
)


def _extract_existing_slot_meta(current_chat_db: Any, slot_msg_id: int | None) -> dict[str, Any]:
    """기존 사전 슬롯 메시지에서 groupId·agentName·spawnedAt 메타데이터를 안전하게 추출한다."""
    meta: dict[str, Any] = {"groupId": None, "agentName": None, "spawnedAt": None}
    if not (isinstance(slot_msg_id, int) and slot_msg_id > 0 and current_chat_db and hasattr(current_chat_db, "get_message")):
        return meta
    try:
        row = current_chat_db.get_message(slot_msg_id)
    except Exception:
        return meta
    if not isinstance(row, dict):
        return meta
    if row.get("groupId"):
        meta["groupId"] = row["groupId"]
    prev_steps = row.get("steps")
    if isinstance(prev_steps, list):
        for s in prev_steps:
            if isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass"):
                if s.get("agentName"):
                    meta["agentName"] = s["agentName"]
                if s.get("spawnedAt") is not None:
                    meta["spawnedAt"] = s["spawnedAt"]
                break
    return meta


def cancel_slot_message_for_task(
    task_id: str,
    room_id: str,
    reason: str = "사용자에 의해 취소되었습니다.",
    *,
    status: str = "cancelled",
    notify_batch: bool = True,
) -> None:
    """하위 작업의 태스크 원장 및 발주처 슬롯 메시지(Pattern E)를 즉시 취소/전환 상태로 영속화한다."""
    if not task_id:
        return
    _rec = master_tasks.get_task(task_id) or {}
    already_same_aborted = isinstance(_rec, dict) and _rec.get("status") == status
    _now_done = time.time()
    is_superseded = (status == "superseded")
    _slot_id = _rec.get("slotMsgId")
    if isinstance(_slot_id, int) and _slot_id > 0:
        try:
            ar_mod = sys.modules.get("bot.web.agent_reporting")
            ar_chat_db = getattr(ar_mod, "chat_db", chat_db) if ar_mod is not None else chat_db
            current_chat_db = ar_chat_db if ar_chat_db is not chat_db else _get_mod_attr("chat_db", chat_db)
            if current_chat_db and hasattr(current_chat_db, "update_message"):
                prev_meta = _extract_existing_slot_meta(current_chat_db, _slot_id)
                cancel_step: dict[str, Any] = {
                    "kind": "subagent_bypass",
                    "tool": "bypass",
                    "title": str(_rec.get("title") or room_id),
                    "roomId": room_id,
                    "taskId": task_id,
                    "status": status,
                    "reason": reason,
                    "bypassedFromRoomId": room_id,
                    "completedAt": _now_done,
                }
                if prev_meta["agentName"]:
                    cancel_step["agentName"] = prev_meta["agentName"]
                if prev_meta["spawnedAt"] is not None:
                    cancel_step["spawnedAt"] = prev_meta["spawnedAt"]
                _cancel_steps = [cancel_step]
                slot_txt = (
                    f"**[{_rec.get('title') or room_id}]** 후속 지시(steer)로 방향 전환되었습니다."
                    if is_superseded
                    else f"🛑 **[{_rec.get('title') or room_id}]** 하위 작업이 취소되었습니다."
                )
                current_chat_db.update_message(
                    _slot_id,
                    text=slot_txt,
                    steps=_cancel_steps,
                    created_at=_now_done,
                    update_preview=False,
                )
        except Exception as slot_err:
            logger.debug("[subagent_slots] 슬롯 메시지(%s) 취소 갱신 경고 (task=%s): %s", _slot_id, task_id, slot_err)
    task_fields: dict[str, Any] = {
        "status": status,
        "user_confirmed": True,
        "reviewed": True,
        "reviewedAt": _now_done,
        "finishedAt": _now_done,
        "error": reason[:400],
    }
    if not is_superseded:
        task_fields["user_cancelled"] = True
    master_tasks.update_task(task_id, **task_fields)
    for aid_cand in {_rec.get("parentAgentId"), _rec.get("originRoomId")}:
        if isinstance(aid_cand, str) and aid_cand.strip():
            try:
                master_memory.reconcile_task_statuses(
                    agent_id=master_memory.normalize_agent_id(aid_cand.strip())
                )
            except Exception as mem_err:
                logger.debug("[subagent_slots] 메모리 상태 정합화 생략 (agent=%s, task=%s): %s", aid_cand, task_id, mem_err)
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    if current_chat_db and hasattr(current_chat_db, "update_room_status"):
        try:
            room_st = "completed" if is_superseded else "failed"
            current_chat_db.update_room_status(room_id, room_st, active_job_id=None, run_updated_at=_now_done)
        except Exception as st_err:
            logger.debug("[subagent_slots] 방(%s) 취소 상태 DB 갱신 경고: %s", room_id, st_err)
    batch_id = str(_rec.get("batchId") or "").strip()
    if notify_batch and batch_id and not already_same_aborted:
        try:
            from bot.web.fanout_coordinator import on_batch_child_completed

            coro = on_batch_child_completed(
                batch_id=batch_id,
                task_id=task_id,
                room_id=room_id,
                room_title=str(_rec.get("title") or room_id),
                status=status,
                is_success=False,
                result_text="",
                error_text=reason,
            )
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(coro)
            except RuntimeError:
                coro.close()
                master_tasks.record_batch_task_result(
                    batch_id,
                    task_id=task_id,
                    room_id=room_id,
                    room_title=str(_rec.get("title") or room_id),
                    status=status,
                    is_success=False,
                    result_text="",
                    error_text=reason,
                )
        except Exception as batch_err:
            logger.debug("[agent_reporting] 취소 배치 동기화 경고 (task=%s): %s", task_id, batch_err)
    poke_master_supervisor()


async def finalize_cancelled_watch_turn(
    *,
    room_id: str | None,
    room_key: str,
    job_id: str,
    msg_id: int | None,
    user_msg_id: int | None = None,
    task_id: str | None,
    channel: str,
    is_orchestrator: bool,
    is_steer_interrupt: bool = False,
    stream_text: str = "",
    steps: list[dict[str, Any]] | None = None,
    model: str | None = None,
    effort: str | None = None,
    on_complete: Callable[[dict[str, Any]], Any] | None = None,
    current_broadcast: Callable[[dict[str, Any]], Any] | None = None,
    current_chat_db: Any = None,
    remove_job_fn: Callable[[str], Any] | None = None,
    temp_paths: tuple[str, ...] = (),
) -> None:
    """실행 중 취소(또는 steer 중단)된 턴의 DB·작업원장·브로드캐스트 정리를 일원화한다."""
    db = current_chat_db or _get_mod_attr("chat_db", chat_db)
    bcast = current_broadcast or _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    # 취소 상태 브로드캐스트(status/activeRuns 포함) 전에 런타임 실행 상태를 먼저 비운다.
    ar_mod = sys.modules.get("bot.web.agent_reporting")
    clear_fn = getattr(ar_mod, "clear_room_live_runtime", clear_room_live_runtime) if ar_mod is not None else clear_room_live_runtime
    if job_id:
        try:
            clear_fn(room_key, job_id=job_id)
        except TypeError:
            clear_fn(room_key)
    else:
        clear_fn(room_key)
    cancel_status = "superseded" if is_steer_interrupt else "cancelled"
    cancel_reason = (
        "후속 지시(steer)로 방향 전환되었습니다."
        if is_steer_interrupt
        else "작업이 취소되었습니다."
    )
    from bot.web.agent_reporting import _finalize_orchestrator_completion
    try:
        try:
            await _finalize_orchestrator_completion(
                room_id=room_key,
                task_id=task_id,
                channel=channel,
                is_orchestrator=is_orchestrator,
                is_success=False,
                result_text=cancel_reason,
                status=cancel_status,
                error_text=cancel_reason,
                on_complete=on_complete,
            )
        except Exception as fin_err:
            logger.warning("[subagent_slots] 취소 완료 훅 처리 오류 (room=%s, task=%s): %s", room_key, task_id, fin_err)
        poke_master_supervisor()

        curr_txt = str(stream_text or "").strip()
        suffix = (
            "후속 지시(steer)로 방향이 전환되었습니다."
            if is_steer_interrupt
            else "🛑 사용자에 의해 실행이 중단되었습니다."
        )
        cancel_txt = f"{curr_txt}\n\n{suffix}" if curr_txt else suffix
        cancel_ts = time.time()
        step_list = list(steps or [])

        if msg_id and db:
            try:
                db.update_message(
                    msg_id,
                    text=cancel_txt,
                    steps=step_list,
                    created_at=cancel_ts,
                    update_preview=True,
                )
            except Exception as db_err:
                logger.debug("[agent_reporting] 취소 메시지 DB 갱신 경고 (%s): %s", msg_id, db_err)

        if bcast:
            payload: dict[str, Any] = {
                "type": "cancelled",
                "jobId": job_id,
                "msgId": msg_id,
                "userMsgId": user_msg_id,
                "roomId": room_id if room_id is not None else room_key,
                "text": cancel_txt,
                "steps": step_list,
                "model": model,
                "effort": effort,
                "createdAt": cancel_ts,
                "steered": is_steer_interrupt,
            }
            if task_id:
                payload["taskId"] = task_id
            try:
                await bcast(payload)
                build_status_fn = _get_mod_attr("build_status_payload", None)
                if build_status_fn:
                    await bcast(build_status_fn())
            except Exception as bcast_err:
                logger.debug("[subagent_slots] 취소 이벤트 브로드캐스트 경고 (room=%s): %s", room_key, bcast_err)
    finally:
        if remove_job_fn is not None and job_id:
            try:
                remove_job_fn(job_id)
            except Exception as rm_err:
                logger.debug("[subagent_slots] 취소 job(%s) 제거 경고: %s", job_id, rm_err)
        from bot.web.jobs import remove_job_files
        remove_job_files(*temp_paths)


def record_orchestrator_memory_if_needed(
    *,
    room_id: str,
    user_text: str,
    reply_text: str | None,
    channel: str,
    task_id: str | None,
    resolved_session_id: str | None,
    delegated_rooms: list[Any] | None = None,
) -> None:
    """오케스트레이터 턴 완료 시 마스터 4계층 메모리 기록 및 세션 체크포인트를 안전하게 수행한다."""
    if not reply_text or reply_text.startswith("⚠️"):
        return
    try:
        orch_agent = master_memory.normalize_agent_id(room_id)
        master_memory.record_orchestrator_turn_memory(
            user_text=user_text,
            reply_text=reply_text,
            channel=channel,
            task_id=task_id or "",
            room_id=room_id,
            agent_id=orch_agent,
            delegated_rooms=delegated_rooms,
        )
        if resolved_session_id:
            master_memory.commit_memory_prompt_checkpoint(resolved_session_id, agent_id=orch_agent)
    except Exception as mem_err:
        logger.debug("[subagent_slots] 오케스트레이터 메모리 기록 생략 (room=%s): %s", room_id, mem_err)


