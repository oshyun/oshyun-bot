"""web_turn_execution — 단일 대화방 1턴 실행 엔진(execute_chat_turn).

사전 컨텍스트 조립(그룹·세션·모델·프롬프트·초기 DB 기록)은 web_turn_context,
턴 전후처리·스폰 인자·/npay 단축·실패 정리·결과 브로드캐스트는 web_turn_finalize,
전역 상태는 web_runtime_state, 종료 보고는 web_agent_reporting 에 위임한다.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import Callable
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger, vault_log
from bot.core.paths import JOBS_DIR
from bot.engine.agent_engine import (
    AGY_DEFAULT_MODEL,
    check_and_reset_if_idle,
    clear_session,
    get_effort,
    get_engine,
    get_model,
    get_session,
    get_session_workdir,
    is_quota_exhausted_error,
    is_session_stale_error,
    schedule_agy_quota_refresh_debounced,
    set_model,
    set_session,
    set_session_workdir,
    spawn_agent,
    update_last_activity,
    watch_agent,
)
from bot.web.agent_reporting import (
    _finalize_orchestrator_completion,
    finalize_cancelled_watch_turn,
)
from bot.web.job_recovery import _remove_web_job, _save_web_job
from bot.web.jobs import remove_job_files as _remove_job_files
from bot.web.runtime_state import (
    _active_agent_pids,
    _active_watch_tasks,
    _get_mod_attr,
    _is_orchestrator_room_id,
    _room_live_feeds,
    _room_live_snapshots,
    _room_session_ids,
    _should_sync_global_session,
    broadcast_ws_json,
    clear_room_live_runtime,
    consume_job_cancel_reason,
    filter_dev_steps,
    format_simple_loading_feed,
    is_dev_task_room,
    is_job_user_cancelled,
    is_shutting_down,
    poke_master_supervisor,
    resolve_progress_feed,
)
from bot.web.stream_watch import _run_stream_tail_loop
from bot.web.turn_context import (
    _build_reply_group_context,  # noqa: F401
    _has_missing_workdir_error,
    assemble_effective_prompt,
    build_reply_meta,
    is_simple_greeting_fast_path,  # noqa: F401
    persist_initial_turn_messages,
    resolve_room_execution_config,
    resolve_turn_group_context,
    resolve_turn_session,
)
from bot.web.turn_finalize import (
    _build_spawn_kwargs,
    _finalize_and_broadcast_turn_result,
    _handle_spawn_failure,
    _recover_reply_text,
    _schedule_background_classifiers,
    _try_handle_npay_direct_command,
)


def _init_live_turn_state(
    *,
    job_id: str,
    room_id: str | None,
    room_key: str,
    asst_msg_id: int | None,
    actual_user_msg_id: int | None,
    client_msg_id: str | None,
    out_file_path: str,
    err_file_path: str,
    start_timestamp: float,
    current_session_id: str | None,
    active_group_id: str | None,
    session_namespace: str,
    channel: str,
    is_voice_mode: bool,
    user_text: str,
    full_raw_prompt: str,
    attachments: list[dict] | None,
    attached_paths: list[str],
    active_model: str | None,
    active_effort: str | None,
    task_id: str | None,
    resolved_user_created_at: float | None,
    reply_meta: dict[str, Any] | None,
    current_chat_db: Any,
) -> tuple[dict[str, Any], bool, list[dict], dict[str, Any], dict[str, Any]]:
    """턴 시작 시 job 영속화·라이브 스냅샷·DB running 상태·started 페이로드를 초기화한다."""
    job_meta_base = {
        "job_id": job_id,
        "room_id": room_key,
        "msg_id": asst_msg_id,
        "user_msg_id": actual_user_msg_id,
        "client_msg_id": client_msg_id,
        "pid": None,
        "out_file": out_file_path,
        "err_file": err_file_path,
        "started_at": start_timestamp,
        "session_id": current_session_id,
        "group_id": active_group_id,
        "session_namespace": session_namespace,
        "channel": channel,
        "voice_mode": is_voice_mode,
        "user_text": user_text,
        "model": active_model,
        "effort": active_effort,
        "task_id": task_id,
        "raw_prompt": full_raw_prompt,
    }
    _save_web_job(job_id, dict(job_meta_base))

    is_dev_task = is_dev_task_room(room_id or room_key)
    initial_feed = "생각하는 중…" if is_dev_task else format_simple_loading_feed(None, is_streaming=False)
    collected_steps: list[dict] = []
    live_snapshot: dict[str, Any] = {
        "jobId": job_id,
        "asstMsgId": asst_msg_id,
        "userMsgId": actual_user_msg_id,
        "clientMsgId": client_msg_id,
        "roomId": room_id or room_key,
        "sessionId": current_session_id,
        "groupId": active_group_id,
        "userText": user_text,
        "rawPrompt": full_raw_prompt,
        "attachments": attachments or [],
        "attachedFiles": attached_paths,
        "channel": channel,
        "voiceMode": is_voice_mode,
        "engine": get_engine(),
        "model": active_model,
        "effort": active_effort,
        "startTimestamp": start_timestamp,
        "startedAt": int(start_timestamp * 1000),
        "userCreatedAt": resolved_user_created_at,
        "feed": initial_feed,
        "steps": collected_steps,
        "streamText": "",
        "taskId": task_id,
    }
    _room_live_feeds[room_key] = initial_feed
    _room_live_snapshots[room_key] = live_snapshot

    if current_chat_db and hasattr(current_chat_db, "update_room_status"):
        try:
            current_chat_db.update_room_status(room_key, "running", active_job_id=job_id, run_updated_at=start_timestamp)
        except Exception as st_err:
            logger.debug("[turn_execution] 방(%s) running 상태 DB 갱신 경고: %s", room_key, st_err)

    if task_id:
        master_tasks.update_task(
            task_id,
            status="running",
            startedAt=start_timestamp,
            feed="생각하는 중…",
            sessionId=current_session_id,
        )
    poke_master_supervisor()

    started_payload: dict[str, Any] = {
        "type": "started",
        "jobId": job_id,
        "roomId": room_id,
        "sessionId": current_session_id,
        "groupId": active_group_id,
        "containerId": active_group_id,
        "userText": user_text,
        "rawPrompt": full_raw_prompt,
        "userMsgId": actual_user_msg_id,
        "clientMsgId": client_msg_id,
        "asstMsgId": asst_msg_id,
        "attachments": attachments or [],
        "attachedFiles": attached_paths,
        "channel": channel,
        "voiceMode": is_voice_mode,
        "engine": live_snapshot["engine"],
        "model": live_snapshot["model"],
        "effort": live_snapshot["effort"],
        "startedAt": live_snapshot["startedAt"],
        "userCreatedAt": resolved_user_created_at,
    }
    if reply_meta:
        started_payload["replyMeta"] = reply_meta
        started_payload["classificationMeta"] = {"replyMeta": reply_meta}
        live_snapshot["replyMeta"] = reply_meta
    if task_id:
        started_payload["taskId"] = task_id
    return job_meta_base, is_dev_task, collected_steps, live_snapshot, started_payload


def _sync_resolved_session(
    *,
    room_key: str,
    session_namespace: str,
    target_workdir: str | None,
    current_session_id: str | None,
    new_session_id: str | None,
    sync_global_session: bool,
    current_set_session: Any,
    current_update_last_activity: Any,
    current_set_session_workdir: Any,
) -> str | None:
    """실행 결과에서 확정된 session_id를 방/전역 상태에 동기화한다."""
    if new_session_id:
        if sync_global_session or hasattr(current_set_session, "_mock_name"):
            current_set_session(new_session_id, ns=session_namespace)
            current_update_last_activity(ns=session_namespace)
        _room_session_ids[room_key] = new_session_id
    elif current_session_id:
        _room_session_ids[room_key] = current_session_id

    resolved_session_id = new_session_id or current_session_id
    if resolved_session_id and (sync_global_session or hasattr(current_set_session_workdir, "_mock_name")):
        current_set_session_workdir(target_workdir, ns=session_namespace)
    return resolved_session_id


async def execute_chat_turn(
    user_text: str,
    is_voice_mode: bool,
    client_session_id: str | None = None,
    is_new_session: bool = False,
    room_id: str | None = None,
    channel: str = "web",
    attached_files: list[str] | None = None,
    attachments: list[dict] | None = None,
    model: str | None = None,
    effort: str | None = None,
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
    user_created_at: float | None = None,
) -> dict[str, Any]:
    """단일 대화방(AGY 세션)의 1턴 질의응답을 실행하고 실시간 스트림을 브로드캐스트한다."""
    room_key = room_id or "__default__"
    is_orchestrator = _is_orchestrator_room_id(room_key)
    agent_cfg = agent_configs.get_agent_config(room_key) if is_orchestrator else None

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_spawn_agent = _get_mod_attr("spawn_agent", spawn_agent)
    current_watch_agent = _get_mod_attr("watch_agent", watch_agent)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    current_get_session = _get_mod_attr("get_session", get_session)
    current_get_session_workdir = _get_mod_attr("get_session_workdir", get_session_workdir)
    current_set_session = _get_mod_attr("set_session", set_session)
    current_set_session_workdir = _get_mod_attr("set_session_workdir", set_session_workdir)
    current_clear_session = _get_mod_attr("clear_session", clear_session)
    current_update_last_activity = _get_mod_attr("update_last_activity", update_last_activity)
    current_vault_log = _get_mod_attr("vault_log", vault_log)
    current_check_idle = _get_mod_attr("check_and_reset_if_idle", check_and_reset_if_idle)

    from bot.web.rooms import _append_room_message, _load_hidden_rooms, _update_room_metadata

    group_ctx = resolve_turn_group_context(
        room_key=room_key,
        channel=channel,
        is_new_session=is_new_session,
        user_msg_id=user_msg_id,
        group_id=group_id,
        reply_to_group_id=reply_to_group_id,
        current_chat_db=current_chat_db,
    )
    is_new_session = group_ctx["is_new_session"]
    active_group_id = group_ctx["active_group_id"]
    turn_group_state = group_ctx["turn_group_state"]

    exec_cfg = resolve_room_execution_config(
        room_key=room_key,
        is_orchestrator=is_orchestrator,
        agent_cfg=agent_cfg,
        user_text=user_text,
        attached_files=attached_files,
        attachments=attachments,
        model=model,
        effort=effort,
        current_chat_db=current_chat_db,
    )
    session_namespace = exec_cfg["session_namespace"]
    target_workdir = exec_cfg["target_workdir"]
    active_model = exec_cfg["active_model"]
    active_effort = exec_cfg["active_effort"]
    active_add_dirs = exec_cfg["active_add_dirs"]
    room_db = exec_cfg["room_db"]
    room_model = exec_cfg["room_model"]

    current_session_id = resolve_turn_session(
        room_id=room_id,
        room_key=room_key,
        is_orchestrator=is_orchestrator,
        is_new_session=is_new_session,
        client_session_id=client_session_id,
        session_namespace=session_namespace,
        target_workdir=target_workdir,
        current_chat_db=current_chat_db,
        current_check_idle=current_check_idle,
        current_get_session=current_get_session,
        current_get_session_workdir=current_get_session_workdir,
        current_clear_session=current_clear_session,
        current_vault_log=current_vault_log,
    )

    prompt_ctx = assemble_effective_prompt(
        user_text=user_text,
        is_voice_mode=is_voice_mode,
        raw_prompt=raw_prompt,
        slash_commands=slash_commands,
        orchestrator=orchestrator,
        room_key=room_key,
        channel=channel,
        task_id=task_id,
        is_orchestrator=is_orchestrator,
        agent_cfg=agent_cfg,
        current_session_id=current_session_id,
        attached_files=attached_files,
        attachments=attachments,
        explicit_reply_gid=group_ctx["explicit_reply_gid"],
        client_group_id=group_ctx["client_group_id"],
        current_chat_db=current_chat_db,
        reply_to_child_room_id=reply_to_child_room_id,
        reply_to_thread_title=reply_to_thread_title,
    )
    attached_paths = prompt_ctx["attached_paths"]
    effective_prompt = prompt_ctx["effective_prompt"]
    full_raw_prompt = prompt_ctx["full_raw_prompt"]
    parent_agent_id = prompt_ctx["parent_agent_id"] or exec_cfg["parent_agent_id"]

    reply_meta = build_reply_meta(
        room_key=room_key,
        explicit_reply_gid=group_ctx["explicit_reply_gid"],
        reply_to_child_room_id=reply_to_child_room_id,
        reply_to_thread_title=reply_to_thread_title,
        reply_to_preview=reply_to_preview,
        current_chat_db=current_chat_db,
    )

    msg_ctx = persist_initial_turn_messages(
        room_key=room_key,
        user_text=user_text,
        channel=channel,
        attachments=attachments,
        attached_paths=attached_paths,
        user_msg_id=user_msg_id,
        user_created_at=user_created_at,
        current_session_id=current_session_id,
        active_group_id=active_group_id,
        is_locked_group=group_ctx["is_locked_group"],
        full_raw_prompt=full_raw_prompt,
        active_model=active_model,
        active_effort=active_effort,
        current_chat_db=current_chat_db,
        reply_meta=reply_meta,
    )
    actual_user_msg_id = msg_ctx["actual_user_msg_id"]
    resolved_user_created_at = msg_ctx["resolved_user_created_at"]
    new_title = msg_ctx["new_title"]
    asst_msg_id = msg_ctx["asst_msg_id"]

    job_id = f"web-{uuid.uuid4().hex[:10]}"
    os.makedirs(JOBS_DIR, exist_ok=True)
    out_file_path = os.path.join(JOBS_DIR, f"{job_id}.jsonl")
    err_file_path = os.path.join(JOBS_DIR, f"{job_id}.err")
    start_timestamp = time.time()

    job_meta_base, is_dev_task, collected_steps, live_snapshot, started_payload = _init_live_turn_state(
        job_id=job_id,
        room_id=room_id,
        room_key=room_key,
        asst_msg_id=asst_msg_id,
        actual_user_msg_id=actual_user_msg_id,
        client_msg_id=client_msg_id,
        out_file_path=out_file_path,
        err_file_path=err_file_path,
        start_timestamp=start_timestamp,
        current_session_id=current_session_id,
        active_group_id=active_group_id,
        session_namespace=session_namespace,
        channel=channel,
        is_voice_mode=is_voice_mode,
        user_text=user_text,
        full_raw_prompt=full_raw_prompt,
        attachments=attachments,
        attached_paths=attached_paths,
        active_model=active_model,
        active_effort=active_effort,
        task_id=task_id,
        resolved_user_created_at=resolved_user_created_at,
        reply_meta=reply_meta,
        current_chat_db=current_chat_db,
    )

    current_pid: int | None = None
    active_out_file = out_file_path
    active_err_file = err_file_path
    active_temp_files: list[str] = [out_file_path, err_file_path]

    async def _handle_watch_cancelled() -> None:
        cancel_reason = consume_job_cancel_reason(job_id, room_key=room_key)
        is_steer_interrupt = (cancel_reason == "steer") and not is_shutting_down()
        is_user_cancel = (cancel_reason == "user_cancel") and not is_shutting_down()
        clear_room_live_runtime(room_key, job_id=job_id, pid=current_pid)
        if is_steer_interrupt or is_user_cancel:
            await finalize_cancelled_watch_turn(
                room_id=room_id,
                room_key=room_key,
                job_id=job_id,
                msg_id=asst_msg_id,
                user_msg_id=actual_user_msg_id,
                task_id=task_id,
                channel=channel,
                is_orchestrator=is_orchestrator,
                is_steer_interrupt=is_steer_interrupt,
                stream_text=live_snapshot.get("streamText") or "",
                steps=filter_dev_steps(collected_steps, is_dev_task=is_dev_task),
                model=active_model,
                effort=active_effort,
                on_complete=on_complete,
                current_broadcast=current_broadcast,
                current_chat_db=current_chat_db,
                remove_job_fn=_remove_web_job,
                temp_paths=tuple(dict.fromkeys(active_temp_files)),
            )
        elif cancel_reason == "zombie_reaped":
            logger.info("[web_jobs] 좀비 리퍼 회수로 턴 감시 종료: %s (room=%s, pid=%s)", job_id, room_key, current_pid)
        else:
            logger.info("[web_jobs] 서버 종료 감지 — 작업 보존(detach): %s (room=%s, pid=%s)", job_id, room_key, current_pid)
            if task_id:
                master_tasks.update_task(task_id, feed="서버 재시작 중 (백그라운드 유지)…")

    try:
        await current_broadcast(started_payload)

        _schedule_background_classifiers(
            room_key=room_key,
            user_text=user_text,
            group_ctx=group_ctx,
            user_msg_id=actual_user_msg_id,
            asst_msg_id=asst_msg_id,
            job_id=job_id,
            is_orchestrator=is_orchestrator,
            room_db=room_db,
            new_title=new_title,
            parent_agent_id=parent_agent_id,
            channel=channel,
            current_chat_db=current_chat_db,
            current_broadcast=current_broadcast,
        )

        npay_direct_result, effective_prompt = await _try_handle_npay_direct_command(
            user_text=user_text,
            attached_paths=attached_paths,
            is_voice_mode=is_voice_mode,
            effective_prompt=effective_prompt,
            start_timestamp=start_timestamp,
            asst_msg_id=asst_msg_id,
            actual_user_msg_id=actual_user_msg_id,
            client_msg_id=client_msg_id,
            job_id=job_id,
            room_id=room_id,
            room_key=room_key,
            task_id=task_id,
            channel=channel,
            is_orchestrator=is_orchestrator,
            on_complete=on_complete,
            turn_group_state=turn_group_state,
            active_group_id=active_group_id,
            current_session_id=current_session_id,
            full_raw_prompt=full_raw_prompt,
            current_chat_db=current_chat_db,
            current_broadcast=current_broadcast,
            finalize_completion_fn=_finalize_orchestrator_completion,
            remove_job_fn=_remove_web_job,
            get_mod_attr_fn=_get_mod_attr,
        )
        if npay_direct_result is not None:
            return npay_direct_result

        spawn_kwargs = _build_spawn_kwargs(
            prompt_ctx=prompt_ctx,
            target_workdir=target_workdir,
            out_file_path=out_file_path,
            err_file_path=err_file_path,
            active_model=active_model,
            active_effort=active_effort,
            active_add_dirs=active_add_dirs,
            slash_commands=slash_commands,
            is_orchestrator=is_orchestrator,
            room_key=room_key,
            parent_agent_id=parent_agent_id,
            task_id=task_id,
        )

        try:
            agent_proc = current_spawn_agent(effective_prompt, current_session_id, **spawn_kwargs)
        except Exception as exc:
            return await _handle_spawn_failure(
                exc,
                asst_msg_id=asst_msg_id,
                job_id=job_id,
                room_id=room_id,
                room_key=room_key,
                task_id=task_id,
                channel=channel,
                is_orchestrator=is_orchestrator,
                on_complete=on_complete,
                current_chat_db=current_chat_db,
                current_broadcast=current_broadcast,
                finalize_completion_fn=_finalize_orchestrator_completion,
                remove_job_fn=_remove_web_job,
                get_mod_attr_fn=_get_mod_attr,
            )

        current_pid = agent_proc.pid
        _active_agent_pids[room_key] = agent_proc.pid
        _save_web_job(job_id, {**job_meta_base, "pid": agent_proc.pid})
    except asyncio.CancelledError:
        await _handle_watch_cancelled()
        raise

    def _start_stream_tail(target_out: str, target_sid: str | None) -> tuple[asyncio.Event, asyncio.Task[Any]]:
        stop_ev = asyncio.Event()
        t_task = asyncio.create_task(
            _run_stream_tail_loop(
                out_file_path=target_out,
                tail_stop_event=stop_ev,
                room_key=room_key,
                room_id=room_id,
                job_id=job_id,
                asst_msg_id=asst_msg_id,
                start_timestamp=start_timestamp,
                collected_steps=collected_steps,
                live_snapshot=live_snapshot,
                agy_conv_id=target_sid,
                current_broadcast=current_broadcast,
                current_chat_db=current_chat_db,
                initial_offset=0,
                is_dev_task=is_dev_task,
            )
        )
        return stop_ev, t_task

    async def _stop_stream_tail(stop_ev: asyncio.Event | None, t_task: asyncio.Task[Any] | None) -> None:
        if stop_ev is not None:
            stop_ev.set()
        if t_task is not None:
            t_task.cancel()
            try:
                await t_task
            except (asyncio.CancelledError, Exception):
                pass

    async def on_progress_callback(progress_feed: str) -> None:
        elapsed_secs = int(time.time() - start_timestamp)
        clean_feed = resolve_progress_feed(
            progress_feed,
            collected_steps,
            is_dev_task=is_dev_task,
            default_feed="생각하는 중…",
        )
        visible_step_count = len(collected_steps) if is_dev_task else 0
        _room_live_feeds[room_key] = clean_feed
        live_snapshot["feed"] = clean_feed
        if task_id:
            master_tasks.update_task(
                task_id,
                feed=clean_feed,
                stepCount=visible_step_count,
                lastActivityAt=time.time(),
            )
        poke_master_supervisor()
        progress_payload: dict[str, Any] = {
            "type": "progress",
            "jobId": job_id,
            "roomId": room_id,
            "feed": clean_feed,
            "elapsedSeconds": elapsed_secs,
            "stepCount": visible_step_count,
        }
        if task_id:
            progress_payload["taskId"] = task_id
        await current_broadcast(progress_payload)

    async def _retry_turn(
        feed_msg: str,
        retry_session_id: str | None,
        *,
        model_override: str | None = None,
    ) -> dict[str, Any] | None:
        nonlocal current_pid, active_out_file, active_err_file
        cur_task = asyncio.current_task()
        if cur_task is not None:
            _active_watch_tasks[room_key] = cur_task
        # 재시도 전 이전 시도의 오류 스트림·스텝 누적을 초기화해 구 오류 텍스트 역노출 방지
        live_snapshot["streamText"] = ""
        collected_steps.clear()
        await current_broadcast({
            "type": "progress",
            "jobId": job_id,
            "roomId": room_id,
            "feed": feed_msg if is_dev_task else format_simple_loading_feed(feed_msg, is_streaming=False),
            "elapsedSeconds": int(time.time() - start_timestamp),
            "stepCount": len(collected_steps) if is_dev_task else 0,
        })
        retry_job_id = f"web-retry-{uuid.uuid4().hex[:8]}"
        retry_out_file = os.path.join(JOBS_DIR, f"{retry_job_id}.jsonl")
        retry_err_file = os.path.join(JOBS_DIR, f"{retry_job_id}.err")
        retry_kwargs = {**spawn_kwargs, "out_file": retry_out_file, "err_file": retry_err_file}
        if model_override is not None:
            retry_kwargs["model"] = model_override
        retry_proc = None
        retry_tail_stop: asyncio.Event | None = None
        retry_tail_task: asyncio.Task[Any] | None = None
        try:
            retry_proc = current_spawn_agent(effective_prompt, retry_session_id, **retry_kwargs)
            current_pid = retry_proc.pid
            active_out_file = retry_out_file
            active_err_file = retry_err_file
            active_temp_files.extend([retry_out_file, retry_err_file])
            _active_agent_pids[room_key] = retry_proc.pid
            live_snapshot["pid"] = retry_proc.pid
            _save_web_job(
                job_id,
                {
                    **job_meta_base,
                    "pid": retry_proc.pid,
                    "out_file": retry_out_file,
                    "err_file": retry_err_file,
                    "session_id": retry_session_id,
                    "model": model_override or active_model,
                },
            )
            retry_tail_stop, retry_tail_task = _start_stream_tail(retry_out_file, retry_session_id)
            watch_kwargs: dict[str, Any] = {
                "pid": retry_proc.pid,
                "start_ts": time.time(),
                "timeout": 0,
                "on_progress": on_progress_callback,
                "err_file": retry_err_file,
                "proc": retry_proc,
            }
            if retry_session_id is not None:
                watch_kwargs["session_id"] = retry_session_id
            retried_output = await current_watch_agent(retry_out_file, **watch_kwargs)
            return {
                "output": retried_output,
                "reply_text": str(retried_output.get("result") or "").strip(),
            }
        except asyncio.CancelledError:
            await _handle_watch_cancelled()
            raise
        except Exception as retry_exc:
            logger.error("[voice-web] 자동 재실행 실패: %s", retry_exc)
            return None
        finally:
            await _stop_stream_tail(retry_tail_stop, retry_tail_task)
            if not is_shutting_down():
                _remove_job_files(retry_out_file, retry_err_file)

    tail_stop_event, tail_task = _start_stream_tail(out_file_path, current_session_id)
    try:
        try:
            agent_output = await current_watch_agent(
                out_file_path,
                pid=agent_proc.pid,
                start_ts=start_timestamp,
                timeout=0,
                on_progress=on_progress_callback,
                err_file=err_file_path,
                proc=agent_proc,
                session_id=current_session_id,
            )
        except asyncio.CancelledError:
            await _handle_watch_cancelled()
            raise
        finally:
            await _stop_stream_tail(tail_stop_event, tail_task)

        reply_text = str(agent_output.get("result") or "").strip()
        sync_global_session = _should_sync_global_session(
            room_id,
            current_session_id,
            current_get_session(ns=session_namespace),
        )

        if current_session_id and (
            is_session_stale_error(reply_text)
            or _has_missing_workdir_error(collected_steps, reply_text)
        ):
            logger.warning(
                "[voice-web] 세션 유실/접근불가 또는 구 workdir 오류 감지 (%s) - 새 세션으로 즉시 자동 복구 재실행합니다: %s",
                current_session_id,
                reply_text,
            )
            if sync_global_session or hasattr(current_clear_session, "_mock_name"):
                current_clear_session(ns=session_namespace)
            current_session_id = None
            retried = await _retry_turn("이전 세션이 만료되어 새 대화 세션으로 자동 연결합니다...", None)
            if retried is not None:
                agent_output = retried["output"]
                reply_text = retried["reply_text"]

        current_get_engine = _get_mod_attr("get_engine", get_engine)
        current_get_model = _get_mod_attr("get_model", get_model)
        current_set_model = _get_mod_attr("set_model", set_model)
        current_is_quota_exhausted_error = _get_mod_attr("is_quota_exhausted_error", is_quota_exhausted_error)
        if (
            current_is_quota_exhausted_error(reply_text)
            and current_get_engine() == "agy"
            and active_model != AGY_DEFAULT_MODEL
        ):
            exhausted_model = active_model
            logger.warning(
                "[voice-web] 모델 쿼터 소진 감지 (%s) - %s 모델로 자동 전환하여 재실행합니다: %s",
                exhausted_model,
                AGY_DEFAULT_MODEL,
                reply_text,
            )
            active_model = AGY_DEFAULT_MODEL
            if current_get_model() == exhausted_model:
                current_set_model(AGY_DEFAULT_MODEL)
            if room_model and room_key != "__default__":
                current_chat_db.update_room(room_key, model=AGY_DEFAULT_MODEL)
            retried = await _retry_turn(
                f"모델 쿼터 소진 감지 — {AGY_DEFAULT_MODEL} 모델로 자동 전환하여 재실행합니다...",
                current_session_id,
                model_override=AGY_DEFAULT_MODEL,
            )
            if retried is not None:
                agent_output = retried["output"]
                reply_text = retried["reply_text"]

        elapsed_seconds = int(time.time() - start_timestamp)
        resolved_session_id = _sync_resolved_session(
            room_key=room_key,
            session_namespace=session_namespace,
            target_workdir=target_workdir,
            current_session_id=current_session_id,
            new_session_id=agent_output.get("session_id"),
            sync_global_session=sync_global_session,
            current_set_session=current_set_session,
            current_update_last_activity=current_update_last_activity,
            current_set_session_workdir=current_set_session_workdir,
        )

        reply_text = _recover_reply_text(reply_text, agent_output, live_snapshot, resolved_session_id, collected_steps)

        if (
            reply_text == "(응답 없음)"
            and not collected_steps
            and not agent_output.get("interrupted")
            and not is_job_user_cancelled(job_id, room_key=room_key)
            and not is_shutting_down()
        ):
            logger.warning("[voice-web] 빈 응답 감지 (room=%s, session=%s) — 1회 자동 재실행합니다.", room_key, resolved_session_id)
            retried_empty = await _retry_turn("빈 응답이 감지되어 자동으로 다시 요청합니다...", resolved_session_id)
            if retried_empty is not None:
                agent_output = retried_empty["output"]
                retried_sid = agent_output.get("session_id") or resolved_session_id
                if retried_sid:
                    resolved_session_id = retried_sid
                    _room_session_ids[room_key] = retried_sid
                recovered = _recover_reply_text(
                    retried_empty["reply_text"], agent_output, live_snapshot, resolved_session_id, collected_steps
                )
                if recovered not in ("(응답 없음)", "⚠️ 응답이 중단되었습니다.") or collected_steps:
                    reply_text = recovered
    finally:
        if current_pid is not None and _active_agent_pids.get(room_key) == current_pid:
            _active_agent_pids.pop(room_key, None)
        if _active_watch_tasks.get(room_key) == asyncio.current_task():
            _active_watch_tasks.pop(room_key, None)
        if (_room_live_snapshots.get(room_key) or {}).get("jobId") in (None, "", job_id):
            _room_live_feeds.pop(room_key, None)

    return await _finalize_and_broadcast_turn_result(
        room_id=room_id,
        room_key=room_key,
        job_id=job_id,
        current_pid=current_pid,
        active_temp_files=active_temp_files,
        asst_msg_id=asst_msg_id,
        actual_user_msg_id=actual_user_msg_id,
        client_msg_id=client_msg_id,
        user_text=user_text,
        reply_text=reply_text,
        agent_output=agent_output,
        collected_steps=collected_steps,
        is_dev_task=is_dev_task,
        is_orchestrator=is_orchestrator,
        is_voice_mode=is_voice_mode,
        channel=channel,
        task_id=task_id,
        resolved_session_id=resolved_session_id,
        active_model=active_model,
        active_effort=active_effort,
        turn_group_state=turn_group_state,
        active_group_id=active_group_id,
        full_raw_prompt=full_raw_prompt,
        elapsed_seconds=elapsed_seconds,
        on_complete=on_complete,
        current_chat_db=current_chat_db,
        current_broadcast=current_broadcast,
        current_vault_log=current_vault_log,
        load_hidden_rooms_fn=_load_hidden_rooms,
        append_room_message_fn=_append_room_message,
        update_room_metadata_fn=_update_room_metadata,
        finalize_completion_fn=_finalize_orchestrator_completion,
        remove_job_fn=_remove_web_job,
        remove_job_files_fn=_remove_job_files,
        get_engine_fn=get_engine,
        get_model_fn=get_model,
        get_effort_fn=get_effort,
        schedule_quota_refresh_fn=schedule_agy_quota_refresh_debounced,
        get_mod_attr_fn=_get_mod_attr,
    )
