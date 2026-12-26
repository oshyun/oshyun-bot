"""web_rooms_queries — 대화방 목록·검색·히스토리 조회·설정/컨테이너 변경 REST API 모듈."""

from __future__ import annotations

import time
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.core.paths as paths
from bot.core.bot_logger import logger
from bot.core.paths import child_default_workdir
from bot.engine.engine_settings import get_effort, get_model
from bot.web.rooms_storage import (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    ORCHESTRATOR_ROOM_IDS,
    SLOW_API_THRESHOLD_SECONDS,
    _attach_delegated_subagents,
    _is_orchestrator_room_id,
    _load_chat_rooms_index,
    _load_hidden_rooms,
    _load_room_messages,
)
from bot.web.runtime_state import _get_mod_attr


async def handle_chat_rooms_backup(request: web.Request) -> web.Response:
    """GET /api/chat/rooms/backup — SQLite SSOT 대화방 목록 반환."""
    current_load_index = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)
    rooms = current_load_index()
    return web.json_response({"ok": True, "rooms": rooms})


async def handle_chat_rooms_backup_save(request: web.Request) -> web.Response:
    """POST /api/chat/rooms/backup — 클라이언트 캐시 역동기화 차단 (SQLite 단일 SSOT 보장)."""
    try:
        payload = await request.json()
        rooms = payload.get("rooms") if isinstance(payload, dict) else []
        count = len(rooms) if isinstance(rooms, list) else 0
        return web.json_response({"ok": True, "count": count, "ssot": "chat_db"})
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid payload"}, status=400)


async def handle_api_rename_room(request: web.Request) -> web.Response:
    """POST /api/chat/room/rename — 특정 대화방의 제목을 변경하고 SQLite SSOT에 영속 저장 후 브로드캐스트한다."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "유효하지 않은 JSON 요청입니다."}, status=400)

    room_id = str(payload.get("roomId") or payload.get("id") or "").strip()
    session_id = str(payload.get("sessionId") or "").strip() or None
    new_title = str(payload.get("title") or "").strip()

    target_key = room_id or session_id
    if not target_key or not new_title:
        return web.json_response({"ok": False, "error": "roomId 및 title 이 필요합니다."}, status=400)

    new_title = new_title[:80]
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    clean_sid = current_chat_db.sanitize_session_id(session_id, target_key) if session_id else None

    try:
        current_chat_db.update_room(room_id=target_key, title=new_title, session_id=clean_sid, force_title=True)
        if clean_sid and clean_sid != target_key:
            current_chat_db.update_room(room_id=clean_sid, title=new_title, session_id=clean_sid, force_title=True)
    except Exception as exc:
        logger.warning("[chat_db] 대화방 이름 변경 실패 (%s): %s", target_key, exc)

    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn:
        await broadcast_fn({
            "type": "room_renamed",
            "roomId": room_id or session_id,
            "sessionId": session_id,
            "title": new_title,
        })

    return web.json_response({
        "ok": True,
        "roomId": room_id or session_id,
        "sessionId": session_id,
        "title": new_title,
    })


async def handle_api_room_settings(request: web.Request) -> web.Response:
    """POST /api/chat/room/settings — 특정 대화방의 model/effort 설정을 변경하고 SQLite SSOT에 저장 후 브로드캐스트한다."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "유효하지 않은 JSON 요청입니다."}, status=400)

    room_id = str(payload.get("roomId") or payload.get("id") or "").strip()
    session_id = str(payload.get("sessionId") or "").strip() or None
    target_key = room_id or session_id
    if not target_key:
        return web.json_response({"ok": False, "error": "roomId 또는 sessionId 가 필요합니다."}, status=400)

    model = payload.get("model")
    clean_model = str(model).strip() if (isinstance(model, str) and model.strip()) else None

    effort = payload.get("effort")
    clean_effort = str(effort).strip() if (isinstance(effort, str) and effort.strip()) else None

    workdir = payload.get("workdir")
    clean_workdir = str(workdir).strip() if (isinstance(workdir, str) and workdir.strip()) else None
    current_chat_db = _get_mod_attr("chat_db", chat_db)

    update_kwargs: dict[str, Any] = {"model": clean_model, "effort": clean_effort}
    if "workdir" in payload:
        update_kwargs["workdir"] = clean_workdir
    if "addDirs" in payload or "add_dirs" in payload:
        update_kwargs["add_dirs"] = payload.get("addDirs") if "addDirs" in payload else payload.get("add_dirs")

    clean_sid = current_chat_db.sanitize_session_id(session_id, target_key) if session_id is not None else None
    try:
        current_chat_db.update_room(room_id=target_key, session_id=clean_sid, **update_kwargs)
        if clean_sid and clean_sid != target_key:
            current_chat_db.update_room(room_id=clean_sid, session_id=clean_sid, **update_kwargs)
    except Exception as exc:
        logger.warning("[chat_db] 대화방 설정 변경 실패 (%s): %s", target_key, exc)
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    updated_room = current_chat_db.get_room(target_key)
    parent_aid = (updated_room.get("parent_agent_id") or updated_room.get("parentAgentId")) if updated_room else None
    parent_cfg = agent_configs.get_agent_config(parent_aid) if parent_aid else None
    orch_cfg = agent_configs.get_agent_config(target_key) if target_key in agent_configs.get_orchestrator_room_ids() else None
    if orch_cfg:
        def_m = orch_cfg.get("model") or get_model()
        def_e = orch_cfg.get("effort") or get_effort()
    elif parent_cfg:
        def_m = parent_cfg.get("childModel") or parent_cfg.get("model") or get_model()
        def_e = parent_cfg.get("childEffort") or parent_cfg.get("effort") or get_effort()
    else:
        def_m = get_model()
        def_e = get_effort()

    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn:
        broadcast_data: dict[str, Any] = {
            "type": "room_settings_updated",
            "roomId": target_key,
            "sessionId": session_id,
            "model": clean_model,
            "effort": clean_effort,
            "defaultModel": def_m,
            "defaultEffort": def_e,
            "room": updated_room,
        }
        if "workdir" in payload:
            broadcast_data["workdir"] = clean_workdir
        if "addDirs" in payload or "add_dirs" in payload:
            broadcast_data["addDirs"] = updated_room.get("addDirs") if updated_room else None
        await broadcast_fn(broadcast_data)

    resp_data: dict[str, Any] = {
        "ok": True,
        "roomId": target_key,
        "sessionId": session_id,
        "model": clean_model,
        "effort": clean_effort,
        "defaultModel": def_m,
        "defaultEffort": def_e,
        "room": updated_room,
    }
    if "workdir" in payload:
        resp_data["workdir"] = clean_workdir
    return web.json_response(resp_data)


async def handle_api_room_container(request: web.Request) -> web.Response:
    """POST /api/chat/room/container — 대화방의 소속 주제 컨테이너를 변경·고정하고 브로드캐스트한다."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "유효하지 않은 JSON 요청입니다."}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)

    room_id = str(payload.get("roomId") or payload.get("id") or "").strip()
    if not room_id:
        return web.json_response({"ok": False, "error": "roomId 가 필요합니다."}, status=400)

    raw_cid = payload.get("containerId")
    raw_ctitle = payload.get("containerTitle")
    clean_ctitle = str(raw_ctitle).strip()[:40] if isinstance(raw_ctitle, str) and raw_ctitle.strip() else None
    clean_cid = str(raw_cid).strip() if isinstance(raw_cid, str) and raw_cid.strip() else None
    if clean_ctitle and not clean_cid:
        from bot.web.container_classifier import make_container_id
        clean_cid = make_container_id(clean_ctitle)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    existing = current_chat_db.get_room(room_id)
    if not existing:
        return web.json_response({"ok": False, "error": "대상 대화방을 찾을 수 없습니다."}, status=404)

    meta = {"source": "manual", "updatedAt": time.time()} if (clean_cid or clean_ctitle) else None
    current_chat_db.update_room(
        room_id,
        container_id=clean_cid,
        container_title=clean_ctitle,
        container_meta=meta,
    )
    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)
    if broadcast_fn:
        await broadcast_fn({
            "type": "container_assigned",
            "scope": "room_topic",
            "roomId": room_id,
            "parentAgentId": existing.get("parentAgentId"),
            "containerId": clean_cid,
            "containerTitle": clean_ctitle,
            "containerMeta": meta,
            "classificationMeta": meta,
        })
    return web.json_response({
        "ok": True,
        "roomId": room_id,
        "containerId": clean_cid,
        "containerTitle": clean_ctitle,
        "containerMeta": meta,
    })


async def handle_api_containers_classify(request: web.Request) -> web.Response:
    """POST /api/orchestrator/containers/classify — 미분류 전문가 하위 채팅방들을 AI 기반으로 컨테이너에 일괄 분배한다."""
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    parent_agent_id = str(payload.get("parentAgentId") or payload.get("parent_agent_id") or "").strip() or None
    force_all = bool(payload.get("forceAll"))
    try:
        limit = min(max(int(payload.get("limit", 12)), 1), 30)
    except (TypeError, ValueError):
        limit = 12

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    from bot.web.container_classifier import classify_and_assign_room_container

    rooms = current_chat_db.get_rooms(limit=100, include_hidden=False, include_archived=False)
    targets = [
        r for r in rooms
        if r.get("id")
        and not _is_orchestrator_room_id(r.get("id"))
        and (not parent_agent_id or r.get("parentAgentId") == parent_agent_id)
        and (force_all or not r.get("containerId"))
    ][:limit]

    updated_rooms: list[dict[str, Any]] = []
    broadcast_fn = _get_mod_attr("broadcast_ws_json", None)

    for r in targets:
        rid = str(r["id"])
        info = await classify_and_assign_room_container(
            rid,
            title=str(r.get("title") or ""),
            message=str(r.get("preview") or ""),
            parent_agent_id=r.get("parentAgentId"),
            chat_db_mod=current_chat_db,
            broadcast_fn=broadcast_fn,
            force=force_all,
        )
        if info:
            updated_rooms.append(info)

    return web.json_response({"ok": True, "classifiedCount": len(updated_rooms), "rooms": updated_rooms})


async def handle_chat_rooms(_request: web.Request) -> web.Response:
    """GET /api/chat/rooms — 우리 앱 전용 대화방 목록 반환 (초고속 단일 진실 원천 SSOT)."""
    t0 = time.perf_counter()
    current_load_index = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)
    rooms = current_load_index()
    from bot.web.runtime_state import build_active_runs_payload
    build_payload_fn = _get_mod_attr("build_active_runs_payload", build_active_runs_payload)
    active_runs = build_payload_fn()
    elapsed = time.perf_counter() - t0
    if elapsed >= SLOW_API_THRESHOLD_SECONDS:
        logger.warning(
            "[slow_api] /api/chat/rooms 응답 지연: %.2fs (대화방 %d건, 활성실행 %d건)",
            elapsed,
            len(rooms),
            len(active_runs) if active_runs else 0,
        )
    return web.json_response({
        "ok": True,
        "rooms": rooms,
        "activeRuns": active_runs,
    })


async def handle_search_chat_rooms(request: web.Request) -> web.Response:
    """GET /api/chat/rooms/search?q=... — 대화방 제목·메시지 본문 전체 검색."""
    query = (request.query.get("q") or "").strip()
    if not query:
        return web.json_response({"ok": True, "rooms": [], "query": ""})
    try:
        limit = min(max(int(request.query.get("limit", "100")), 1), 200)
    except ValueError:
        limit = 100
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    rooms = current_chat_db.search_rooms(query, limit=limit)
    return web.json_response({
        "ok": True,
        "rooms": rooms,
        "query": query,
    })


def _is_subagent_slot_message(msg: Any) -> bool:
    """메시지가 하위 에이전트 사전 예약 슬롯(thread_bypass / subagent_bypass)인지 판별한다."""
    if not isinstance(msg, dict):
        return False
    if msg.get("channel") == "thread_bypass" or msg.get("isSlotPlaceholder") or msg.get("bypassedFromRoomId"):
        return True
    steps = msg.get("steps")
    if isinstance(steps, list):
        return any(
            isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass")
            for s in steps
        )
    return False


def _filter_active_live_messages(messages: list[dict], live_run: Any) -> list[dict]:
    """진행 중인 liveRun / web_jobs 의 미완료 어시스턴트 플레이스홀더 메시지를 목록에서 제외한다.

    단, 하위 에이전트 사전 예약 슬롯(thread_bypass / subagent_bypass)은 절대 제거하지 않는다.
    """
    if not messages:
        return messages
    active_msg_ids: set[Any] = set()
    if isinstance(live_run, dict) and live_run.get("asstMsgId"):
        active_msg_ids.add(live_run["asstMsgId"])
    from bot.web.job_recovery import _load_web_jobs
    load_jobs_fn = _get_mod_attr("_load_web_jobs", _load_web_jobs)
    for job_rec in load_jobs_fn().values():
        if isinstance(job_rec, dict) and job_rec.get("msg_id"):
            active_msg_ids.add(job_rec["msg_id"])
    filtered = [
        m for m in messages
        if _is_subagent_slot_message(m) or m.get("id") not in active_msg_ids
    ] if active_msg_ids else list(messages)
    if isinstance(live_run, dict) and live_run.get("isRunning") and filtered:
        last_msg = filtered[-1]
        if (
            last_msg.get("role") in ("assistant", "model")
            and not str(last_msg.get("text") or "").strip()
            and not _is_subagent_slot_message(last_msg)
        ):
            filtered = filtered[:-1]
    return filtered


def _resolve_history_workdir(resolved_room_id: str, room_id: str, room_rec: dict | None) -> str:
    if room_rec and room_rec.get("workdir"):
        return str(room_rec["workdir"])
    if resolved_room_id == EXPERT_CODING_ROOM_ID or room_id == EXPERT_CODING_ROOM_ID:
        return paths.CODEDIR or paths.WORKDIR
    if (
        resolved_room_id in (CORE_ORCHESTRATOR_ROOM_ID, EXPERT_VAULT_ROOM_ID)
        or room_id in (CORE_ORCHESTRATOR_ROOM_ID, EXPERT_VAULT_ROOM_ID)
    ):
        return paths.WORKDIR
    parent_workdir = child_default_workdir(room_rec.get("parent_agent_id") if room_rec else None)
    if parent_workdir:
        return parent_workdir
    return paths.WORKDIR


async def handle_chat_history(request: web.Request) -> web.Response:
    """GET /api/chat/history?roomId=...&sessionId=...&lazy=1|flat=1&limit=50&beforeId=... — 대화방 내역을 반환한다."""
    t0 = time.perf_counter()
    room_id = request.query.get("roomId", "").strip() or request.query.get("sessionId", "").strip()
    if not room_id:
        return web.json_response({"ok": False, "error": "roomId 또는 sessionId 파라미터가 필요합니다."}, status=400)

    is_lazy = request.query.get("lazy", "").strip().lower() in ("1", "true", "yes")
    is_flat = request.query.get("flat", "").strip().lower() in ("1", "true", "yes")
    raw_limit = request.query.get("limit", "").strip()
    raw_before_id = request.query.get("beforeId", "").strip()
    is_paged = bool(not is_lazy and (is_flat or raw_limit or raw_before_id))

    page_limit = 50
    if raw_limit:
        try:
            page_limit = min(max(int(raw_limit), 1), 200)
        except ValueError:
            page_limit = 50
    before_id: int | None = None
    if raw_before_id:
        try:
            before_id = int(raw_before_id)
        except ValueError:
            return web.json_response({"ok": False, "error": "유효하지 않은 beforeId 파라미터입니다."}, status=400)

    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)
    hidden = current_load_hidden()
    if room_id in hidden and room_id not in ORCHESTRATOR_ROOM_IDS:
        resp_data: dict[str, Any] = {"ok": True, "roomId": room_id, "messages": [], "liveRun": None}
        if is_lazy:
            resp_data["lazy"] = True
            resp_data["containers"] = []
        if is_paged:
            resp_data["hasMore"] = False
            resp_data["nextBeforeId"] = None
            resp_data["totalCount"] = 0
        return web.json_response(resp_data)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    resolved_room_id = room_id
    room_rec = current_chat_db.get_room(resolved_room_id) or current_chat_db.get_room(room_id)
    if room_rec and room_rec.get("id"):
        resolved_room_id = room_rec["id"]

    from bot.web.runtime_state import get_live_run_for_room
    get_live_run_fn = _get_mod_attr("get_live_run_for_room", get_live_run_for_room)
    live_run = get_live_run_fn(resolved_room_id) or get_live_run_fn(room_id)

    containers: list[dict] | None = None
    page_meta: dict[str, Any] | None = None
    if is_lazy:
        active_gid = (live_run.get("groupId") or live_run.get("replyGroupId")) if isinstance(live_run, dict) else None
        lazy_data = current_chat_db.get_room_lazy_history(
            resolved_room_id,
            recent_seconds=3600,
            active_group_id=active_gid,
        )
        containers = lazy_data.get("containers", [])
        messages = _filter_active_live_messages(lazy_data.get("messages", []), live_run)
        _attach_delegated_subagents(resolved_room_id, messages, current_chat_db)
    elif is_paged:
        page_data = current_chat_db.get_messages_page(
            resolved_room_id,
            limit=page_limit,
            before_id=before_id,
        )
        raw_msgs = page_data.get("messages", [])
        messages = _filter_active_live_messages(raw_msgs, live_run) if before_id is None else list(raw_msgs)
        _attach_delegated_subagents(resolved_room_id, messages, current_chat_db)
        page_meta = {
            "hasMore": bool(page_data.get("hasMore")),
            "nextBeforeId": page_data.get("nextBeforeId"),
            "totalCount": int(page_data.get("totalCount") or 0),
        }
    else:
        current_load_msgs = _get_mod_attr("_load_room_messages", _load_room_messages)
        messages = current_load_msgs(room_id)
        if not messages:
            current_load_index = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)
            rooms = current_load_index()
            matched = next((r for r in rooms if r.get("sessionId") == room_id or r.get("id") == room_id), None)
            if matched:
                target_id = matched.get("id")
                if target_id and target_id != room_id:
                    resolved_room_id = target_id
                    messages = current_load_msgs(target_id)
                if not messages and matched.get("messages"):
                    messages = matched.get("messages")
        messages = _filter_active_live_messages(messages, live_run)
        _attach_delegated_subagents(resolved_room_id, messages, current_chat_db)
        if not room_rec:
            room_rec = current_chat_db.get_room(resolved_room_id) or current_chat_db.get_room(room_id)

    resolved_workdir = _resolve_history_workdir(resolved_room_id, room_id, room_rec)

    elapsed = time.perf_counter() - t0
    if elapsed >= SLOW_API_THRESHOLD_SECONDS:
        logger.warning(
            "[slow_api] /api/chat/history 응답 지연: %.2fs (roomId=%s, lazy=%s, paged=%s, 메시지 %d건)",
            elapsed,
            resolved_room_id,
            is_lazy,
            is_paged,
            len(messages) if messages else 0,
        )

    payload: dict[str, Any] = {
        "ok": True,
        "roomId": resolved_room_id,
        "workdir": resolved_workdir,
        "messages": messages,
        "liveRun": live_run if before_id is None else None,
        "model": (room_rec.get("model") if room_rec else None),
        "effort": (room_rec.get("effort") if room_rec else None),
    }
    if is_lazy:
        payload["lazy"] = True
        payload["containers"] = containers or []
    if page_meta is not None:
        payload.update(page_meta)
    return web.json_response(payload)


async def handle_chat_container_messages(request: web.Request) -> web.Response:
    """GET /api/chat/container-messages?roomId=...&containerId=... — 단일 턴 컨테이너의 메시지 전체를 지연 로드한다."""
    room_id = request.query.get("roomId", "").strip()
    container_id = request.query.get("containerId", "").strip()
    if not room_id or not container_id:
        return web.json_response({"ok": False, "error": "roomId 와 containerId 파라미터가 필요합니다."}, status=400)

    current_load_hidden = _get_mod_attr("_load_hidden_rooms", _load_hidden_rooms)
    hidden = current_load_hidden()
    if room_id in hidden and room_id not in ORCHESTRATOR_ROOM_IDS:
        return web.json_response({"ok": True, "roomId": room_id, "containerId": container_id, "messages": []})

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    room_rec = current_chat_db.get_room(room_id)
    resolved_room_id = room_rec["id"] if room_rec and room_rec.get("id") else room_id

    from bot.web.runtime_state import get_live_run_for_room
    get_live_run_fn = _get_mod_attr("get_live_run_for_room", get_live_run_for_room)
    live_run = get_live_run_fn(resolved_room_id) or get_live_run_fn(room_id)

    messages = current_chat_db.get_container_messages(resolved_room_id, container_id)
    messages = _filter_active_live_messages(messages, live_run)
    _attach_delegated_subagents(resolved_room_id, messages, current_chat_db)
    last_activity_at = max(
        (m.get("createdAt") for m in messages if m.get("createdAt") is not None),
        default=None,
    )
    return web.json_response({
        "ok": True,
        "roomId": resolved_room_id,
        "containerId": container_id,
        "lastActivityAt": last_activity_at,
        "messages": messages,
    })
