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
    slot_status = "queued" if will_be_queued else "running"
    slot_reason = (
        "대기열 대기 중…"
        if will_be_queued
        else ("방향 전환(steer) 실행 중…" if is_steer else "백그라운드 실행 중…")
    )
    subagent_label = room_title
    if parent_cfg and parent_cfg.get("name"):
        subagent_label = f"{parent_cfg.get('name')} ({room_title})"

    slot_steps = [{
        "kind": "subagent_bypass",
        "tool": "bypass",
        "isSlotPlaceholder": True,
        "title": room_title,
        "roomId": room_id,
        "taskId": allocated_task_id,
        "agentName": subagent_label,
        "status": slot_status,
        "reason": slot_reason,
        "instructionPreview": message[:160],
        "reused": tgt["reused_existing"],
        "bypassedFromRoomId": room_id,
    }]

    if not wait_for_result and current_chat_db and target_ui_room_id:
        try:
            from bot.web.runtime_state import _room_group_ids
            raw_slot_id = current_chat_db.add_message(
                room_id=target_ui_room_id,
                role="assistant",
                text="",
                channel="thread_bypass",
                steps=slot_steps,
                model=clean_model,
                effort=clean_effort,
                group_id=_room_group_ids.get(target_ui_room_id),
                created_at=time.time(),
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
    )
    task_id = task_rec["id"]

    dispatch_event: dict[str, Any] = {
        "type": "orchestrator_dispatch",
        "action": opts["action"],
        "roomId": room_id,
        "sessionId": session_id,
        "title": room_title,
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
            intent_hint = master_memory.summarize_user_query(message, max_chars=48) or room_title
            master_memory.add_memory(
                dispatch_summary,
                title=room_title,
                kind="dispatch",
                room_id=room_id,
                task_id=task_id,
                summarize=True,
                agent_id=master_memory.normalize_agent_id(parent_agent_id),
                user_intent=intent_hint,
                topic=room_title[:26],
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
    dispatch_event["queued"] = bool(is_already_running and actual_mode == "queue")
    dispatch_event["steered"] = actual_steer
    dispatch_event["deliveryMode"] = actual_mode
    if superseded_task_id:
        dispatch_event["supersededTaskId"] = superseded_task_id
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


def _is_valid_subagent_room_id(rid: str) -> bool:
    """하위 에이전트 roomId 형식(room-...) 유효성을 검사한다."""
    if not rid:
        return False
    clean = rid.strip()
    if _is_orchestrator_room_id(clean):
        return False
    return bool(re.match(r"^room-[a-zA-Z0-9_\-]+$", clean))


def _normalize_subagent_title(title: str) -> str:
    """비교·병합을 위해 하위 에이전트 제목의 따옴표/대괄호/공백을 정규화한다."""
    s = str(title or "").strip()
    s = re.sub(r"^[\"\'\[\]]+|[\"\'\[\]]+$", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _parse_delegation_step(idx: int, step: dict[str, Any], raw_steps: list[dict]) -> dict[str, Any] | None:
    """단일 실행 step(및 인접 tool_result)에서 session-ctl spawn/send 위임 후보를 추출한다."""
    title = str(step.get("title") or "")
    detail = str(step.get("detail") or "")
    output = str(step.get("output") or "")

    next_result_text = ""
    for j in range(idx + 1, min(idx + 3, len(raw_steps))):
        next_s = raw_steps[j]
        if isinstance(next_s, dict) and next_s.get("kind") == "tool_result":
            next_result_text += "\n" + str(next_s.get("detail") or next_s.get("output") or "")

    combined = f"{title}\n{detail}\n{output}\n{next_result_text}"

    cmd_line = ""
    for line in detail.splitlines():
        stripped = line.strip()
        if stripped.startswith("$ "):
            cmd_line = stripped[2:].strip()
            break
    if not cmd_line:
        cmd_line = detail.splitlines()[0].strip() if detail.strip() else title

    if re.search(r"(?:^|\s)(?:--help|-h)(?:\s|$)", f"{title}\n{cmd_line}"):
        return None

    is_spawn = "session-ctl spawn" in combined or title.startswith("session-ctl spawn")
    is_send = "session-ctl send" in combined or title.startswith("session-ctl send")
    if not (is_spawn or is_send):
        return None

    extracted_room_id = ""
    extracted_title = ""

    m_bracket = re.search(
        r'\[([^\]]+)\]\s*\((?:Room\s+)?ID:\s*(room-[a-zA-Z0-9_\-]+)',
        combined,
        re.IGNORECASE,
    )
    if m_bracket:
        extracted_title = m_bracket.group(1).strip()
        extracted_room_id = m_bracket.group(2).strip()

    if not extracted_room_id:
        m_rid = re.search(
            r'(?:Room\s+ID|roomId|room_id)["\']?\s*[:=]\s*["\']?(room-[a-zA-Z0-9_\-]+)',
            combined,
            re.IGNORECASE,
        )
        if m_rid:
            extracted_room_id = m_rid.group(1).strip()

    if not extracted_title:
        m_jtitle = re.search(r'"title"\s*:\s*"([^"]+)"', combined)
        if m_jtitle:
            extracted_title = m_jtitle.group(1).strip()

    cmd_source = cmd_line if "session-ctl" in cmd_line else title
    if is_spawn and not extracted_title:
        m_spawn_cmd = re.search(
            r'session-ctl\s+spawn\s+(?:--[a-zA-Z0-9_-]+(?:\s+[^\s"\'\-]+)?\s+)*(?:["\']([^"\']+)["\']|(\S+))',
            cmd_source,
        )
        if m_spawn_cmd:
            extracted_title = (m_spawn_cmd.group(1) or m_spawn_cmd.group(2) or "").strip()
        elif ":" in title and "spawn" in title:
            extracted_title = title.split(":", 1)[1].strip()

    if is_send:
        m_send_cmd = re.search(
            r'session-ctl\s+send\s+(?:--[a-zA-Z0-9_-]+(?:\s+[^\s"\'\-]+)?\s+)*(?:["\']([^"\']+)["\']|(\S+))',
            cmd_source,
        )
        tgt = ""
        if m_send_cmd:
            tgt = (m_send_cmd.group(1) or m_send_cmd.group(2) or "").strip()
        elif ":" in title and "send" in title:
            tgt = title.split(":", 1)[1].strip()
        if tgt:
            if tgt.startswith("room-"):
                if not extracted_room_id:
                    extracted_room_id = tgt
            elif not extracted_title:
                extracted_title = tgt

    if not extracted_room_id and extracted_title and re.match(r"^\(\d+줄\)", extracted_title):
        return None

    if extracted_room_id and not _is_valid_subagent_room_id(extracted_room_id):
        extracted_room_id = ""

    res_output = f"{output}\n{next_result_text}".strip()
    cmd_failed = False
    cmd_err_msg = ""
    if step.get("status") == "error":
        cmd_failed = True
        cmd_err_msg = str(step.get("error") or step.get("detail") or "도구 실행 실패")[:100]
    elif res_output:
        if re.search(r"Command exited with code\s+[1-9]", res_output):
            cmd_failed = True
            m_err = re.search(r"Command output:\s*(.*)", res_output, re.DOTALL)
            cmd_err_msg = (m_err.group(1).strip() if m_err else "명령어 비정상 종료")[:100]
        elif any(
            err_word in res_output
            for err_word in ("⚠️ 세션 목록 조회 실패", "⚠️ 작업 원장 조회 실패", "API 연결 실패", "세션 생성 실패", "세션 지시 실패")
        ):
            cmd_failed = True
            cmd_err_msg = res_output.split("\n", 1)[0][:100]

    return {
        "room_id": extracted_room_id,
        "title": extracted_title,
        "failed": cmd_failed,
        "err_msg": cmd_err_msg,
        "step_status": step.get("status") or "done",
        "step_index": idx,
    }


def _enrich_delegation_candidates_from_db(candidates: list[dict[str, Any]], db: Any) -> None:
    """DB 조회로 누락된 room_id 또는 title 을 후보 리스트에 보강한다."""
    if db is None:
        return
    try:
        rooms = db.get_rooms(limit=100, include_hidden=True) if hasattr(db, "get_rooms") else db.list_rooms(include_hidden=True)
        for cand in candidates:
            if not cand["room_id"] and cand["title"]:
                clean_cand_title = cand["title"].strip()
                cand_norm = _normalize_subagent_title(clean_cand_title)
                for r in rooms:
                    r_id = r.get("id") or ""
                    if not _is_valid_subagent_room_id(r_id):
                        continue
                    r_title = (r.get("title") or "").strip()
                    if r_title == clean_cand_title or _normalize_subagent_title(r_title) == cand_norm:
                        cand["room_id"] = r_id
                        cand["title"] = r_title
                        break

            if cand["room_id"] and (not cand["title"] or cand["title"] == cand["room_id"]):
                for r in rooms:
                    if r.get("id") == cand["room_id"] and r.get("title"):
                        cand["title"] = r["title"]
                        break
    except Exception:
        pass


def _group_delegation_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """동일한 room_id 또는 정규화 제목을 가진 위임 후보들을 단일 그룹으로 병합한다."""
    groups: list[dict[str, Any]] = []
    for cand in candidates:
        r_id = cand["room_id"]
        title_str = cand["title"]
        norm_title = _normalize_subagent_title(title_str)

        matched_group = None
        for g in groups:
            if (r_id and g["room_id"] and r_id == g["room_id"]) or (
                norm_title and g["norm_title"] and norm_title == g["norm_title"]
            ):
                matched_group = g
                break

        if matched_group is not None:
            if not matched_group["room_id"] and r_id:
                matched_group["room_id"] = r_id
            if not matched_group["title"] and title_str:
                matched_group["title"] = title_str
                matched_group["norm_title"] = norm_title
            matched_group["candidates"].append(cand)
        else:
            groups.append({
                "room_id": r_id,
                "title": title_str,
                "norm_title": norm_title,
                "candidates": [cand],
            })
    return groups


def _resolve_delegation_group_status(
    group: dict[str, Any],
    exec_mod: Any,
    tasks_mod: Any,
) -> tuple[str, str]:
    """위임 그룹의 현재 실행/완료/오류 상태와 사유 문자열을 판정한다."""
    final_rid = group["room_id"]
    status = "done"
    reason = "정상 완료"

    if exec_mod is not None and final_rid:
        try:
            is_busy_fn = getattr(exec_mod, "is_room_busy", None)
            if callable(is_busy_fn) and is_busy_fn(final_rid):
                return "running", "백그라운드 실행 중"
        except Exception:
            pass

    if tasks_mod is not None and final_rid:
        try:
            for t in tasks_mod.list_tasks(include_closed=True, limit=50):
                if t.get("roomId") != final_rid:
                    continue
                t_status = t.get("status")
                if t_status in ("queued", "running", "stalled"):
                    return "running", t.get("feed") or "실행 중..."
                if t_status in ("failed", "lost"):
                    status, reason = "error", t.get("error") or "작업 실패"
                    break
                if t_status == "cancelled":
                    status, reason = "error", t.get("error") or "작업 취소됨"
                    break
                if t_status == "done":
                    status, reason = "done", "정상 완료"
                    break
        except Exception:
            pass

    if not any(not c["failed"] for c in group["candidates"]):
        status = "error"
        reason = next((c["err_msg"] for c in reversed(group["candidates"]) if c["err_msg"]), "명령 실행 오류")

    return status, reason


def extract_delegated_subagents(
    steps: list[dict] | None,
    text: str = "",
    *,
    chat_db_module: Any = None,
    master_tasks_module: Any = None,
    web_exec_module: Any = None,
) -> list[dict[str, Any]]:
    """마스터/전문가 에이전트의 실행 단계(steps) 및 본문에서 위임된 하위 에이전트 목록을 추출한다."""
    raw_steps = steps if isinstance(steps, list) else []
    if not raw_steps:
        return []

    db = chat_db_module or _get_mod_attr("chat_db", chat_db)
    tasks_mod = master_tasks_module or _get_mod_attr("master_tasks", master_tasks)
    try:
        import bot.web.room_queue as room_queue
        exec_mod = web_exec_module or room_queue
    except Exception:
        exec_mod = web_exec_module

    candidates: list[dict[str, Any]] = []
    for idx, s in enumerate(raw_steps):
        if not isinstance(s, dict):
            continue
        parsed = _parse_delegation_step(idx, s, raw_steps)
        if parsed is not None:
            candidates.append(parsed)

    if not candidates:
        return []

    _enrich_delegation_candidates_from_db(candidates, db)
    groups = _group_delegation_candidates(candidates)

    delegated: list[dict[str, Any]] = []
    for g in groups:
        final_rid = g["room_id"]
        final_title = g["title"] or final_rid or "하위 에이전트"
        if _is_orchestrator_room_id(final_rid) or _is_orchestrator_room_id(g["title"]) or _is_orchestrator_room_id(final_title):
            continue
        if not final_rid and not g["title"]:
            continue

        status, reason = _resolve_delegation_group_status(g, exec_mod, tasks_mod)
        clean_final_rid = final_rid if _is_valid_subagent_room_id(final_rid) else ""
        delegated.append({
            "roomId": clean_final_rid,
            "title": final_title,
            "status": status,
            "reason": reason,
        })

    return delegated


def classify_turn_notification(
    channel: str,
    steps: list[dict] | None,
    reply_text: str,
    *,
    chat_db_module: Any = None,
    extract_fn: Any = None,
) -> tuple[str, str, bool, list[dict[str, Any]]]:
    """턴 결과의 알림 유형(turnType), 알림 레벨(notifyLevel), 침묵 여부 및 위임 목록을 결정한다.

    1. 내부 보고/정기 점검 턴(task_report, master_patrol) -> internal_report (silent)
    2. 상위 에이전트가 하위 작업을 스폰/위임하고 남긴 중간 안내 -> delegation_ack (silent, 알림 억제)
    3. 정기 스케줄 직접 응답(위임 없이 즉시 브리핑) -> schedule_report (alert)
    4. 일반 직접 응답 -> direct_answer (alert)
    """
    if channel in ("task_report", "master_patrol"):
        return "internal_report", "silent", True, []

    delegated_subagents: list[dict[str, Any]] = []
    extractor = extract_fn or extract_delegated_subagents
    try:
        delegated_subagents = extractor(
            steps,
            reply_text or "",
            chat_db_module=chat_db_module,
        ) or []
    except Exception as extract_err:
        logger.debug("[orchestrator_dispatch] 위임 하위 에이전트 추출 예외: %s", extract_err)
        delegated_subagents = []

    active_delegations = [
        d for d in delegated_subagents
        if isinstance(d, dict) and d.get("status") in ("running", "queued", "done") and not d.get("failed")
    ]
    if active_delegations:
        return "delegation_ack", "silent", True, delegated_subagents
    if channel == "schedule_trigger":
        return "schedule_report", "alert", False, delegated_subagents
    return "direct_answer", "alert", False, delegated_subagents
