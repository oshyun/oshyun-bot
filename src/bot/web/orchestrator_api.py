"""orchestrator_api — 오케스트레이터 세션 조회, 요약, 그래프, 작업 원장, 보고·콜백 및 메모리/스킬 API."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.core.paths import WORKDIR
from bot.engine.agent_engine import get_session
from bot.engine.agy_wrapper import cap_summary_text
from bot.web.orchestrator_similarity import (
    _collect_orchestrator_candidate_rooms,
    _load_room_summaries_map,
    _resolve_orchestrator_target_room,
)
from bot.web.orchestrator_state import (
    AGY_BRAIN_DIR,
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    _bg_skill_tasks,
    _format_updated_at,
    _is_orchestrator_room_id,
    _is_room_currently_running,
    _record_master_state_event,
    parse_json_dict,
    reset_core_orchestrator_state,
)
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor


def _inspect_agy_brain(session_id: str | None) -> dict | None:
    """AGY 세션의 ~/.gemini/antigravity/brain/<session_id> 아티팩트 및 최근 트랜스크립트를 요약한다."""
    if not session_id:
        return None
    safe_sid = re.sub(r"[^a-zA-Z0-9_\-]", "", str(session_id).strip())
    if not safe_sid:
        return None
    brain_path = os.path.join(AGY_BRAIN_DIR, safe_sid)
    if not os.path.isdir(brain_path):
        return None

    artifacts: list[str] = []
    try:
        for name in sorted(os.listdir(brain_path)):
            if not name.startswith("."):
                artifacts.append(name)
    except OSError:
        pass

    recent_steps: list[dict] = []
    transcript_path = os.path.join(brain_path, ".system_generated", "logs", "transcript.jsonl")
    if os.path.isfile(transcript_path):
        try:
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-15:]
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    step_obj = json.loads(ln)
                    tool_names = [
                        tc.get("name") or tc.get("tool_name") or ""
                        for tc in (step_obj.get("tool_calls") or [])
                        if isinstance(tc, dict)
                    ]
                    recent_steps.append({
                        "stepIndex": step_obj.get("step_index"),
                        "type": step_obj.get("type"),
                        "status": step_obj.get("status"),
                        "contentPreview": str(step_obj.get("content") or "")[:200],
                        "tools": [t for t in tool_names if t],
                    })
                except Exception:
                    pass
        except OSError:
            pass

    return {
        "sessionId": safe_sid,
        "brainPath": brain_path,
        "artifacts": artifacts,
        "recentSteps": recent_steps,
    }


async def handle_orchestrator_sessions(request: web.Request) -> web.Response:
    """GET /api/orchestrator/sessions — 전체 활성 채팅방(AGY 세션) 목록과 실시간 실행 상태를 반환한다."""
    from bot.web.rooms import _load_chat_rooms_index, _normalize_room_ts
    from bot.web.runtime_state import _room_session_ids
    load_index_fn = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)

    try:
        limit = max(1, min(200, int(request.query.get("limit", "30"))))
    except ValueError:
        limit = 30

    all_rooms = load_index_fn()
    room_summaries_map = _load_room_summaries_map(limit=300)
    sessions: list[dict] = []
    for r in all_rooms:
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        if not rid or rid == CORE_ORCHESTRATOR_ROOM_ID:
            continue
        sid = str(r.get("sessionId") or "").strip() or None
        is_run, q_size, live_feed = _is_room_currently_running(rid, sid)
        rsum = room_summaries_map.get(rid) or {}
        sessions.append({
            "id": rid,
            "roomId": rid,
            "sessionId": sid,
            "title": r.get("title") or "새 대화",
            "preview": r.get("preview") or "",
            "summary": rsum.get("summary") or (r.get("preview") or ""),
            "queries": list(rsum.get("queries") or []),
            "lastResult": rsum.get("lastResult") or "",
            "taskCount": int(rsum.get("taskCount") or 0),
            "messageCount": r.get("messageCount") or 0,
            "updatedAt": _normalize_room_ts(r.get("updatedAt") or r.get("createdAt")),
            "updatedAtFormatted": _format_updated_at(r.get("updatedAt") or r.get("createdAt")),
            "isRunning": is_run,
            "queueSize": q_size,
            "liveFeed": live_feed,
            "containerId": r.get("containerId"),
            "containerTitle": r.get("containerTitle"),
            "agyCmd": f"agy --conversation {sid} --add-dir {WORKDIR}" if sid else f"agy -i --add-dir {WORKDIR}",
        })
        if len(sessions) >= limit:
            break

    core_sid = _room_session_ids.get(CORE_ORCHESTRATOR_ROOM_ID) or get_session(ns="core_")
    core_is_run, core_q_size, core_feed = _is_room_currently_running(CORE_ORCHESTRATOR_ROOM_ID, core_sid)
    return web.json_response({
        "ok": True,
        "total": len(sessions),
        "runningCount": sum(1 for s in sessions if s.get("isRunning")),
        "coreOrchestrator": {
            "roomId": CORE_ORCHESTRATOR_ROOM_ID,
            "sessionId": core_sid,
            "isRunning": core_is_run,
            "queueSize": core_q_size,
            "liveFeed": core_feed,
        },
        "sessions": sessions,
    })


async def handle_orchestrator_read(request: web.Request) -> web.Response:
    """GET /api/orchestrator/session/read?target=...&limit=20&brain=0 — 특정 채팅방(AGY 세션)의 대화 내역 및 브레인 상태를 반환한다."""
    target = request.query.get("target", "").strip()
    if not target:
        return web.json_response({"ok": False, "error": "target 파라미터가 필요합니다."}, status=400)

    try:
        limit = max(1, min(100, int(request.query.get("limit", "20"))))
    except ValueError:
        limit = 20
    include_brain = request.query.get("brain", "0").strip() in ("1", "true", "yes")

    resolve_fn = _get_mod_attr("_resolve_orchestrator_target_room", _resolve_orchestrator_target_room)
    matched = resolve_fn(target)
    if not matched:
        return web.json_response(
            {"ok": False, "error": f"대상 채팅방(세션)을 찾을 수 없습니다: {target}"},
            status=404,
        )

    from bot.web.rooms import _load_room_messages, _normalize_room_ts
    load_msgs_fn = _get_mod_attr("_load_room_messages", _load_room_messages)

    rid = str(matched.get("id") or matched.get("roomId") or "").strip()
    sid = str(matched.get("sessionId") or "").strip() or None
    messages = load_msgs_fn(rid)
    if not messages and sid and sid != rid:
        messages = load_msgs_fn(sid)

    is_run, q_size, live_feed = _is_room_currently_running(rid, sid)
    rsum = master_tasks.get_room_summary(rid)
    session_info = {
        "id": rid,
        "roomId": rid,
        "sessionId": sid,
        "title": matched.get("title") or "대화방",
        "preview": matched.get("preview") or "",
        "summary": (rsum or {}).get("summary") or (matched.get("preview") or ""),
        "messageCount": len(messages) or matched.get("messageCount") or 0,
        "updatedAt": _normalize_room_ts(matched.get("updatedAt") or matched.get("createdAt")),
        "updatedAtFormatted": _format_updated_at(matched.get("updatedAt") or matched.get("createdAt")),
        "isRunning": is_run,
        "queueSize": q_size,
        "liveFeed": live_feed,
    }

    resp_data: dict[str, Any] = {
        "ok": True,
        "session": session_info,
        "roomSummary": rsum,
        "messages": messages[-limit:],
    }
    if include_brain:
        resp_data["brain"] = _inspect_agy_brain(sid or rid)

    return web.json_response(resp_data)


async def handle_orchestrator_summaries(request: web.Request) -> web.Response:
    """GET /api/orchestrator/summaries?limit=50&includeArchived=0 — 마스터가 관리 중인 하위 채팅 요약본 목록을 반환한다."""
    from bot.web.rooms import _normalize_room_ts

    try:
        limit = max(1, min(200, int(request.query.get("limit", "50"))))
    except ValueError:
        limit = 50
    inc_raw = request.query.get("includeArchived") or request.query.get("include_archived") or "0"
    include_archived = inc_raw.strip().lower() in ("1", "true", "yes")

    rooms_by_id: dict[str, dict] = {}
    for r in _collect_orchestrator_candidate_rooms():
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        if rid:
            rooms_by_id[rid] = r

    summaries: list[dict] = []
    for item in master_tasks.list_room_summaries(limit=300):
        rid = str(item.get("roomId") or "").strip()
        if not rid or rid == CORE_ORCHESTRATOR_ROOM_ID:
            continue
        meta = rooms_by_id.get(rid)
        if meta is None:
            continue
        is_archived = bool(meta.get("isArchived"))
        if is_archived and not include_archived:
            continue

        sid = str(meta.get("sessionId") or item.get("sessionId") or "").strip() or None
        is_run, q_size, live_feed = _is_room_currently_running(rid, sid)
        updated_raw = meta.get("updatedAt") or item.get("updatedAt")
        summaries.append({
            "roomId": rid,
            "sessionId": sid,
            "title": meta.get("title") or item.get("title") or rid,
            "summary": item.get("summary") or "",
            "customSummary": item.get("customSummary") or "",
            "queries": list(item.get("queries") or []),
            "lastResult": item.get("lastResult") or "",
            "lastNote": item.get("lastNote") or "",
            "taskCount": int(item.get("taskCount") or 0),
            "lastTaskId": item.get("lastTaskId") or "",
            "lastStatus": item.get("lastStatus") or "",
            "busy": bool(is_run or q_size > 0),
            "isRunning": is_run,
            "queueSize": q_size,
            "liveFeed": live_feed,
            "archived": is_archived,
            "updatedAt": _normalize_room_ts(updated_raw),
            "updatedAtFormatted": _format_updated_at(updated_raw),
        })
        if len(summaries) >= limit:
            break

    return web.json_response({
        "ok": True,
        "total": len(summaries),
        "summaries": summaries,
    })


async def handle_orchestrator_summary_update(request: web.Request) -> web.Response:
    """POST /api/orchestrator/session/summary — 특정 하위 채팅방의 요약본(`room_summaries`)을 명시적으로 갱신한다."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    target = str(payload.get("target") or payload.get("roomId") or payload.get("sessionId") or "").strip()
    if not target:
        return web.json_response({"ok": False, "error": "target 식별자가 필요합니다."}, status=400)

    resolve_fn = _get_mod_attr("_resolve_orchestrator_target_room", _resolve_orchestrator_target_room)
    matched = resolve_fn(target)
    if not matched:
        return web.json_response(
            {"ok": False, "error": f"대상 채팅방(세션)을 찾을 수 없습니다: {target}"},
            status=404,
        )

    rid = str(matched.get("id") or matched.get("roomId") or "").strip()
    sid = str(matched.get("sessionId") or "").strip() or None
    summary_val = payload.get("summary")
    title_val = payload.get("title")
    query_val = payload.get("query")
    result_val = payload.get("resultSummary") if "resultSummary" in payload else payload.get("result_summary")
    note_val = payload.get("note")
    status_val = payload.get("status")

    if all(v is None for v in (summary_val, title_val, query_val, result_val, note_val, status_val)):
        return web.json_response(
            {"ok": False, "error": "갱신할 summary, query, resultSummary, note, title 또는 status 필드가 필요합니다."},
            status=400,
        )

    updated = master_tasks.upsert_room_summary(
        rid,
        title=str(title_val).strip() if title_val is not None else (matched.get("title") or rid),
        session_id=sid,
        summary=str(summary_val) if summary_val is not None else None,
        query=str(query_val) if query_val is not None else None,
        result_summary=str(result_val) if result_val is not None else None,
        note=str(note_val) if note_val is not None else None,
        status=str(status_val).strip() if status_val is not None else None,
    )

    supervisor = get_master_supervisor()
    if supervisor:
        supervisor.poke()

    return web.json_response({
        "ok": True,
        "roomId": rid,
        "summary": updated.get("summary") or "",
        "roomSummary": updated,
    })


async def handle_orchestrator_graph(request: web.Request) -> web.Response:
    """GET /api/orchestrator/graph — 실시간 마스터-슬레이브 관계도 및 감독 상태 반환.

    `?compact=1` 쿼리가 지정되면 웹 UI에 필요한 경량 요약(`master`, `summary`, `memory`)만 반환한다.
    """
    supervisor = get_master_supervisor()
    if supervisor is None:
        return web.json_response({"ok": False, "error": "Supervisor not initialized"}, status=503)
    graph = supervisor.current_graph()
    compact_flag = str(request.query.get("compact") or "").strip().lower()
    if compact_flag in ("1", "true", "yes"):
        from bot.master.master_supervisor import compact_graph_for_ws
        graph = compact_graph_for_ws(graph, include_memory=True)
    return web.json_response({"ok": True, "graph": graph})


async def handle_orchestrator_tasks(request: web.Request) -> web.Response:
    """GET /api/orchestrator/tasks?limit=50&include_closed=1 — 작업 원장 목록 반환."""
    try:
        limit = max(1, min(200, int(request.query.get("limit", "50"))))
    except ValueError:
        limit = 50
    include_closed = request.query.get("include_closed", "1").strip() not in ("0", "false", "no")
    tasks = master_tasks.list_tasks(include_closed=include_closed, limit=limit)
    return web.json_response({"ok": True, "tasks": tasks, "total": len(tasks)})


async def handle_orchestrator_task_update(request: web.Request) -> web.Response:
    """POST /api/orchestrator/task/update — 작업에 검토 메모 추가 또는 종결 처리."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    task_id = str(payload.get("taskId") or payload.get("id") or "").strip()
    room_id = str(payload.get("roomId") or "").strip()
    if not task_id and room_id:
        marked = master_tasks.mark_room_reviewed(room_id)
        supervisor = get_master_supervisor()
        if supervisor:
            supervisor.poke()
        return web.json_response({"ok": True, "roomId": room_id, "marked": marked})
    if not task_id:
        return web.json_response({"ok": False, "error": "taskId 가 필요합니다."}, status=400)

    note = payload.get("note")
    close = bool(payload.get("close", False))
    status = payload.get("status")
    reviewed = payload.get("reviewed")

    fields: dict[str, Any] = {}
    if close:
        fields["status"] = "closed"
        fields["reviewed"] = True
    elif status:
        fields["status"] = str(status).strip()
    if reviewed is not None:
        fields["reviewed"] = bool(reviewed)

    updated = master_tasks.update_task(task_id, note=note, **fields)
    if not updated:
        return web.json_response({"ok": False, "error": f"작업을 찾을 수 없습니다: {task_id}"}, status=404)

    supervisor = get_master_supervisor()
    if supervisor:
        supervisor.poke()
    return web.json_response({"ok": True, "task": updated})


async def handle_orchestrator_room_mark_read(request: web.Request) -> web.Response:
    """POST /api/orchestrator/room/mark-read — 특정 방(roomId)에 속한 모든 위임 작업을 읽음/검토 완료(reviewed=True) 처리."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    room_id = str(payload.get("roomId") or payload.get("id") or "").strip()
    if not room_id:
        return web.json_response({"ok": False, "error": "roomId 가 필요합니다."}, status=400)

    marked = master_tasks.mark_room_reviewed(room_id)
    supervisor = get_master_supervisor()
    if supervisor:
        supervisor.poke()

    return web.json_response({"ok": True, "roomId": room_id, "marked": marked})


async def handle_orchestrator_patrol_trigger(request: web.Request) -> web.Response:
    """POST /api/orchestrator/patrol/trigger — 정기 점검 턴을 즉시 수동 트리거."""
    supervisor = get_master_supervisor()
    if supervisor is None:
        return web.json_response({"ok": False, "error": "Supervisor not initialized"}, status=503)
    res = await supervisor.start_patrol(reason="사용자 수동 점검", force=True)
    return web.json_response(res)


async def handle_orchestrator_archive_session(request: web.Request) -> web.Response:
    """POST /api/orchestrator/session/archive — 마스터 모니터에서 하위 세션 아카이브 처리."""
    from bot.web.rooms import handle_archive_chat_room
    handler = _get_mod_attr("handle_archive_chat_room", handle_archive_chat_room)
    return await handler(request)


async def handle_orchestrator_notify(request: web.Request) -> web.Response:
    """POST /api/orchestrator/notify — 하위 작업 완료 또는 상태 변경 시 마스터 에이전트(__core__)에게 보고 턴을 전달하여 후속 작업을 트리거."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    message = str(payload.get("message") or payload.get("prompt") or payload.get("text") or "").strip()
    req_parent = payload.get("parentAgentId") or payload.get("parent_agent_id") or payload.get("parent")
    parent_agent_id = str(req_parent).strip() if (isinstance(req_parent, str) and req_parent.strip()) else CORE_ORCHESTRATOR_ROOM_ID
    if not _is_orchestrator_room_id(parent_agent_id):
        parent_agent_id = CORE_ORCHESTRATOR_ROOM_ID

    if not message:
        return web.json_response({"ok": False, "error": "전송할 message가 비어 있습니다."}, status=400)

    task_id = str(payload.get("taskId") or payload.get("task_id") or "").strip() or None
    room_id = str(payload.get("roomId") or payload.get("room_id") or "").strip() or None
    channel = str(payload.get("channel") or "task_report").strip()

    from bot.web.agent_reporting import is_room_completion_recently_reported
    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import _room_session_ids, broadcast_ws_json

    if task_id and channel == "task_report" and master_tasks.get_task(task_id) and not master_tasks.claim_report(task_id):
        return web.json_response({"ok": True, "status": "duplicate", "taskId": task_id})
    if not task_id and channel == "task_report" and room_id and is_room_completion_recently_reported(room_id, content=message):
        return web.json_response({"ok": True, "status": "duplicate", "roomId": room_id})

    current_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)

    parent_cfg = agent_configs.get_agent_config(parent_agent_id)
    default_ns = {
        CORE_ORCHESTRATOR_ROOM_ID: "core_",
        EXPERT_GENERAL_ROOM_ID: "general_",
        EXPERT_VAULT_ROOM_ID: "vault_",
        EXPERT_CODING_ROOM_ID: "coding_",
    }.get(parent_agent_id, "coding_")
    parent_ns = (
        str(parent_cfg.get("sessionNamespace"))
        if parent_cfg and parent_cfg.get("sessionNamespace")
        else default_ns
    )
    target_sid = _room_session_ids.get(parent_agent_id) or get_session(ns=parent_ns)

    enqueue_result = await current_enqueue(
        room_id=parent_agent_id,
        user_text=message,
        is_voice_mode=False,
        client_session_id=target_sid,
        is_new_session=False,
        channel=channel,
        task_id=task_id,
    )
    is_already_running = enqueue_result["already_running"]
    q_size = enqueue_result["queue_size"]

    _record_notify_memory(parent_agent_id, channel, room_id, task_id, message)

    await current_broadcast({
        "type": "orchestrator_notify",
        "roomId": parent_agent_id,
        "taskId": task_id,
        "sourceRoomId": room_id,
        "text": message[:120],
        "queueSize": q_size,
    })

    logger.info("[orchestrator] 부모 에이전트(%s) 완료보고 턴 적재 (taskId=%s, sourceRoom=%s, q_size=%s)", parent_agent_id, task_id, room_id, q_size)
    return web.json_response({
        "ok": True,
        "status": "queued" if is_already_running else "started",
        "target": parent_agent_id,
        "taskId": task_id,
        "sourceRoomId": room_id,
        "queuePosition": q_size,
    })


def _record_notify_memory(
    parent_agent_id: str,
    channel: str,
    room_id: str | None,
    task_id: str | None,
    message: str,
) -> None:
    """부모 에이전트 보고 알림을 4계층 메모리에 기록한다."""
    try:
        notify_summary = master_memory.format_notify_memory(
            status_label=("완료" if channel == "task_report" else channel),
            room_id=room_id or "",
            task_id=task_id or "",
            result_text=message,
        )
        if not master_memory.strip_memory_meta_tags(notify_summary):
            return
        notify_title = ""
        if room_id:
            try:
                current_chat_db = _get_mod_attr("chat_db", chat_db)
                r_info = current_chat_db.get_room(room_id)
                if r_info and r_info.get("title"):
                    notify_title = str(r_info["title"]).strip()
            except Exception:
                pass
        if not notify_title:
            notify_title = f"보고: {task_id or room_id}" if (task_id or room_id) else "하위보고"
        _, notify_action = master_memory._compact_prompt_tag(notify_summary)
        topic_str = notify_title[:26] if not notify_title.startswith("보고:") else ""
        master_memory.add_memory(
            notify_summary,
            title=notify_title,
            kind="notify",
            room_id=room_id or "",
            task_id=task_id or "",
            summarize=True,
            agent_id=master_memory.normalize_agent_id(parent_agent_id),
            action_taken=notify_action or notify_summary,
            topic=topic_str,
            upsert_by_topic=bool(topic_str),
        )
    except Exception:
        pass


def _build_task_event_ledger_fields(
    event_type: str,
    attempt: int,
    summary: str,
    missing_reason: str | None,
    now_ts: float,
) -> dict[str, Any]:
    """래퍼 콜백 이벤트 유형에 따른 master_tasks 원장 업데이트 필드를 구성한다."""
    if event_type == "COMPLETED":
        return {"status": "done", "finishedAt": now_ts, "resultPreview": summary[:400], "feed": "완료"}
    if event_type == "INTERIM_REPORT_AND_RETRY":
        return {"status": "running", "feed": f"보강 실행 중 (Attempt #{attempt + 1})"}
    if event_type in ("PARTIAL_SUCCESS", "FAILED"):
        return {
            "status": "failed",
            "finishedAt": now_ts,
            "resultPreview": summary[:400],
            "error": str(missing_reason or summary or event_type)[:300],
            "feed": "중단/미완료",
        }
    return {}


def _build_task_event_prompt(
    task_id: str,
    event_type: str,
    attempt: int,
    verdict: str,
    summary: str,
    missing_reason: str | None,
    next_action_taken: str,
    pointers: dict[str, str],
    requires_intervention: bool,
) -> str:
    """마스터 에이전트(__core__)에게 전달할 압축된 태스크 이벤트 보고 프롬프트를 생성한다."""
    event_lines = [
        f"[System Event] 서브 태스크 {task_id}의 보고가 도착했습니다 ({event_type}, Attempt #{attempt})",
        f"• 판정(Verdict): {verdict or '-'}",
        f"• 핵심 요약:\n{summary or '(요약 없음)'}",
    ]
    if missing_reason:
        event_lines.append(f"• 미흡/중단 사유: {missing_reason}")
    if next_action_taken:
        event_lines.append(f"• Wrapper 조치: {next_action_taken}")
    if pointers["artifact_path"] or pointers["raw_log_path"]:
        event_lines.append(
            "• 산출물 포인터 (세부 데이터 필요 시에만 열람):\n"
            f"  - artifact_path: {pointers['artifact_path'] or '-'}\n"
            f"  - raw_log_path: {pointers['raw_log_path'] or '-'}"
        )
    event_lines.append(
        f"• 마스터 개입 필요 여부: {'예 (확인 및 후속 조치 필요)' if requires_intervention else '아니오 (정보성 보고)'}"
    )
    return "\n".join(event_lines)


_seen_task_event_keys: dict[tuple[str, str, int], float] = {}
_TASK_EVENT_IDEMPOTENCY_TTL = 600.0


def _claim_task_event_idempotency(task_id: str, event_type: str, attempt: int) -> bool:
    """(task_id, event_type, attempt) 멱등 키를 선점한다. 이미 처리된 경우 False."""
    key = (task_id, event_type, attempt)
    now_mono = time.monotonic()
    prev = _seen_task_event_keys.get(key)
    if prev is not None and (now_mono - prev) <= _TASK_EVENT_IDEMPOTENCY_TTL:
        return False
    _seen_task_event_keys[key] = now_mono
    if len(_seen_task_event_keys) > 512:
        expired = [k for k, ts in _seen_task_event_keys.items() if (now_mono - ts) > _TASK_EVENT_IDEMPOTENCY_TTL]
        for k in expired:
            _seen_task_event_keys.pop(k, None)
    return True


async def handle_task_events_callback(request: web.Request) -> web.Response:
    """POST /v1/callbacks/task-events — `agy_wrapper.py` 가 보내는 서브 태스크 보고를 수신한다."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    task_id = str(payload.get("task_id") or payload.get("taskId") or "").strip()
    event_type = str(payload.get("event_type") or payload.get("eventType") or "").strip().upper()
    if not task_id or not event_type:
        return web.json_response(
            {"ok": False, "error": "task_id 및 event_type 필드가 필요합니다."},
            status=400,
        )

    verdict = str(payload.get("verdict") or "").strip().upper()
    try:
        attempt = max(1, int(payload.get("attempt") or 1))
    except (TypeError, ValueError):
        attempt = 1

    if not _claim_task_event_idempotency(task_id, event_type, attempt):
        return web.json_response({
            "ok": True,
            "status": "duplicate",
            "task_id": task_id,
            "event_type": event_type,
            "attempt": attempt,
        })

    summary = cap_summary_text(str(payload.get("summary") or ""))
    missing_raw = payload.get("missing_reason") if "missing_reason" in payload else payload.get("missingReason")
    missing_reason = str(missing_raw).strip() if missing_raw is not None and str(missing_raw).strip() else None
    next_action_taken = str(payload.get("next_action_taken") or payload.get("nextActionTaken") or "").strip()
    requires_intervention = bool(
        payload.get("requires_master_intervention")
        if "requires_master_intervention" in payload
        else payload.get("requiresMasterIntervention", False)
    )

    raw_pointers = payload.get("pointers") if isinstance(payload.get("pointers"), dict) else {}
    pointers = {
        "artifact_path": str(raw_pointers.get("artifact_path") or "").strip(),
        "raw_log_path": str(raw_pointers.get("raw_log_path") or "").strip(),
    }

    now_ts = time.time()
    event_record = {
        "task_id": task_id,
        "event_type": event_type,
        "verdict": verdict,
        "attempt": attempt,
        "summary": summary,
        "missing_reason": missing_reason,
        "next_action_taken": next_action_taken,
        "requires_master_intervention": requires_intervention,
        "pointers": pointers,
        "updated_at": now_ts,
    }
    _record_master_state_event(event_record)

    if master_tasks.get_task(task_id) is None:
        master_tasks.create_task(
            room_id=CORE_ORCHESTRATOR_ROOM_ID,
            instruction=summary or task_id,
            title=f"Wrapper:{task_id}",
            origin="wrapper",
            task_id=task_id,
        )

    ledger_fields = _build_task_event_ledger_fields(event_type, attempt, summary, missing_reason, now_ts)
    note_text = f"[{event_type} #{attempt}] {summary[:200]}" if summary else f"[{event_type} #{attempt}]"
    master_tasks.update_task(task_id, note=note_text, **ledger_fields)

    if event_type == "COMPLETED" and not requires_intervention:
        if not master_tasks.claim_report(task_id):
            return web.json_response({
                "ok": True,
                "status": "duplicate",
                "task_id": task_id,
                "event_type": event_type,
                "attempt": attempt,
            })

    try:
        event_summary = master_memory.format_task_event_memory(
            event_type=event_type,
            verdict=verdict or "-",
            task_id=task_id,
            summary=summary or task_id,
            missing_reason=missing_reason,
        )
        master_memory.add_memory(
            event_summary,
            title=f"Task:{task_id}",
            kind="task_event",
            task_id=task_id,
            summarize=True,
        )
    except Exception:
        pass

    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import _room_session_ids, broadcast_ws_json

    current_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)

    should_enqueue = not (event_type == "INTERIM_REPORT_AND_RETRY" and not requires_intervention)
    is_already_running = False
    q_size = 0

    if should_enqueue:
        system_prompt = _build_task_event_prompt(
            task_id, event_type, attempt, verdict, summary,
            missing_reason, next_action_taken, pointers, requires_intervention,
        )
        core_sid = _room_session_ids.get(CORE_ORCHESTRATOR_ROOM_ID) or get_session(ns="core_")
        enqueue_result = await current_enqueue(
            room_id=CORE_ORCHESTRATOR_ROOM_ID,
            user_text=system_prompt,
            is_voice_mode=False,
            client_session_id=core_sid,
            is_new_session=False,
            channel="task_report",
            task_id=task_id,
        )
        is_already_running = enqueue_result["already_running"]
        q_size = enqueue_result["queue_size"]

    await current_broadcast({
        "type": "orchestrator_task_event",
        "roomId": CORE_ORCHESTRATOR_ROOM_ID,
        "taskId": task_id,
        "eventType": event_type,
        "verdict": verdict,
        "attempt": attempt,
        "summary": summary,
        "pointers": pointers,
        "requiresMasterIntervention": requires_intervention,
        "queueSize": q_size,
    })

    supervisor = get_master_supervisor()
    if supervisor is not None:
        supervisor.poke()

    logger.info(
        "[orchestrator] 래퍼 태스크 콜백 수신 (taskId=%s, event=%s, verdict=%s, attempt=%s, enqueued=%s)",
        task_id, event_type, verdict, attempt, should_enqueue,
    )
    status_str = ("queued" if is_already_running else "started") if should_enqueue else "recorded"
    return web.json_response({
        "ok": True,
        "status": status_str,
        "task_id": task_id,
        "event_type": event_type,
        "verdict": verdict,
        "attempt": attempt,
        "pointers": pointers,
        "queuePosition": q_size,
    })


async def handle_orchestrator_memory_get(request: web.Request) -> web.Response:
    """GET /api/orchestrator/memory — 마스터 또는 전문가 에이전트 4계층 메모리 현황 조회."""
    tier_raw = request.query.get("tier")
    tier = tier_raw.strip().lower() if isinstance(tier_raw, str) and tier_raw.strip() else None
    agent_id = request.query.get("agentId") or request.query.get("agent_id") or request.query.get("agent") or "master"
    try:
        limit = max(1, min(200, int(request.query.get("limit", "50"))))
    except ValueError:
        limit = 50
    try:
        snap = master_memory.get_memory_snapshot(tier=tier, limit_per_tier=limit, agent_id=agent_id)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    return web.json_response({"ok": True, **snap})


async def handle_orchestrator_memory_post(request: web.Request) -> web.Response:
    """POST /api/orchestrator/memory — 메모리 추가/하위이동/초기화/한도 변경 (자동 cascade 포함)."""
    payload, _ = await parse_json_dict(request, allow_empty=True)
    assert payload is not None

    agent_id = str(payload.get("agentId") or payload.get("agent_id") or payload.get("agent") or "master").strip()
    action = str(payload.get("action") or "add").strip().lower()
    try:
        if action == "add":
            text = str(payload.get("text") or "").strip()
            if not text:
                return web.json_response({"ok": False, "error": "text 필드가 필요합니다."}, status=400)
            limits_override = payload.get("limits") if isinstance(payload.get("limits"), dict) else None
            snap = master_memory.add_memory(
                text,
                title=str(payload.get("title") or "").strip(),
                kind=str(payload.get("kind") or "note").strip() or "note",
                room_id=str(payload.get("roomId") or payload.get("room_id") or "").strip(),
                task_id=str(payload.get("taskId") or payload.get("task_id") or "").strip(),
                tier=str(payload.get("tier") or "hot").strip().lower(),
                limits_override=limits_override,
                agent_id=agent_id,
                user_intent=str(payload.get("userIntent") or payload.get("user_intent") or "").strip(),
                action_taken=str(payload.get("actionTaken") or payload.get("action_taken") or "").strip(),
                topic=str(payload.get("topic") or "").strip(),
                category=str(payload.get("category") or "").strip(),
                status=str(payload.get("status") or "").strip(),
            )
        elif action == "demote":
            from_tier = str(payload.get("fromTier") or payload.get("from_tier") or payload.get("tier") or "hot").strip().lower()
            snap = master_memory.demote_tier(from_tier, agent_id=agent_id)
        elif action == "promote":
            from_tier = str(payload.get("fromTier") or payload.get("from_tier") or payload.get("tier") or "warm").strip().lower()
            snap = master_memory.promote_tier(from_tier, agent_id=agent_id)
        elif action == "move":
            item_id = str(payload.get("itemId") or payload.get("id") or "").strip()
            to_tier = str(payload.get("toTier") or payload.get("to_tier") or payload.get("tier") or "hot").strip().lower()
            snap = master_memory.move_memory_item(item_id, to_tier, agent_id=agent_id)
        elif action in ("delete", "remove"):
            item_id = str(payload.get("itemId") or payload.get("id") or "").strip()
            snap = master_memory.delete_memory_item(item_id, agent_id=agent_id)
        elif action == "update":
            item_id = str(payload.get("itemId") or payload.get("id") or "").strip()
            snap = master_memory.apply_memory_batch([{
                "action": "update",
                "id": item_id,
                "text": payload.get("text"),
                "topic": payload.get("topic") if payload.get("topic") is not None else payload.get("title"),
                "category": payload.get("category"),
                "status": payload.get("status"),
                "tier": payload.get("tier") or payload.get("toTier"),
            }], agent_id=agent_id)
        elif action == "batch":
            operations = payload.get("operations")
            if not isinstance(operations, list):
                return web.json_response({"ok": False, "error": "operations 리스트가 필요합니다."}, status=400)
            snap = master_memory.apply_memory_batch(operations, agent_id=agent_id)
        elif action in ("rebalance", "rebalance_memory"):
            snap = await master_memory.rebalance_memory_with_llm(agent_id=agent_id)
        elif action in ("compact", "compact_memory"):
            snap = master_memory.compact_memory(agent_id=agent_id)
        elif action == "clear":
            target_tier = payload.get("tier")
            snap = master_memory.clear_memory(str(target_tier).strip().lower() if target_tier else "all", agent_id=agent_id)
        elif action in ("set_limits", "limits"):
            limits_patch = payload.get("limits")
            if not isinstance(limits_patch, dict):
                return web.json_response({"ok": False, "error": "limits 객체가 필요합니다."}, status=400)
            snap = master_memory.update_tier_limits(limits_patch, agent_id=agent_id)
        else:
            return web.json_response({"ok": False, "error": f"지원하지 않는 action 입니다: {action}"}, status=400)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)

    supervisor = get_master_supervisor()
    if supervisor is not None:
        supervisor.poke()
    return web.json_response({"ok": True, **snap})


async def handle_orchestrator_skill_post(request: web.Request) -> web.Response:
    """POST /api/orchestrator/skill — 추가 프롬프트 주입 없이 `/<skill>` 만 순수 실행한다."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    raw_skill = str(payload.get("skill") or payload.get("name") or "").strip().lstrip("/")
    if not raw_skill or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", raw_skill):
        return web.json_response(
            {"ok": False, "error": "유효한 skill 이름(영문·숫자·-·_)이 필요합니다."},
            status=400,
        )

    args_str = str(payload.get("args") or "").strip()
    prompt = f"/{raw_skill} {args_str}".strip() if args_str else f"/{raw_skill}"
    model = str(payload.get("model") or "gemini-helium").strip()
    effort_raw = payload.get("effort")
    effort = str(effort_raw).strip() if effort_raw is not None and str(effort_raw).strip() else "low"
    wait_sync = bool(payload.get("wait"))

    import bot.engine.agent_engine as agent_engine
    from bot.web.runtime_state import broadcast_ws_json

    current_run_agent = _get_mod_attr("run_agent", agent_engine.run_agent)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)

    async def _execute_skill() -> dict[str, Any]:
        out = await current_run_agent(
            prompt,
            None,
            workdir=WORKDIR,
            model=model,
            effort=effort,
            slash_commands=True,
            orchestrator=True,
            timeout=180,
        )
        result_text = str((out or {}).get("result") or "").strip()
        mem_snap = master_memory.get_memory_snapshot(limit_per_tier=50)
        supervisor = get_master_supervisor()
        if supervisor is not None:
            supervisor.poke()
        return {
            "ok": True,
            "skill": raw_skill,
            "prompt": prompt,
            "result": result_text,
            "model": (out or {}).get("model") or model,
            "memory": mem_snap,
        }

    if wait_sync:
        return web.json_response(await _execute_skill())

    async def _run_bg() -> None:
        try:
            res_data = await _execute_skill()
            await current_broadcast({"type": "orchestrator_skill_done", **res_data})
        except Exception as exc:
            logger.warning("[skill] 백그라운드 스킬 실행 실패 (%s): %s", raw_skill, exc)
            try:
                await current_broadcast({
                    "type": "orchestrator_skill_done",
                    "ok": False,
                    "skill": raw_skill,
                    "error": str(exc),
                })
            except Exception:
                pass

    task = asyncio.create_task(_run_bg())
    _bg_skill_tasks.add(task)
    task.add_done_callback(_bg_skill_tasks.discard)

    return web.json_response({
        "ok": True,
        "status": "started",
        "skill": raw_skill,
        "prompt": prompt,
    })


async def handle_orchestrator_reset(request: web.Request) -> web.Response:
    """POST /api/orchestrator/reset — 마스터 또는 전문가 에이전트 대화/세션 초기화 및 메모리 정리."""
    payload, _ = await parse_json_dict(request, allow_empty=True)
    assert payload is not None

    agent_alias_map = {
        "general": EXPERT_GENERAL_ROOM_ID,
        "expert_general": EXPERT_GENERAL_ROOM_ID,
        "vault": EXPERT_VAULT_ROOM_ID,
        "expert_vault": EXPERT_VAULT_ROOM_ID,
        "second_brain": EXPERT_VAULT_ROOM_ID,
        "coding": EXPERT_CODING_ROOM_ID,
        "expert_coding": EXPERT_CODING_ROOM_ID,
        "bot_dev": EXPERT_CODING_ROOM_ID,
    }
    raw_agent = str(payload.get("agentId") or payload.get("agent_id") or "").strip()
    target_room_id = str(
        payload.get("roomId") or payload.get("room_id")
        or agent_alias_map.get(raw_agent)
        or raw_agent
        or CORE_ORCHESTRATOR_ROOM_ID
    ).strip()
    if not _is_orchestrator_room_id(target_room_id):
        target_room_id = CORE_ORCHESTRATOR_ROOM_ID

    if payload.get("clearMemory") is True and "memoryMode" not in payload and "memory_mode" not in payload:
        memory_mode = "clear"
    else:
        memory_mode = str(payload.get("memoryMode") or payload.get("memory_mode") or "keep").strip().lower()
    clear_done_tasks = bool(payload.get("clearDoneTasks") or payload.get("clear_done_tasks"))

    try:
        res = await reset_core_orchestrator_state(
            target_room_id=target_room_id,
            memory_mode=memory_mode,
            clear_done_tasks=clear_done_tasks,
        )
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    return web.json_response(res)
