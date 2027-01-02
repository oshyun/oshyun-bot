"""orchestrator_fanout — 오케스트레이터 배치 병렬 발주(fanout) 엔드포인트."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from typing import Any

from aiohttp import web

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr


def _reject_fanout_notify_redirect(item_idx: int, item_payload: dict[str, Any]) -> web.Response | None:
    """fanout 배치 내부의 allowCore/notify 리다이렉션을 사전 차단한다."""
    target = str(item_payload.get("target") or item_payload.get("roomId") or item_payload.get("sessionId") or "").strip()
    if target and _is_orchestrator_room_id(target) and (
        item_payload.get("allowCore")
        or item_payload.get("channel") in ("task_report", "master_patrol", "schedule_trigger")
    ):
        return web.json_response(
            {
                "ok": False,
                "error": f"tasks[{item_idx}] fanout 배치에서는 allowCore/notify 리다이렉션을 사용할 수 없습니다. /api/orchestrator/notify 를 사용하세요.",
            },
            status=400,
        )
    return None


def _parse_fanout_items(
    raw_tasks: list[Any],
    *,
    batch_id: str,
    group_id: str,
    aggregate: bool,
    aggregate_prompt: str,
    default_parent: str,
    default_origin: str,
    od_mod: Any,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]] | None, web.Response | None]:
    """fanout 요청의 tasks 배열을 검증하고 각 항목의 디스패치 옵션을 정규화한다."""
    parsed_items: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for idx, item in enumerate(raw_tasks, start=1):
        if not isinstance(item, dict):
            return None, web.json_response({"ok": False, "error": f"tasks[{idx - 1}] 형식이 올바르지 않습니다."}, status=400)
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
            return None, web.json_response(
                {"ok": False, "error": f"tasks[{idx - 1}] 지원하지 않는 action: {merged_item['action']}"},
                status=400,
            )
        if merged_item["action"] in ("send", "delegate"):
            redirect_err = _reject_fanout_notify_redirect(idx - 1, merged_item)
            if redirect_err is not None:
                return None, redirect_err
        opts, opt_err = od_mod._parse_dispatch_options(merged_item)
        if opt_err is not None:
            return None, opt_err
        assert opts is not None
        parsed_items.append((merged_item, opts))
    return parsed_items, None


async def _prepare_fanout_targets(
    request: web.Request,
    parsed_items: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    current_chat_db: Any,
    current_broadcast: Any,
    od_mod: Any,
) -> tuple[list[dict[str, Any]] | None, list[str], web.Response | None]:
    """1단계(send/delegate 사전 검증) → 2단계(spawn 방 준비·고아 롤백)로 발주 대상을 확정한다."""
    claimed_room_ids: set[str] = set()
    prepped_targets: list[dict[str, Any] | None] = [None] * len(parsed_items)

    for idx, (item_payload, opts) in enumerate(parsed_items):
        if opts["action"] in ("send", "delegate"):
            tgt, prep_err = await od_mod._prepare_send_target(request, item_payload, opts, current_chat_db)
            if prep_err is not None:
                return None, [], prep_err
            assert tgt is not None
            if tgt.get("room_id"):
                claimed_room_ids.add(str(tgt["room_id"]))
            prepped_targets[idx] = tgt

    spawn_claimed_rids: list[str] = []
    newly_created_rids: list[str] = []
    for idx, (item_payload, opts) in enumerate(parsed_items):
        if opts["action"] != "spawn":
            continue
        try:
            tgt = await od_mod._prepare_spawn_target(
                item_payload,
                opts,
                current_chat_db,
                current_broadcast,
                exclude_room_ids=claimed_room_ids,
            )
        except od_mod._SpawnPreparationError as prep_exc:
            for orphan_rid in newly_created_rids:
                if hasattr(current_chat_db, "delete_room"):
                    try:
                        current_chat_db.delete_room(orphan_rid, hard_delete=True)
                    except Exception as del_err:
                        logger.debug("[fanout] 실패 배치 고아 방(%s) 롤백 경고: %s", orphan_rid, del_err)
            return None, spawn_claimed_rids, web.json_response({"ok": False, "error": str(prep_exc)}, status=500)
        if tgt.get("room_id"):
            rid = str(tgt["room_id"])
            claimed_room_ids.add(rid)
            spawn_claimed_rids.append(rid)
            if tgt.get("is_new_session") and not tgt.get("reused_existing"):
                newly_created_rids.append(rid)
        prepped_targets[idx] = tgt

    return [t for t in prepped_targets if t is not None], spawn_claimed_rids, None


async def _enqueue_fanout_contexts(
    contexts: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]],
    *,
    batch_id: str,
    current_enqueue: Any,
    current_broadcast: Any,
    current_chat_db: Any,
    od_mod: Any,
) -> tuple[list[web.Response], set[int]]:
    """방 단위 직렬화·교차 방 병렬 적재를 수행하고 항목별 실패를 격리·배치 동기화한다."""
    room_chains: dict[str, list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], str]]] = {}
    for idx, (opts, tgt, ctx, cmid) in enumerate(contexts):
        room_chains.setdefault(str(tgt["room_id"]), []).append((idx, opts, tgt, ctx, cmid))

    responses_by_idx: dict[int, web.Response] = {}
    failed_indices: set[int] = set()

    async def _enqueue_room_chain(
        chain: list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], str]],
    ) -> None:
        for idx, opts, tgt, ctx, cmid in chain:
            try:
                responses_by_idx[idx] = await od_mod._finalize_dispatch_response(
                    opts,
                    tgt,
                    ctx,
                    cmid,
                    current_enqueue,
                    current_broadcast,
                    defer_broadcast=True,
                    current_chat_db=current_chat_db,
                )
            except Exception as exc:
                logger.warning(
                    "[fanout] 배치(%s) 항목 %d 적재 실패 (room=%s, task=%s): %s",
                    batch_id,
                    idx,
                    tgt["room_id"],
                    ctx["task_id"],
                    exc,
                )
                failed_indices.add(idx)
                err_msg = f"작업 적재 실패: {exc}"
                responses_by_idx[idx] = web.json_response(
                    {
                        "ok": False,
                        "status": "failed",
                        "error": err_msg,
                        "action": opts["action"],
                        "taskId": ctx["task_id"],
                        "roomId": tgt["room_id"],
                        "title": tgt["room_title"],
                        "batchId": batch_id,
                    },
                    status=500,
                )
                try:
                    from bot.web.fanout_coordinator import on_batch_child_completed

                    await on_batch_child_completed(
                        batch_id=batch_id,
                        task_id=ctx["task_id"],
                        room_id=tgt["room_id"],
                        room_title=tgt["room_title"],
                        status="failed",
                        is_success=False,
                        result_text="",
                        error_text=err_msg,
                    )
                except Exception as batch_err:
                    logger.debug(
                        "[fanout] 실패 항목 배치 동기화 경고 (batch=%s, task=%s): %s",
                        batch_id,
                        ctx["task_id"],
                        batch_err,
                    )

    await asyncio.gather(*[_enqueue_room_chain(chain) for chain in room_chains.values()])
    responses = [responses_by_idx[i] for i in range(len(contexts))]
    for idx, (_, _, ctx, _) in enumerate(contexts):
        if idx in failed_indices:
            continue
        try:
            await current_broadcast(ctx["dispatch_event"])
        except Exception as bcast_err:
            logger.warning("[fanout] dispatch_event 브로드캐스트 경고 (batch=%s, idx=%d): %s", batch_id, idx, bcast_err)
    return responses, failed_indices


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

    from bot.web import orchestrator_dispatch as _od

    parsed_items, parse_err = _parse_fanout_items(
        raw_tasks,
        batch_id=batch_id,
        group_id=group_id,
        aggregate=aggregate,
        aggregate_prompt=aggregate_prompt,
        default_parent=default_parent,
        default_origin=default_origin,
        od_mod=_od,
    )
    if parse_err is not None:
        return parse_err
    assert parsed_items is not None

    from bot.web.room_queue import enqueue_room_turn
    from bot.web.runtime_state import broadcast_ws_json

    od_mod = sys.modules.get("bot.web.orchestrator_dispatch")
    od_chat_db = getattr(od_mod, "chat_db", chat_db) if od_mod is not None else chat_db
    current_chat_db = _get_mod_attr("chat_db", od_chat_db)
    # orchestrator_dispatch.chat_db 가 직접 패치된 경우 우선 존중한다.
    if od_chat_db is not chat_db:
        current_chat_db = od_chat_db
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    current_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)

    spawn_claimed_rids: list[str] = []
    try:
        prepped_targets, spawn_claimed_rids, prep_err = await _prepare_fanout_targets(
            request,
            parsed_items,
            current_chat_db=current_chat_db,
            current_broadcast=current_broadcast,
            od_mod=_od,
        )
        if prep_err is not None:
            return prep_err
        assert prepped_targets is not None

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
        try:
            for (_, opts), tgt in zip(parsed_items, prepped_targets):
                client_msg_id = f"orch-{uuid.uuid4().hex[:12]}"
                ctx = _od._create_dispatch_slot_and_task(opts, tgt, current_chat_db, client_msg_id)
                contexts.append((opts, tgt, ctx, client_msg_id))
                task_ids.append(ctx["task_id"])
        except Exception as slot_exc:
            abort_reason = f"배치 준비 중단: {slot_exc}"
            for _, tgt_done, ctx_done, _ in contexts:
                _od._rollback_failed_dispatch(
                    task_id=ctx_done["task_id"],
                    room_id=tgt_done["room_id"],
                    room_title=tgt_done["room_title"],
                    slot_msg_id=ctx_done["slot_msg_id"],
                    reason=abort_reason,
                    current_chat_db=current_chat_db,
                )
                master_tasks.record_batch_task_result(
                    batch_id,
                    task_id=ctx_done["task_id"],
                    room_id=tgt_done["room_id"],
                    room_title=tgt_done["room_title"],
                    status="failed",
                    is_success=False,
                    result_text="",
                    error_text=abort_reason,
                )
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
            # 적재 전 중단된 배치는 후속 집계 Wake-up 대상에서 제외해 정리 가능 상태로 둔다.
            master_tasks.claim_batch_aggregation(batch_id)
            raise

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

        responses, failed_indices = await _enqueue_fanout_contexts(
            contexts,
            batch_id=batch_id,
            current_enqueue=current_enqueue,
            current_broadcast=current_broadcast,
            current_chat_db=current_chat_db,
            od_mod=_od,
        )
    finally:
        for rid in spawn_claimed_rids:
            _od._release_spawn_room(rid)

    dispatched: list[dict[str, Any]] = []
    for resp in responses:
        try:
            dispatched.append(json.loads(resp.text))
        except Exception:
            dispatched.append({"ok": True})

    failed_count = len(failed_indices)
    succeeded_count = len(dispatched) - failed_count
    body: dict[str, Any] = {
        "ok": succeeded_count > 0,
        "batchId": batch_id,
        "groupId": group_id,
        "aggregateOnComplete": aggregate,
        "count": succeeded_count,
        "tasks": dispatched,
    }
    if failed_count > 0:
        body["failedCount"] = failed_count
        if succeeded_count == 0:
            body["error"] = "모든 fanout 항목 적재에 실패했습니다."
            return web.json_response(body, status=500)
    return web.json_response(body)
