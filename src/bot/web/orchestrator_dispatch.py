"""orchestrator_dispatch — 오케스트레이터 작업 디스패치(spawn/send/delegate) 파이프라인 및 위임 추출."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.core.paths import child_default_workdir
from bot.engine.agent_engine import get_session
from bot.web.orchestrator_api import handle_orchestrator_notify
from bot.web.orchestrator_similarity import (
    _find_similar_orchestrator_room,
    _resolve_orchestrator_target_room,
)
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    ensure_orchestrator_room,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr

_INFLIGHT_SPAWN_CLAIM_TTL = 30.0
_inflight_spawn_claims: dict[str, float] = {}


class _SpawnPreparationError(RuntimeError):
    """신규 하위 채팅방 준비(DB 생성 등) 중 복구 불가 오류."""


def _get_active_spawn_claims() -> set[str]:
    """진행 중(미적재) spawn 대상 방 ID 집합을 반환하며 만료된 선점은 정리한다."""
    now = time.monotonic()
    expired = [rid for rid, ts in _inflight_spawn_claims.items() if (now - ts) > _INFLIGHT_SPAWN_CLAIM_TTL]
    for rid in expired:
        _inflight_spawn_claims.pop(rid, None)
    return set(_inflight_spawn_claims.keys())


def _claim_spawn_room(room_id: str | None) -> None:
    """동시 spawn 요청 간 동일 유휴 방 이중 재사용을 막기 위해 방 ID를 일시 선점한다."""
    rid = str(room_id or "").strip()
    if rid:
        _inflight_spawn_claims[rid] = time.monotonic()


def _release_spawn_room(room_id: str | None) -> None:
    """큐 적재 완료 또는 실패 시 일시 선점한 방 ID를 해제한다."""
    rid = str(room_id or "").strip()
    if rid:
        _inflight_spawn_claims.pop(rid, None)


def _rollback_failed_dispatch(
    *,
    task_id: str | None,
    room_id: str,
    room_title: str,
    slot_msg_id: int | None,
    reason: str,
    current_chat_db: Any = None,
) -> None:
    """enqueue 실패 시 사전 생성된 슬롯 메시지와 작업 원장을 실패 상태로 롤백한다."""
    now_ts = time.time()
    clean_reason = str(reason or "작업 적재 실패")[:400]
    db = current_chat_db or _get_mod_attr("chat_db", chat_db)
    if isinstance(slot_msg_id, int) and slot_msg_id > 0 and db and hasattr(db, "update_message"):
        try:
            from bot.web.subagent_slots import _extract_existing_slot_meta

            prev_meta = _extract_existing_slot_meta(db, slot_msg_id)
            fail_step: dict[str, Any] = {
                "kind": "subagent_bypass",
                "tool": "bypass",
                "isSlotPlaceholder": False,
                "title": room_title or room_id,
                "roomId": room_id,
                "taskId": task_id,
                "status": "error",
                "reason": clean_reason,
                "bypassedFromRoomId": room_id,
                "completedAt": now_ts,
            }
            if prev_meta["agentName"]:
                fail_step["agentName"] = prev_meta["agentName"]
            if prev_meta["spawnedAt"] is not None:
                fail_step["spawnedAt"] = prev_meta["spawnedAt"]
            db.update_message(
                slot_msg_id,
                text=f"⚠️ **[{room_title or room_id}]** 하위 작업 적재에 실패했습니다: {clean_reason}",
                steps=[fail_step],
                created_at=now_ts,
                update_preview=False,
            )
        except Exception as slot_err:
            logger.debug("[orchestrator] 실패 슬롯(%s) 롤백 갱신 경고: %s", slot_msg_id, slot_err)
    if task_id:
        try:
            master_tasks.update_task(
                task_id,
                status="failed",
                finishedAt=now_ts,
                error=clean_reason,
                feed="적재 실패",
            )
        except Exception as task_err:
            logger.debug("[orchestrator] 실패 태스크(%s) 롤백 갱신 경고: %s", task_id, task_err)


def _merge_room_titles(existing_title: str, incoming_title: str, max_len: int = 36) -> str:
    """기존 방 제목과 새 요청 제목이 다를 경우 두 주제를 자연스럽게 아우르는 통합 제목을 생성한다."""
    t1 = str(existing_title or "").strip()
    t2 = str(incoming_title or "").strip()
    if not t1:
        return t2[:max_len]
    if not t2:
        return t1[:max_len]

    n1 = re.sub(r"\s+", " ", t1)
    n2 = re.sub(r"\s+", " ", t2)
    if n1 == n2 or n2 in n1:
        return t1[:max_len]
    if n1 in n2:
        return t2[:max_len]

    sep = " · "
    merged = f"{t1}{sep}{t2}"
    if len(merged) <= max_len:
        return merged

    avail = max_len - len(sep) - 1
    half = max(6, avail // 2)
    p1 = t1[:half].rstrip()
    p2 = t2[: (avail - len(p1))].rstrip()
    candidate = f"{p1}…{sep}{p2}"
    if len(candidate) <= max_len:
        return candidate
    return merged[: max_len - 1] + "…"


def _bind_existing_room_for_dispatch(
    matched: dict,
    current_chat_db: Any,
    clean_model: str | None,
    clean_effort: str | None,
) -> tuple[str, str | None, str]:
    """기존 채팅방(세션) 메타데이터를 추출하고 필요 시 모델/effort를 갱신한다."""
    room_id = str(matched.get("id") or matched.get("roomId") or "").strip()
    session_id = str(matched.get("sessionId") or "").strip() or None
    room_title = str(matched.get("title") or room_id)
    if clean_model is not None or clean_effort is not None:
        try:
            current_chat_db.update_room(room_id, model=clean_model, effort=clean_effort)
        except Exception as exc:
            logger.warning("[orchestrator] 대화방 모델/effort 갱신 실패: %s", exc)
    return room_id, session_id, room_title


def _parse_dispatch_options(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, web.Response | None]:
    """디스패치 페이로드의 액션·전달모드·모델·부모 에이전트·프롬프트 옵션을 검증 및 정규화한다."""
    action = str(payload.get("action") or "send").strip().lower()
    message = str(payload.get("message") or payload.get("prompt") or payload.get("text") or "").strip()
    wait_for_result = bool(payload.get("wait", False))
    force_new = bool(payload.get("forceNew") or payload.get("force_new"))

    raw_mode = payload.get("mode") or payload.get("deliveryMode") or payload.get("delivery_mode")
    if raw_mode is None and payload.get("steer") is True:
        raw_mode = "steer"
    elif raw_mode is None and payload.get("queue") is True:
        raw_mode = "queue"
    delivery_mode_req = str(raw_mode or "auto").strip().lower()
    if delivery_mode_req not in ("auto", "queue", "steer"):
        return None, web.json_response(
            {"ok": False, "error": f"지원하지 않는 mode입니다: {delivery_mode_req} (auto|queue|steer 중 선택)"},
            status=400,
        )

    req_model = payload.get("model")
    clean_model = str(req_model).strip() if (isinstance(req_model, str) and req_model.strip()) else None
    req_effort = payload.get("effort")
    clean_effort = str(req_effort).strip().lower() if (isinstance(req_effort, str) and req_effort.strip()) else None

    if clean_model or clean_effort:
        import bot.engine.engine_drivers as engine_drivers
    else:
        engine_drivers = None  # type: ignore[assignment]

    if clean_model:
        import bot.core.child_error_report as child_error_report
        import bot.engine.engine_settings as engine_settings
        clean_model = engine_drivers._LEGACY_AGY_MODEL_ALIASES.get(clean_model, clean_model)
        known = engine_settings.get_all_model_labels()
        norm_model, norm_effort = child_error_report.normalize_model(clean_model, known)
        if norm_model is None:
            return None, web.json_response(
                {
                    "ok": False,
                    "error": f"invalid model selection (--model \"{clean_model}\"): 허용 모델 목록: "
                    + child_error_report.format_allowed_models(known),
                    "allowedModels": list(known),
                },
                status=400,
            )
        clean_model = norm_model
        if clean_effort is None and norm_effort:
            clean_effort = norm_effort.strip().lower()

    if clean_effort is not None:
        allowed_efforts = getattr(engine_drivers, "EFFORT_LEVELS", ("low", "medium", "high", "xhigh", "max"))
        if clean_effort not in allowed_efforts:
            return None, web.json_response(
                {
                    "ok": False,
                    "error": f"지원하지 않는 effort입니다: {clean_effort} (허용값: {', '.join(allowed_efforts)})",
                    "allowedEfforts": list(allowed_efforts),
                },
                status=400,
            )

    explicit_model = clean_model
    explicit_effort = clean_effort

    req_parent = payload.get("parentAgentId") or payload.get("parent_agent_id") or payload.get("parent")
    parent_agent_id = str(req_parent).strip() if (isinstance(req_parent, str) and req_parent.strip()) else CORE_ORCHESTRATOR_ROOM_ID
    if not _is_orchestrator_room_id(parent_agent_id):
        parent_agent_id = CORE_ORCHESTRATOR_ROOM_ID

    req_origin = payload.get("originRoomId") or payload.get("origin_room_id") or payload.get("origin")
    origin_room_id = str(req_origin).strip() if (isinstance(req_origin, str) and req_origin.strip()) else None
    if not origin_room_id:
        origin_room_id = parent_agent_id

    parent_cfg = agent_configs.get_agent_config(parent_agent_id)
    if clean_model is None and parent_cfg and parent_cfg.get("childModel"):
        clean_model = str(parent_cfg["childModel"]).strip() or None
    if clean_effort is None and parent_cfg and parent_cfg.get("childEffort"):
        clean_effort = str(parent_cfg["childEffort"]).strip() or None

    raw_prompt = bool(payload.get("rawPrompt") or payload.get("raw_prompt"))
    slash_commands = bool(payload.get("slashCommands") or payload.get("slash_commands"))
    req_orchestrator = payload.get("orchestrator")
    orchestrator_flag: bool | None = bool(req_orchestrator) if req_orchestrator is not None else None
    batch_id = str(payload.get("batchId") or payload.get("batch_id") or "").strip() or None
    group_id = str(payload.get("groupId") or payload.get("group_id") or batch_id or "").strip() or None
    aggregate = bool(payload.get("aggregate") or payload.get("aggregateOnComplete") or payload.get("wakeOnComplete"))
    aggregate_prompt = str(payload.get("aggregatePrompt") or payload.get("aggregate_prompt") or "").strip()

    if not message:
        return None, web.json_response({"ok": False, "error": "전송할 message가 비어 있습니다."}, status=400)

    effective_message = (
        message
        if (raw_prompt or slash_commands)
        else agent_configs.compose_child_dispatch_prompt(parent_agent_id, message, raw_prompt=raw_prompt)
    )

    return {
        "action": action,
        "message": message,
        "effective_message": effective_message,
        "wait_for_result": wait_for_result,
        "force_new": force_new,
        "delivery_mode_req": delivery_mode_req,
        "clean_model": clean_model,
        "clean_effort": clean_effort,
        "explicit_model": explicit_model,
        "explicit_effort": explicit_effort,
        "parent_agent_id": parent_agent_id,
        "origin_room_id": origin_room_id,
        "parent_cfg": parent_cfg,
        "raw_prompt": raw_prompt,
        "slash_commands": slash_commands,
        "orchestrator_flag": orchestrator_flag,
        "batch_id": batch_id,
        "group_id": group_id,
        "aggregate": aggregate,
        "aggregate_prompt": aggregate_prompt,
    }, None


def _append_dispatch_user_message(
    room_id: str,
    effective_message: str,
    room_title: str,
    raw_message: str,
) -> int | None:
    """스폰된(또는 재사용된) 하위 방에 사용자 지시 메시지를 기록하고 방 메타데이터를 갱신한다."""
    from bot.web.rooms import _append_room_message, _update_room_metadata
    msg_id = _append_room_message(
        room_id,
        {
            "type": "user",
            "role": "user",
            "text": effective_message,
            "channel": "orchestrator",
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )
    _update_room_metadata(room_id, title=room_title, preview=raw_message[:60], delta_msgs=1)
    return msg_id


async def _prepare_spawn_target(
    payload: dict[str, Any],
    opts: dict[str, Any],
    current_chat_db: Any,
    current_broadcast: Any,
    *,
    exclude_room_ids: set[str] | None = None,
) -> dict[str, Any]:
    """action == 'spawn' 에 대해 기존 유사 방 재사용 또는 신규 하위 방 생성을 수행한다."""
    message = opts["message"]
    effective_message = opts["effective_message"]
    parent_agent_id = opts["parent_agent_id"]
    clean_model = opts["clean_model"]
    clean_effort = opts["clean_effort"]

    raw_title = str(payload.get("title") or "").strip()
    room_title = (raw_title or message.splitlines()[0].strip())[:36] or "새 에이전트 세션"

    matched_room = None
    sim_score = 0.0
    combined_exclude = _get_active_spawn_claims()
    if exclude_room_ids:
        combined_exclude |= set(exclude_room_ids)

    if not opts["force_new"]:
        find_similar = _get_mod_attr("_find_similar_orchestrator_room", _find_similar_orchestrator_room)
        matched_room, sim_score = find_similar(
            room_title,
            message,
            parent_agent_id=parent_agent_id,
            exclude_room_ids=combined_exclude or None,
        )

    if matched_room is not None:
        explicit_model = opts["explicit_model"]
        explicit_effort = opts["explicit_effort"]
        room_id, session_id, existing_room_title = _bind_existing_room_for_dispatch(
            matched_room, current_chat_db, explicit_model, explicit_effort
        )
        _claim_spawn_room(room_id)
        reused_model = explicit_model if explicit_model is not None else (matched_room.get("model") or None)
        reused_effort = explicit_effort if explicit_effort is not None else (matched_room.get("effort") or None)
        merged_title = _merge_room_titles(existing_room_title, room_title)
        room_title = merged_title
        if merged_title != existing_room_title:
            try:
                current_chat_db.update_room(
                    room_id=room_id, title=merged_title, session_id=session_id, force_title=True
                )
            except Exception as exc:
                logger.warning("[orchestrator] 유사 방 재사용 시 통합 제목 DB 갱신 실패: %s", exc)
            try:
                master_tasks.upsert_room_summary(room_id=room_id, title=merged_title, session_id=session_id)
            except Exception as exc:
                logger.warning("[orchestrator] 유사 방 재사용 시 room_summaries 제목 갱신 실패: %s", exc)
            try:
                await current_broadcast({
                    "type": "room_renamed",
                    "roomId": room_id,
                    "sessionId": session_id,
                    "title": merged_title,
                })
            except Exception:
                pass

        rsum = master_tasks.get_room_summary(room_id)
        matched_summary = str((rsum or {}).get("summary") or matched_room.get("preview") or "").strip()
        user_msg_id = _append_dispatch_user_message(room_id, effective_message, room_title, message)
        logger.info(
            "[orchestrator] 유사 채팅방 재사용: 요청='%s' -> 기존 방='%s' (통합제목='%s', roomId=%s, score=%.2f)",
            raw_title or room_title, existing_room_title, room_title, room_id, sim_score,
        )
        return {
            "room_id": room_id,
            "session_id": session_id,
            "room_title": room_title,
            "is_new_session": False,
            "reused_existing": True,
            "matched_similarity": round(sim_score, 3),
            "matched_summary": matched_summary,
            "user_msg_id": user_msg_id,
            "is_orchestrator_target": False,
            "effective_message": effective_message,
            "clean_model": reused_model,
            "clean_effort": reused_effort,
        }

    workdir = child_default_workdir(parent_agent_id)
    room_id = f"room-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}"
    try:
        current_chat_db.get_or_create_room(
            room_id,
            title=room_title,
            channel="web",
            model=clean_model,
            effort=clean_effort,
            workdir=workdir,
            parent_agent_id=parent_agent_id,
        )
    except Exception as exc:
        logger.error("[orchestrator] 새 대화방 DB 생성 실패 (%s): %s", room_id, exc)
        raise _SpawnPreparationError(f"새 대화방 생성에 실패했습니다: {exc}") from exc
    _claim_spawn_room(room_id)
    user_msg_id = _append_dispatch_user_message(room_id, effective_message, room_title, message)
    try:
        await current_broadcast({
            "type": "room_created",
            "room": {
                "id": room_id,
                "roomId": room_id,
                "title": room_title,
                "preview": message[:60],
                "messageCount": 1,
                "updatedAt": time.time(),
                "sessionId": None,
                "isNewSession": True,
                "model": clean_model,
                "effort": clean_effort,
                "workdir": workdir,
                "byOrchestrator": True,
                "isOrchestratorChild": True,
                "parentAgentId": parent_agent_id,
                "containerId": None,
                "containerTitle": None,
                "containerMeta": None,
                "channel": "orchestrator",
            },
            "byOrchestrator": True,
        })
    except Exception as bcast_err:
        logger.warning("[orchestrator] room_created 브로드캐스트 경고 (%s): %s", room_id, bcast_err)
    return {
        "room_id": room_id,
        "session_id": None,
        "room_title": room_title,
        "is_new_session": True,
        "reused_existing": False,
        "matched_similarity": None,
        "matched_summary": "",
        "user_msg_id": user_msg_id,
        "is_orchestrator_target": False,
        "effective_message": effective_message,
        "clean_model": clean_model,
        "clean_effort": clean_effort,
    }


async def _prepare_send_target(
    request: web.Request,
    payload: dict[str, Any],
    opts: dict[str, Any],
    current_chat_db: Any,
) -> tuple[dict[str, Any] | None, web.Response | None]:
    """action in ('send', 'delegate') 에 대해 대상 오케스트레이터 또는 일반 채팅방을 해결한다."""
    target = str(payload.get("target") or payload.get("roomId") or payload.get("sessionId") or "").strip()
    if not target:
        return None, web.json_response({"ok": False, "error": "target 식별자가 필요합니다."}, status=400)

    origin_room_id = opts["origin_room_id"]
    explicit_model = opts["explicit_model"]
    explicit_effort = opts["explicit_effort"]

    if _is_orchestrator_room_id(target):
        if payload.get("allowCore") or payload.get("channel") in ("task_report", "master_patrol", "schedule_trigger"):
            return None, await handle_orchestrator_notify(request, payload_override=payload)
        can_delegate_to_expert = (
            target != CORE_ORCHESTRATOR_ROOM_ID
            and bool(origin_room_id)
            and _is_orchestrator_room_id(origin_room_id)
            and origin_room_id != target
            and (
                origin_room_id == CORE_ORCHESTRATOR_ROOM_ID
                or agent_configs.is_ancestor_agent(origin_room_id, target)
            )
        )
        if not can_delegate_to_expert:
            return None, web.json_response(
                {"ok": False, "error": f"오케스트레이터 에이전트({target})에게는 일반 지시를 재귀 전송할 수 없습니다. 보고/알림은 /api/orchestrator/notify 를 사용하세요."},
                status=400,
            )
        target_cfg = agent_configs.get_agent_config(target)
        ensure_orchestrator_room(target, current_chat_db, model=explicit_model, effort=explicit_effort)
        from bot.web.runtime_state import _room_session_ids
        target_ns = str((target_cfg or {}).get("sessionNamespace") or f"{target.strip('_')}_")
        target_room_row = current_chat_db.get_room(target) if current_chat_db else None
        session_id = (
            _room_session_ids.get(target)
            or get_session(ns=target_ns)
            or (target_room_row.get("sessionId") if isinstance(target_room_row, dict) else None)
        )
        return {
            "room_id": target,
            "session_id": session_id,
            "room_title": str((target_cfg or {}).get("title") or (target_cfg or {}).get("name") or target),
            "is_new_session": not bool(session_id),
            "reused_existing": False,
            "matched_similarity": None,
            "matched_summary": "",
            "user_msg_id": None,
            "is_orchestrator_target": True,
            "effective_message": opts["message"],
            "clean_model": explicit_model if explicit_model is not None else ((target_cfg or {}).get("model") or None),
            "clean_effort": explicit_effort if explicit_effort is not None else ((target_cfg or {}).get("effort") or None),
        }, None

    resolve_fn = _get_mod_attr("_resolve_orchestrator_target_room", _resolve_orchestrator_target_room)
    matched = resolve_fn(target)
    if not matched:
        return None, web.json_response(
            {"ok": False, "error": f"대상 채팅방(세션)을 찾을 수 없습니다: {target}"},
            status=404,
        )
    room_id, session_id, room_title = _bind_existing_room_for_dispatch(
        matched, current_chat_db, explicit_model, explicit_effort
    )
    resolved_model = explicit_model if explicit_model is not None else (matched.get("model") or None)
    resolved_effort = explicit_effort if explicit_effort is not None else (matched.get("effort") or None)
    return {
        "room_id": room_id,
        "session_id": session_id,
        "room_title": room_title,
        "is_new_session": False,
        "reused_existing": False,
        "matched_similarity": None,
        "matched_summary": "",
        "user_msg_id": None,
        "is_orchestrator_target": False,
        "effective_message": opts["effective_message"],
        "clean_model": resolved_model,
        "clean_effort": resolved_effort,
    }, None


def _create_dispatch_slot_and_task(
    opts: dict[str, Any],
    tgt: dict[str, Any],
    current_chat_db: Any,
    dispatch_client_msg_id: str,
) -> dict[str, Any]:
    """사전 슬롯 메시지·태스크 원장 레코드·WS 디스패치 이벤트를 생성하고 메모리를 기록한다."""
    from bot.web.room_queue import is_room_busy, resolve_dispatch_delivery_mode

    room_id = tgt["room_id"]
    session_id = tgt["session_id"]
    room_title = tgt["room_title"]
    clean_model = tgt["clean_model"]
    clean_effort = tgt["clean_effort"]
    parent_agent_id = opts["parent_agent_id"]
    origin_room_id = opts["origin_room_id"]
    parent_cfg = opts["parent_cfg"]
    message = opts["message"]
    wait_for_result = opts["wait_for_result"]

    is_busy_now = is_room_busy(room_id)
    effective_delivery_mode, delivery_reason = resolve_dispatch_delivery_mode(
        mode=opts["delivery_mode_req"],
        message=message,
        is_busy=is_busy_now,
    )
    will_be_queued = is_busy_now and (effective_delivery_mode == "queue")
    is_steer = is_busy_now and (effective_delivery_mode == "steer")
    allocated_task_id = f"mt-{uuid.uuid4().hex[:8]}"
    target_ui_room_id = (
        origin_room_id
        if (origin_room_id and _is_orchestrator_room_id(origin_room_id))
        else parent_agent_id
    )
    slot_msg_id: int | None = None
    slot_created_at = time.time()
    slot_status = "queued" if will_be_queued else "running"
    slot_reason = (
        "대기열 대기 중…"
        if will_be_queued
        else ("방향 전환(steer) 실행 중…" if is_steer else "백그라운드 실행 중…")
    )
    parent_name = str(parent_cfg.get("name") or "").strip() if isinstance(parent_cfg, dict) else ""
    if parent_agent_id == CORE_ORCHESTRATOR_ROOM_ID or parent_name in ("마스터", "마스터 에이전트", "마스터 오케스트레이터"):
        concise_agent_name = "하위 에이전트"
    elif parent_name:
        concise_agent_name = parent_name
    else:
        concise_agent_name = room_title

    slot_steps = [{
        "kind": "subagent_bypass",
        "tool": "bypass",
        "isSlotPlaceholder": True,
        "title": room_title,
        "roomId": room_id,
        "taskId": allocated_task_id,
        "agentName": concise_agent_name,
        "status": slot_status,
        "reason": slot_reason,
        "instructionPreview": message[:160],
        "reused": tgt["reused_existing"],
        "bypassedFromRoomId": room_id,
        "spawnedAt": slot_created_at,
    }]

    batch_id = opts.get("batch_id")
    raw_group_id = opts.get("group_id") or batch_id
    from bot.web.runtime_state import _room_group_ids
    resolved_group_id = raw_group_id or (_room_group_ids.get(target_ui_room_id) if target_ui_room_id else None)
    aggregate = bool(opts.get("aggregate"))
    aggregate_prompt = str(opts.get("aggregate_prompt") or "")

    if not wait_for_result and current_chat_db and target_ui_room_id:
        try:
            raw_slot_id = current_chat_db.add_message(
                room_id=target_ui_room_id,
                role="assistant",
                text="",
                channel="thread_bypass",
                steps=slot_steps,
                model=clean_model,
                effort=clean_effort,
                group_id=resolved_group_id,
                created_at=slot_created_at,
            )
            if isinstance(raw_slot_id, int) and raw_slot_id > 0:
                slot_msg_id = raw_slot_id
        except Exception as exc:
            logger.warning("[orchestrator] 사전 슬롯 메시지 생성 실패 (%s): %s", target_ui_room_id, exc)

    task_rec = master_tasks.create_task(
        room_id=room_id,
        instruction=message,
        session_id=session_id,
        title=room_title,
        origin="dispatch",
        wait=wait_for_result,
        task_id=allocated_task_id,
        origin_room_id=origin_room_id,
        parent_agent_id=parent_agent_id,
        slot_msg_id=slot_msg_id,
        batch_id=batch_id,
        group_id=resolved_group_id,
        aggregate=aggregate,
        aggregate_prompt=aggregate_prompt,
    )
    task_id = task_rec["id"]

    dispatch_event: dict[str, Any] = {
        "type": "orchestrator_dispatch",
        "action": opts["action"],
        "roomId": room_id,
        "sessionId": session_id,
        "title": room_title,
        "agentName": concise_agent_name,
        "text": tgt["effective_message"],
        "msgId": tgt["user_msg_id"],
        "clientMsgId": dispatch_client_msg_id,
        "queued": will_be_queued,
        "isOrchestratorChild": not tgt["is_orchestrator_target"],
        "isExpertDelegation": tgt["is_orchestrator_target"],
        "parentAgentId": parent_agent_id,
        "originRoomId": origin_room_id,
        "targetUiRoomId": target_ui_room_id,
        "taskId": task_id,
        "slotMsgId": slot_msg_id,
        "slotCreatedAt": slot_created_at,
        "slotSteps": slot_steps,
        "slotStatus": slot_status,
        "model": clean_model,
        "effort": clean_effort,
        "wait": wait_for_result,
        "reused": tgt["reused_existing"],
        "deliveryMode": effective_delivery_mode,
        "deliveryReason": delivery_reason,
        "steered": is_steer,
        "containerId": None,
        "containerTitle": None,
    }
    if batch_id:
        dispatch_event["batchId"] = batch_id
    if resolved_group_id:
        dispatch_event["groupId"] = resolved_group_id
    if aggregate:
        dispatch_event["aggregateOnComplete"] = True
    if tgt["matched_similarity"] is not None:
        dispatch_event["matchedSimilarity"] = tgt["matched_similarity"]

    if not wait_for_result:
        try:
            dispatch_summary = master_memory.format_dispatch_memory(
                action=opts["action"],
                room_title=room_title,
                room_id=room_id,
                task_id=task_id,
                message=message,
            )
            master_memory.add_memory(
                dispatch_summary,
                title=room_title,
                kind="dispatch",
                category="task",
                status="진행중",
                room_id=room_id,
                task_id=task_id,
                summarize=True,
                agent_id=master_memory.normalize_agent_id(parent_agent_id),
                topic=room_title[:24] if room_title else "",
            )
        except Exception:
            pass

    return {
        "task_id": task_id,
        "slot_msg_id": slot_msg_id,
        "initial_slot_status": slot_status,
        "initial_slot_reason": slot_reason,
        "is_busy_now": is_busy_now,
        "effective_delivery_mode": effective_delivery_mode,
        "delivery_reason": delivery_reason,
        "dispatch_event": dispatch_event,
    }


async def _finalize_dispatch_response(
    opts: dict[str, Any],
    tgt: dict[str, Any],
    ctx: dict[str, Any],
    dispatch_client_msg_id: str,
    current_enqueue: Any,
    current_broadcast: Any,
    *,
    defer_broadcast: bool = False,
    current_chat_db: Any = None,
) -> web.Response:
    """대상 방 큐에 턴을 적재하고 이벤트를 브로드캐스트한 뒤 즉시/대기 HTTP 응답을 반환한다."""
    wait_for_result = opts["wait_for_result"]
    loop = asyncio.get_running_loop()
    result_future: asyncio.Future | None = loop.create_future() if wait_for_result else None

    enqueue_kwargs: dict[str, Any] = {
        "room_id": tgt["room_id"],
        "user_text": tgt["effective_message"],
        "is_voice_mode": False,
        "client_session_id": tgt["session_id"],
        "is_new_session": tgt["is_new_session"],
        "channel": "orchestrator",
        "model": tgt["clean_model"],
        "effort": tgt["clean_effort"],
        "result_future": result_future,
        "task_id": ctx["task_id"],
        "user_msg_id": tgt["user_msg_id"],
        "client_msg_id": dispatch_client_msg_id,
    }
    if opts["raw_prompt"]:
        enqueue_kwargs["raw_prompt"] = True
    if opts["slash_commands"]:
        enqueue_kwargs["slash_commands"] = True
    if opts["orchestrator_flag"] is not None:
        enqueue_kwargs["orchestrator"] = opts["orchestrator_flag"]
    if opts["delivery_mode_req"] != "auto" or ctx["is_busy_now"]:
        enqueue_kwargs["delivery_mode"] = opts["delivery_mode_req"]

    db = current_chat_db or _get_mod_attr("chat_db", chat_db)
    try:
        enqueue_result = await current_enqueue(**enqueue_kwargs)
    except Exception as enqueue_err:
        _release_spawn_room(tgt["room_id"])
        _rollback_failed_dispatch(
            task_id=ctx["task_id"],
            room_id=tgt["room_id"],
            room_title=tgt["room_title"],
            slot_msg_id=ctx["slot_msg_id"],
            reason=f"턴 큐 적재 실패: {enqueue_err}",
            current_chat_db=db,
        )
        raise
    else:
        _release_spawn_room(tgt["room_id"])

    is_already_running = enqueue_result["already_running"]
    q_size = enqueue_result["queue_size"]
    actual_mode = enqueue_result.get("delivery_mode") or ctx["effective_delivery_mode"]
    actual_steer = actual_mode == "steer"
    superseded_task_id = enqueue_result.get("superseded_task_id")
    if superseded_task_id:
        try:
            master_tasks.update_task(ctx["task_id"], supersedesTaskId=superseded_task_id)
        except Exception:
            pass

    dispatch_event = ctx["dispatch_event"]
    final_queued = bool(is_already_running and actual_mode == "queue")
    final_slot_status = "queued" if final_queued else "running"
    final_slot_reason = (
        "대기열 대기 중…"
        if final_queued
        else ("방향 전환(steer) 실행 중…" if actual_steer else "백그라운드 실행 중…")
    )
    dispatch_event["queued"] = final_queued
    dispatch_event["steered"] = actual_steer
    dispatch_event["deliveryMode"] = actual_mode
    dispatch_event["slotStatus"] = final_slot_status
    if isinstance(dispatch_event.get("slotSteps"), list) and dispatch_event["slotSteps"]:
        first_step = dispatch_event["slotSteps"][0]
        if isinstance(first_step, dict):
            first_step["status"] = final_slot_status
            first_step["reason"] = final_slot_reason
            if superseded_task_id:
                first_step["supersededTaskId"] = superseded_task_id
    if superseded_task_id:
        from bot.web.room_queue import build_superseded_slot_fields
        dispatch_event["supersededTaskId"] = superseded_task_id
        dispatch_event.update(build_superseded_slot_fields(superseded_task_id))

    # enqueue 확정 결과(queued/running/steer/superseded)가 사전 예측과 다르면 DB 슬롯도 동기화한다.
    slot_msg_id = ctx.get("slot_msg_id")
    slot_drifted = (
        ("initial_slot_status" in ctx and final_slot_status != ctx["initial_slot_status"])
        or ("initial_slot_reason" in ctx and final_slot_reason != ctx["initial_slot_reason"])
        or bool(superseded_task_id)
    )
    if (
        slot_drifted
        and isinstance(slot_msg_id, int)
        and slot_msg_id > 0
        and db
        and hasattr(db, "update_message")
        and isinstance(dispatch_event.get("slotSteps"), list)
    ):
        try:
            db.update_message(slot_msg_id, steps=dispatch_event["slotSteps"], update_preview=False)
        except Exception as sync_err:
            logger.debug("[orchestrator] 사전 슬롯(%s) 확정 상태 DB 동기화 경고: %s", slot_msg_id, sync_err)

    if not defer_broadcast:
        try:
            await current_broadcast(dispatch_event)
        except Exception as bcast_err:
            logger.warning("[orchestrator] orchestrator_dispatch 브로드캐스트 경고 (%s): %s", tgt["room_id"], bcast_err)

    # 기존 클라이언트가 참조하는 방 컨테이너 필드는 비활성화 후에도 null로 응답한다.
    common = {
        "action": opts["action"],
        "reused": tgt["reused_existing"],
        "taskId": ctx["task_id"],
        "roomId": tgt["room_id"],
        "title": tgt["room_title"],
        "containerId": None,
        "containerTitle": None,
    }
    if tgt["matched_similarity"] is not None:
        common["matchedSimilarity"] = tgt["matched_similarity"]
    if tgt["matched_summary"]:
        common["matchedSummary"] = tgt["matched_summary"]

    if not wait_for_result or result_future is None:
        status_val = "steered" if actual_steer else ("queued" if final_queued else "started")
        resp_body: dict[str, Any] = {
            **common,
            "ok": True,
            "status": status_val,
            "deliveryMode": actual_mode,
            "deliveryReason": ctx["delivery_reason"],
            "steered": actual_steer,
            "slotMsgId": ctx["slot_msg_id"],
            "sessionId": tgt["session_id"],
            "parentAgentId": opts["parent_agent_id"],
            "queuePosition": q_size,
            "serverOnComplete": True,
        }
        if opts.get("batch_id"):
            resp_body["batchId"] = opts["batch_id"]
        if opts.get("group_id"):
            resp_body["groupId"] = opts["group_id"]
        if opts.get("aggregate"):
            resp_body["aggregateOnComplete"] = True
        if superseded_task_id:
            resp_body["supersededTaskId"] = superseded_task_id
        return web.json_response(resp_body)

    try:
        turn_res = await asyncio.shield(result_future)
    except asyncio.CancelledError:
        if not result_future.done():
            raise
        return web.json_response(
            {
                "ok": False,
                "error": "대상 세션의 실행이 취소되었습니다.",
                "taskId": ctx["task_id"],
                "roomId": tgt["room_id"],
                "sessionId": tgt["session_id"],
                "title": tgt["room_title"],
            },
            status=409,
        )
    except Exception as exc:
        return web.json_response(
            {
                "ok": False,
                "error": f"대상 세션 실행 중 오류 발생: {exc}",
                "taskId": ctx["task_id"],
                "roomId": tgt["room_id"],
                "sessionId": tgt["session_id"],
                "title": tgt["room_title"],
            },
            status=500,
        )

    done_body: dict[str, Any] = {
        **common,
        "ok": bool(turn_res.get("ok", True)),
        "status": "completed",
        "sessionId": turn_res.get("sessionId") or tgt["session_id"],
        "model": tgt["clean_model"],
        "effort": tgt["clean_effort"],
        "reply": turn_res.get("reply") or "",
        "elapsedSeconds": turn_res.get("elapsedSeconds") or 0,
        "steps": turn_res.get("steps") or [],
    }
    return web.json_response(done_body)


async def handle_orchestrator_dispatch(request: web.Request) -> web.Response:
    """POST /api/orchestrator/dispatch — 특정 채팅방(AGY 세션)에 지시 메시지를 전송하거나 새 채팅방 세션을 스폰한다."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    opts, err = _parse_dispatch_options(payload)
    if err is not None:
        return err
    assert opts is not None

    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import broadcast_ws_json

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    current_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
    dispatch_client_msg_id = f"orch-{uuid.uuid4().hex[:12]}"

    action = opts["action"]
    claimed_room_id: str | None = None
    try:
        if action == "spawn":
            try:
                tgt = await _prepare_spawn_target(payload, opts, current_chat_db, current_broadcast)
            except _SpawnPreparationError as prep_exc:
                return web.json_response({"ok": False, "error": str(prep_exc)}, status=500)
            claimed_room_id = tgt["room_id"]
        elif action in ("send", "delegate"):
            tgt, send_err = await _prepare_send_target(request, payload, opts, current_chat_db)
            if send_err is not None:
                return send_err
            assert tgt is not None
        else:
            return web.json_response({"ok": False, "error": f"지원하지 않는 action입니다: {action}"}, status=400)

        ctx = _create_dispatch_slot_and_task(opts, tgt, current_chat_db, dispatch_client_msg_id)
        return await _finalize_dispatch_response(
            opts,
            tgt,
            ctx,
            dispatch_client_msg_id,
            current_enqueue,
            current_broadcast,
            current_chat_db=current_chat_db,
        )
    finally:
        if claimed_room_id:
            _release_spawn_room(claimed_room_id)


from bot.web.orchestrator_fanout import handle_orchestrator_fanout  # noqa: E402, F401
from bot.web.orchestrator_delegation import (  # noqa: E402, F401
    classify_turn_notification,
    extract_delegated_subagents,
)
