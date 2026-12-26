"""web_turn_finalize — 단일 턴의 사전 보조 처리·실패 정리·결과 영속화/브로드캐스트 모듈.

`turn_execution.execute_chat_turn`에서 분리된 턴 전후처리(백그라운드 분류기 예약,
스폰 인자 조립, /npay 직접 명령 단축 경로, 기동 실패 정리, 빈 응답 복구,
완료 결과 DB 영속화·오케스트레이터 보고·메모리 기록·WS 브로드캐스트)를 담당한다.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

import bot.core.child_error_report as child_error_report
from bot.core.bot_logger import logger
from bot.core.paths import DEFAULT_SSL_CERT_FILE
from bot.engine.agent_engine import (
    fmt_cost,
    get_effort,
    get_engine,
    get_model,
    schedule_agy_quota_refresh_debounced,
)
from bot.engine.stream_parser import (
    _EMPTY_OUTPUT_TEXT,
    _NO_RESULT_TEXT,
    extract_agy_transcript_final_response,
)
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL
from bot.web.agent_reporting import (
    _finalize_orchestrator_completion,
    record_orchestrator_memory_if_needed,
)
from bot.web.job_recovery import _remove_web_job
from bot.web.jobs import remove_job_files as _remove_job_files
from bot.web.runtime_state import (
    EXPERT_CODING_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    ORCHESTRATOR_ROOM_IDS,
    WEB_PORT,
    WEB_TOKEN,
    _get_mod_attr,
    _room_group_ids,
    _room_last_turn_times,
    _room_live_snapshots,
    clear_room_live_runtime,
    filter_dev_steps,
    poke_master_supervisor,
)
from bot.web.speech import VOICE_MODE_PROMPT_SUFFIX, clean_text_for_speech
from bot.web.turn_context import is_simple_greeting_fast_path

_EMPTY_OR_PLACEHOLDER_REPLIES = (
    "",
    _EMPTY_OUTPUT_TEXT,
    _NO_RESULT_TEXT,
    "(결과 없음)",
    "(빈 출력)",
    "⚠️ 응답이 중단되었습니다.",
    "(도구 실행이 완료되었습니다)",
    "(응답 없음)",
)


def _schedule_background_classifiers(
    *,
    room_key: str,
    user_text: str,
    group_ctx: dict[str, Any],
    user_msg_id: int | None,
    asst_msg_id: int | None,
    job_id: str,
    is_orchestrator: bool,
    room_db: dict[str, Any] | None,
    new_title: str,
    parent_agent_id: str | None,
    channel: str,
    current_chat_db: Any,
    current_broadcast: Any,
) -> None:
    try:
        from bot.web.container_classifier import (
            schedule_room_container_classification,
            schedule_turn_container_classification,
            should_skip_turn_classification,
        )
        explicit_reply_gid = group_ctx["explicit_reply_gid"]
        is_new_session = group_ctx["is_new_session"]
        is_prev_scheduled = group_ctx["is_prev_scheduled"]
        if not explicit_reply_gid and os.getenv("WEB_TURN_CONTAINER_CLASSIFY", "0").strip() == "1":
            skip_ai = should_skip_turn_classification(
                user_text,
                is_new_session=is_new_session,
                explicit_reply_gid=explicit_reply_gid,
                channel=channel,
            ) or is_simple_greeting_fast_path(user_text)
            schedule_turn_container_classification(
                room_key=room_key,
                user_text=user_text,
                optimistic_group_id=group_ctx["active_group_id"],
                was_merged_into_latest=group_ctx["was_merged_into_latest"],
                latest_existing_group_id=None if (is_new_session or is_prev_scheduled) else group_ctx["latest_existing_gid"],
                inactivity_gap=group_ctx["inactivity_gap"],
                user_msg_id=user_msg_id,
                asst_msg_id=asst_msg_id,
                job_id=job_id,
                turn_group_state=group_ctx["turn_group_state"],
                chat_db_mod=current_chat_db,
                broadcast_fn=current_broadcast,
                room_group_ids_map=_room_group_ids,
                live_snapshots_map=_room_live_snapshots,
                skip_ai_attach_fallback=skip_ai,
                allow_short_continuation_attach=bool(not is_new_session and not group_ctx["is_expired_or_scheduled"]),
            )
        if not is_orchestrator and room_db and not room_db.get("containerId"):
            schedule_room_container_classification(
                room_id=room_key,
                title=new_title,
                message=user_text,
                parent_agent_id=parent_agent_id,
                chat_db_mod=current_chat_db,
                broadcast_fn=current_broadcast,
            )
    except Exception as cls_err:
        logger.debug("[turn_execution] 백그라운드 컨테이너 분류 예약 생략: %s", cls_err)


def _recover_reply_text(
    reply_text: str,
    agent_output: dict[str, Any],
    live_snapshot: dict[str, Any],
    resolved_session_id: str | None,
    collected_steps: list[dict],
) -> str:
    if not reply_text or reply_text in _EMPTY_OR_PLACEHOLDER_REPLIES:
        curr_stream = (live_snapshot.get("streamText") or "").strip()
        if curr_stream:
            reply_text = curr_stream
        elif resolved_session_id:
            transcript_txt = extract_agy_transcript_final_response(resolved_session_id)
            if transcript_txt:
                reply_text = transcript_txt

    if not reply_text or reply_text in (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, "(결과 없음)", "(빈 출력)"):
        curr_stream = (live_snapshot.get("streamText") or "").strip()
        if curr_stream:
            return curr_stream
        if agent_output.get("interrupted"):
            return "⚠️ 응답이 중단되었습니다."
        if collected_steps:
            return "(도구 실행이 완료되었습니다)"
        return "(응답 없음)"
    return reply_text


def _resolve_log_tag(channel: str, is_orchestrator: bool, room_key: str, is_voice_mode: bool) -> str:
    if channel == MASTER_PATROL_CHANNEL:
        return "정기점검"
    if channel == "schedule_trigger":
        return "🔔 스케줄"
    if is_orchestrator:
        if room_key == EXPERT_VAULT_ROOM_ID:
            return "세컨브레인"
        if room_key == EXPERT_CODING_ROOM_ID:
            return "봇개발"
        return "마스터에이전트"
    if channel == "orchestrator":
        return "세션지시"
    return "🎙️ 음성대화" if is_voice_mode else "🌐 웹대화"


def _safe_update_room_status(chat_db_mod: Any, room_key: str, status: str, ts: float) -> None:
    if chat_db_mod and hasattr(chat_db_mod, "update_room_status"):
        try:
            chat_db_mod.update_room_status(room_key, status, active_job_id=None, run_updated_at=ts)
        except Exception:
            pass


def _build_spawn_kwargs(
    *,
    prompt_ctx: dict[str, Any],
    target_workdir: str,
    out_file_path: str,
    err_file_path: str,
    active_model: str,
    active_effort: str | None,
    active_add_dirs: list[str] | None,
    slash_commands: bool,
    is_orchestrator: bool,
    room_key: str,
    parent_agent_id: str | None,
    task_id: str | None,
) -> dict[str, Any]:
    """에이전트 실행(spawn_agent)에 전달할 키워드 인자와 환경변수를 조립한다."""
    use_orchestrator = prompt_ctx["use_orchestrator"]
    is_expert_vault = prompt_ctx["is_expert_vault"]
    is_expert_coding = prompt_ctx["is_expert_coding"]
    is_custom_agent = prompt_ctx["is_custom_agent"]

    spawn_kwargs: dict[str, Any] = {
        "workdir": target_workdir,
        "out_file": out_file_path,
        "err_file": err_file_path,
        "web": not use_orchestrator and not is_expert_vault and not is_expert_coding and not is_custom_agent,
        "model": active_model,
        "effort": active_effort,
    }
    if active_add_dirs is not None:
        spawn_kwargs["add_dirs"] = active_add_dirs
    if slash_commands:
        spawn_kwargs["slash_commands"] = True
    if use_orchestrator:
        spawn_kwargs["orchestrator"] = True
    elif is_expert_vault:
        spawn_kwargs["expert_vault"] = True
    elif is_expert_coding:
        spawn_kwargs["expert_coding"] = True
    if is_orchestrator:
        spawn_kwargs["agent_id"] = room_key

    extra_env: dict[str, str] = {}
    if use_orchestrator or is_expert_vault or is_expert_coding or is_custom_agent:
        ssl_enabled = os.getenv("WEB_SSL_ENABLED", "").lower() not in ("0", "false", "no") and os.path.exists(DEFAULT_SSL_CERT_FILE)
        proto = "https" if ssl_enabled else "http"
        extra_env.update({
            "OSHYUN_ORCHESTRATOR_API_URL": f"{proto}://127.0.0.1:{WEB_PORT}",
            "OSHYUN_ORCHESTRATOR_TOKEN": WEB_TOKEN,
            "OSHYUN_AGENT_ROOM_ID": room_key,
        })
    else:
        extra_env["OSHYUN_AGENT_ROOM_ID"] = room_key
        if parent_agent_id:
            extra_env["OSHYUN_PARENT_AGENT_ID"] = str(parent_agent_id)
        if task_id:
            extra_env["OSHYUN_TASK_ID"] = str(task_id)
    if extra_env:
        spawn_kwargs["extra_env"] = extra_env
    return spawn_kwargs


async def _try_handle_npay_direct_command(
    *,
    user_text: str,
    attached_paths: list[str],
    is_voice_mode: bool,
    effective_prompt: str,
    start_timestamp: float,
    asst_msg_id: int | None,
    actual_user_msg_id: int | None,
    client_msg_id: str | None,
    job_id: str,
    room_id: str | None,
    room_key: str,
    task_id: str | None,
    channel: str,
    is_orchestrator: bool,
    on_complete: Callable[[dict[str, Any]], Any] | None,
    turn_group_state: dict[str, Any],
    active_group_id: str | None,
    current_session_id: str | None,
    full_raw_prompt: str,
    current_chat_db: Any,
    current_broadcast: Any,
    finalize_completion_fn: Callable[..., Any] = _finalize_orchestrator_completion,
    remove_job_fn: Callable[[str], Any] = _remove_web_job,
    get_mod_attr_fn: Callable[[str, Any], Any] = _get_mod_attr,
) -> tuple[dict[str, Any] | None, str]:
    """/npay 선파싱을 수행하고 direct/error_help 모드면 즉시 응답 완료 처리한다."""
    try:
        from bot.web.npay_command import prepare_npay_turn
        npay_res = prepare_npay_turn(user_text, attached_files=attached_paths)
    except Exception as npay_err:
        logger.error("[turn_execution] /npay 선파싱 예외: %s", npay_err, exc_info=True)
        return None, effective_prompt

    if npay_res is None:
        return None, effective_prompt

    if npay_res.mode in ("direct", "error_help"):
        completed_at = time.time()
        elapsed_seconds = round(max(0.0, completed_at - start_timestamp), 3)
        reply_text = npay_res.reply_text
        if asst_msg_id:
            try:
                current_chat_db.update_message(
                    asst_msg_id,
                    text=reply_text,
                    model="naverpay-parser",
                    effort="direct",
                    cost=0.0,
                    created_at=completed_at,
                    update_preview=True,
                )
            except Exception as db_err:
                logger.warning("[turn_execution] /npay DB 메시지 갱신 실패: %s", db_err)
        remove_job_fn(job_id)
        clear_room_live_runtime(room_key)
        _safe_update_room_status(current_chat_db, room_key, "completed", completed_at)
        await finalize_completion_fn(
            room_id=room_key,
            task_id=task_id,
            channel=channel,
            is_orchestrator=is_orchestrator,
            is_success=True,
            result_text=reply_text,
            status="completed",
            on_complete=on_complete,
        )
        final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
        await current_broadcast({
            "type": "result",
            "jobId": job_id,
            "msgId": asst_msg_id,
            "userMsgId": actual_user_msg_id,
            "clientMsgId": client_msg_id,
            "roomId": room_id,
            "text": reply_text,
            "result": reply_text,
            "speechText": reply_text[:300],
            "steps": [],
            "sessionId": current_session_id,
            "groupId": final_group_id,
            "rawPrompt": full_raw_prompt,
            "model": "naverpay-parser",
            "effort": "direct",
            "engine": "naverpay-parser",
            "cost": 0.0,
            "elapsedSeconds": elapsed_seconds,
            "createdAt": completed_at,
            "voiceMode": is_voice_mode,
            "channel": channel,
            "interrupted": False,
            "turnType": "direct_command",
            "notifyLevel": "normal",
            "silentNotification": False,
        })
        build_status_fn = get_mod_attr_fn("build_status_payload", None)
        if build_status_fn:
            await current_broadcast(build_status_fn())
        return {
            "ok": True,
            "roomId": room_id,
            "sessionId": current_session_id,
            "reply": reply_text,
            "elapsedSeconds": elapsed_seconds,
            "steps": [],
        }, effective_prompt

    if npay_res.mode == "agent" and npay_res.agent_prompt:
        effective_prompt = (
            npay_res.agent_prompt + VOICE_MODE_PROMPT_SUFFIX
            if is_voice_mode
            else npay_res.agent_prompt
        )
    return None, effective_prompt


async def _handle_spawn_failure(
    exc: Exception,
    *,
    asst_msg_id: int | None,
    job_id: str,
    room_id: str | None,
    room_key: str,
    task_id: str | None,
    channel: str,
    is_orchestrator: bool,
    on_complete: Callable[[dict[str, Any]], Any] | None,
    current_chat_db: Any,
    current_broadcast: Any,
    finalize_completion_fn: Callable[..., Any] = _finalize_orchestrator_completion,
    remove_job_fn: Callable[[str], Any] = _remove_web_job,
    get_mod_attr_fn: Callable[[str, Any], Any] = _get_mod_attr,
) -> dict[str, Any]:
    """spawn_agent 기동 실패 시 DB·런타임·브로드캐스트를 원자적으로 마무리한다."""
    logger.error("[voice-web] 에이전트 실행 실패: %s", exc)
    err_ts = time.time()
    if asst_msg_id:
        current_chat_db.update_message(
            asst_msg_id,
            text=f"⚠️ 에이전트 기동 실패: {exc}",
            created_at=err_ts,
            update_preview=True,
        )
    remove_job_fn(job_id)
    clear_room_live_runtime(room_key, job_id=job_id)
    _safe_update_room_status(current_chat_db, room_key, "failed", err_ts)
    await finalize_completion_fn(
        room_id=room_key,
        task_id=task_id,
        channel=channel,
        is_orchestrator=is_orchestrator,
        is_success=False,
        result_text=f"에이전트 기동 실패: {exc}",
        status="failed",
        error_text=str(exc),
        on_complete=on_complete,
    )
    poke_master_supervisor()
    await current_broadcast({
        "type": "error",
        "jobId": job_id,
        "msgId": asst_msg_id,
        "roomId": room_id,
        "message": f"에이전트 기동 실패: {exc}",
        "createdAt": err_ts,
    })
    build_status_fn = get_mod_attr_fn("build_status_payload", None)
    if build_status_fn:
        await current_broadcast(build_status_fn())
    return {"ok": False, "error": str(exc), "roomId": room_id}


async def _finalize_and_broadcast_turn_result(
    *,
    room_id: str | None,
    room_key: str,
    job_id: str,
    current_pid: int | None,
    active_temp_files: list[str],
    asst_msg_id: int | None,
    actual_user_msg_id: int | None,
    client_msg_id: str | None,
    user_text: str,
    reply_text: str,
    agent_output: dict[str, Any],
    collected_steps: list[dict[str, Any]],
    is_dev_task: bool,
    is_orchestrator: bool,
    is_voice_mode: bool,
    channel: str,
    task_id: str | None,
    resolved_session_id: str | None,
    active_model: str,
    active_effort: str | None,
    turn_group_state: dict[str, Any],
    active_group_id: str | None,
    full_raw_prompt: str,
    elapsed_seconds: int,
    on_complete: Callable[[dict[str, Any]], Any] | None,
    current_chat_db: Any,
    current_broadcast: Any,
    current_vault_log: Any,
    load_hidden_rooms_fn: Any,
    append_room_message_fn: Any,
    update_room_metadata_fn: Any,
    finalize_completion_fn: Callable[..., Any] = _finalize_orchestrator_completion,
    remove_job_fn: Callable[[str], Any] = _remove_web_job,
    remove_job_files_fn: Callable[..., Any] = _remove_job_files,
    get_engine_fn: Callable[[], str] = get_engine,
    get_model_fn: Callable[[], str] = get_model,
    get_effort_fn: Callable[[], str | None] = get_effort,
    schedule_quota_refresh_fn: Callable[..., Any] = schedule_agy_quota_refresh_debounced,
    get_mod_attr_fn: Callable[[str, Any], Any] = _get_mod_attr,
) -> dict[str, Any]:
    """완료된 턴의 DB 반영·임시파일 정리·오케스트레이터 보고·메모리 기록·결과 브로드캐스트를 수행한다."""
    speech_text = clean_text_for_speech(reply_text)
    hidden_now = load_hidden_rooms_fn()
    is_room_deleted = (
        room_key not in ORCHESTRATOR_ROOM_IDS
        and (room_key in hidden_now or (resolved_session_id and resolved_session_id in hidden_now))
    )
    asst_model = agent_output.get("model") or active_model or get_model_fn()
    asst_effort = active_effort if active_effort is not None else get_effort_fn()
    completed_at = time.time()
    final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
    filtered_steps = filter_dev_steps(collected_steps, is_dev_task=is_dev_task)

    if not is_room_deleted:
        if asst_msg_id:
            current_chat_db.update_message(
                asst_msg_id,
                text=reply_text,
                steps=filtered_steps,
                model=asst_model,
                effort=asst_effort,
                cost=agent_output.get("cost"),
                session_id=resolved_session_id,
                group_id=final_group_id,
                raw_prompt=full_raw_prompt,
                created_at=completed_at,
                update_preview=True,
            )
        else:
            append_room_message_fn(room_key, {
                "type": "assistant",
                "role": "assistant",
                "text": reply_text,
                "channel": channel,
                "steps": filtered_steps,
                "model": asst_model,
                "effort": asst_effort,
                "cost": agent_output.get("cost"),
                "sessionId": resolved_session_id,
                "groupId": final_group_id,
                "rawPrompt": full_raw_prompt,
                "createdAt": completed_at,
            })

        update_room_metadata_fn(
            room_key,
            preview=reply_text[:60],
            delta_msgs=1,
            session_id=resolved_session_id,
            channel=channel,
        )

    remove_job_fn(job_id)
    remove_job_files_fn(*tuple(dict.fromkeys(active_temp_files)))

    oneline_summary = " ".join(reply_text.split())
    log_tag = _resolve_log_tag(channel, is_orchestrator, room_key, is_voice_mode)
    current_vault_log(log_tag, f"{user_text} → {oneline_summary[:300]}{fmt_cost(agent_output.get('cost'))}")

    is_interrupted = bool(agent_output.get("interrupted"))
    is_turn_error = is_interrupted or child_error_report.looks_like_error_reply(reply_text)
    is_turn_success = bool(reply_text) and not is_turn_error

    clear_room_live_runtime(room_key, job_id=job_id, pid=current_pid)
    _safe_update_room_status(current_chat_db, room_key, "failed" if is_turn_error else "completed", completed_at)

    await finalize_completion_fn(
        room_id=room_key,
        task_id=task_id,
        channel=channel,
        is_orchestrator=is_orchestrator,
        is_success=is_turn_success,
        result_text=reply_text,
        status=("failed" if is_turn_error else "done"),
        resolved_session_id=resolved_session_id,
        elapsed_seconds=elapsed_seconds,
        error_text=(reply_text if is_turn_error else None),
        on_complete=on_complete,
        model=asst_model,
        effort=asst_effort,
        user_text=user_text,
        asst_msg_id=asst_msg_id,
    )

    from bot.web.orchestrator import classify_turn_notification, extract_delegated_subagents
    turn_type, notify_level, is_silent_notification, delegated_subagents = classify_turn_notification(
        channel,
        collected_steps,
        reply_text or "",
        chat_db_module=current_chat_db,
        extract_fn=extract_delegated_subagents,
    )

    if is_orchestrator:
        record_orchestrator_memory_if_needed(
            room_id=room_key,
            user_text=user_text or "",
            reply_text=reply_text,
            channel=channel,
            task_id=task_id,
            resolved_session_id=resolved_session_id,
            delegated_rooms=delegated_subagents,
        )
    poke_master_supervisor()

    logger.info(
        "[web_turn_execution] 턴 알림 분류: room=%s, turn_type=%s, notify_level=%s (delegated=%d)",
        room_key,
        turn_type,
        notify_level,
        len(delegated_subagents),
    )

    final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
    result_payload: dict[str, Any] = {
        "type": "result",
        "jobId": job_id,
        "msgId": asst_msg_id,
        "userMsgId": actual_user_msg_id,
        "clientMsgId": client_msg_id,
        "roomId": room_id,
        "text": reply_text,
        "result": reply_text,
        "speechText": speech_text,
        "steps": filtered_steps,
        "sessionId": resolved_session_id,
        "groupId": final_group_id,
        "rawPrompt": full_raw_prompt,
        "model": asst_model,
        "effort": asst_effort,
        "engine": get_engine_fn(),
        "cost": agent_output.get("cost"),
        "elapsedSeconds": elapsed_seconds,
        "createdAt": completed_at,
        "voiceMode": is_voice_mode,
        "channel": channel,
        "interrupted": is_interrupted,
        "turnType": turn_type,
        "notifyLevel": notify_level,
        "silentNotification": is_silent_notification,
    }
    if task_id:
        result_payload["taskId"] = task_id
    if delegated_subagents:
        result_payload["delegatedRooms"] = delegated_subagents

    if final_group_id and not is_turn_error and reply_text.strip():
        try:
            from bot.web.turn_title import schedule_turn_title_update
            schedule_turn_title_update(room_key, final_group_id, current_chat_db, current_broadcast)
        except Exception:
            pass
    await current_broadcast(result_payload)
    build_status_fn = get_mod_attr_fn("build_status_payload", None)
    if build_status_fn:
        await current_broadcast(build_status_fn())
    schedule_quota_refresh_fn()
    _room_last_turn_times[room_key] = time.time()
    return {
        "ok": True,
        "roomId": room_id,
        "sessionId": resolved_session_id,
        "reply": reply_text,
        "elapsedSeconds": elapsed_seconds,
        "steps": filtered_steps,
    }
