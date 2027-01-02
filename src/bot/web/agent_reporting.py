"""web_agent_reporting — 완료 보고·마스터 바이패스 보고·턴 종료 일원화 모듈.

턴 종료 시 작업 원장 갱신·on_complete 훅 실행·부모 에이전트 자동 보고를
일원화한다(_finalize_orchestrator_completion). 하위 작업 결과를 부모 방에
직접 삽입하고 웹소켓으로 즉시 표출하며(_notify_master_agent), 완료 보고
TTL 캐시(_recent_reported_rooms)로 중복 보고를 막는다.
execute_chat_turn 의 종료 경로 계약(정상/실패/취소/종료중 스킵)의 실체가 여기 있다.
web_rooms ↔ 순환 방향: agent_reporting → web_rooms 단방향 지연 import(parentAgentId 조회).web_rooms 는 agent_reporting 을 import 하지 않는다 — 순환 방지를 위해 web_rooms 쪽은 역방향import 를 금지하고, agent_reporting 쪽 지연 import 를 유지한다.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import time
from collections.abc import Callable
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.core.child_error_report as child_error_report
from bot.core.bot_logger import logger
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks

from bot.web.jobs import _is_task_rec_aborted
from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    _get_mod_attr,
    _is_orchestrator_room_id,
    broadcast_ws_json,
    build_active_runs_payload,
    clear_room_live_runtime,  # noqa: F401 — 테스트 patch 호환 유지
    poke_master_supervisor,
)

from bot.web.subagent_slots import (  # noqa: F401
    _extract_existing_slot_meta,
    cancel_slot_message_for_task,
    finalize_cancelled_watch_turn,
    record_orchestrator_memory_if_needed,
)


_recent_reported_rooms: dict[str, float] = {}
_followup_sync_locks: dict[str, asyncio.Lock] = {}
_SKIP_FOLLOWUP_REPLIES: frozenset[str] = frozenset({
    "",
    "(결과 없음)",
    "(빈 출력)",
    "(응답 없음)",
    "(도구 실행이 완료되었습니다)",
    "⚠️ 응답이 중단되었습니다.",
    "⚠️ 작업이 중단되었습니다.",
    "⚠️ 서버 재시작으로 답변이 중단되었습니다.",
})


def _get_followup_sync_lock(room_id: str) -> asyncio.Lock:
    """방 단위 후속 대화 동기화 직렬화 락을 반환한다."""
    rid = str(room_id or "").strip()
    lock = _followup_sync_locks.get(rid)
    if lock is None:
        if len(_followup_sync_locks) > 512:
            # 비활성 락 정리
            idle = [k for k, lk in _followup_sync_locks.items() if not lk.locked()]
            for k in idle[:256]:
                _followup_sync_locks.pop(k, None)
        lock = asyncio.Lock()
        _followup_sync_locks[rid] = lock
    return lock

def _build_report_dedup_key(
    room_id: str | None,
    *,
    content: str | None = None,
    msg_id: int | str | None = None,
) -> str:
    rid = str(room_id or "").strip()
    if not rid:
        return ""
    if msg_id is not None and str(msg_id).strip():
        return f"{rid}:msg:{str(msg_id).strip()}"
    if content is not None and str(content).strip():
        digest = hashlib.sha256(str(content).strip().encode("utf-8")).hexdigest()[:16]
        return f"{rid}:h:{digest}"
    return rid


def mark_room_completion_reported(
    room_id: str | None,
    *,
    content: str | None = None,
    msg_id: int | str | None = None,
) -> None:
    """서버 완료 훅이 해당 대화방의 완료 보고를 전송했음을 기록(중복 보고 방지용)."""
    key = _build_report_dedup_key(room_id, content=content, msg_id=msg_id)
    if not key:
        return
    now = time.monotonic()
    _recent_reported_rooms[key] = now
    if len(_recent_reported_rooms) > 256:
        # 만료 정리 기준을 읽기 TTL(120초, is_room_completion_recently_reported 기본값)과 일치시킨다.
        expired = [k for k, ts in _recent_reported_rooms.items() if now - ts > 120.0]
        for k in expired:
            _recent_reported_rooms.pop(k, None)

def is_room_completion_recently_reported(
    room_id: str | None,
    ttl: float = 120.0,
    *,
    content: str | None = None,
    msg_id: int | str | None = None,
) -> bool:
    """최근 TTL 이내에 서버 완료 훅이 해당 방(동일 내용/메시지 또는 방 전체 마킹)을 이미 보고했는지 확인한다."""
    rid = str(room_id or "").strip()
    key = _build_report_dedup_key(room_id, content=content, msg_id=msg_id)
    if not key:
        return False
    now = time.monotonic()
    for candidate in (key, rid) if key != rid else (key,):
        ts = _recent_reported_rooms.get(candidate)
        if ts is None:
            continue
        if now - ts <= ttl:
            return True
        _recent_reported_rooms.pop(candidate, None)
    return False

async def _invoke_on_complete_hook(
    on_complete: Callable[[dict[str, Any]], Any] | None,
    event: dict[str, Any],
) -> None:
    """턴 종료 시 전달된 on_complete 콜백을 안전하게 비동기/동기 실행한다."""
    if on_complete is None:
        return
    try:
        maybe_coro = on_complete(event)
        if inspect.isawaitable(maybe_coro):
            await maybe_coro
    except Exception as exc:
        logger.warning(
            "[web_execution] on_complete 훅 실행 오류 (room=%s, task=%s): %s",
            event.get("roomId"),
            event.get("taskId"),
            exc,
        )

async def _finalize_orchestrator_completion(
    *,
    room_id: str,
    task_id: str | None,
    channel: str,
    is_orchestrator: bool,
    is_success: bool,
    result_text: str,
    status: str,
    resolved_session_id: str | None = None,
    elapsed_seconds: int = 0,
    error_text: str | None = None,
    on_complete: Callable[[dict[str, Any]], Any] | None = None,
    model: str | None = None,
    effort: str | None = None,
    user_text: str | None = None,
    asst_msg_id: int | None = None,
) -> None:
    """턴 종료 시 작업 원장 갱신, 사용자 정의 on_complete 훅 호출, 부모 에이전트 자동 보고를 일원화한다."""
    is_wait = False
    is_superseded = (status == "superseded")
    is_user_aborted = (status == "cancelled")
    if task_id:
        try:
            _rec = master_tasks.get_task(task_id) or {}
        except Exception as rec_err:
            logger.debug("[agent_reporting] 태스크(%s) 조회 경고: %s", task_id, rec_err)
            _rec = {}
        is_wait = bool(_rec.get("wait"))
        if not is_user_aborted and not is_superseded and _is_task_rec_aborted(_rec):
            if _rec.get("status") == "superseded":
                is_superseded = True
            else:
                is_user_aborted = True
        _now_done = time.time()
        try:
            if is_superseded:
                cancel_slot_message_for_task(
                    task_id,
                    room_id,
                    error_text or result_text or "후속 지시(steer)로 방향 전환되었습니다.",
                    status="superseded",
                    notify_batch=False,
                )
            elif is_user_aborted:
                cancel_slot_message_for_task(
                    task_id,
                    room_id,
                    error_text or result_text or "사용자에 의해 작업이 취소되었습니다.",
                    notify_batch=False,
                )
            elif status == "done":
                done_fields: dict[str, Any] = {
                    "status": "done",
                    "finishedAt": _now_done,
                    "resultPreview": result_text[:400],
                    "sessionId": resolved_session_id,
                    "feed": "완료",
                }
                if is_wait:
                    done_fields["reportedAt"] = _now_done
                    done_fields["reviewed"] = True
                    done_fields["reviewedAt"] = _now_done
                master_tasks.update_task(task_id, **done_fields)
            else:
                master_tasks.update_task(
                    task_id,
                    status=status,
                    finishedAt=_now_done,
                    error=(error_text or result_text)[:400],
                )
        except Exception as task_err:
            logger.warning("[agent_reporting] 태스크(%s) 종료 상태 원장 갱신 경고: %s", task_id, task_err)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    if current_chat_db and hasattr(current_chat_db, "update_room_status"):
        try:
            if is_superseded:
                final_status = "completed"
            elif is_user_aborted or not is_success or status in ("failed", "cancelled"):
                final_status = "failed"
            else:
                final_status = "completed"
            current_chat_db.update_room_status(room_id, final_status, active_job_id=None, run_updated_at=time.time())
        except Exception as st_err:
            logger.debug("[agent_reporting] 방(%s) %s 상태 DB 갱신 경고: %s", room_id, status, st_err)

    final_hook_status = "superseded" if is_superseded else ("cancelled" if is_user_aborted else status)
    await _invoke_on_complete_hook(
        on_complete,
        {
            "ok": is_success and not is_user_aborted and not is_superseded,
            "status": final_hook_status,
            "roomId": room_id,
            "taskId": task_id,
            "channel": channel,
            "sessionId": resolved_session_id,
            "reply": result_text,
            "elapsedSeconds": elapsed_seconds,
            "error": error_text,
        },
    )

    # 사용자가 명시적으로 중단(cancelled)하거나 방향 전환(superseded)한 작업은 부모 에이전트에게 오류 보고를 보내지 않는다.
    # 부모 에이전트가 실패 보고를 받고 '재시도'를 수행하여 중단된 작업을 강제로 재실행하는 루프를 차단한다.
    if is_user_aborted or is_superseded:
        logger.info(
            "[web_execution] 사용자에 의해 명시적으로 중단된 작업 — 부모 에이전트 재시도/보고 차단 (room=%s, task=%s)",
            room_id,
            task_id,
        )
        if task_id:
            try:
                t_aborted = master_tasks.get_task(task_id) or {}
                b_id = str(t_aborted.get("batchId") or "").strip()
                if b_id:
                    existing_batch = master_tasks.get_batch(b_id) if hasattr(master_tasks, "get_batch") else None
                    existing_res = (
                        (existing_batch.get("results") or {}).get(task_id)
                        if isinstance(existing_batch, dict)
                        else None
                    )
                    already_recorded = (
                        isinstance(existing_res, dict)
                        and existing_res.get("status") == final_hook_status
                    )
                    if not already_recorded:
                        from bot.web.fanout_coordinator import on_batch_child_completed
                        await on_batch_child_completed(
                            batch_id=b_id,
                            task_id=task_id,
                            room_id=room_id,
                            room_title=str(t_aborted.get("title") or room_id),
                            status=final_hook_status,
                            is_success=False,
                            result_text="",
                            error_text=error_text or result_text or final_hook_status,
                        )
            except Exception as batch_err:
                logger.debug("[agent_reporting] 중단 배치 동기화 경고 (task=%s): %s", task_id, batch_err)
        return

    # 비동기 위임(--async)은 마스터가 응답을 기다리지 않으므로 서버 내장 완료 훅이 직접 보고 턴을 건다.
    # 실패(오류·중단·타임아웃·잘못된 모델)는 사용자가 UI 에서 직접 띄운 하위 채팅(부모 지정 방)도 부모에게 보고한다.
    # 부모/보고 턴 자체(is_orchestrator, task_report 채널)는 제외해 오류 보고의 재귀 루프를 차단하되,
    # 상위 오케스트레이터가 하위 전문가 방에 직접 위임(channel=="orchestrator", originRoomId != room_id)한 경우는 발주처 슬롯을 하이드레이션한다.
    is_delegated_expert = False
    if is_orchestrator and channel == "orchestrator" and task_id:
        t_rec = master_tasks.get_task(task_id) or {}
        t_orig = str(t_rec.get("originRoomId") or "").strip()
        if t_orig and t_orig != room_id and _is_orchestrator_room_id(t_orig):
            is_delegated_expert = True
    if (is_orchestrator and not is_delegated_expert) or is_wait or channel in child_error_report.NO_REPORT_CHANNELS:
        return
    if channel == "orchestrator" or (not is_success and _room_parent_id(room_id)):
        notify_fn = _get_mod_attr("_notify_master_agent", _notify_master_agent)
        if is_success:
            await notify_fn(room_id, task_id, result_text, is_success=True)
        else:
            effective_err_text = error_text or result_text
            if model or effort:
                await notify_fn(
                    room_id, task_id, effective_err_text, is_success=False, model=model, effort=effort
                )
            else:
                await notify_fn(room_id, task_id, effective_err_text, is_success=False)
    elif is_success and _room_parent_id(room_id):
        # 사용자가 스폰된 하위 채팅방에서 직접 후속 대화를 진행한 경우:
        # 부모 LLM 세션을 깨우지 않고 메모리(HOT/WARM)·room_summaries·경량 WS 알림으로 안전 동기화한다.
        sync_fn = _get_mod_attr("_sync_child_followup_to_parent", _sync_child_followup_to_parent)
        await sync_fn(
            room_id=room_id,
            user_text=user_text or "",
            result_text=result_text,
            resolved_session_id=resolved_session_id,
            asst_msg_id=asst_msg_id,
            model=model,
            effort=effort,
        )

def _room_parent_id(room_id: str) -> str | None:
    """방 레코드의 parentAgentId (없으면 isOrchestratorChild 인 경우 __core__, 그 외 None)."""
    db = _get_mod_attr("chat_db", chat_db)
    try:
        rec = db.get_room(room_id) if db else None
    except Exception:
        return None
    if not isinstance(rec, dict):
        return None
    pid = rec.get("parentAgentId") or rec.get("parent_agent_id")
    if isinstance(pid, str) and pid.strip():
        return pid.strip()
    if rec.get("isOrchestratorChild"):
        return CORE_ORCHESTRATOR_ROOM_ID
    return None


def _resolve_parent_hierarchy(
    room_id: str,
    room_record: dict[str, Any] | None,
    latest_task: dict[str, Any] | None = None,
) -> tuple[str | None, list[str]]:
    """하위 방의 직속 부모 오케스트레이터 ID와 상위 조상 에이전트 체인(순환 가드 포함)을 반환한다."""
    raw_parent = None
    if isinstance(room_record, dict):
        raw_parent = room_record.get("parentAgentId") or room_record.get("parent_agent_id")
        if (not raw_parent or not str(raw_parent).strip()) and room_record.get("isOrchestratorChild"):
            raw_parent = CORE_ORCHESTRATOR_ROOM_ID
    if (not raw_parent or not str(raw_parent).strip()) and isinstance(latest_task, dict):
        raw_parent = latest_task.get("parentAgentId")

    direct_parent = str(raw_parent or "").strip()
    if not direct_parent or direct_parent == room_id or not _is_orchestrator_room_id(direct_parent):
        return None, []

    visited: set[str] = {room_id, direct_parent}
    ancestors: list[str] = []

    cur = direct_parent
    for _ in range(10):
        try:
            cfg = agent_configs.get_agent_config(cur)
        except Exception:
            cfg = None
        next_parent = str((cfg or {}).get("parentAgentId") or "").strip() if isinstance(cfg, dict) else ""
        if not next_parent or next_parent in visited or not _is_orchestrator_room_id(next_parent):
            break
        visited.add(next_parent)
        ancestors.append(next_parent)
        cur = next_parent

    # 최초 발주처(originRoomId)가 별도 오케스트레이터 방이면 조상 체인에 포함
    raw_origin = ""
    if isinstance(latest_task, dict):
        raw_origin = str(latest_task.get("originRoomId") or "").strip()
    if not raw_origin and isinstance(room_record, dict):
        raw_origin = str(room_record.get("originRoomId") or "").strip()
    if raw_origin and raw_origin not in visited and _is_orchestrator_room_id(raw_origin):
        visited.add(raw_origin)
        ancestors.append(raw_origin)

    return direct_parent, ancestors


async def _sync_child_followup_to_parent(
    *,
    room_id: str,
    user_text: str,
    result_text: str,
    resolved_session_id: str | None = None,
    asst_msg_id: int | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> bool:
    """스폰된 하위 채팅방에서 사용자가 직접 나눈 후속 대화를 상위 계층에 경량 동기화한다.

    설계 원칙:
    - 부모 LLM 세션을 깨우지 않아 토큰 낭비·무한 보고 루프를 원천 차단한다.
    - 방 단위 asyncio.Lock + master_tasks.claim_followup_sync(msg_id/hash)로 동시성·중복 보고를 방지한다.
    - 직속 부모 4계층 메모리 HOT 에 방 단위 제자리 갱신(Upsert)해 HOT 슬롯 도배를 막고,
      다음 부모 턴에서 HOT 변경분(delta)으로 자동 주입되게 한다.
    - 다단계 상위 조상(전문가/마스터/발주처) 메모리 WARM 에 1줄 요약을 제자리 갱신(LLM 재요약 생략)한다.
    - master_tasks.room_summaries 를 최신 질문·결과·세션 ID 로 갱신한다.
    - 부모 방 타임라인을 새 버블로 오염시키지 않고 경량 WS 이벤트(`child_followup_synced`)만 브로드캐스트한다.
    """
    rid = str(room_id or "").strip()
    if not rid or _is_orchestrator_room_id(rid):
        return False

    clean_res = str(result_text or "").strip()
    if not clean_res or clean_res in _SKIP_FOLLOWUP_REPLIES or child_error_report.looks_like_error_reply(clean_res):
        return False

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    room_record = current_chat_db.get_room(rid) if current_chat_db else None
    if not isinstance(room_record, dict):
        room_record = None

    current_tasks = _get_mod_attr("master_tasks", master_tasks)
    latest_task: dict[str, Any] | None = None
    if current_tasks and hasattr(current_tasks, "get_latest_room_task"):
        try:
            latest_task = current_tasks.get_latest_room_task(rid)
        except Exception:
            latest_task = None

    direct_parent, ancestors = _resolve_parent_hierarchy(rid, room_record, latest_task)
    if not direct_parent:
        return False

    clean_user = str(user_text or "").strip()
    fallback_key = hashlib.sha1(f"{rid}\n{clean_user}\n{clean_res}".encode("utf-8")).hexdigest()[:16]

    lock = _get_followup_sync_lock(rid)
    async with lock:
        followup_count = 1
        claimed = True
        if current_tasks and hasattr(current_tasks, "claim_followup_sync"):
            try:
                claimed, followup_count = current_tasks.claim_followup_sync(
                    rid,
                    msg_id=asst_msg_id if isinstance(asst_msg_id, int) and asst_msg_id > 0 else None,
                    sync_key=fallback_key,
                )
            except Exception as claim_err:
                logger.debug("[agent_reporting] 후속 대화 동기화 선점 경고 (room=%s): %s", rid, claim_err)
        if not claimed:
            return False

        try:
            raw_title = (room_record.get("title") if room_record else None) or (
                latest_task.get("title") if isinstance(latest_task, dict) else None
            )
            room_title = str(raw_title or rid).strip() or rid
            latest_task_id = str((latest_task or {}).get("id") or "").strip()

            # 1. 작업 원장 room_summaries 최신화 (유사 방 탐색·상태 조회 일관성 확보)
            if current_tasks and hasattr(current_tasks, "upsert_room_summary"):
                try:
                    current_tasks.upsert_room_summary(
                        rid,
                        title=room_title,
                        session_id=resolved_session_id,
                        query=clean_user or None,
                        result_summary=clean_res,
                        status="done",
                    )
                except Exception as sum_err:
                    logger.debug("[agent_reporting] room_summaries 갱신 경고 (room=%s): %s", rid, sum_err)

            # 2. 직속 부모(HOT) + 상위 조상(WARM) 4계층 메모리 제자리 Upsert
            current_memory = _get_mod_attr("master_memory", master_memory)
            summary_text = ""
            if current_memory:
                try:
                    summary_text = current_memory.format_child_followup_memory(
                        room_id=rid,
                        room_title=room_title,
                        user_text=clean_user,
                        result_text=clean_res,
                        followup_count=followup_count,
                    )
                    raw_qa = f"질문: {clean_user}\n응답: {clean_res}" if clean_user else clean_res
                    direct_scope = current_memory.normalize_agent_id(direct_parent)
                    current_memory.add_memory(
                        summary_text,
                        title=room_title,
                        kind="child_followup",
                        room_id=rid,
                        task_id=latest_task_id,
                        tier="hot",
                        summarize=True,
                        raw_text_for_llm=raw_qa,
                        filter_noise=False,
                        llm_refine=True,
                        agent_id=direct_scope,
                    )

                    # 다단계 상위 조상 전파: 동일 요약에 직속 부모 도메인 태그만 붙여 WARM 에 Upsert (LLM 재요약 생략)
                    parent_cfg = agent_configs.get_agent_config(direct_parent)
                    parent_tag = (
                        f"[{parent_cfg.get('name')}]"
                        if isinstance(parent_cfg, dict) and parent_cfg.get("name")
                        else current_memory.AGENT_DOMAIN_TAGS.get(direct_scope, f"[{direct_scope}]")
                    )
                    ancestor_text = f"{parent_tag} {summary_text}".strip()
                    for anc_id in ancestors:
                        try:
                            anc_scope = current_memory.normalize_agent_id(anc_id)
                            current_memory.add_memory(
                                ancestor_text,
                                title=f"{parent_tag} {room_title}".strip(),
                                kind="child_followup",
                                room_id=rid,
                                task_id=latest_task_id,
                                tier="warm",
                                summarize=True,
                                filter_noise=False,
                                llm_refine=False,
                                agent_id=anc_scope,
                            )
                        except Exception as anc_err:
                            logger.debug(
                                "[agent_reporting] 상위 조상(%s) 메모리 동기화 생략 (room=%s): %s",
                                anc_id,
                                rid,
                                anc_err,
                            )
                except Exception as mem_err:
                    logger.warning("[agent_reporting] 후속 대화 메모리 동기화 오류 (room=%s): %s", rid, mem_err)

            # 3. 경량 WS 동기화 이벤트 브로드캐스트 (부모 타임라인 오염 없이 상태 갱신)
            now_ts = time.time()
            try:
                current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
                if current_broadcast:
                    await current_broadcast({
                        "type": "child_followup_synced",
                        "roomId": direct_parent,
                        "childRoomId": rid,
                        "childTitle": room_title,
                        "parentAgentId": direct_parent,
                        "ancestors": ancestors,
                        "taskId": latest_task_id or None,
                        "msgId": asst_msg_id,
                        "summary": summary_text or clean_res[:180],
                        "followupCount": followup_count,
                        "model": model,
                        "effort": effort,
                        "updatedAt": now_ts,
                    })
                poke_master_supervisor()
            except Exception as ws_err:
                logger.debug("[agent_reporting] 후속 대화 WS 알림 생략 (room=%s): %s", rid, ws_err)

            logger.info(
                "[agent_reporting] 하위 방(%s) 직접 후속 대화 #%d 상위 동기화 완료 -> parent=%s, ancestors=%s",
                rid,
                followup_count,
                direct_parent,
                ancestors,
            )
            return True
        except Exception:
            if current_tasks and hasattr(current_tasks, "release_followup_sync"):
                try:
                    current_tasks.release_followup_sync(
                        rid,
                        msg_id=asst_msg_id if isinstance(asst_msg_id, int) and asst_msg_id > 0 else None,
                        sync_key=fallback_key,
                    )
                except Exception as rel_err:
                    logger.debug("[agent_reporting] 후속 대화 동기화 선점 해제 경고 (room=%s): %s", rid, rel_err)
            raise

def _resolve_bypass_target_context(
    room_id: str,
    task_id: str | None,
    task_rec: dict[str, Any],
    current_chat_db: Any,
) -> dict[str, Any]:
    """하위 작업 완료 바이패스 대상(부모/발주처/슬롯/제목/발화자 레이블)을 해석한다."""
    room_record = current_chat_db.get_room(room_id) if current_chat_db else None
    if not isinstance(room_record, dict):
        room_record = None
    raw_parent = room_record.get("parentAgentId") if room_record else None
    target_parent_id = (
        raw_parent.strip() if isinstance(raw_parent, str) and raw_parent.strip() else CORE_ORCHESTRATOR_ROOM_ID
    )
    if not _is_orchestrator_room_id(target_parent_id):
        target_parent_id = CORE_ORCHESTRATOR_ROOM_ID

    origin_room_id: str | None = None
    slot_msg_id: int | None = None
    if task_rec:
        raw_orig = task_rec.get("originRoomId")
        if isinstance(raw_orig, str) and raw_orig.strip():
            origin_room_id = raw_orig.strip()
        raw_slot_id = task_rec.get("slotMsgId")
        if isinstance(raw_slot_id, int) and raw_slot_id > 0:
            slot_msg_id = raw_slot_id
    if not origin_room_id and room_record:
        raw_orig = room_record.get("originRoomId")
        if isinstance(raw_orig, str) and raw_orig.strip():
            origin_room_id = raw_orig.strip()
    if slot_msg_id is None and current_chat_db and hasattr(current_chat_db, "find_unhydrated_slot_msg"):
        try:
            fallback_slot = current_chat_db.find_unhydrated_slot_msg(room_id, task_id)
            if fallback_slot:
                slot_msg_id = fallback_slot.get("id")
                fb_rid = str(fallback_slot.get("roomId") or "").strip()
                if not origin_room_id and fb_rid and _is_orchestrator_room_id(fb_rid):
                    origin_room_id = fb_rid
        except Exception as slot_err:
            logger.debug("[agent_reporting] 미하이드레이션 슬롯 탐색 경고 (room=%s, task=%s): %s", room_id, task_id, slot_err)

    target_ui_room_id = (
        origin_room_id if (origin_room_id and _is_orchestrator_room_id(origin_room_id)) else target_parent_id
    )

    room_title = room_id
    raw_title = room_record.get("title") if room_record else None
    if isinstance(raw_title, str) and raw_title.strip():
        room_title = raw_title.strip()
    else:
        try:
            from bot.web.rooms import _load_chat_rooms_index
            for r in _load_chat_rooms_index():
                if isinstance(r, dict) and r.get("id") == room_id:
                    rt = r.get("title")
                    if isinstance(rt, str) and rt.strip():
                        room_title = rt.strip()
                    break
        except Exception as idx_err:
            logger.debug("[agent_reporting] 방 인덱스 제목 조회 경고 (room=%s): %s", room_id, idx_err)

    stripped_parent = raw_parent.strip() if isinstance(raw_parent, str) and raw_parent.strip() else None
    parent_cfg = agent_configs.get_agent_config(stripped_parent) if stripped_parent else None
    parent_label = (
        str(parent_cfg.get("name")).strip()
        if parent_cfg and parent_cfg.get("name")
        else (
            "일반 대화" if target_parent_id == EXPERT_GENERAL_ROOM_ID
            else ("세컨브레인" if target_parent_id == EXPERT_VAULT_ROOM_ID
            else ("봇개발" if target_parent_id == EXPERT_CODING_ROOM_ID else "마스터"))
        )
    )
    subagent_name = (
        "하위 에이전트"
        if (target_parent_id == CORE_ORCHESTRATOR_ROOM_ID or parent_label in ("마스터", "마스터 에이전트", "마스터 오케스트레이터"))
        else parent_label
    )
    return {
        "room_record": room_record,
        "target_parent_id": target_parent_id,
        "target_ui_room_id": target_ui_room_id,
        "slot_msg_id": slot_msg_id,
        "room_title": room_title,
        "parent_label": parent_label,
        "subagent_name": subagent_name,
    }


def _record_bypass_memories(
    *,
    is_success: bool,
    room_id: str,
    task_id: str | None,
    result_text: str,
    room_title: str,
    target_ui_room_id: str,
    target_parent_id: str,
) -> None:
    """하위 작업 완료 결과를 발주처 및 부모 에이전트 4계층 메모리에 기록한다."""
    try:
        status_label = "성공" if is_success else "실패"
        notify_summary = master_memory.format_notify_memory(
            status_label=status_label,
            room_id=room_id,
            task_id=task_id or "",
            result_text=result_text or "",
        )
        if not master_memory.strip_memory_meta_tags(notify_summary):
            return
        targets = [target_ui_room_id]
        if target_parent_id != target_ui_room_id:
            targets.append(target_parent_id)
        for target_rid in targets:
            master_memory.add_memory(
                notify_summary,
                title=room_title or f"보고: {task_id or room_id}",
                kind="notify",
                room_id=room_id,
                task_id=task_id or "",
                summarize=True,
                agent_id=master_memory.normalize_agent_id(target_rid),
                topic=room_title[:24] if room_title else "",
                upsert_by_topic=True,
            )
    except Exception as mem_err:
        logger.debug("[agent_reporting] 바이패스 메모리 기록 생략 (room=%s, task=%s): %s", room_id, task_id, mem_err)


def _persist_bypass_message(
    *,
    current_chat_db: Any,
    target_ui_room_id: str,
    slot_msg_id: int | None,
    task_rec: dict[str, Any],
    msg_text: str,
    steps: list[dict[str, Any]],
    model: str | None,
    effort: str | None,
    completed_at: float,
) -> tuple[int | None, bool, str | None, bool]:
    """발주처 방에 바이패스 결과를 인플레이스 하이드레이션 또는 신규 삽입하고 (msg_id, hydrated, group_id, persist_ok)를 반환한다."""
    bypass_group_id: str | None = None
    if isinstance(task_rec, dict):
        raw_grp = task_rec.get("groupId") or task_rec.get("batchId")
        if isinstance(raw_grp, str) and raw_grp.strip():
            bypass_group_id = raw_grp.strip()
    if not bypass_group_id:
        try:
            from bot.web.runtime_state import _room_group_ids
            bypass_group_id = _room_group_ids.get(target_ui_room_id)
        except Exception as grp_err:
            logger.debug("[agent_reporting] 방(%s) groupId 조회 생략: %s", target_ui_room_id, grp_err)
            bypass_group_id = None

    msg_id: int | None = None
    in_place_hydrated = False
    persist_ok = True
    if current_chat_db:
        try:
            if slot_msg_id and hasattr(current_chat_db, "update_message"):
                prev_meta = _extract_existing_slot_meta(current_chat_db, slot_msg_id)
                if prev_meta["groupId"]:
                    bypass_group_id = prev_meta["groupId"]
                if prev_meta["spawnedAt"] is not None:
                    steps[0]["spawnedAt"] = prev_meta["spawnedAt"]
                updated = current_chat_db.update_message(
                    slot_msg_id,
                    text=msg_text,
                    steps=steps,
                    model=model,
                    effort=effort,
                    created_at=completed_at,
                    update_preview=True,
                )
                if updated:
                    msg_id = slot_msg_id
                    in_place_hydrated = True
            if msg_id is None:
                msg_id = current_chat_db.add_message(
                    room_id=target_ui_room_id,
                    role="assistant",
                    text=msg_text,
                    channel="thread_bypass",
                    steps=steps,
                    model=model,
                    effort=effort,
                    group_id=bypass_group_id,
                    created_at=completed_at,
                )
        except Exception as exc:
            persist_ok = False
            logger.error("[web_jobs] 대상 방(%s) 바이패스 메시지 저장 실패: %s", target_ui_room_id, exc)
    return msg_id, in_place_hydrated, bypass_group_id, persist_ok


def _build_bypass_content_and_steps(
    *,
    room_id: str,
    task_id: str | None,
    room_title: str,
    subagent_name: str,
    clean_res: str,
    is_success: bool,
    completed_at: float,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """바이패스 표시 본문, subagent_bypass steps, delegatedRooms 페이로드를 조립한다."""
    if is_success:
        msg_text = clean_res if clean_res else "작업이 정상적으로 완료되었습니다."
    else:
        err_body = clean_res if clean_res else "작업이 중단되었습니다."
        msg_text = (
            f"⚠️ **[{room_title}]** 하위 작업이 중단되었거나 오류가 발생했습니다.\n\n"
            f"{err_body}\n\n"
            f"👉 상단 칩을 클릭하여 스레드 패널에서 세부 로그를 확인하거나 추가 지시를 전달할 수 있습니다."
        )
    steps = [{
        "kind": "subagent_bypass",
        "tool": "bypass",
        "title": room_title,
        "roomId": room_id,
        "taskId": task_id,
        "agentName": subagent_name,
        "status": "done" if is_success else "error",
        "reason": "정상 완료" if is_success else (clean_res[:60] if clean_res else "작업 중단"),
        "bypassedFromRoomId": room_id,
        "completedAt": completed_at,
    }]
    delegated_rooms = [{
        "roomId": room_id,
        "title": room_title,
        "status": "done" if is_success else "error",
        "reason": "정상 완료" if is_success else "오류",
        "taskId": task_id,
    }]
    return msg_text, steps, delegated_rooms


async def _broadcast_bypass_result(
    *,
    room_id: str,
    target_ui_room_id: str,
    msg_id: int | None,
    slot_msg_id: int | None,
    task_id: str | None,
    in_place_hydrated: bool,
    msg_text: str,
    steps: list[dict[str, Any]],
    subagent_name: str,
    room_title: str,
    model: str | None,
    effort: str | None,
    silent_notification: bool,
    delegated_rooms: list[dict[str, Any]],
    is_success: bool,
    completed_at: float,
    bypass_group_id: str | None,
) -> bool:
    """발주처 방에 바이패스 결과 WS 이벤트를 브로드캐스트하고 슈퍼바이저를 깨운다."""
    try:
        current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
        if not current_broadcast:
            return True
        active_runs_fn = _get_mod_attr("build_active_runs_payload", build_active_runs_payload)
        raw_active_runs = active_runs_fn() if active_runs_fn else []
        active_runs = [
            r for r in raw_active_runs
            if not (isinstance(r, dict) and r.get("roomId") == room_id and not r.get("queueCount"))
        ]
        bypass_payload: dict[str, Any] = {
            "type": "result",
            "roomId": target_ui_room_id,
            "msgId": msg_id,
            "slotMsgId": slot_msg_id,
            "taskId": task_id,
            "inPlaceHydrated": in_place_hydrated,
            "text": msg_text,
            "steps": steps,
            "agentName": subagent_name,
            "subagentTitle": room_title,
            "model": model,
            "effort": effort,
            "bypassedFromRoomId": room_id,
            "turnType": "delegation_result",
            "notifyLevel": "silent" if silent_notification else "alert",
            "silentNotification": bool(silent_notification),
            "delegatedRooms": delegated_rooms,
            "isSuccess": is_success,
            "activeRuns": active_runs,
            "createdAt": completed_at,
        }
        if bypass_group_id:
            bypass_payload["groupId"] = bypass_group_id
        await current_broadcast(bypass_payload)
        poke_master_supervisor()
        return True
    except Exception as exc:
        logger.error("[web_jobs] 대상 방(%s) 바이패스 웹소켓 브로드캐스트 실패: %s", target_ui_room_id, exc)
        return False


async def _run_bypass_post_actions(
    *,
    room_id: str,
    target_ui_room_id: str,
    msg_id: int | None,
    task_id: str | None,
    batch_id: str,
    room_title: str,
    clean_res: str,
    steps: list[dict[str, Any]],
    is_success: bool,
    current_chat_db: Any,
    subagent_name: str,
    schedule_summary: bool,
) -> None:
    """바이패스 후속 비동기 작업(백그라운드 요약 예약, Fan-out 배치 완료 집계)을 수행한다."""
    if schedule_summary:
        try:
            from bot.web.bypass_summary import schedule_bypass_summary_update
            schedule_bypass_summary_update(
                room_id=target_ui_room_id,
                msg_id=msg_id,
                task_id=task_id,
                child_room_id=room_id,
                room_title=room_title,
                result_text=clean_res,
                steps=steps,
                is_success=is_success,
                chat_db_mod=current_chat_db,
                broadcast_fn=_get_mod_attr("broadcast_ws_json", broadcast_ws_json),
                agent_name=subagent_name,
            )
        except Exception as exc:
            logger.debug("[web_jobs] 바이패스 백그라운드 요약 스케줄 실패: %s", exc)

    if task_id and batch_id:
        try:
            from bot.web.fanout_coordinator import on_batch_child_completed
            await on_batch_child_completed(
                batch_id=batch_id,
                task_id=task_id,
                room_id=room_id,
                room_title=room_title,
                status="done" if is_success else "failed",
                is_success=is_success,
                result_text=clean_res,
                error_text="" if is_success else clean_res,
            )
        except Exception as exc:
            logger.debug("[web_jobs] Fan-out 배치 완료 수집 오류 (batch=%s, task=%s): %s", batch_id, task_id, exc)


async def _dispatch_child_error_report(
    *,
    room_id: str,
    task_id: str | None,
    result_text: str,
    room_record: dict[str, Any] | None,
    room_title: str,
    parent_label: str,
    target_parent_id: str,
    model: str | None,
    effort: str | None,
    error_claimed: bool,
    enqueue_room_turn_default: Any,
) -> bool:
    """하위 작업 실패 시 부모 에이전트에 오류 보고 턴을 큐잉하고 성공 여부를 반환한다."""
    try:
        if not (model or effort) and room_record:
            raw_m = room_record.get("model")
            raw_e = room_record.get("effort")
            model = raw_m if isinstance(raw_m, str) else None
            effort = raw_e if isinstance(raw_e, str) else None
        try:
            import bot.engine.engine_settings as engine_settings
            allowed = engine_settings.get_all_model_labels()
        except Exception:
            allowed = {}
        report_msg = child_error_report.build_error_report(
            room_title=room_title,
            room_id=room_id,
            error_text=result_text,
            task_id=task_id,
            model=model,
            effort=effort,
            parent_label=parent_label,
            allowed_models=allowed,
        )
        enqueue_fn = _get_mod_attr("enqueue_room_turn", enqueue_room_turn_default)
        await enqueue_fn(
            room_id=target_parent_id,
            user_text=report_msg,
            channel="task_report",
            task_id=task_id,
        )
        if task_id:
            try:
                master_tasks.update_task(task_id, errorReportedAt=time.time())
            except Exception as err_ts_exc:
                logger.debug("[agent_reporting] errorReportedAt 기록 경고 (task=%s): %s", task_id, err_ts_exc)
        logger.info("[web_jobs] %s 에이전트(%s)에게 오류 보고 전달 완료 (task_id=%s, room=%s)", parent_label, target_parent_id, task_id, room_id)
        return True
    except Exception as exc:
        logger.error("[web_jobs] %s 에이전트 오류 보고 전달 실패: %s", parent_label, exc)
        if task_id:
            master_tasks.release_report(task_id)
        elif error_claimed:
            child_error_report.release_error_report(room_id, result_text)
        return False


async def _notify_master_agent(
    room_id: str,
    task_id: str | None,
    result_text: str,
    is_success: bool = True,
    *,
    model: str | None = None,
    effort: str | None = None,
    silent_notification: bool = False,
) -> None:
    """하위 작업 완료/중단 시 부모 에이전트(마스터 또는 담당 전문가) 방에 결과를 직접 바이패스 삽입하고 사용자에게 표출한다."""
    from bot.web.room_queue import enqueue_room_turn  # 순환 import 회피 지연 임포트
    if _is_orchestrator_room_id(room_id):
        t_rec = master_tasks.get_task(task_id) if task_id else None
        t_orig = str((t_rec or {}).get("originRoomId") or "").strip()
        if not (t_orig and t_orig != room_id and _is_orchestrator_room_id(t_orig)):
            return
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    raw_task_rec = master_tasks.get_task(task_id) if task_id else None
    task_rec = raw_task_rec if isinstance(raw_task_rec, dict) else {}
    bypass_done = isinstance(task_rec.get("bypassedAt"), (int, float))
    error_report_done = isinstance(task_rec.get("errorReportedAt"), (int, float))
    batch_id = str(task_rec.get("batchId") or "").strip()
    batch_aggregates = bool((task_rec or {}).get("aggregateOnComplete"))
    already_reported = False
    claimed_task_report = False
    unhydrated_slot: dict[str, Any] | None = None
    if task_id:
        if master_tasks.claim_report(task_id):
            claimed_task_report = True
        else:
            unhydrated_slot = (
                current_chat_db.find_unhydrated_slot_msg(room_id, task_id)
                if current_chat_db and hasattr(current_chat_db, "find_unhydrated_slot_msg")
                else None
            )
            needs_error_retry = (
                not is_success
                and not error_report_done
                and not (batch_id and batch_aggregates)
            )
            if not unhydrated_slot and not needs_error_retry:
                return
            already_reported = isinstance(raw_task_rec, dict)
    error_claimed = False
    if not is_success and not task_id:
        if not child_error_report.claim_error_report(room_id, result_text):
            return
        error_claimed = True

    ctx = _resolve_bypass_target_context(room_id, task_id, task_rec, current_chat_db)
    room_record = ctx["room_record"]
    target_parent_id = ctx["target_parent_id"]
    target_ui_room_id = ctx["target_ui_room_id"]
    slot_msg_id = ctx["slot_msg_id"]
    room_title = ctx["room_title"]
    parent_label = ctx["parent_label"]
    subagent_name = ctx["subagent_name"]

    effective_model = model
    effective_effort = effort
    if isinstance(room_record, dict):
        if effective_model is None:
            raw_m = room_record.get("model")
            if isinstance(raw_m, str) and raw_m.strip():
                effective_model = raw_m.strip()
        if effective_effort is None:
            raw_e = room_record.get("effort")
            if isinstance(raw_e, str) and raw_e.strip():
                effective_effort = raw_e.strip()

    clean_res = result_text.strip() if result_text else ""
    completed_at = time.time()
    msg_text, steps, delegated_rooms = _build_bypass_content_and_steps(
        room_id=room_id,
        task_id=task_id,
        room_title=room_title,
        subagent_name=subagent_name,
        clean_res=clean_res,
        is_success=is_success,
        completed_at=completed_at,
    )

    if not already_reported and not bypass_done:
        _record_bypass_memories(
            is_success=is_success,
            room_id=room_id,
            task_id=task_id,
            result_text=result_text,
            room_title=room_title,
            target_ui_room_id=target_ui_room_id,
            target_parent_id=target_parent_id,
        )

    msg_id: int | None = None
    in_place_hydrated = False
    bypass_group_id: str | None = None
    bypass_persist_ok = True
    needs_bypass_persist = (not bypass_done) or (unhydrated_slot is not None)
    if needs_bypass_persist:
        msg_id, in_place_hydrated, bypass_group_id, bypass_persist_ok = _persist_bypass_message(
            current_chat_db=current_chat_db,
            target_ui_room_id=target_ui_room_id,
            slot_msg_id=slot_msg_id,
            task_rec=task_rec,
            msg_text=msg_text,
            steps=steps,
            model=effective_model,
            effort=effective_effort,
            completed_at=completed_at,
        )

        await _broadcast_bypass_result(
            room_id=room_id,
            target_ui_room_id=target_ui_room_id,
            msg_id=msg_id,
            slot_msg_id=slot_msg_id,
            task_id=task_id,
            in_place_hydrated=in_place_hydrated,
            msg_text=msg_text,
            steps=steps,
            subagent_name=subagent_name,
            room_title=room_title,
            model=effective_model,
            effort=effective_effort,
            silent_notification=silent_notification,
            delegated_rooms=delegated_rooms,
            is_success=is_success,
            completed_at=completed_at,
            bypass_group_id=bypass_group_id,
        )

        await _run_bypass_post_actions(
            room_id=room_id,
            target_ui_room_id=target_ui_room_id,
            msg_id=msg_id,
            task_id=task_id,
            batch_id=batch_id,
            room_title=room_title,
            clean_res=clean_res,
            steps=steps,
            is_success=is_success,
            current_chat_db=current_chat_db,
            subagent_name=subagent_name,
            schedule_summary=bypass_persist_ok,
        )

        if task_id:
            if bypass_persist_ok:
                try:
                    master_tasks.update_task(task_id, bypassedAt=completed_at)
                    bypass_done = True
                except Exception as bp_err:
                    logger.debug("[agent_reporting] bypassedAt 기록 경고 (task=%s): %s", task_id, bp_err)
            elif claimed_task_report:
                # DB 바이패스 영속화가 실패했으면 보고 선점을 롤백해 복구 경로가 슬롯 하이드레이션을 재시도하게 한다.
                try:
                    master_tasks.release_report(task_id)
                except Exception as rel_err:
                    logger.debug("[agent_reporting] 바이패스 저장 실패 선점 롤백 경고 (task=%s): %s", task_id, rel_err)

    error_report_ok = True
    if not is_success and not error_report_done and not (batch_id and batch_aggregates):
        error_report_ok = await _dispatch_child_error_report(
            room_id=room_id,
            task_id=task_id,
            result_text=result_text,
            room_record=room_record,
            room_title=room_title,
            parent_label=parent_label,
            target_parent_id=target_parent_id,
            model=effective_model,
            effort=effective_effort,
            error_claimed=error_claimed,
            enqueue_room_turn_default=enqueue_room_turn,
        )

    if bypass_persist_ok and error_report_ok:
        mark_room_completion_reported(room_id, content=clean_res)
    logger.info(
        "[web_jobs] %s 에이전트(%s) 방에 하위 작업(%s) 결과 바이패스 전달 완료 (task_id=%s, msg_id=%s, persist_ok=%s, err_ok=%s)",
        parent_label,
        target_ui_room_id,
        room_id,
        task_id,
        msg_id,
        bypass_persist_ok,
        error_report_ok,
    )
