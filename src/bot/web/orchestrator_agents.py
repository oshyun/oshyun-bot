"""orchestrator_agents — 에이전트(마스터·전문가·커스텀) 설정 및 프롬프트 레이어 CRUD API."""

from __future__ import annotations

import sys
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger
from bot.core.paths import normalize_workdir_path
from bot.engine.agent_engine import clear_session
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    ensure_orchestrator_room,
    parse_json_dict,
)
from bot.web.runtime_state import _get_mod_attr, _room_session_ids


async def _broadcast_prompt_layers_updated(target_id: str, detail: Any) -> None:
    """프롬프트 레이어 변경 이벤트를 연결된 웹소켓 클라이언트에 브로드캐스트한다."""
    from bot.web.runtime_state import broadcast_ws_json
    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    if not broadcast_fn:
        return
    try:
        await broadcast_fn({
            "type": "prompt_layers_updated",
            "targetId": target_id,
            "detail": detail,
        })
    except Exception:
        pass


async def handle_orchestrator_agents_get(request: web.Request) -> web.Response:
    """GET /api/orchestrator/agents — 전체 에이전트(마스터, 세컨브레인, 봇개발, 커스텀 에이전트) 설정 목록 반환."""
    agent_id = (request.query.get("id") or request.query.get("agentId") or "").strip()
    if agent_id:
        cfg = agent_configs.get_agent_config(agent_id)
        if not cfg:
            return web.json_response({"ok": False, "error": f"에이전트를 찾을 수 없습니다: {agent_id}"}, status=404)
        return web.json_response({"ok": True, "agent": cfg})

    agents = agent_configs.list_agent_configs()
    return web.json_response({
        "ok": True,
        "total": len(agents),
        "agents": agents,
        "orchestratorRoomIds": [a["id"] for a in agents],
    })


async def handle_orchestrator_agent_upsert(request: web.Request) -> web.Response:
    """POST /api/orchestrator/agents — 에이전트 설정 저장(기존 에이전트 수정 또는 신규 커스텀 에이전트 생성)."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    action = str(payload.get("action") or "upsert").strip().lower()
    req_id = str(payload.get("id") or payload.get("agentId") or "").strip()
    prev_cfg = agent_configs.get_agent_config(req_id) if req_id else None
    prev_workdir = prev_cfg.get("workdir") if prev_cfg else None

    if action == "reset":
        target_id = req_id
        try:
            saved = agent_configs.reset_builtin_agent_config(target_id)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
    else:
        try:
            saved = agent_configs.upsert_agent_config(payload)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    workdir_changed = bool(
        prev_cfg
        and normalize_workdir_path(prev_workdir) != normalize_workdir_path(saved.get("workdir"))
    )
    if workdir_changed:
        _room_session_ids.pop(saved["id"], None)
        server_mod = sys.modules.get("bot.web.server")
        if server_mod is not None and isinstance(getattr(server_mod, "_room_session_ids", None), dict):
            server_mod._room_session_ids.pop(saved["id"], None)
        clear_session_fn = _get_mod_attr("clear_session", clear_session)
        ns = str(saved.get("sessionNamespace") or "")
        clear_session_fn(ns=ns)
        logger.info(
            "[orchestrator] 에이전트(%s) workdir 변경(%s -> %s)으로 활성 세션 초기화",
            saved["id"],
            prev_workdir,
            saved.get("workdir"),
        )

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    try:
        ensure_orchestrator_room(
            saved["id"],
            current_chat_db,
            model=saved.get("model"),
            effort=saved.get("effort"),
        )
        update_kwargs: dict[str, Any] = {
            "title": saved.get("title") or saved.get("name"),
            "model": saved.get("model"),
            "effort": saved.get("effort"),
            "workdir": saved.get("workdir"),
            "parent_agent_id": saved.get("parentAgentId"),
            "force_title": True,
        }
        if workdir_changed:
            update_kwargs["clear_session_id"] = True
        current_chat_db.update_room(saved["id"], **update_kwargs)
    except Exception as exc:
        logger.warning("[orchestrator] 에이전트 설정 DB 동기화 경고 (%s): %s", saved["id"], exc)

    from bot.web.runtime_state import broadcast_ws_json
    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    all_agents = agent_configs.list_agent_configs()
    if broadcast_fn:
        await broadcast_fn({
            "type": "agent_configs_updated",
            "agent": saved,
            "agents": all_agents,
            "orchestratorRoomIds": [a["id"] for a in all_agents],
        })

    return web.json_response({
        "ok": True,
        "agent": saved,
        "agents": all_agents,
        "orchestratorRoomIds": [a["id"] for a in all_agents],
    })


async def handle_orchestrator_agent_delete(request: web.Request) -> web.Response:
    """POST /api/orchestrator/agents/delete (또는 DELETE) — 커스텀 에이전트 삭제."""
    agent_id = request.match_info.get("agent_id", "").strip()
    payload, _ = await parse_json_dict(request, allow_empty=True)
    if not agent_id and isinstance(payload, dict):
        agent_id = str(payload.get("id") or payload.get("agentId") or "").strip()
    if not agent_id:
        agent_id = (request.query.get("id") or request.query.get("agentId") or "").strip()
    if not agent_id:
        return web.json_response({"ok": False, "error": "삭제할 에이전트 ID가 필요합니다."}, status=400)

    try:
        deleted = agent_configs.delete_custom_agent_config(agent_id)
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)
    if not deleted:
        return web.json_response({"ok": False, "error": f"에이전트를 찾을 수 없습니다: {agent_id}"}, status=404)

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    try:
        current_chat_db.delete_room(agent_id, hard_delete=True, allow_custom_agent=True)
    except Exception:
        pass

    from bot.web.room_queue import cancel_active_run
    from bot.web.runtime_state import broadcast_ws_json
    cancel_fn = _get_mod_attr("cancel_active_run", cancel_active_run)
    if cancel_fn:
        cancel_fn(agent_id)
    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    all_agents = agent_configs.list_agent_configs()
    if broadcast_fn:
        await broadcast_fn({
            "type": "agent_configs_updated",
            "deletedAgentId": agent_id,
            "agents": all_agents,
            "orchestratorRoomIds": [a["id"] for a in all_agents],
        })

    return web.json_response({
        "ok": True,
        "deletedAgentId": agent_id,
        "agents": all_agents,
        "orchestratorRoomIds": [a["id"] for a in all_agents],
    })


async def handle_orchestrator_agent_preview(request: web.Request) -> web.Response:
    """POST/GET /api/orchestrator/agents/preview — 에이전트 지침 및 하위 채팅 전달 프롬프트 조립 미리보기 반환."""
    if getattr(request, "method", "POST") == "POST":
        payload, _ = await parse_json_dict(request, allow_empty=True)
        assert payload is not None
        agent_id = str(payload.get("id") or payload.get("agentId") or CORE_ORCHESTRATOR_ROOM_ID).strip()
        sample_task = str(payload.get("sampleTask") or payload.get("sample_task") or "").strip()
        if isinstance(payload.get("draft"), dict):
            overrides = payload.get("draft")
        elif isinstance(payload.get("overrides"), dict):
            overrides = payload.get("overrides")
        else:
            overrides = payload
    else:
        agent_id = (request.query.get("id") or request.query.get("agentId") or CORE_ORCHESTRATOR_ROOM_ID).strip()
        sample_task = (request.query.get("sampleTask") or request.query.get("sample_task") or "").strip()
        overrides = None

    preview = agent_configs.build_agent_prompt_preview(
        agent_id,
        sample_task=sample_task,
        overrides=overrides,
    )
    return web.json_response({"ok": True, "preview": preview, **preview})


async def handle_prompts_list(request: web.Request) -> web.Response:
    """GET /api/prompts — 시스템 전체 프롬프트/인스트럭션 레이어 목록 반환."""
    try:
        layers = agent_configs.list_all_prompt_layers()
        return web.json_response({
            "ok": True,
            "prompts": layers,
            "total": len(layers),
        })
    except Exception as exc:
        logger.exception("[orchestrator] 프롬프트 목록 조회 오류: %s", exc)
        return web.json_response({"ok": False, "error": str(exc)}, status=500)


async def handle_prompt_detail(request: web.Request) -> web.Response:
    """GET /api/prompts/detail — 특정 프롬프트 레이어의 상세 내용 및 조립 결과 반환."""
    target_id = (request.query.get("id") or request.query.get("target_id") or "common").strip()
    sample_task = (request.query.get("sampleTask") or request.query.get("sample_task") or "").strip()
    try:
        detail = agent_configs.get_prompt_layer_detail(target_id, sample_task=sample_task)
        return web.json_response({"ok": True, "detail": detail})
    except ValueError as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=404)
    except Exception as exc:
        logger.exception("[orchestrator] 프롬프트 상세 조회 오류: %s", exc)
        return web.json_response({"ok": False, "error": str(exc)}, status=500)


async def handle_prompt_save(request: web.Request) -> web.Response:
    """POST /api/prompts/save — 프롬프트 레이어 저장 및 런타임 즉시 반영."""
    payload, err = await parse_json_dict(request)
    if err is not None:
        return err
    assert payload is not None

    target_id = str(payload.get("id") or payload.get("target_id") or "").strip()
    if not target_id:
        return web.json_response({"ok": False, "error": "저장할 프롬프트 대상 식별자(id)가 필요합니다."}, status=400)

    content = payload.get("content")
    if content is None:
        content = payload.get("systemPrompt") or ""

    child_prompt = payload.get("childPromptTemplate")
    inject_child = payload.get("injectChildTemplate")

    try:
        detail = agent_configs.save_prompt_layer(
            target_id,
            str(content),
            child_prompt=child_prompt,
            inject_child=inject_child,
        )
    except Exception as exc:
        logger.exception("[orchestrator] 프롬프트 저장 실패 (%s): %s", target_id, exc)
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    await _broadcast_prompt_layers_updated(target_id, detail)
    return web.json_response({"ok": True, "detail": detail})


async def handle_prompt_reset(request: web.Request) -> web.Response:
    """POST /api/prompts/reset — 프롬프트 레이어를 리포지토리 초기 기본값으로 복원."""
    payload, _ = await parse_json_dict(request, allow_empty=True)
    assert payload is not None

    target_id = str(payload.get("id") or payload.get("target_id") or request.query.get("id") or "").strip()
    if not target_id:
        return web.json_response({"ok": False, "error": "복원할 프롬프트 대상 식별자(id)가 필요합니다."}, status=400)

    try:
        detail = agent_configs.reset_prompt_layer(target_id)
    except Exception as exc:
        logger.exception("[orchestrator] 프롬프트 복원 실패 (%s): %s", target_id, exc)
        return web.json_response({"ok": False, "error": str(exc)}, status=500)

    await _broadcast_prompt_layers_updated(target_id, detail)
    return web.json_response({"ok": True, "detail": detail})
