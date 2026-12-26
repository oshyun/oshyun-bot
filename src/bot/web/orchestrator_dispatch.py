"""orchestrator_dispatch — 오케스트레이터 작업 디스패치(spawn/send/delegate) 파이프라인 및 위임 추출."""

from __future__ import annotations

import asyncio
import json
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
    _collect_orchestrator_candidate_rooms,
    _find_similar_orchestrator_room,
    _resolve_orchestrator_target_room,
)
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    _is_room_currently_running,
    ensure_orchestrator_room,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr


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


def _collect_parent_spawn_candidates(parent_agent_id: str) -> list[dict]:
    """동일 부모 에이전트 산하에서 재사용·분류 대상이 되는 유휴 활성 하위 채팅방 목록을 수집한다."""
    candidates: list[dict] = []
    for cand_r in _collect_orchestrator_candidate_rooms(exclude_orchestrators=True):
        c_rid = str(cand_r.get("id") or cand_r.get("roomId") or "").strip()
        if not c_rid or c_rid == CORE_ORCHESTRATOR_ROOM_ID or _is_orchestrator_room_id(c_rid):
            continue
        if cand_r.get("isArchived"):
            continue
        c_parent = str(cand_r.get("parentAgentId") or cand_r.get("parent_agent_id") or "").strip()
        if parent_agent_id and parent_agent_id != CORE_ORCHESTRATOR_ROOM_ID:
            if c_parent != parent_agent_id:
                continue
        elif c_parent and c_parent != CORE_ORCHESTRATOR_ROOM_ID:
            continue
        c_sid = str(cand_r.get("sessionId") or "").strip() or None
        is_run, q_size, _ = _is_room_currently_running(c_rid, c_sid)
        if is_run or q_size > 0:
            continue
        if int(cand_r.get("messageCount") or 0) <= 0 and not cand_r.get("messages"):
            continue
        candidates.append(cand_r)
    return candidates


async def _resolve_spawn_room_and_container(
    payload: dict[str, Any],
    room_title: str,
    message: str,
    *,
    parent_agent_id: str,
    force_new: bool,
    current_chat_db: Any,
    exclude_room_ids: set[str] | None = None,
) -> tuple[dict | None, float, str | None, str | None, dict[str, Any] | None]:
    """스폰 요청에 대해 기존 방 재사용 여부 및 명시적 컨테이너 지정을 판별한다(미지정 시 지연 분류)."""
    from bot.web.container_classifier import make_container_id

    req_cid = str(payload.get("containerId") or payload.get("container_id") or "").strip() or None
    req_ctitle = str(
        payload.get("containerTitle") or payload.get("container_title") or payload.get("container") or ""
    ).strip()[:40] or None
    if req_ctitle and not req_cid:
        req_cid = make_container_id(req_ctitle)

    _collect_parent_spawn_candidates(parent_agent_id)
    matched_room: dict | None = None
    sim_score = 0.0
    if not force_new:
        find_similar_fn = _get_mod_attr("_find_similar_orchestrator_room", _find_similar_orchestrator_room)
        if exclude_room_ids:
            try:
                matched_room, sim_score = find_similar_fn(
                    room_title,
                    message,
                    parent_agent_id=parent_agent_id,
                    exclude_room_ids=exclude_room_ids,
                )
            except TypeError:
                matched_room, sim_score = find_similar_fn(room_title, message, parent_agent_id=parent_agent_id)
                if matched_room is not None:
                    m_rid = str(matched_room.get("id") or matched_room.get("roomId") or "").strip()
                    if m_rid in exclude_room_ids:
                        matched_room, sim_score = None, 0.0
        else:
            matched_room, sim_score = find_similar_fn(room_title, message, parent_agent_id=parent_agent_id)

    assigned_cid: str | None = req_cid
    assigned_ctitle: str | None = req_ctitle
    assigned_cmeta: dict[str, Any] | None = {"source": "manual"} if (req_cid or req_ctitle) else None
    if not assigned_cid and matched_room and matched_room.get("containerId"):
        assigned_cid = matched_room.get("containerId")
        assigned_ctitle = matched_room.get("containerTitle")
        assigned_cmeta = matched_room.get("containerMeta")

    return matched_room, sim_score, assigned_cid, assigned_ctitle, assigned_cmeta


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
    clean_effort = str(req_effort).strip() if (isinstance(req_effort, str) and req_effort.strip()) else None

    if clean_model:
        import bot.core.child_error_report as child_error_report
        import bot.engine.engine_drivers as engine_drivers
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
        if clean_effort is None:
            clean_effort = norm_effort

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

    (
        matched_room,
        sim_score,
        assigned_cid,
        assigned_ctitle,
        assigned_cmeta,
    ) = await _resolve_spawn_room_and_container(
        payload,
        room_title,
        message,
        parent_agent_id=parent_agent_id,
        force_new=opts["force_new"],
        current_chat_db=current_chat_db,
        exclude_room_ids=exclude_room_ids,
    )

    if matched_room is not None:
        room_id, session_id, existing_room_title = _bind_existing_room_for_dispatch(
            matched_room, current_chat_db, clean_model, clean_effort
        )
        if assigned_cid and not matched_room.get("containerId"):
            try:
                current_chat_db.update_room(
                    room_id,
                    container_id=assigned_cid,
                    container_title=assigned_ctitle,
                    container_meta=assigned_cmeta,
                )
                await current_broadcast({
                    "type": "container_assigned",
                    "scope": "room_topic",
                    "roomId": room_id,
                    "parentAgentId": parent_agent_id,
                    "containerId": assigned_cid,
                    "containerTitle": assigned_ctitle,
                    "containerMeta": assigned_cmeta,
                    "classificationMeta": assigned_cmeta,
                })
            except Exception:
                pass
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
            "assigned_cid": assigned_cid,
            "assigned_ctitle": assigned_ctitle,
            "is_orchestrator_target": False,
            "effective_message": effective_message,
            "clean_model": clean_model,
            "clean_effort": clean_effort,
        }

    room_id = f"room-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}"
    try:
        current_chat_db.get_or_create_room(
            room_id,
            title=room_title,
            channel="web",
            model=clean_model,
            effort=clean_effort,
            workdir=child_default_workdir(parent_agent_id),
            parent_agent_id=parent_agent_id,
            container_id=assigned_cid,
            container_title=assigned_ctitle,
            container_meta=assigned_cmeta,
        )
    except Exception as exc:
        logger.warning("[orchestrator] 새 대화방 DB 생성 실패: %s", exc)
    user_msg_id = _append_dispatch_user_message(room_id, effective_message, room_title, message)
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
            "workdir": child_default_workdir(parent_agent_id),
            "byOrchestrator": True,
            "isOrchestratorChild": True,
            "parentAgentId": parent_agent_id,
            "containerId": assigned_cid,
            "containerTitle": assigned_ctitle,
            "containerMeta": assigned_cmeta,
            "channel": "orchestrator",
        },
        "byOrchestrator": True,
    })
    if not assigned_cid:
        try:
            from bot.web.container_classifier import schedule_room_container_classification
            schedule_room_container_classification(
                room_id=room_id,
                title=room_title,
                message=message,
                parent_agent_id=parent_agent_id,
                chat_db_mod=current_chat_db,
                broadcast_fn=current_broadcast,
            )
        except Exception:
            pass
    return {
        "room_id": room_id,
        "session_id": None,
        "room_title": room_title,
        "is_new_session": True,
        "reused_existing": False,
        "matched_similarity": None,
        "matched_summary": "",
        "user_msg_id": user_msg_id,
        "assigned_cid": assigned_cid,
        "assigned_ctitle": assigned_ctitle,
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
            return None, await handle_orchestrator_notify(request)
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
            "assigned_cid": None,
            "assigned_ctitle": None,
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
        matched, current_chat_db, opts["clean_model"], opts["clean_effort"]
    )
    return {
        "room_id": room_id,
        "session_id": session_id,
        "room_title": room_title,
        "is_new_session": False,
        "reused_existing": False,
        "matched_similarity": None,
        "matched_summary": "",
        "user_msg_id": None,
        "assigned_cid": None,
        "assigned_ctitle": None,
        "is_orchestrator_target": False,
        "effective_message": opts["effective_message"],
        "clean_model": opts["clean_model"],
        "clean_effort": opts["clean_effort"],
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
        "containerId": tgt["assigned_cid"],
        "containerTitle": tgt["assigned_ctitle"],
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

    enqueue_result = await current_enqueue(**enqueue_kwargs)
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
        from bot.web.room_queue import build_superseded_slot_fields
        dispatch_event["supersededTaskId"] = superseded_task_id
        dispatch_event.update(build_superseded_slot_fields(superseded_task_id))
    if not defer_broadcast:
        await current_broadcast(dispatch_event)

    if not wait_for_result or result_future is None:
        status_val = "steered" if actual_steer else ("queued" if (is_already_running and actual_mode == "queue") else "started")
        resp_body: dict[str, Any] = {
            "ok": True,
            "status": status_val,
            "action": opts["action"],
            "reused": tgt["reused_existing"],
            "deliveryMode": actual_mode,
            "deliveryReason": ctx["delivery_reason"],
            "steered": actual_steer,
            "taskId": ctx["task_id"],
            "slotMsgId": ctx["slot_msg_id"],
            "roomId": tgt["room_id"],
            "sessionId": tgt["session_id"],
            "parentAgentId": opts["parent_agent_id"],
            "title": tgt["room_title"],
            "queuePosition": q_size,
            "serverOnComplete": True,
            "containerId": tgt["assigned_cid"],
            "containerTitle": tgt["assigned_ctitle"],
        }
        if opts.get("batch_id"):
            resp_body["batchId"] = opts["batch_id"]
        if opts.get("group_id"):
            resp_body["groupId"] = opts["group_id"]
        if opts.get("aggregate"):
            resp_body["aggregateOnComplete"] = True
        if superseded_task_id:
            resp_body["supersededTaskId"] = superseded_task_id
        if tgt["matched_similarity"] is not None:
            resp_body["matchedSimilarity"] = tgt["matched_similarity"]
        if tgt["matched_summary"]:
            resp_body["matchedSummary"] = tgt["matched_summary"]
        return web.json_response(resp_body)

    try:
        turn_res = await result_future
    except asyncio.CancelledError:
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
        "ok": bool(turn_res.get("ok", True)),
        "status": "completed",
        "action": opts["action"],
        "reused": tgt["reused_existing"],
        "taskId": ctx["task_id"],
        "roomId": tgt["room_id"],
        "sessionId": turn_res.get("sessionId") or tgt["session_id"],
        "title": tgt["room_title"],
        "model": tgt["clean_model"],
        "effort": tgt["clean_effort"],
        "reply": turn_res.get("reply") or "",
        "elapsedSeconds": turn_res.get("elapsedSeconds") or 0,
        "steps": turn_res.get("steps") or [],
        "containerId": tgt["assigned_cid"],
        "containerTitle": tgt["assigned_ctitle"],
    }
    if tgt["matched_similarity"] is not None:
        done_body["matchedSimilarity"] = tgt["matched_similarity"]
    if tgt["matched_summary"]:
        done_body["matchedSummary"] = tgt["matched_summary"]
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
    if action == "spawn":
        tgt = await _prepare_spawn_target(payload, opts, current_chat_db, current_broadcast)
    elif action in ("send", "delegate"):
        tgt, send_err = await _prepare_send_target(request, payload, opts, current_chat_db)
        if send_err is not None:
            return send_err
        assert tgt is not None
    else:
        return web.json_response({"ok": False, "error": f"지원하지 않는 action입니다: {action}"}, status=400)

    ctx = _create_dispatch_slot_and_task(opts, tgt, current_chat_db, dispatch_client_msg_id)
    return await _finalize_dispatch_response(opts, tgt, ctx, dispatch_client_msg_id, current_enqueue, current_broadcast)


async def handle_orchestrator_fanout(request: web.Request) -> web.Response:
    """POST /api/orchestrator/fanout — 여러 하위 작업을 batchId/groupId 단위로 병렬 발주한다."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        return web.json_response({"ok": False, "error": "tasks 배열(1건 이상)이 필요합니다."}, status=400)
    if len(raw_tasks) > 20:
        return web.json_response({"ok": False, "error": "한 번에 최대 20건까지 병렬 발주할 수 있습니다."}, status=400)

    batch_id = str(payload.get("batchId") or payload.get("batch_id") or "").strip() or f"batch-{uuid.uuid4().hex[:8]}"
    group_id = str(payload.get("groupId") or payload.get("group_id") or batch_id).strip() or batch_id
    aggregate = bool(payload.get("aggregate") or payload.get("aggregateOnComplete") or payload.get("wakeOnComplete"))
    aggregate_prompt = str(payload.get("aggregatePrompt") or payload.get("aggregate_prompt") or "").strip()
    default_parent = str(
        payload.get("parentAgentId") or payload.get("parent_agent_id") or payload.get("parent") or CORE_ORCHESTRATOR_ROOM_ID
    ).strip() or CORE_ORCHESTRATOR_ROOM_ID
    if not _is_orchestrator_room_id(default_parent):
        default_parent = CORE_ORCHESTRATOR_ROOM_ID
    default_origin = str(
        payload.get("originRoomId") or payload.get("origin_room_id") or payload.get("origin") or default_parent
    ).strip() or default_parent

    parsed_items: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for idx, item in enumerate(raw_tasks, start=1):
        if not isinstance(item, dict):
            return web.json_response({"ok": False, "error": f"tasks[{idx - 1}] 형식이 올바르지 않습니다."}, status=400)
        merged_item = dict(item)
        merged_item["action"] = str(merged_item.get("action") or "spawn").strip().lower()
        merged_item["wait"] = False  # 팬아웃 병렬 발주는 항상 비동기
        merged_item["batchId"] = batch_id
        merged_item["groupId"] = group_id
        merged_item["aggregate"] = aggregate
        if aggregate_prompt and not merged_item.get("aggregatePrompt"):
            merged_item["aggregatePrompt"] = aggregate_prompt
        merged_item.setdefault("parentAgentId", default_parent)
        merged_item.setdefault("originRoomId", default_origin)
        if merged_item["action"] not in ("spawn", "send", "delegate"):
            return web.json_response(
                {"ok": False, "error": f"tasks[{idx - 1}] 지원하지 않는 action: {merged_item['action']}"},
                status=400,
            )
        opts, opt_err = _parse_dispatch_options(merged_item)
        if opt_err is not None:
            return opt_err
        assert opts is not None
        parsed_items.append((merged_item, opts))

    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import broadcast_ws_json

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    current_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)

    # 같은 배치 내 유사 spawn 여러 건이 동일한 유휴 방을 중복 매칭하지 않도록 순차 예약(claimed_room_ids)한다.
    claimed_room_ids: set[str] = set()
    prepped: list[tuple[dict[str, Any] | None, web.Response | None]] = []
    for item_payload, opts in parsed_items:
        if opts["action"] == "spawn":
            tgt = await _prepare_spawn_target(
                item_payload,
                opts,
                current_chat_db,
                current_broadcast,
                exclude_room_ids=claimed_room_ids,
            )
            prep_err = None
        else:
            tgt, prep_err = await _prepare_send_target(request, item_payload, opts, current_chat_db)
        if prep_err is not None:
            return prep_err
        if tgt is not None and tgt.get("room_id"):
            claimed_room_ids.add(str(tgt["room_id"]))
        prepped.append((tgt, None))

    # 배치 사전 등록(미봉인 + expectedCount 지정)으로 조기 allDone 판정을 차단한다.
    master_tasks.create_batch(
        batch_id,
        origin_room_id=default_origin,
        parent_agent_id=default_parent,
        task_ids=[],
        group_id=group_id,
        aggregate=aggregate,
        aggregate_prompt=aggregate_prompt,
        expected_count=len(parsed_items),
        sealed=False,
    )

    # 슬롯 생성 및 배치 등록은 순서(1..N)대로 확정해 UI 타임라인 순서를 보장한다.
    contexts: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
    task_ids: list[str] = []
    for (_, opts), (tgt, _) in zip(parsed_items, prepped):
        assert tgt is not None
        client_msg_id = f"orch-{uuid.uuid4().hex[:12]}"
        ctx = _create_dispatch_slot_and_task(opts, tgt, current_chat_db, client_msg_id)
        contexts.append((opts, tgt, ctx, client_msg_id))
        task_ids.append(ctx["task_id"])

    master_tasks.create_batch(
        batch_id,
        origin_room_id=default_origin,
        parent_agent_id=default_parent,
        task_ids=task_ids,
        group_id=group_id,
        aggregate=aggregate,
        aggregate_prompt=aggregate_prompt,
        expected_count=len(task_ids),
        sealed=True,
    )

    # 서로 다른 room_id 는 병렬 적재하되, 동일 room_id 대상 적재는 발주 순서(1..N)대로 직렬화한다.
    room_chains: dict[str, list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], str]]] = {}
    for idx, (opts, tgt, ctx, cmid) in enumerate(contexts):
        room_chains.setdefault(str(tgt["room_id"]), []).append((idx, opts, tgt, ctx, cmid))

    responses_by_idx: dict[int, web.Response] = {}

    async def _enqueue_room_chain(
        chain: list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], str]],
    ) -> None:
        for idx, opts, tgt, ctx, cmid in chain:
            responses_by_idx[idx] = await _finalize_dispatch_response(
                opts, tgt, ctx, cmid, current_enqueue, current_broadcast, defer_broadcast=True
            )

    await asyncio.gather(*[_enqueue_room_chain(chain) for chain in room_chains.values()])
    responses = [responses_by_idx[i] for i in range(len(contexts))]
    for _, _, ctx, _ in contexts:
        await current_broadcast(ctx["dispatch_event"])

    dispatched: list[dict[str, Any]] = []
    for resp in responses:
        try:
            dispatched.append(json.loads(resp.text))
        except Exception:
            dispatched.append({"ok": True})

    return web.json_response({
        "ok": True,
        "batchId": batch_id,
        "groupId": group_id,
        "aggregateOnComplete": aggregate,
        "count": len(dispatched),
        "tasks": dispatched,
    })


from bot.web.orchestrator_delegation import (  # noqa: F401
    _enrich_delegation_candidates_from_db,
    _group_delegation_candidates,
    _is_valid_subagent_room_id,
    _normalize_subagent_title,
    _parse_delegation_step,
    _resolve_delegation_group_status,
    classify_turn_notification,
    extract_delegated_subagents,
)
