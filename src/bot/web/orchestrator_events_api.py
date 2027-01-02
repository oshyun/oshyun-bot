"""orchestrator_events_api — 오케스트레이터 완료 보고(notify) 및 래퍼 태스크 콜백(task-events) API."""

from __future__ import annotations

import sys
import time
from typing import Any

from aiohttp import web

import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.engine.agent_engine import get_session
from bot.engine.agy_wrapper import cap_summary_text
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    _record_master_state_event,
    _resolve_agent_reset_meta,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor


def _resolve_mod_attr(name: str, default: Any = None) -> Any:
    """orchestrator_api 모듈에 패치된 `_get_mod_attr` 도 함께 존중한다."""
    api_mod = sys.modules.get("bot.web.orchestrator_api")
    getter = getattr(api_mod, "_get_mod_attr", None) if api_mod is not None else None
    if callable(getter):
        return getter(name, default)
    return _get_mod_attr(name, default)


async def handle_orchestrator_notify(
    request: web.Request,
    *,
    payload_override: dict[str, Any] | None = None,
) -> web.Response:
    """POST /api/orchestrator/notify — 하위 작업 완료 또는 상태 변경 시 마스터 에이전트(__core__)에게 보고 턴을 전달하여 후속 작업을 트리거."""
    if payload_override is not None:
        if not isinstance(payload_override, dict):
            return web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)
        payload = payload_override
    else:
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

    from bot.web.agent_reporting import (
        is_room_completion_recently_reported,
        mark_room_completion_reported,
    )
    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import _room_session_ids, broadcast_ws_json

    claimed_report = False
    if task_id and channel == "task_report" and master_tasks.get_task(task_id):
        if not master_tasks.claim_report(task_id):
            return web.json_response({"ok": True, "status": "duplicate", "taskId": task_id})
        claimed_report = True
    if not task_id and channel == "task_report" and room_id and is_room_completion_recently_reported(room_id, content=message):
        return web.json_response({"ok": True, "status": "duplicate", "roomId": room_id})

    current_enqueue = _resolve_mod_attr("enqueue_room_turn", enqueue_room_turn)
    current_broadcast = _resolve_mod_attr("broadcast_ws_json", broadcast_ws_json)

    parent_ns, _, _ = _resolve_agent_reset_meta(parent_agent_id)
    target_sid = _room_session_ids.get(parent_agent_id) or get_session(ns=parent_ns)

    try:
        enqueue_result = await current_enqueue(
            room_id=parent_agent_id,
            user_text=message,
            is_voice_mode=False,
            client_session_id=target_sid,
            is_new_session=False,
            channel=channel,
            task_id=task_id,
        )
    except Exception:
        if claimed_report and task_id:
            master_tasks.release_report(task_id)
        raise

    if not task_id and channel == "task_report" and room_id:
        mark_room_completion_reported(room_id, content=message)

    is_already_running = enqueue_result["already_running"]
    q_size = enqueue_result["queue_size"]

    _record_notify_memory(parent_agent_id, channel, room_id, task_id, message)

    try:
        await current_broadcast({
            "type": "orchestrator_notify",
            "roomId": parent_agent_id,
            "taskId": task_id,
            "sourceRoomId": room_id,
            "text": message[:120],
            "queueSize": q_size,
        })
    except Exception as bcast_err:
        logger.warning("[orchestrator] orchestrator_notify 브로드캐스트 경고 (parent=%s): %s", parent_agent_id, bcast_err)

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
                current_chat_db = _resolve_mod_attr("chat_db", chat_db)
                r_info = current_chat_db.get_room(room_id)
                if r_info and r_info.get("title"):
                    notify_title = str(r_info["title"]).strip()
            except Exception as title_err:
                logger.debug("[orchestrator] 보고 대상 방 제목 조회 생략 (room=%s): %s", room_id, title_err)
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
    except Exception as mem_err:
        logger.debug("[orchestrator] 부모 보고 메모리 기록 생략 (parent=%s, task=%s): %s", parent_agent_id, task_id, mem_err)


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


def _release_task_event_idempotency(task_id: str, event_type: str, attempt: int) -> None:
    """콜백 처리 실패 시 선점한 멱등 키를 해제해 래퍼 재전송이 중복으로 차단되지 않게 한다."""
    _seen_task_event_keys.pop((task_id, event_type, attempt), None)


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
    claimed_report = False
    try:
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
            claimed_report = True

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
        except Exception as mem_err:
            logger.debug("[orchestrator] 태스크 이벤트 메모리 기록 생략 (task=%s): %s", task_id, mem_err)

        from bot.web.room_queue import enqueue_room_turn
        from bot.web.runtime_state import _room_session_ids, broadcast_ws_json

        current_enqueue = _resolve_mod_attr("enqueue_room_turn", enqueue_room_turn)
        current_broadcast = _resolve_mod_attr("broadcast_ws_json", broadcast_ws_json)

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
    except Exception:
        _release_task_event_idempotency(task_id, event_type, attempt)
        if claimed_report:
            master_tasks.release_report(task_id)
        raise

    try:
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
    except Exception as bcast_err:
        logger.warning("[orchestrator] orchestrator_task_event 브로드캐스트 경고 (task=%s): %s", task_id, bcast_err)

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
