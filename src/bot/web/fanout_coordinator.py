"""fanout_coordinator — 마스터 Fan-out/Fan-in 병렬 발주 완료 수집 및 선택적 집계 Wake-up."""

from __future__ import annotations

from typing import Any

import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _get_mod_attr,
    _is_orchestrator_room_id,
    broadcast_ws_json,
)

_MAX_RESULT_CHARS_PER_CHILD = 6000


def _clip_child_result(text: str, limit: int = _MAX_RESULT_CHARS_PER_CHILD) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "\n...(이하 원문 카드 참조)..."


def build_fanout_wake_prompt(batch: dict[str, Any]) -> str:
    """모든 하위 작업이 완료된 배치의 원문 결과를 모아 마스터 후속 집계 턴 프롬프트를 조립한다."""
    batch_id = str(batch.get("batchId") or "")
    task_ids = list(batch.get("taskIds") or [])
    results = batch.get("results") or {}
    total = len(task_ids)
    done_cnt = sum(1 for tid in task_ids if (results.get(tid) or {}).get("isSuccess"))
    fail_cnt = sum(1 for tid in task_ids if tid in results and not (results.get(tid) or {}).get("isSuccess"))
    agg_prompt = str(batch.get("aggregatePrompt") or "").strip()

    sections: list[str] = []
    for idx, tid in enumerate(task_ids, start=1):
        rec = results.get(tid) or {}
        title = str(rec.get("roomTitle") or rec.get("roomId") or tid)
        room_id = str(rec.get("roomId") or "")
        status = str(rec.get("status") or "unknown")
        ok = bool(rec.get("isSuccess"))
        body = _clip_child_result(
            str(rec.get("resultText") or rec.get("errorText") or "(결과 없음)")
        )
        badge = "성공" if ok else f"실패/{status}"
        sections.append(
            f"### [{idx}] {title} (task: `{tid}`, room: `{room_id}`, 상태: {badge})\n{body}"
        )

    directive = (
        agg_prompt
        if agg_prompt
        else "각 하위 작업의 원문 카드는 이미 사용자 타임라인에 무손실로 표시되었습니다. 원문을 그대로 반복하지 말고, 위 결과들을 교차 비교·종합해 핵심 결론과 다음 액션만 간결히 정리하세요."
    )

    return (
        f"[Fan-in 병렬 작업 완료 집계: batch={batch_id}]\n"
        f"• 총 {total}건 완료 (성공 {done_cnt}건 / 실패·중단 {fail_cnt}건)\n"
        f"• 집계 지시: {directive}\n\n"
        + "\n\n".join(sections)
    )


def _resolve_target_session_id(target_room: str) -> str | None:
    """집계 Wake-up 대상 오케스트레이터 방의 기존 AGY session_id 를 안전하게 조회한다."""
    try:
        from bot.engine.agent_engine import get_session
        from bot.web.orchestrator_state import _resolve_agent_reset_meta
        from bot.web.runtime_state import _room_session_ids

        cached = _room_session_ids.get(target_room)
        if cached:
            return cached
        ns, _, _ = _resolve_agent_reset_meta(target_room)
        return get_session(ns=ns)
    except Exception:
        return None


async def _trigger_aggregation_for_snapshot(snapshot: dict[str, Any]) -> bool:
    """전원 완료된 aggregate 배치에 대해 마스터/전문가 집계 Wake-up 턴을 1회 트리거한다."""
    batch_id = str(snapshot.get("batchId") or "").strip()
    if not batch_id or not snapshot.get("allDone") or not snapshot.get("aggregateOnComplete"):
        return False
    if not master_tasks.claim_batch_aggregation(batch_id):
        return False

    target_room = str(snapshot.get("originRoomId") or snapshot.get("parentAgentId") or CORE_ORCHESTRATOR_ROOM_ID).strip()
    if not _is_orchestrator_room_id(target_room):
        target_room = CORE_ORCHESTRATOR_ROOM_ID
    wake_prompt = build_fanout_wake_prompt(snapshot)
    target_sid = _resolve_target_session_id(target_room)
    try:
        from bot.web.room_queue import enqueue_room_turn
        enqueue_fn = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
        enqueue_kwargs: dict[str, Any] = {
            "room_id": target_room,
            "user_text": wake_prompt,
            "channel": "task_report",
            "task_id": batch_id,
        }
        if target_sid:
            enqueue_kwargs["client_session_id"] = target_sid
        await enqueue_fn(**enqueue_kwargs)
        logger.info(
            "[fanout] 배치(%s) 전원 완료(%d건) -> %s 집계 턴 Wake-up 완료",
            batch_id,
            snapshot["total"],
            target_room,
        )
        return True
    except Exception as exc:
        logger.error("[fanout] 배치(%s) 집계 턴 Wake-up 실패: %s", batch_id, exc)
        master_tasks.release_batch_aggregation(batch_id)
        return False


async def trigger_ready_batch_aggregations(*, batch_ids: list[str] | None = None) -> int:
    """방 삭제·봉인 전환 등으로 전원 완료된 aggregate 배치들의 집계 턴을 일괄 트리거한다."""
    ready = master_tasks.list_ready_aggregation_batches(batch_ids=batch_ids)
    triggered = 0
    for snap in ready:
        if await _trigger_aggregation_for_snapshot(snap):
            triggered += 1
    return triggered


async def on_batch_child_completed(
    *,
    batch_id: str,
    task_id: str,
    room_id: str,
    room_title: str,
    status: str,
    is_success: bool,
    result_text: str,
    error_text: str = "",
) -> dict[str, Any] | None:
    """하위 작업 완료 시 배치 상태를 갱신하고, aggregate=True 이고 전원 완료 시 마스터를 깨운다."""
    snapshot = master_tasks.record_batch_task_result(
        batch_id,
        task_id=task_id,
        room_id=room_id,
        room_title=room_title,
        status=status,
        is_success=is_success,
        result_text=result_text,
        error_text=error_text,
    )
    if snapshot is None:
        return None

    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    if current_broadcast:
        try:
            await current_broadcast({
                "type": "fanout_progress",
                "batchId": snapshot["batchId"],
                "groupId": snapshot.get("groupId") or snapshot["batchId"],
                "originRoomId": snapshot.get("originRoomId"),
                "parentAgentId": snapshot.get("parentAgentId"),
                "total": snapshot["total"],
                "completed": snapshot["completed"],
                "doneCount": snapshot["doneCount"],
                "failedCount": snapshot["failedCount"],
                "allDone": snapshot["allDone"],
                "aggregateOnComplete": bool(snapshot.get("aggregateOnComplete")),
                "latestTaskId": task_id,
                "latestRoomId": room_id,
                "latestStatus": status,
            })
        except Exception as exc:
            logger.debug("[fanout] 진행 이벤트 브로드캐스트 실패 (batch=%s): %s", batch_id, exc)

    if snapshot["allDone"] and snapshot.get("aggregateOnComplete"):
        await _trigger_aggregation_for_snapshot(snapshot)

    return snapshot
