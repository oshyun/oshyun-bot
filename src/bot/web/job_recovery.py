"""web_job_recovery — 웹 job 영속화·재시작 복구·좀비 세션 회수 모듈.

web_jobs.json 의 원자적 load/save/remove 와 대기 턴 영속화/복원
(persist_pending_room_turns, _restore_pending_room_turns), 재시작 복구
(_recover_single_web_job, _recover_web_jobs, _recover_startup_placeholders),
좀비 세션 능동 회수(reap_zombie_sessions, run_zombie_reaper_loop)를 담당한다.
영속화와 복구가 같은 파일 포맷/레코드를 다루므로 한 모듈로 묶는다.
web_runtime_state 의 mutable 전역을 참조만 하고 절대 재바인딩하지 않는다.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import bot.core.chat_db as chat_db
import bot.core.child_error_report as child_error_report
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import JOBS_DIR, get_agy_transcript_path
from bot.engine.agent_engine import (
    detached_pid_alive,
    get_effort,
    get_engine,
    get_model,
    kill_job,
    watch_agent,
)
from bot.engine.stream_parser import (
    _EMPTY_OUTPUT_TEXT,
    _NO_RESULT_TEXT,
    extract_agy_transcript_final_response,
)
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL
from bot.web.agent_reporting import _notify_master_agent, _sync_child_followup_to_parent
from bot.web.jobs import (
    _is_task_rec_aborted,
    extract_steps_from_jsonl as _extract_steps_from_jsonl,
    is_user_cancelled_reply_text,
    load_web_jobs as _load_web_jobs_from_file,
    remove_job_files as _remove_job_files,
    remove_web_job as _remove_web_job_from_file,
    save_web_job as _save_web_job_to_file,
    sweep_orphan_job_files as _sweep_orphan_job_files,
)
from bot.web.room_queue import enqueue_room_turn
from bot.web.runtime_state import (
    ORCHESTRATOR_ROOM_IDS,
    WEB_JOBS_FILE,
    _active_agent_pids,
    _active_watch_tasks,
    _get_mod_attr,
    _room_live_feeds,
    _room_live_snapshots,
    _room_queues,
    _room_session_ids,
    _sync_global_session_if_needed,
    broadcast_ws_json,
    build_active_runs_payload,
    consume_job_cancel_reason,
    is_job_user_cancelled,
    is_shutting_down,
    mark_job_cancelled,
    poke_master_supervisor,
)
from bot.web.stream_watch import _watch_and_finish_web_job, extract_stream_events_from_line

_zombie_mono_tracker: dict[str, dict[str, Any]] = {}

_RESTART_INTERRUPTED_TEXT = "⚠️ 서버 재시작으로 답변이 중단되었습니다."
_JOB_INTERRUPTED_TEXT = "⚠️ 작업이 중단되었습니다."
_USER_CANCELLED_TEXT = "🛑 사용자에 의해 실행이 중단되었습니다."
_TOOLS_COMPLETED_TEXT = "(도구 실행이 완료되었습니다)"
_EMPTY_RECOVERY_REPLIES = (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, "(결과 없음)", "(빈 출력)")
_TRANSCRIPT_FALLBACK_REPLIES = (*_EMPTY_RECOVERY_REPLIES, _RESTART_INTERRUPTED_TEXT, _TOOLS_COMPLETED_TEXT)


def _fetch_latest_messages(current_chat_db: Any, room_id: str, limit: int) -> list[dict]:
    """대화방의 최신 N건 메시지를 시간순으로 안전하게 조회한다."""
    if hasattr(current_chat_db, "get_recent_messages"):
        try:
            recent = current_chat_db.get_recent_messages(room_id, limit=limit)
            if isinstance(recent, list):
                return recent
        except Exception as exc:
            logger.debug("[web_jobs] get_recent_messages 폴백 (room=%s): %s", room_id, exc)
    if hasattr(current_chat_db, "get_messages_page"):
        try:
            page = current_chat_db.get_messages_page(room_id, limit=limit)
            if isinstance(page, dict) and isinstance(page.get("messages"), list):
                return page["messages"]
        except Exception as exc:
            logger.debug("[web_jobs] get_messages_page 폴백 (room=%s): %s", room_id, exc)
    msgs = current_chat_db.get_messages(room_id) or []
    return msgs[-limit:] if limit > 0 else msgs


def _safe_kill_pid(
    pid: int | None,
    *,
    check_alive: bool = True,
    kill_job_fn: Any = None,
    context: str = "web_jobs",
) -> None:
    """프로세스를 안전하게 종료하며 실패 시 디버그 로그만 남긴다."""
    if not pid or (check_alive and not detached_pid_alive(pid)):
        return
    try:
        (kill_job_fn or _get_mod_attr("kill_job", kill_job))(pid)
    except Exception as exc:
        logger.debug("[%s] 프로세스 종료 경고 (pid=%s): %s", context, pid, exc)


def _safe_update_room_status(
    current_chat_db: Any,
    room_id: str,
    status: str,
    *,
    now: float | None = None,
) -> None:
    """대화방 실행 상태를 DB에 안전하게 갱신한다."""
    if not (current_chat_db and hasattr(current_chat_db, "update_room_status")):
        return
    try:
        current_chat_db.update_room_status(
            room_id,
            status,
            active_job_id=None,
            run_updated_at=now if now is not None else time.time(),
        )
    except Exception as exc:
        logger.debug("[web_jobs] 방 상태 DB 갱신 경고 (room=%s, status=%s): %s", room_id, status, exc)


def _is_room_hidden(room_id: str, session_id: str | None, hidden_rooms: set[str] | list[str]) -> bool:
    """오케스트레이터 고정 방을 제외하고 삭제(숨김)된 대화방인지 판별한다."""
    return (
        room_id not in ORCHESTRATOR_ROOM_IDS
        and (room_id in hidden_rooms or bool(session_id and session_id in hidden_rooms))
    )


def _get_web_jobs_file() -> str:
    return _get_mod_attr("WEB_JOBS_FILE", WEB_JOBS_FILE)


def _load_web_jobs() -> dict:
    """진행 중인 웹 비서 job 레코드를 읽어온다."""
    return _load_web_jobs_from_file(_get_web_jobs_file())


def _save_web_job(job_id: str, rec: dict) -> None:
    """웹 비서 job 레코드를 디스크에 스레드 안전·원자적으로 저장한다."""
    _save_web_job_to_file(_get_web_jobs_file(), job_id, rec)


def _remove_web_job(job_id: str) -> None:
    """완료되거나 취소된 웹 비서 job 레코드를 디스크에서 스레드 안전하게 제거한다."""
    _remove_web_job_from_file(_get_web_jobs_file(), job_id)


def _get_web_pending_turns_file() -> str:
    return os.path.join(os.path.dirname(_get_web_jobs_file()), "web_pending_turns.json")


def _serialize_pending_turn(item: dict[str, Any], room_key: str) -> dict[str, Any]:
    """대기열 턴 항목을 영속화 JSON 레코드로 직렬화한다."""
    return {
        "room_id": item.get("room_id") if item.get("room_id") is not None else room_key,
        "user_text": item.get("user_text") or "",
        "is_voice_mode": bool(item.get("is_voice_mode", False)),
        "client_session_id": item.get("client_session_id"),
        "is_new_session": bool(item.get("is_new_session", False)),
        "channel": item.get("channel", "web"),
        "attached_files": item.get("attached_files") or [],
        "attachments": item.get("attachments") or [],
        "model": item.get("model"),
        "effort": item.get("effort"),
        "task_id": item.get("task_id"),
        "user_msg_id": item.get("user_msg_id"),
        "client_msg_id": item.get("client_msg_id"),
        "raw_prompt": bool(item.get("raw_prompt", False)),
        "slash_commands": bool(item.get("slash_commands", False)),
        "orchestrator": item.get("orchestrator"),
        "group_id": item.get("group_id"),
        "reply_to_group_id": item.get("reply_to_group_id"),
        "reply_to_child_room_id": item.get("reply_to_child_room_id"),
        "reply_to_thread_title": item.get("reply_to_thread_title"),
        "reply_to_preview": item.get("reply_to_preview"),
    }


def persist_pending_room_turns() -> int:
    """서버 종료 시 대기열(_room_queues)에 남은 미실행 턴을 디스크에 저장한다."""
    pending: list[dict[str, Any]] = []
    for r_key, q in list(_room_queues.items()):
        if q is None or q.empty():
            continue
        while not q.empty():
            try:
                item = q.get_nowait()
            except asyncio.QueueEmpty:
                break
            except Exception as exc:
                logger.debug("[web_jobs] 대기열 항목 추출 중단 (room=%s): %s", r_key, exc)
                break
            try:
                if isinstance(item, dict) and item.get("channel") != MASTER_PATROL_CHANNEL:
                    pending.append(_serialize_pending_turn(item, r_key))
            finally:
                try:
                    q.task_done()
                except ValueError as exc:
                    logger.debug("[web_jobs] 대기열 task_done 생략 (room=%s): %s", r_key, exc)
    if pending:
        try:
            write_json_atomic(_get_web_pending_turns_file(), pending)
            logger.info("[web_jobs] 종료 시 대기열 미실행 턴 %d건 영속화 완료", len(pending))
        except Exception as exc:
            logger.warning("[web_jobs] 대기열 미실행 턴 영속화 실패: %s", exc)
            return 0
    return len(pending)


async def _restore_pending_room_turns() -> None:
    """서버 기동 시 이전에 영속화된 대기열 턴을 다시 큐에 적재한다."""
    pending_file = _get_web_pending_turns_file()
    if not os.path.exists(pending_file):
        return
    items = read_json(pending_file, [], expect_type=list)
    try:
        os.remove(pending_file)
    except OSError:
        write_json_atomic(pending_file, [])
    if not items:
        return
    logger.info("[web_jobs] 기동 시 대기열 미실행 턴 %d건 복원 시작", len(items))
    for item in items:
        if not isinstance(item, dict):
            continue
        user_text = item.get("user_text") or ""
        attached_files = item.get("attached_files") or []
        attachments = item.get("attachments") or []
        if not str(user_text).strip() and not attached_files and not attachments:
            continue
        pending_tid = item.get("task_id")
        if pending_tid:
            t_rec = master_tasks.get_task(pending_tid)
            if t_rec and _is_task_rec_aborted(t_rec):
                logger.info("[web_jobs] 취소된 태스크(%s) 대기열 복원 제외", pending_tid)
                continue
        try:
            await enqueue_room_turn(
                room_id=item.get("room_id"),
                user_text=user_text,
                is_voice_mode=bool(item.get("is_voice_mode", False)),
                client_session_id=item.get("client_session_id"),
                is_new_session=bool(item.get("is_new_session", False)),
                channel=item.get("channel", "web"),
                attached_files=attached_files,
                attachments=attachments,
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
            )
        except Exception as exc:
            logger.warning("[web_jobs] 대기열 턴 복원 실패: %s", exc)


def _handle_aborted_recovered_job(job_id: str, rec: dict[str, Any], room_id: str, current_chat_db: Any) -> None:
    """이미 취소/중단된 태스크의 잔여 web_job·프로세스·빈 플레이스홀더를 정리한다."""
    logger.info(
        "[web_jobs] 기동 시 복구 대상 작업이 이미 취소/중단됨 — 재실행 차단: %s (task=%s)",
        job_id,
        rec.get("task_id"),
    )
    _safe_kill_pid(rec.get("pid"), check_alive=True, context="web_jobs")
    msg_id = rec.get("msg_id")
    if msg_id and current_chat_db:
        try:
            existing_msg = (
                current_chat_db.get_message(msg_id)
                if hasattr(current_chat_db, "get_message")
                else None
            )
            if isinstance(existing_msg, dict) and not str(existing_msg.get("text") or "").strip():
                current_chat_db.update_message(
                    msg_id,
                    text=_USER_CANCELLED_TEXT,
                    created_at=time.time(),
                    update_preview=True,
                )
        except Exception as db_err:
            logger.debug("[web_jobs] 취소된 작업 플레이스홀더 정리 경고 (msg_id=%s): %s", msg_id, db_err)
    _safe_update_room_status(current_chat_db, room_id, "failed")
    _remove_web_job(job_id)
    _remove_job_files(rec.get("out_file"), rec.get("err_file"))


async def _handle_missing_out_file_job(job_id: str, rec: dict[str, Any], room_id: str, current_chat_db: Any) -> None:
    """출력 파일이 유실된 web_job을 실패 처리하고 잔여 프로세스·파일·상태를 정리한다."""
    _safe_kill_pid(rec.get("pid"), check_alive=True, context="web_jobs")
    msg_id = rec.get("msg_id")
    if msg_id and current_chat_db:
        try:
            current_chat_db.update_message(msg_id, text=_RESTART_INTERRUPTED_TEXT, update_preview=True)
        except Exception as db_err:
            logger.warning("[web_jobs] 출력파일 유실 DB 갱신 경고 (msg_id=%s): %s", msg_id, db_err)
    _safe_update_room_status(current_chat_db, room_id, "failed")
    task_id = rec.get("task_id")
    if task_id:
        master_tasks.update_task(
            task_id,
            status="failed",
            finishedAt=time.time(),
            error="서버 재시작으로 작업 중단됨",
        )
        if rec.get("channel") == "orchestrator":
            await _notify_master_agent(
                room_id,
                task_id,
                "서버 재시작으로 작업 중단됨",
                is_success=False,
                silent_notification=True,
            )
    _remove_web_job(job_id)
    _remove_job_files(rec.get("out_file"), rec.get("err_file"))


def _reattach_live_web_job(
    job_id: str,
    rec: dict[str, Any],
    room_id: str,
    pid: int,
    started_at: float,
    steps: list[dict[str, Any]],
    initial_offset: int,
) -> None:
    """살아있는 detached 백그라운드 프로세스에 라이브 상태와 비동기 감시 태스크를 재부착한다."""
    session_id = rec.get("session_id")
    task_id = rec.get("task_id")
    logger.info(
        "[web_jobs] 프로세스 살아있음 감지 — 백그라운드 재부착 태스크 생성: %s (pid=%s, task=%s)",
        job_id,
        pid,
        task_id,
    )
    _active_agent_pids[room_id] = pid
    _room_live_feeds[room_id] = "실행 중 (재부착됨)…"
    _room_live_snapshots[room_id] = {
        "jobId": job_id,
        "pid": pid,
        "asstMsgId": rec.get("msg_id"),
        "userMsgId": rec.get("user_msg_id"),
        "clientMsgId": rec.get("client_msg_id"),
        "roomId": room_id,
        "sessionId": session_id,
        "groupId": rec.get("group_id"),
        "userText": rec.get("user_text", ""),
        "rawPrompt": rec.get("raw_prompt"),
        "channel": rec.get("channel", "web"),
        "voiceMode": rec.get("voice_mode", False),
        "engine": get_engine(),
        "model": rec.get("model") or get_model(),
        "effort": rec.get("effort") or get_effort(),
        "startTimestamp": started_at,
        "startedAt": int(started_at * 1000),
        "feed": "실행 중 (재부착됨)…",
        "steps": steps,
        "streamText": "",
        "taskId": task_id,
    }
    if task_id:
        master_tasks.update_task(
            task_id,
            status="running",
            feed="실행 중 (재부착됨)…",
            sessionId=session_id,
        )
    poke_master_supervisor()
    watch_task = asyncio.create_task(
        _watch_and_finish_web_job(job_id, rec, steps, initial_offset=initial_offset)
    )
    _active_watch_tasks[room_id] = watch_task


def _resolve_recovered_reply_text(
    agent_output: dict[str, Any],
    resolved_session_id: str | None,
    steps: list[dict[str, Any]],
) -> tuple[str, bool]:
    """다운타임 복구 응답 본문을 정규화하고 트랜스크립트 단발 조회로 중복 I/O·중단 문구 중복을 방지한다."""
    reply_text = str(agent_output.get("result") or "").strip()
    transcript_checked = False
    transcript_resp: str | None = None

    def _get_transcript_once() -> str | None:
        nonlocal transcript_checked, transcript_resp
        if not transcript_checked:
            transcript_checked = True
            if resolved_session_id:
                transcript_resp = extract_agy_transcript_final_response(resolved_session_id)
        return transcript_resp

    if not reply_text or reply_text in _TRANSCRIPT_FALLBACK_REPLIES:
        t_resp = _get_transcript_once()
        if t_resp:
            reply_text = t_resp

    if not reply_text or reply_text in _EMPTY_RECOVERY_REPLIES:
        reply_text = _TOOLS_COMPLETED_TEXT if steps else _RESTART_INTERRUPTED_TEXT
    elif agent_output.get("interrupted") and not _get_transcript_once():
        if _RESTART_INTERRUPTED_TEXT not in reply_text and not is_user_cancelled_reply_text(reply_text):
            reply_text = f"{reply_text}\n\n{_RESTART_INTERRUPTED_TEXT}"

    return reply_text, bool(transcript_resp)


def _classify_recovered_job_outcome(
    agent_output: dict[str, Any],
    reply_text: str,
    task_rec: dict[str, Any] | None,
    *,
    transcript_recovered: bool,
) -> tuple[bool, bool]:
    """복구된 작업의 (is_success, is_aborted) 판정을 일관되게 계산한다."""
    is_aborted = is_user_cancelled_reply_text(reply_text) or bool(task_rec and _is_task_rec_aborted(task_rec))
    is_error_reply = bool(agent_output.get("is_error") or child_error_report.looks_like_error_reply(reply_text))
    effective_interrupted = bool(agent_output.get("interrupted")) and not transcript_recovered
    is_success = bool(
        reply_text
        and not effective_interrupted
        and not is_error_reply
        and not is_aborted
        and reply_text not in (_RESTART_INTERRUPTED_TEXT, _JOB_INTERRUPTED_TEXT)
    )
    return is_success, is_aborted


async def _report_recovered_job_outcome(
    *,
    room_id: str,
    rec: dict[str, Any],
    reply_text: str,
    resolved_session_id: str | None,
    job_model: str | None,
    job_effort: str | None,
    is_success: bool,
    is_aborted: bool,
) -> None:
    """복구된 작업의 태스크 원장 갱신 및 마스터/부모 에이전트 보고를 수행한다."""
    task_id = rec.get("task_id")
    if task_id:
        if is_aborted:
            master_tasks.update_task(
                task_id,
                status="cancelled",
                user_cancelled=True,
                user_confirmed=True,
                reviewed=True,
                finishedAt=time.time(),
                error="사용자에 의해 작업이 취소되었습니다.",
            )
        elif is_success:
            master_tasks.update_task(
                task_id,
                status="done",
                finishedAt=time.time(),
                resultPreview=reply_text[:400],
                sessionId=resolved_session_id,
                feed="완료",
            )
            await _notify_master_agent(room_id, task_id, reply_text, is_success=True)
        else:
            master_tasks.update_task(
                task_id,
                status="failed",
                finishedAt=time.time(),
                error="서버 재시작으로 작업 중단됨",
            )
            await _notify_master_agent(
                room_id,
                task_id,
                "서버 재시작으로 작업 중단됨",
                is_success=False,
                silent_notification=True,
            )
    elif is_success and rec.get("channel") in ("orchestrator", "task_report"):
        await _notify_master_agent(room_id, None, reply_text, is_success=True)
    elif (
        is_success
        and room_id not in ORCHESTRATOR_ROOM_IDS
        and not str(room_id).startswith("__custom_")
        and rec.get("channel") not in child_error_report.NO_REPORT_CHANNELS
    ):
        sync_fn = _get_mod_attr("_sync_child_followup_to_parent", _sync_child_followup_to_parent)
        await sync_fn(
            room_id=room_id,
            user_text=rec.get("user_text") or "",
            result_text=reply_text,
            resolved_session_id=resolved_session_id,
            asst_msg_id=rec.get("msg_id"),
            model=job_model,
            effort=job_effort,
        )


async def _recover_single_web_job(job_id: str, rec: dict) -> None:
    """다운타임/재시작 동안 방치된 단일 web_job 을 검사하고 복구한다."""
    room_id = rec.get("room_id") or "__default__"
    msg_id = rec.get("msg_id")
    out_file = rec.get("out_file")
    err_file = rec.get("err_file")
    pid = rec.get("pid")
    started_at = rec.get("started_at") or time.time()
    session_id = rec.get("session_id")
    session_namespace = rec.get("session_namespace", "")

    current_watch_agent = _get_mod_attr("watch_agent", watch_agent)
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    from bot.web.rooms import _load_hidden_rooms, _update_room_metadata

    if _is_room_hidden(room_id, session_id, _load_hidden_rooms()):
        _safe_kill_pid(pid, check_alive=False, context="web_jobs")
        _remove_web_job(job_id)
        _remove_job_files(out_file, err_file)
        return

    task_id = rec.get("task_id")
    task_rec = master_tasks.get_task(task_id) if task_id else None
    if task_rec and _is_task_rec_aborted(task_rec):
        _handle_aborted_recovered_job(job_id, rec, room_id, current_chat_db)
        return

    if not out_file or not os.path.exists(out_file):
        await _handle_missing_out_file_job(job_id, rec, room_id, current_chat_db)
        return

    steps, initial_offset = _extract_steps_from_jsonl(out_file, extract_stream_events_from_line)

    if pid and detached_pid_alive(pid):
        _reattach_live_web_job(job_id, rec, room_id, pid, started_at, steps, initial_offset)
        return

    agent_output = await current_watch_agent(
        out_file,
        pid=None,
        start_ts=started_at,
        timeout=0,
        err_file=err_file,
        session_id=session_id,
    )

    resolved_session_id = agent_output.get("session_id") or session_id
    if resolved_session_id:
        _sync_global_session_if_needed(room_id, session_id, resolved_session_id, session_namespace)
        _room_session_ids[room_id] = resolved_session_id

    reply_text, transcript_recovered = _resolve_recovered_reply_text(agent_output, resolved_session_id, steps)
    job_model = agent_output.get("model") or rec.get("model") or get_model()
    job_effort = rec.get("effort") or get_effort()

    if msg_id and not _is_room_hidden(room_id, resolved_session_id, _load_hidden_rooms()):
        try:
            current_chat_db.update_message(
                msg_id,
                text=reply_text,
                steps=steps,
                model=job_model,
                effort=job_effort,
                cost=agent_output.get("cost"),
                session_id=resolved_session_id,
                group_id=rec.get("group_id"),
                created_at=time.time(),
                update_preview=True,
            )
            _update_room_metadata(
                room_id,
                preview=reply_text[:60],
                delta_msgs=1,
                session_id=resolved_session_id,
                channel=rec.get("channel") or "web",
            )
        except Exception as db_err:
            logger.warning("[web_jobs] 복구 DB 갱신 경고 (msg_id=%s): %s", msg_id, db_err)

    is_success, is_aborted = _classify_recovered_job_outcome(
        agent_output,
        reply_text,
        task_rec,
        transcript_recovered=transcript_recovered,
    )
    _safe_update_room_status(current_chat_db, room_id, "completed" if is_success else "failed")

    await _report_recovered_job_outcome(
        room_id=room_id,
        rec=rec,
        reply_text=reply_text,
        resolved_session_id=resolved_session_id,
        job_model=job_model,
        job_effort=job_effort,
        is_success=is_success,
        is_aborted=is_aborted,
    )

    poke_master_supervisor()
    _remove_web_job(job_id)
    _remove_job_files(out_file, err_file)
    logger.info("[web_jobs] 작업 복구 완료: %s (room=%s, msg_id=%s)", job_id, room_id, msg_id)


async def _recover_web_jobs() -> None:
    """웹 서버 시작 시 남은 web_jobs.json 레코드를 확인하고 미완결/완료된 작업을 복구한다."""
    jobs_data = _load_web_jobs()
    if jobs_data:
        logger.info("[web_jobs] 기동 시 복구 대상 작업 %d건 발견", len(jobs_data))
        for job_id, rec in list(jobs_data.items()):
            try:
                await _recover_single_web_job(job_id, rec)
            except Exception as exc:
                logger.error("[web_jobs] 작업 복구 중 오류 (%s): %s", job_id, exc)
    # 복구 후 남은 활성 웹 작업 + 실행 중인 버닝 세션 ID를 보호하면서 오래된 고아 파일만 정리
    active_ids = set(_load_web_jobs().keys())
    try:
        import bot.scheduler.burn_runner as burn_runner
        active_job = burn_runner.get_active_burn_job()
        if active_job and active_job.get("session_id"):
            active_ids.add(str(active_job["session_id"]))
    except Exception as exc:
        logger.debug("[web_jobs] 버닝 활성 세션 조회 생략: %s", exc)
    current_jobs_dir = _get_mod_attr("JOBS_DIR", JOBS_DIR)
    _sweep_orphan_job_files(current_jobs_dir, active_ids)
    await _restore_pending_room_turns()
    await _recover_startup_placeholders()

    # DB 내 running 상태인 방들 중 실제 살아있는 detached 프로세스가 없는 고아 룸 클린업
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    if current_chat_db and hasattr(current_chat_db, "cleanup_stale_running_rooms"):
        try:
            live_job_ids = set(_load_web_jobs().keys())
            cleaned_stale = current_chat_db.cleanup_stale_running_rooms(live_job_ids)
            if cleaned_stale > 0:
                logger.info("[web_jobs] 기동 시 DB 고아 running 대화방 %d건 정리 완료", cleaned_stale)
        except Exception as cl_err:
            logger.debug("[web_jobs] DB 고아 running 룸 정리 예외: %s", cl_err)


async def _recover_startup_placeholders() -> int:
    """웹 서버 시작 시, web_jobs에 등록되지 않았지만 DB에 빈 플레이스홀더('text'=='')로 남아있는 고아 메시지를 복구한다."""
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    if not current_chat_db:
        return 0
    fixed_count = 0
    try:
        active_room_ids = set(_active_agent_pids.keys()) | set(_room_live_snapshots.keys())
        if hasattr(current_chat_db, "cleanup_stale_slot_messages"):
            try:
                try:
                    slot_cleaned = current_chat_db.cleanup_stale_slot_messages(active_room_ids, max_age_sec=0.0)
                except TypeError:
                    slot_cleaned = current_chat_db.cleanup_stale_slot_messages(active_room_ids)
                if isinstance(slot_cleaned, int) and slot_cleaned > 0:
                    fixed_count += slot_cleaned
                    logger.info("[web_jobs] 기동 시 고아 슬롯 플레이스홀더 메시지 %d건 정리/복구 완료", slot_cleaned)
            except Exception as exc:
                logger.debug("[web_jobs] cleanup_stale_slot_messages 예외: %s", exc)

        rooms = current_chat_db.get_rooms(limit=300)
        for r in rooms:
            rid = str(r.get("id") or "").strip()
            if not rid or rid in active_room_ids:
                continue
            msgs = _fetch_latest_messages(current_chat_db, rid, limit=5)
            if not msgs:
                continue
            last_msg = msgs[-1]
            if last_msg.get("role") in ("assistant", "agent") and not str(last_msg.get("text") or "").strip():
                if last_msg.get("channel") == "thread_bypass":
                    last_steps = last_msg.get("steps") or []
                    slot_step = next(
                        (s for s in last_steps if isinstance(s, dict) and s.get("kind") == "subagent_bypass"),
                        None,
                    )
                    child_rid = str((slot_step or {}).get("roomId") or "").strip()
                    if child_rid and child_rid in active_room_ids:
                        continue
                msg_id = last_msg.get("id")
                if msg_id:
                    current_chat_db.update_message(
                        msg_id,
                        text=_RESTART_INTERRUPTED_TEXT,
                        created_at=time.time(),
                        update_preview=True,
                    )
                    fixed_count += 1
        if fixed_count > 0:
            logger.info("[web_jobs] 기동 시 고아 빈 플레이스홀더 메시지 %d건 복구 완료", fixed_count)
    except Exception as exc:
        logger.warning("[web_jobs] 기동 시 고아 플레이스홀더 복구 경고: %s", exc)
    return fixed_count


def _coerce_epoch_sec(raw: Any) -> float | None:
    """epoch 초(또는 ms) 숫자를 초 단위 float 로 안전 정규화한다."""
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0.0:
        return None
    return val / 1000.0 if val > 1e12 else val


def _collect_last_activity_time(
    started_at: float,
    snap: dict[str, Any] | None,
    job_rec: dict[str, Any] | None,
) -> float:
    """방 소속의 모든 실제 활동 신호(로그·에러로그·트랜스크립트·메모리 스냅샷·태스크 원장) 최신 시각을 수집한다."""
    last_activity_time = started_at

    if job_rec:
        for file_key in ("out_file", "err_file"):
            path = job_rec.get(file_key)
            if path and os.path.exists(path):
                try:
                    last_activity_time = max(last_activity_time, os.path.getmtime(path))
                except OSError as exc:
                    logger.debug("[zombie_reaper] %s mtime 조회 실패 (%s): %s", file_key, path, exc)

    session_id = (snap.get("sessionId") if snap else None) or (job_rec.get("session_id") if job_rec else None)
    if session_id:
        transcript_path = get_agy_transcript_path(session_id)
        if transcript_path and os.path.exists(transcript_path):
            try:
                last_activity_time = max(last_activity_time, os.path.getmtime(transcript_path))
            except OSError as exc:
                logger.debug("[zombie_reaper] transcript mtime 조회 실패 (%s): %s", transcript_path, exc)

    if snap:
        snap_act = _coerce_epoch_sec(snap.get("lastActivityTime"))
        if snap_act is not None:
            last_activity_time = max(last_activity_time, snap_act)

    task_id = (snap.get("taskId") if snap else None) or (job_rec.get("task_id") if job_rec else None)
    if task_id:
        try:
            task_rec = master_tasks.get_task(task_id)
            if isinstance(task_rec, dict):
                task_act = _coerce_epoch_sec(task_rec.get("lastActivityAt"))
                if task_act is not None:
                    last_activity_time = max(last_activity_time, task_act)
        except Exception as exc:
            logger.debug("[zombie_reaper] task lastActivityAt 조회 실패 (task=%s): %s", task_id, exc)

    return last_activity_time


def _evaluate_zombie_status(
    room_id: str,
    snap: dict[str, Any] | None,
    job_id: str | None,
    job_rec: dict[str, Any] | None,
    *,
    now: float,
    now_mono: float,
    max_inactive_seconds: float,
    max_elapsed_seconds: float,
    max_active_elapsed_seconds: float | None = None,
    active_progress_window_seconds: float = 180.0,
) -> tuple[bool, str, int | None, float, float]:
    """단일 방의 좀비(프로세스 사망·무응답·최대시간 초과) 여부를 평가한다.

    최근 active_progress_window_seconds 내 실제 활동이 이어지는 정상 장기 작업은
    max_elapsed_seconds 를 넘더라도 max_active_elapsed_seconds 하드 캡까지 유예한다.
    """
    pid = (
        _active_agent_pids.get(room_id)
        or (snap.get("pid") if snap else None)
        or (job_rec.get("pid") if job_rec else None)
    )
    started_at = float(
        (snap.get("startTimestamp") if snap else None)
        or (snap.get("startedAt", 0) / 1000.0 if snap and snap.get("startedAt") else None)
        or (job_rec.get("started_at") if job_rec else None)
        or now
    )
    wall_elapsed = max(0.0, now - started_at)
    last_activity_time = _collect_last_activity_time(started_at, snap, job_rec)
    wall_inactive = max(0.0, now - last_activity_time)

    # wall-clock 점프(NTP 역행/급점프) 방어: monotonic 기준 경과·비활동 추적
    # 작업명/플래그 분기 없이 실제 스트림 길이·스텝 수 증가도 보편적 활성 신호로 반영한다.
    cur_stream_len = len(str(snap.get("streamText") or "")) if snap else 0
    cur_step_count = len(snap.get("steps") or []) if snap else 0
    track_key = f"{job_id or ''}:{pid or ''}:{int(started_at)}"
    tr = _zombie_mono_tracker.get(room_id)
    if tr is None or tr.get("key") != track_key:
        tr = {
            "key": track_key,
            "base_mono": now_mono - wall_elapsed,
            "last_act_mono": now_mono - wall_inactive,
            "last_wall_act": last_activity_time,
            "last_wall_now": now,
            "last_stream_len": cur_stream_len,
            "last_step_count": cur_step_count,
        }
        _zombie_mono_tracker[room_id] = tr
    else:
        state_progressed = (
            cur_stream_len != tr.get("last_stream_len", cur_stream_len)
            or cur_step_count != tr.get("last_step_count", cur_step_count)
        )
        if last_activity_time > tr["last_wall_act"] + 0.001 or state_progressed:
            tr["last_wall_act"] = max(tr["last_wall_act"], last_activity_time)
            tr["last_act_mono"] = now_mono
        tr["last_stream_len"] = cur_stream_len
        tr["last_step_count"] = cur_step_count
        tr["last_wall_now"] = now

    mono_elapsed = max(0.0, now_mono - tr["base_mono"])
    mono_inactive = max(0.0, now_mono - tr["last_act_mono"])
    elapsed = mono_elapsed if (now < started_at or abs(wall_elapsed - mono_elapsed) > 60.0) else wall_elapsed
    inactive_seconds = (
        mono_inactive if (now < last_activity_time or abs(wall_inactive - mono_inactive) > 60.0) else wall_inactive
    )

    if pid:
        if not detached_pid_alive(pid):
            return True, f"프로세스 비정상 종료 (PID {pid} 부재)", pid, elapsed, inactive_seconds
    elif elapsed >= 30.0:
        return True, "실행 프로세스(PID) 부재 고아 세션", pid, elapsed, inactive_seconds

    if max_inactive_seconds > 0 and inactive_seconds >= max_inactive_seconds:
        timeout_mins = max(1, int(round(max_inactive_seconds / 60.0)))
        return True, f"{timeout_mins}분 무응답 타임아웃 (최근 비활동 {int(inactive_seconds)}초)", pid, elapsed, inactive_seconds

    if max_elapsed_seconds > 0 and elapsed >= max_elapsed_seconds:
        effective_active_cap = (
            max(max_elapsed_seconds, float(max_active_elapsed_seconds))
            if max_active_elapsed_seconds is not None and max_active_elapsed_seconds > 0
            else max_elapsed_seconds
        )
        active_window = (
            min(active_progress_window_seconds, max_inactive_seconds / 2.0)
            if max_inactive_seconds > 0
            else active_progress_window_seconds
        )
        is_actively_progressing = active_window > 0 and inactive_seconds < active_window
        if not is_actively_progressing:
            return True, f"최대 실행 시간 초과 ({int(elapsed)}초 경과)", pid, elapsed, inactive_seconds
        if elapsed >= effective_active_cap:
            return True, f"활성 최대 실행 시간 초과 ({int(elapsed)}초 경과)", pid, elapsed, inactive_seconds
        logger.debug(
            "[zombie_reaper] 활성 진행 감지 — 최대 실행 유예: room=%s, elapsed=%.1fs, inactive=%.1fs, active_cap=%.1fs",
            room_id,
            elapsed,
            inactive_seconds,
            effective_active_cap,
        )

    return False, "", pid, elapsed, inactive_seconds


def _resolve_zombie_final_text(stream_txt: str, notice_text: str, *, is_user_aborted: bool) -> str:
    """좀비 회수 시 사용자 취소 여부와 기존 스트림 본문에 맞춰 최종 메시지 문구를 조합한다."""
    if is_user_aborted:
        if is_user_cancelled_reply_text(stream_txt):
            return stream_txt
        return f"{stream_txt}\n\n{_USER_CANCELLED_TEXT}".strip() if stream_txt else _USER_CANCELLED_TEXT
    return f"{stream_txt}\n\n{notice_text}".strip() if stream_txt else notice_text


async def _finalize_zombie_task_and_broadcast(
    *,
    room_id: str,
    task_id: str | None,
    notice_text: str,
    now: float,
    is_user_aborted: bool,
    current_broadcast: Any,
) -> None:
    """좀비 회수된 방의 태스크 원장 갱신·마스터 보고·웹소켓 브로드캐스트를 수행한다."""
    if is_user_aborted:
        if task_id:
            try:
                master_tasks.update_task(
                    task_id,
                    status="cancelled",
                    user_cancelled=True,
                    user_confirmed=True,
                    reviewed=True,
                    finishedAt=now,
                    error="사용자에 의해 취소된 작업 회수",
                )
            except Exception as task_err:
                logger.warning("[zombie_reaper] 취소 태스크 원장 갱신 실패 (%s): %s", task_id, task_err)
    elif task_id:
        try:
            master_tasks.update_task(task_id, status="failed", finishedAt=now, error=notice_text)
        except Exception as task_err:
            logger.warning("[zombie_reaper] 실패 태스크 원장 갱신 실패 (%s): %s", task_id, task_err)
        try:
            await _notify_master_agent(room_id, task_id, notice_text, is_success=False, silent_notification=True)
        except Exception as notify_err:
            logger.warning("[zombie_reaper] 마스터 실패 보고 전달 실패 (task=%s): %s", task_id, notify_err)

    try:
        if not is_user_aborted:
            await current_broadcast({
                "type": "error",
                "roomId": room_id,
                "message": notice_text,
                "notifyLevel": "silent",
                "silentNotification": True,
            })
        await current_broadcast({"type": "active_runs", "activeRuns": build_active_runs_payload()})
    except Exception as bcast_err:
        logger.debug("[zombie_reaper] 좀비 회수 브로드캐스트 경고 (room=%s): %s", room_id, bcast_err)


async def _reap_single_zombie_room(
    room_id: str,
    snap: dict[str, Any] | None,
    matching_jobs: list[tuple[str, dict[str, Any]]],
    *,
    pid: int | None,
    elapsed: float,
    inactive_seconds: float,
    reap_reason: str,
    now: float,
    current_chat_db: Any,
    current_broadcast: Any,
    kill_job_fn: Any,
) -> None:
    """좀비 판정된 단일 방의 프로세스·런타임·DB·태스크 원장·브로드캐스트를 정리한다."""
    job_id, job_rec = matching_jobs[0] if matching_jobs else (None, None)
    logger.warning(
        "[zombie_reaper] 고아 세션 능동 회수: room=%s, pid=%s, elapsed=%.1fs, inactive=%.1fs, reason=%s",
        room_id,
        pid,
        elapsed,
        inactive_seconds,
        reap_reason,
    )

    task_id = (snap.get("taskId") if snap else None) or (job_rec.get("task_id") if job_rec else None)
    task_rec = master_tasks.get_task(task_id) if task_id else None
    effective_job_id = job_id or (snap.get("jobId") if isinstance(snap, dict) else None)
    stream_txt = (snap.get("streamText") if snap else "") or ""
    is_user_aborted = (
        is_job_user_cancelled(effective_job_id, room_key=room_id)
        or (task_rec and _is_task_rec_aborted(task_rec))
        or is_user_cancelled_reply_text(stream_txt)
    )
    consume_job_cancel_reason(effective_job_id, room_key=room_id)

    _safe_kill_pid(pid, check_alive=True, kill_job_fn=kill_job_fn, context="zombie_reaper")

    _active_agent_pids.pop(room_id, None)
    _room_live_snapshots.pop(room_id, None)
    _room_live_feeds.pop(room_id, None)
    _zombie_mono_tracker.pop(room_id, None)
    watch_task = _active_watch_tasks.pop(room_id, None)
    if watch_task and not watch_task.done():
        # watch_task가 서버 종료(detach)로 오인해 failed 상태를 덮어쓰지 않도록 전용 사유를 먼저 기록한다.
        mark_job_cancelled(effective_job_id, "zombie_reaped", room_key=room_id)
        watch_task.cancel()

    for j_id, rec in matching_jobs:
        _remove_web_job(j_id)
        if rec:
            _remove_job_files(rec.get("out_file"), rec.get("err_file"))

    asst_msg_id = (snap.get("asstMsgId") if snap else None) or (job_rec.get("msg_id") if job_rec else None)
    steps = snap.get("steps") if snap else None
    notice_text = f"⚠️ 비정상 종료 감지 및 자동 회수되었습니다. ({reap_reason})"

    if current_chat_db:
        if not asst_msg_id:
            try:
                msgs = _fetch_latest_messages(current_chat_db, room_id, limit=3)
                for m in reversed(msgs):
                    if m.get("role") in ("assistant", "agent") and not str(m.get("text") or "").strip():
                        asst_msg_id = m.get("id")
                        break
            except Exception as exc:
                logger.debug("[zombie_reaper] 빈 어시스턴트 메시지 탐색 실패 (room=%s): %s", room_id, exc)

        if asst_msg_id:
            try:
                final_txt = _resolve_zombie_final_text(stream_txt, notice_text, is_user_aborted=is_user_aborted)
                current_chat_db.update_message(
                    asst_msg_id,
                    text=final_txt,
                    steps=steps if steps else None,
                    created_at=now,
                    update_preview=True,
                )
            except Exception as db_err:
                logger.warning("[zombie_reaper] DB 메시지 회수 갱신 실패 (%s): %s", asst_msg_id, db_err)

        _safe_update_room_status(current_chat_db, room_id, "failed", now=now)

    await _finalize_zombie_task_and_broadcast(
        room_id=room_id,
        task_id=task_id,
        notice_text=notice_text,
        now=now,
        is_user_aborted=is_user_aborted,
        current_broadcast=current_broadcast,
    )
    poke_master_supervisor()


async def reap_zombie_sessions(
    max_inactive_seconds: float = 900.0,
    max_elapsed_seconds: float = 1800.0,
    *,
    max_active_elapsed_seconds: float | None = None,
    active_progress_window_seconds: float = 180.0,
) -> list[str]:
    """비정상 종료되거나 타임아웃된 고아(Zombie) 세션을 능동 감지하여 회수(Reap)한다.

    1. 프로세스 사망: PID가 기록되었으나 detached_pid_alive(pid)가 False인 경우
    2. 무응답 타임아웃: 최근 max_inactive_seconds (기본 15분) 동안 로그/에러로그/트랜스크립트/메모리/태스크 갱신이 없는 경우
    3. 최대 실행시간 초과: 기본 max_elapsed_seconds (30분) 초과 (단, 최근 활성 진행 중인 정상 장기 작업은 max_active_elapsed_seconds 까지 유예)
    """
    now = time.time()
    now_mono = time.monotonic()
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    kill_job_fn = _get_mod_attr("kill_job", kill_job)

    jobs_data = _load_web_jobs()
    jobs_by_room: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for j_id, rec in jobs_data.items():
        r_id = rec.get("room_id")
        if r_id:
            jobs_by_room.setdefault(r_id, []).append((j_id, rec))
    for entries in jobs_by_room.values():
        entries.sort(key=lambda item: float(item[1].get("started_at") or 0.0), reverse=True)

    candidate_rooms = set(_room_live_snapshots.keys()) | set(_active_agent_pids.keys()) | set(jobs_by_room.keys())
    for stale_rid in list(_zombie_mono_tracker.keys()):
        if stale_rid not in candidate_rooms:
            _zombie_mono_tracker.pop(stale_rid, None)

    reaped_rooms: list[str] = []
    for room_id in list(candidate_rooms):
        snap = _room_live_snapshots.get(room_id)
        matching_jobs = jobs_by_room.get(room_id, [])
        job_id, job_rec = matching_jobs[0] if matching_jobs else (None, None)

        is_zombie, reap_reason, pid, elapsed, inactive_seconds = _evaluate_zombie_status(
            room_id,
            snap,
            job_id,
            job_rec,
            now=now,
            now_mono=now_mono,
            max_inactive_seconds=max_inactive_seconds,
            max_elapsed_seconds=max_elapsed_seconds,
            max_active_elapsed_seconds=max_active_elapsed_seconds,
            active_progress_window_seconds=active_progress_window_seconds,
        )
        if not is_zombie:
            continue

        await _reap_single_zombie_room(
            room_id,
            snap,
            matching_jobs,
            pid=pid,
            elapsed=elapsed,
            inactive_seconds=inactive_seconds,
            reap_reason=reap_reason,
            now=now,
            current_chat_db=current_chat_db,
            current_broadcast=current_broadcast,
            kill_job_fn=kill_job_fn,
        )
        reaped_rooms.append(room_id)

    return reaped_rooms


async def run_zombie_reaper_loop(
    interval: float = 60.0,
    max_inactive_seconds: float = 900.0,
    max_elapsed_seconds: float = 1800.0,
    max_active_elapsed_seconds: float | None = 3600.0,
    active_progress_window_seconds: float = 180.0,
) -> None:
    """주기적으로 고아 세션을 감지하여 회수하는 백그라운드 루프."""
    eff_active_cap = (
        max(max_elapsed_seconds, float(max_active_elapsed_seconds))
        if max_active_elapsed_seconds is not None and max_active_elapsed_seconds > 0
        else max_elapsed_seconds
    )
    logger.info(
        "[zombie_reaper] 고아 세션 능동 회수 루프 가동 (주기: %.0f초, 무응답 한계: %.0f초, 최대 실행: %.0f초, 활성 상한: %.0f초)",
        interval,
        max_inactive_seconds,
        max_elapsed_seconds,
        eff_active_cap,
    )
    while not is_shutting_down():
        try:
            await asyncio.sleep(interval)
            if is_shutting_down():
                break
            reaped = await reap_zombie_sessions(
                max_inactive_seconds=max_inactive_seconds,
                max_elapsed_seconds=max_elapsed_seconds,
                max_active_elapsed_seconds=max_active_elapsed_seconds,
                active_progress_window_seconds=active_progress_window_seconds,
            )
            if reaped:
                logger.info("[zombie_reaper] 고아 세션 %d건 능동 회수 완료: %s", len(reaped), reaped)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.error("[zombie_reaper] 고아 세션 회수 루프 예외: %s", exc)
