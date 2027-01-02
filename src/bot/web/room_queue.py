"""web_room_queue — 대화방 FIFO 큐·워커 및 즉시 중단(취소) 처리 모듈.

enqueue_room_turn 이 룸 큐에 턴을 적재하고 run_room_worker 가 순차 소비하며,
cancel_active_run 이 진행 중 에이전트 프로세스(kill_job/killpg)와 대기열·스냅샷을
즉시 정리한다. 큐 적재와 소비·중단이 같은 런타임 상태를 다루므로 한 모듈로 묶는다.
web_runtime_state 의 mutable 전역을 참조만 하고 절대 재바인딩하지 않는다.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any
from collections.abc import Callable

from bot.engine.agent_engine import kill_job
from bot.core.bot_logger import logger
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL
import bot.master.master_tasks as master_tasks



from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _active_agent_pids,
    _active_watch_tasks,
    _get_mod_attr,
    _room_live_feeds,
    _room_live_snapshots,
    _room_queues,
    _room_session_ids,
    _room_workers,
    _steered_rooms,
    _user_cancelled_rooms,
    broadcast_ws_json,
    clear_room_live_runtime,
    is_shutting_down,
    mark_job_cancelled,
    poke_master_supervisor,
)

_room_queue_locks: dict[str, asyncio.Lock] = {}
_draining_watch_tasks: dict[str, asyncio.Task[Any]] = {}
_DRAINING_TASK_TIMEOUT_SECONDS = 2.0

_NEGATED_STEER_RE = re.compile(
    r"(?:취소|중단|멈추|바꾸|끄|정지)하지\s*말|don['’]?t\s+(?:stop|cancel|abort)|do\s+not\s+(?:stop|cancel|abort)",
    re.IGNORECASE,
)
_QUEUE_CUE_RE = re.compile(
    r"(?:끝나면|완료\s*(?:후|되면)|마무리\s*되면|이어서|다음으로|추가로|나중에|그\s*다음|대기열|afterwards?|after\s+that|when\s+done|once\s+finished|in\s+addition|\bqueue\b)",
    re.IGNORECASE,
)
_STEER_PREFIX_RE = re.compile(
    r"^\s*(?:아니[\s,!.]|잠깐|잠시만|스톱|멈춰|멈추고|중단|취소|그만|그거\s*말고|대신|방향\s*전환|선회|긴급|우선|지금\s*바로|stop\b|abort\b|cancel\b|wait[\s,!]|hold\s+on\b|instead\b|pivot\b|urgent\b|override\b|steer\b)",
    re.IGNORECASE,
)
_STEER_BODY_RE = re.compile(
    r"(?:방향\s*전환|방향전환|취소하고|중단하고|멈추고|그만하고|그거\s*말고|방금\s*거\s*말고|대신\s+[^\s]+|긴급\s*변경|지금\s*바로\s*바꿔)",
    re.IGNORECASE,
)


def _mark_room_failed_in_db(room_key: str) -> None:
    """오류/취소 종료 시 DB의 방 실행 상태를 failed 로 안전하게 정리한다."""
    try:
        import bot.core.chat_db as _chat_db_mod
        _cdb = _get_mod_attr("chat_db", _chat_db_mod)
        if _cdb and hasattr(_cdb, "update_room_status"):
            _cdb.update_room_status(room_key, "failed", active_job_id=None, run_updated_at=time.time())
    except Exception as exc:
        logger.debug("[room_queue] 방(%s) failed 상태 DB 갱신 경고: %s", room_key, exc)


def _track_draining_task(room_key: str, task: asyncio.Task[Any]) -> None:
    """취소 신호가 전달된 기존 watch 태스크가 정리를 마칠 때까지 새 턴 시작과 겹치지 않게 추적한다."""
    if task.done():
        return
    _draining_watch_tasks[room_key] = task

    def _on_done(done_task: asyncio.Task[Any], rk: str = room_key) -> None:
        if _draining_watch_tasks.get(rk) is done_task:
            _draining_watch_tasks.pop(rk, None)

    try:
        task.add_done_callback(_on_done)
    except Exception as exc:
        logger.debug("[room_queue] draining 태스크 콜백 등록 생략 (room=%s): %s", room_key, exc)


def _cancel_task_and_slot(
    task_id: str | None,
    room_key: str,
    *,
    reason: str,
    status: str = "cancelled",
) -> None:
    """태스크 원장과 발주처 슬롯 메시지를 취소/전환 상태로 안전하게 영속화한다."""
    if not task_id:
        return
    try:
        from bot.web.agent_reporting import cancel_slot_message_for_task

        if status == "cancelled":
            cancel_slot_message_for_task(task_id, room_key, reason=reason)
        else:
            cancel_slot_message_for_task(task_id, room_key, reason=reason, status=status)
    except Exception as exc:
        logger.debug("[room_queue] 슬롯 취소 폴백 -> master_tasks 직접 갱신 (task=%s): %s", task_id, exc)
        fields: dict[str, Any] = {
            "status": status,
            "user_confirmed": True,
            "reviewed": True,
            "error": reason,
            "finishedAt": time.time(),
        }
        if status != "superseded":
            fields["user_cancelled"] = True
        try:
            master_tasks.update_task(task_id, **fields)
        except Exception as task_exc:
            logger.debug("[room_queue] 태스크(%s) 상태 폴백 갱신 경고: %s", task_id, task_exc)


def _cleanup_orphan_web_jobs(
    room_key: str,
    *,
    kill_job_fn: Any,
    skip_pid: int | None = None,
    skip_task_id: str | None = None,
    reason: str = "사용자에 의해 작업이 취소되었습니다.",
    status: str = "cancelled",
) -> bool:
    """watch_task 가 없는 상태에서 web_jobs.json 에 남아있는 고아/재부착 직전 프로세스·슬롯을 정리한다."""
    cleaned = False
    try:
        from bot.web.job_recovery import _load_web_jobs, _remove_web_job

        load_jobs_fn = _get_mod_attr("_load_web_jobs", _load_web_jobs)
        remove_job_fn = _get_mod_attr("_remove_web_job", _remove_web_job)
        jobs_data = load_jobs_fn()
        if not isinstance(jobs_data, dict):
            return False
        for jid, jrec in list(jobs_data.items()):
            if not isinstance(jrec, dict):
                continue
            if str(jrec.get("room_id") or "").strip() != room_key:
                continue
            j_pid = jrec.get("pid")
            if j_pid and j_pid != skip_pid:
                kill_job_fn(j_pid)
                cleaned = True
            j_tid = jrec.get("task_id")
            if j_tid and j_tid != skip_task_id:
                _cancel_task_and_slot(str(j_tid), room_key, reason=reason, status=status)
            remove_job_fn(jid)
            cleaned = True
    except Exception as exc:
        logger.debug("[room_queue] 고아 web_jobs 정리 경고 (room=%s): %s", room_key, exc)
    return cleaned


def _get_room_queue_lock(room_key: str) -> asyncio.Lock:
    """방 단위 큐 적재/steer 직렬화를 위한 락을 반환한다."""
    lock = _room_queue_locks.get(room_key)
    if lock is None:
        if len(_room_queue_locks) > 512:
            idle = [k for k, lk in _room_queue_locks.items() if not lk.locked()]
            for k in idle[:256]:
                _room_queue_locks.pop(k, None)
        lock = asyncio.Lock()
        _room_queue_locks[room_key] = lock
    return lock


def classify_auto_delivery_mode(message: str) -> tuple[str, str]:
    """실행 중인 방에 대한 추가 지시 문구를 분석해 queue vs steer 를 자동 판별한다."""
    text = (message or "").strip()
    if not text:
        return "queue", "auto_empty_default_queue"
    if _NEGATED_STEER_RE.search(text):
        return "queue", "auto_negated_steer"
    if _QUEUE_CUE_RE.search(text):
        return "queue", "auto_queue_cue"
    if _STEER_PREFIX_RE.search(text) or _STEER_BODY_RE.search(text):
        return "steer", "auto_steer_cue"
    return "queue", "auto_default_queue"


def resolve_dispatch_delivery_mode(
    *,
    mode: str | None,
    message: str,
    is_busy: bool,
) -> tuple[str, str]:
    """요청 mode(auto|queue|steer)와 방 상태(유휴/실행중)를 바탕으로 최종 전달 방식을 결정한다."""
    norm_mode = (mode or "auto").strip().lower()
    if not is_busy:
        return "immediate", "room_idle"
    if norm_mode == "steer":
        return "steer", "explicit_steer"
    if norm_mode == "queue":
        return "queue", "explicit_queue"
    return classify_auto_delivery_mode(message)



def _cancel_active_turn_for_room(
    r_key: str,
    *,
    kill_job_fn: Any,
    clear_queue: bool = True,
    reason: str = "사용자에 의해 작업이 취소되었습니다.",
) -> bool:
    """단일 대화방의 실행 중 에이전트(및 선택적으로 대기열)를 중단하고 런타임·원장·고아 작업을 정리한다."""
    was_running = False
    if clear_queue:
        q = _room_queues.get(r_key)
        if q is not None:
            while not q.empty():
                try:
                    item = q.get_nowait()
                except asyncio.QueueEmpty:
                    break
                try:
                    fut = item.get("result_future") if isinstance(item, dict) else None
                    if fut is not None and not fut.done():
                        fut.set_exception(asyncio.CancelledError("작업이 취소되었습니다."))
                    queued_tid = item.get("task_id") if isinstance(item, dict) else None
                    if queued_tid:
                        _cancel_task_and_slot(str(queued_tid), r_key, reason="대기열에서 취소됨")
                    was_running = True
                finally:
                    q.task_done()

    snap = _room_live_snapshots.get(r_key)
    snap_tid = snap.get("taskId") if isinstance(snap, dict) else None
    snap_jid = str(snap.get("jobId") or "").strip() if isinstance(snap, dict) else ""
    if snap_tid:
        _cancel_task_and_slot(str(snap_tid), r_key, reason=reason)

    pid = _active_agent_pids.pop(r_key, None)
    if pid is not None:
        kill_job_fn(pid)
        was_running = True
    task = _active_watch_tasks.pop(r_key, None)
    has_live_task = task is not None and not task.done()
    if has_live_task:
        mark_job_cancelled(snap_jid or None, "user_cancel", room_key=r_key)
        _track_draining_task(r_key, task)
        task.cancel()
        was_running = True
    else:
        # 실행 중인 watch_task가 없으면 후속 새 턴을 오염시킬 수 있는 stale 취소 플래그를 남기지 않는다.
        _user_cancelled_rooms.discard(r_key)
    _room_live_feeds.pop(r_key, None)
    if _room_live_snapshots.pop(r_key, None) is not None:
        was_running = True

    if not has_live_task:
        _mark_room_failed_in_db(r_key)
        if _cleanup_orphan_web_jobs(
            r_key,
            kill_job_fn=kill_job_fn,
            skip_pid=pid,
            skip_task_id=str(snap_tid) if snap_tid else None,
            reason=reason,
            status="cancelled",
        ):
            was_running = True
    return was_running


def cancel_active_run(target_room_id: str | None = None) -> bool:
    """특정 대화방(또는 전체 대화방)의 진행 중 에이전트 프로세스 및 대기열을 즉시 중단한다."""
    was_running = False
    if target_room_id is not None:
        clean_target = str(target_room_id).strip() or "__default__"
        target_keys = [clean_target]
    else:
        target_keys = list(
            set(_active_watch_tasks.keys())
            | set(_active_agent_pids.keys())
            | set(_room_queues.keys())
            | set(_room_live_snapshots.keys())
        )
    kill_job_fn = _get_mod_attr("kill_job", kill_job)
    for r_key in target_keys:
        if _cancel_active_turn_for_room(r_key, kill_job_fn=kill_job_fn, clear_queue=True):
            was_running = True
    if was_running:
        poke_master_supervisor()
    return was_running


async def execute_cancel_request(
    *,
    raw_room_id: Any = None,
    cancel_all: bool = False,
    terminate_session: bool = False,
    cancel_run_fn: Callable[[str | None], Any] | None = None,
    broadcast_fn: Callable[[dict[str, Any]], Any] | None = None,
    clear_session_fn: Callable[..., Any] | None = None,
    build_status_fn: Callable[[], dict[str, Any]] | None = None,
    vault_log_fn: Callable[[str, str], Any] | None = None,
) -> dict[str, Any]:
    """WebSocket / REST 취소 요청의 공통 실행·세션정리·브로드캐스트 헬퍼."""
    from bot.engine.agent_engine import clear_session
    from bot.core.bot_logger import vault_log

    target_room = raw_room_id.strip() or None if isinstance(raw_room_id, str) else None
    cancel_target = None if cancel_all else (target_room or "__default__")

    active_cancel_fn = cancel_run_fn or _get_mod_attr("cancel_active_run", cancel_active_run)
    active_broadcast_fn = broadcast_fn or _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    active_clear_fn = clear_session_fn or _get_mod_attr("clear_session", clear_session)
    active_status_fn = build_status_fn or _get_mod_attr("build_status_payload", None)
    active_vlog_fn = vault_log_fn or _get_mod_attr("vault_log", vault_log)

    snap_key = cancel_target or "__default__"
    snap = _room_live_snapshots.get(snap_key) if cancel_target is not None else None
    had_live_task = bool(
        cancel_target is not None
        and snap_key in _active_watch_tasks
        and not _active_watch_tasks[snap_key].done()
    )
    was_running = bool(active_cancel_fn(cancel_target))

    if terminate_session:
        from bot.web.orchestrator_state import _is_orchestrator_room_id, _resolve_agent_reset_meta

        if target_room and _is_orchestrator_room_id(target_room):
            session_namespace, _, _ = _resolve_agent_reset_meta(target_room)
        else:
            session_namespace = ""
        active_clear_fn(ns=session_namespace)
        if target_room:
            _room_session_ids.pop(target_room, None)
        if active_vlog_fn:
            active_vlog_fn(
                "🛑 세션 종료",
                f"[음성/웹 대화 중단] roomId={target_room or '__default__'} 세션 강제 종료",
            )

    if active_broadcast_fn:
        await active_broadcast_fn(
            {
                "type": "cancelled",
                "jobId": snap.get("jobId") if isinstance(snap, dict) else None,
                "roomId": target_room,
                "sessionTerminated": terminate_session,
                "pendingFinalize": had_live_task,
            }
        )
        if not had_live_task and active_status_fn:
            await active_broadcast_fn(active_status_fn())

    return {
        "ok": True,
        "roomId": target_room,
        "cancelled": was_running,
        "sessionTerminated": terminate_session,
    }


def build_superseded_slot_fields(superseded_task_id: str | None) -> dict[str, Any]:
    """steer로 대체된 이전 태스크의 슬롯 메타데이터(supersededSlotMsgId/UiRoomId/Title)를 조립한다."""
    if not superseded_task_id:
        return {}
    fields: dict[str, Any] = {}
    try:
        rec = master_tasks.get_task(superseded_task_id)
    except Exception:
        rec = None
    if not isinstance(rec, dict):
        return fields
    s_slot_id = rec.get("slotMsgId")
    if isinstance(s_slot_id, int) and s_slot_id > 0:
        fields["supersededSlotMsgId"] = s_slot_id
    s_ui_room = rec.get("originRoomId") or rec.get("parentAgentId")
    if isinstance(s_ui_room, str) and s_ui_room.strip():
        fields["supersededUiRoomId"] = s_ui_room.strip()
    s_title = rec.get("title")
    if isinstance(s_title, str) and s_title.strip():
        fields["supersededTitle"] = s_title.strip()
    return fields


def interrupt_active_run_for_steer(
    target_room_id: str,
    *,
    reason: str = "후속 지시(steer)로 방향 전환됨",
) -> str | None:
    """대기열은 보존한 채 현재 실행 중인 턴만 중단(steer)하고 기존 taskId를 반환한다."""
    r_key = target_room_id or "__default__"

    snap = _room_live_snapshots.get(r_key)
    snap_tid = snap.get("taskId") if isinstance(snap, dict) else None
    snap_jid = str(snap.get("jobId") or "").strip() if isinstance(snap, dict) else ""
    if snap_tid:
        _cancel_task_and_slot(str(snap_tid), r_key, reason=reason, status="superseded")

    kill_job_fn = _get_mod_attr("kill_job", kill_job)
    pid = _active_agent_pids.pop(r_key, None)
    if pid is not None:
        kill_job_fn(pid)
    task = _active_watch_tasks.pop(r_key, None)
    has_live_task = task is not None and not task.done()
    if has_live_task:
        mark_job_cancelled(snap_jid or None, "steer", room_key=r_key)
        _track_draining_task(r_key, task)
        task.cancel()
    else:
        _steered_rooms.discard(r_key)
    _room_live_feeds.pop(r_key, None)
    _room_live_snapshots.pop(r_key, None)
    if not has_live_task:
        _cleanup_orphan_web_jobs(
            r_key,
            kill_job_fn=kill_job_fn,
            skip_pid=pid,
            skip_task_id=str(snap_tid) if snap_tid else None,
            reason=reason,
            status="superseded",
        )
    return snap_tid


async def _await_pending_room_task(r_key: str) -> None:
    """기존 실행 중이거나 취소 정리 중인 비-워커 watch 태스크가 종료될 때까지 안전하게 대기한다."""
    existing_watch = _active_watch_tasks.get(r_key)
    if existing_watch is not None and not existing_watch.done():
        try:
            await asyncio.shield(existing_watch)
        except asyncio.CancelledError:
            if not existing_watch.done() or is_shutting_down():
                raise
        except Exception as exc:
            logger.debug("[room_queue] 기존 watch 태스크 대기 중 예외 무시 (room=%s): %s", r_key, exc)

    draining = _draining_watch_tasks.get(r_key)
    if draining is not None:
        if draining.done():
            _draining_watch_tasks.pop(r_key, None)
            return
        try:
            await asyncio.wait_for(asyncio.shield(draining), timeout=_DRAINING_TASK_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            if not draining.done() or is_shutting_down():
                raise
        except asyncio.TimeoutError:
            logger.warning("[room_queue] 취소 정리 태스크 대기 타임아웃 (room=%s)", r_key)
        except Exception as exc:
            logger.debug("[room_queue] 취소 정리 태스크 예외 무시 (room=%s): %s", r_key, exc)
        finally:
            if _draining_watch_tasks.get(r_key) is draining and draining.done():
                _draining_watch_tasks.pop(r_key, None)


def _preempt_master_patrol_if_needed(room_key: str) -> None:
    """코어 방에 일반 요청 도착 시 대기·실행 중인 배경 점검(patrol)만 양보 취소하고 비-점검 대기열은 보존한다."""
    patrol_cancel_reason = "사용자 요청으로 배경 점검이 양보(취소)되었습니다."
    q_existing = _room_queues.get(room_key)
    if q_existing is not None and not q_existing.empty():
        preserved: list[Any] = []
        while not q_existing.empty():
            try:
                item_peek = q_existing.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if isinstance(item_peek, dict) and item_peek.get("channel") == MASTER_PATROL_CHANNEL:
                    p_fut = item_peek.get("result_future")
                    if p_fut is not None and not p_fut.done():
                        p_fut.set_exception(asyncio.CancelledError(patrol_cancel_reason))
                    p_tid = item_peek.get("task_id")
                    if p_tid:
                        _cancel_task_and_slot(str(p_tid), room_key, reason=patrol_cancel_reason)
                else:
                    preserved.append(item_peek)
            finally:
                q_existing.task_done()
        for p_item in preserved:
            q_existing.put_nowait(p_item)

    cur_snap = _room_live_snapshots.get(room_key)
    if isinstance(cur_snap, dict) and cur_snap.get("channel") == MASTER_PATROL_CHANNEL:
        logger.info("[orchestrator] 사용자 요청 도착 — 실행 중인 배경 정기 점검 턴을 즉시 양보(선점)합니다.")
        kill_job_fn = _get_mod_attr("kill_job", kill_job)
        if _cancel_active_turn_for_room(
            room_key,
            kill_job_fn=kill_job_fn,
            clear_queue=False,
            reason=patrol_cancel_reason,
        ):
            poke_master_supervisor()


async def run_room_worker(r_key: str) -> None:
    from bot.web.turn_execution import execute_chat_turn  # 순환 import 회피 지연 임포트
    """특정 대화방의 대기열(FIFO)에서 순차적으로 턴을 꺼내 실행한다."""
    q = _room_queues.get(r_key)
    if q is None:
        return
    try:
        while not is_shutting_down():
            await _await_pending_room_task(r_key)
            if is_shutting_down():
                break
            item = await q.get()
            fut: asyncio.Future | None = item.get("result_future")
            try:
                if _draining_watch_tasks.get(r_key) is not None:
                    await _await_pending_room_task(r_key)
                effective_is_new_session = bool(item.get("is_new_session", False))
                if effective_is_new_session and item.get("channel", "web") == "web" and r_key != "__default__":
                    try:
                        import bot.core.chat_db as _chat_db_mod
                        existing_msgs = _chat_db_mod.get_messages(r_key, limit=1)
                        if existing_msgs:
                            effective_is_new_session = False
                    except Exception as exc:
                        logger.debug("[room_queue] 기존 메시지 조회 생략 (room=%s): %s", r_key, exc)
                effective_session_id = None if effective_is_new_session else (
                    _room_session_ids.get(r_key) or item.get("client_session_id")
                )
                turn_task = asyncio.create_task(
                    execute_chat_turn(
                        item["user_text"],
                        item.get("is_voice_mode", False),
                        client_session_id=effective_session_id,
                        is_new_session=effective_is_new_session,
                        room_id=item.get("room_id"),
                        channel=item.get("channel", "web"),
                        attached_files=item.get("attached_files"),
                        attachments=item.get("attachments"),
                        model=item.get("model"),
                        effort=item.get("effort"),
                        task_id=item.get("task_id"),
                        user_msg_id=item.get("user_msg_id"),
                        client_msg_id=item.get("client_msg_id"),
                        raw_prompt=bool(item.get("raw_prompt", False)),
                        slash_commands=bool(item.get("slash_commands", False)),
                        orchestrator=item.get("orchestrator"),
                        group_id=item.get("group_id"),
                        reply_to_group_id=item.get("reply_to_group_id"),
                        reply_to_child_room_id=item.get("reply_to_child_room_id"),
                        reply_to_thread_title=item.get("reply_to_thread_title"),
                        reply_to_preview=item.get("reply_to_preview"),
                        on_complete=item.get("on_complete"),
                        user_created_at=item.get("queued_at"),
                    )
                )
                _active_watch_tasks[r_key] = turn_task
                try:
                    turn_result = await asyncio.shield(turn_task)
                    if fut is not None and not fut.done():
                        fut.set_result(turn_result)
                except asyncio.CancelledError:
                    if not turn_task.done():
                        # 워커 자체가 취소됨(종료/detach 등): 내부 턴에도 취소를 전파하고 워커를 종료한다.
                        turn_task.cancel()
                        try:
                            await turn_task
                        except (asyncio.CancelledError, Exception):
                            pass
                        if fut is not None and not fut.done():
                            fut.set_exception(asyncio.CancelledError("작업이 취소되었습니다."))
                        raise
                    if fut is not None and not fut.done():
                        fut.set_exception(asyncio.CancelledError("작업이 취소되었습니다."))
                    if is_shutting_down():
                        raise
                except Exception as turn_err:
                    logger.exception("[voice-web] 턴 실행 오류: %s", turn_err)
                    clear_room_live_runtime(r_key, task=turn_task)
                    _mark_room_failed_in_db(r_key)
                    try:
                        _bcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
                        if _bcast:
                            await _bcast({
                                "type": "error",
                                "roomId": item.get("room_id"),
                                "message": f"실행 중 오류가 발생했습니다: {turn_err}",
                            })
                            _status_fn = _get_mod_attr("build_status_payload", None)
                            if _status_fn:
                                await _bcast(_status_fn())
                    except Exception as bcast_err:
                        logger.debug("[room_queue] 오류 상태 브로드캐스트 경고 (room=%s): %s", r_key, bcast_err)
                    if fut is not None and not fut.done():
                        fut.set_exception(turn_err)
                finally:
                    clear_room_live_runtime(r_key, task=turn_task)
            finally:
                q.task_done()
    except asyncio.CancelledError:
        pass
    finally:
        if _room_workers.get(r_key) is asyncio.current_task():
            _room_workers.pop(r_key, None)

def is_room_busy(room_id: str | None) -> bool:
    """해당 대화방이 현재 턴을 실행 중이거나 대기열에 보류 중인 턴이 있는지 반환한다."""
    room_key = room_id or "__default__"
    task = _active_watch_tasks.get(room_key)
    q = _room_queues.get(room_key)
    return bool(
        (task is not None and not task.done())
        or (q is not None and not q.empty())
        or (room_key in _active_agent_pids)
        or (room_key in _room_live_snapshots)
    )

async def enqueue_room_turn(
    *,
    room_id: str | None,
    user_text: str,
    is_voice_mode: bool = False,
    client_session_id: str | None = None,
    is_new_session: bool = False,
    channel: str = "web",
    attached_files: list[str] | None = None,
    attachments: list[dict] | None = None,
    model: str | None = None,
    effort: str | None = None,
    result_future: asyncio.Future | None = None,
    task_id: str | None = None,
    user_msg_id: int | None = None,
    client_msg_id: str | None = None,
    raw_prompt: bool = False,
    slash_commands: bool = False,
    orchestrator: bool | None = None,
    group_id: str | None = None,
    reply_to_group_id: str | None = None,
    reply_to_child_room_id: str | None = None,
    reply_to_thread_title: str | None = None,
    reply_to_preview: str | None = None,
    on_complete: Callable[[dict[str, Any]], Any] | None = None,
    delivery_mode: str = "queue",
) -> dict[str, Any]:
    """대화방 큐에 새 턴을 적재(queue)하거나 현재 실행을 방향 전환(steer)한다."""
    room_key = room_id or "__default__"
    resolved_client_msg_id = (
        str(client_msg_id).strip()
        if (isinstance(client_msg_id, str) and client_msg_id.strip())
        else f"srv-{uuid.uuid4().hex[:12]}"
    )

    superseded_task_id: str | None = None
    try:
        from bot.web.idle_compact import cancel_idle_compact_for_room, record_room_activity
        cancel_idle_compact_for_room(room_key)
    except Exception:
        record_room_activity = None

    async with _get_room_queue_lock(room_key):
        if record_room_activity is not None:
            record_room_activity(room_key)
        if room_key == CORE_ORCHESTRATOR_ROOM_ID and channel != MASTER_PATROL_CHANNEL:
            _preempt_master_patrol_if_needed(room_key)

        if room_key not in _room_queues:
            _room_queues[room_key] = asyncio.Queue()
        q = _room_queues[room_key]

        is_already_running = is_room_busy(room_key)
        resolved_mode, _ = resolve_dispatch_delivery_mode(
            mode=delivery_mode,
            message=user_text,
            is_busy=is_already_running,
        )

        queue_item = {
            "user_text": user_text,
            "is_voice_mode": is_voice_mode,
            "client_session_id": client_session_id,
            "is_new_session": is_new_session,
            "room_id": room_id,
            "channel": channel,
            "attached_files": attached_files or [],
            "attachments": attachments or [],
            "model": model,
            "effort": effort,
            "queued_at": time.time(),
            "result_future": result_future,
            "task_id": task_id,
            "user_msg_id": user_msg_id,
            "client_msg_id": resolved_client_msg_id,
            "raw_prompt": bool(raw_prompt),
            "slash_commands": bool(slash_commands),
            "orchestrator": orchestrator,
            "group_id": group_id,
            "reply_to_group_id": reply_to_group_id,
            "reply_to_child_room_id": reply_to_child_room_id,
            "reply_to_thread_title": reply_to_thread_title,
            "reply_to_preview": reply_to_preview,
            "on_complete": on_complete,
        }

        current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
        enqueued = False
        try:
            if resolved_mode == "steer" and is_already_running:
                superseded_task_id = interrupt_active_run_for_steer(room_key)
                preserved_items = []
                while not q.empty():
                    try:
                        preserved_items.append(q.get_nowait())
                        q.task_done()
                    except asyncio.QueueEmpty:
                        break
                await q.put(queue_item)
                enqueued = True
                for p_item in preserved_items:
                    await q.put(p_item)

                if current_broadcast:
                    steered_payload: dict[str, Any] = {
                        "type": "steered",
                        "roomId": room_id,
                        "supersededTaskId": superseded_task_id,
                        "taskId": task_id,
                        "text": user_text,
                        "channel": channel,
                        "clientMsgId": resolved_client_msg_id,
                        "userMsgId": user_msg_id,
                        "createdAt": queue_item["queued_at"],
                        **build_superseded_slot_fields(superseded_task_id),
                    }
                    try:
                        await current_broadcast(steered_payload)
                    except Exception as bcast_err:
                        logger.warning("[room_queue] steered 이벤트 브로드캐스트 실패 (room=%s): %s", room_key, bcast_err)
            else:
                await q.put(queue_item)
                enqueued = True
                if is_already_running and current_broadcast:
                    try:
                        await current_broadcast(
                            {
                                "type": "queued",
                                "roomId": room_id,
                                "text": user_text,
                                "channel": channel,
                                "clientMsgId": resolved_client_msg_id,
                                "userMsgId": user_msg_id,
                                "queueSize": q.qsize(),
                                "position": q.qsize(),
                                "createdAt": queue_item["queued_at"],
                            }
                        )
                    except Exception as bcast_err:
                        logger.warning("[room_queue] queued 이벤트 브로드캐스트 실패 (room=%s): %s", room_key, bcast_err)
        finally:
            if enqueued:
                worker = _room_workers.get(room_key)
                if worker is None or worker.done():
                    _room_workers[room_key] = asyncio.create_task(run_room_worker(room_key))

    return {
        "already_running": is_already_running,
        "queue_size": q.qsize(),
        "delivery_mode": resolved_mode,
        "superseded_task_id": superseded_task_id,
    }
