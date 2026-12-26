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
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr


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
        opts, opt_err = _od._parse_dispatch_options(merged_item)
        if opt_err is not None:
            return opt_err
        assert opts is not None
        parsed_items.append((merged_item, opts))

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

    # 같은 배치 내 유사 spawn 여러 건이 동일한 유휴 방을 중복 매칭하지 않도록 순차 예약(claimed_room_ids)한다.
    claimed_room_ids: set[str] = set()
    prepped: list[tuple[dict[str, Any] | None, web.Response | None]] = []
    for item_payload, opts in parsed_items:
        if opts["action"] == "spawn":
            tgt = await _od._prepare_spawn_target(
                item_payload,
                opts,
                current_chat_db,
                current_broadcast,
                exclude_room_ids=claimed_room_ids,
            )
            prep_err = None
        else:
            tgt, prep_err = await _od._prepare_send_target(request, item_payload, opts, current_chat_db)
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
        ctx = _od._create_dispatch_slot_and_task(opts, tgt, current_chat_db, client_msg_id)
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
            responses_by_idx[idx] = await _od._finalize_dispatch_response(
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
