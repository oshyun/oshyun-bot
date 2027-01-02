"""web_automation — 정기 작업(Schedules) 및 토큰 버닝(Token Burn) REST API 핸들러.

모든 비즈니스 로직(자연어 cron 파싱, 유효성 검증, 상태 라벨링, 쿼터 조건 계산, 실행 트리거)을
백엔드에서 처리하고, 프론트엔드는 순수 렌더링만 수행하도록 뷰 모델 JSON을 반환한다.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

from aiohttp import web

import bot.scheduler.burn_runner as burn_runner
import bot.core.burn_todo as burn_todo
import bot.core.cron as cron_mod
import bot.scheduler.scheduler as scheduler
import bot.core.schedules as schedules
from bot.engine.agent_engine import run_agent
from bot.core.bot_logger import vault_log
from bot.core.paths import WORKDIR
from bot.web.runtime_state import broadcast_ws_json

_NL_TO_CRON_PROMPT = (
    "다음 사용자의 정기 작업 요청을 5필드 cron 식과 실행 프롬프트, 한 줄 설명으로 변환하라.\n"
    '반드시 JSON 객체 하나만 출력하라(다른 텍스트/코드펜스 금지): '
    '{"cron": "분 시 일 월 요일", "prompt": "에이전트에게 시킬 작업", "description": "한국어 요약"}\n'
    "요청: "
)

_BURN_STATUS_LABELS = {
    "pending": "대기",
    "running": "실행 중",
    "completed": "완료",
    "failed": "실패",
}

_WORKDIR_LABELS = {
    "repo": "코드 워크트리",
    "vault": "Obsidian 볼트",
}


def _extract_json_obj(text: str) -> dict[str, Any] | None:
    """에이전트 응답에서 JSON 객체 하나를 추출한다."""
    cleaned = text.strip()
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _format_schedule_view(entry: dict[str, Any]) -> dict[str, Any]:
    """프론트엔드 렌더링용 정기 작업 뷰 모델을 생성한다."""
    enabled = bool(entry.get("enabled", True))
    kind = str(entry.get("kind") or "prompt")
    kind_labels = {
        "prompt": "스케줄",
        "burn": "토큰버닝",
        "gmail": "메일 동기화",
    }
    target_agent = str(entry.get("target_agent") or "").strip() or "__core__"
    target_agent_label = ""
    try:
        import bot.core.agent_configs as agent_configs

        cfg = agent_configs.get_agent_config(target_agent)
        if isinstance(cfg, dict) and cfg.get("name"):
            target_agent_label = str(cfg["name"]).strip()
    except Exception:
        pass
    return {
        "id": entry.get("id", ""),
        "cron": entry.get("cron", ""),
        "prompt": entry.get("prompt", ""),
        "description": entry.get("description") or entry.get("prompt", ""),
        "model": entry.get("model") or "",
        "effort": entry.get("effort") or "",
        "targetAgent": target_agent,
        "targetAgentLabel": target_agent_label,
        "executionEntry": "__core__",
        "kind": kind,
        "kindLabel": kind_labels.get(kind, "스케줄"),
        "enabled": enabled,
        "statusLabel": "활성" if enabled else "일시중지",
        "created": entry.get("created", ""),
        "updated": entry.get("updated", ""),
    }


def _format_burn_task_view(task: dict[str, Any]) -> dict[str, Any]:
    """프론트엔드 렌더링용 토큰 버닝 TODO 뷰 모델을 생성한다."""
    status = str(task.get("status") or "pending")
    wt = str(task.get("workdir_type") or "repo")
    return {
        "id": task.get("id", ""),
        "title": task.get("title", ""),
        "prompt": task.get("prompt", ""),
        "category": task.get("category") or "custom",
        "workdirType": wt,
        "workdirLabel": _WORKDIR_LABELS.get(wt, wt),
        "priority": int(task.get("priority", 10)),
        "status": status,
        "statusLabel": _BURN_STATUS_LABELS.get(status, status),
        "repeatable": bool(task.get("repeatable", False)),
        "lastRun": task.get("last_run"),
        "resultSummary": task.get("result_summary"),
    }


async def _broadcast_automation_update(scope: str) -> None:
    """자동화 상태 변경 시 연결된 웹 클라이언트에 즉시 갱신 신호를 보낸다."""
    try:
        await broadcast_ws_json({"type": "automation_updated", "scope": scope})
    except Exception:
        pass


async def _read_json_body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def handle_schedules_list(_request: web.Request) -> web.Response:
    """GET /api/schedules — 등록된 정기 작업 목록을 반환한다."""
    items = [_format_schedule_view(e) for e in schedules.list_all()]
    return web.json_response({"status": "ok", "items": items})


def _validate_cron_or_error(cron_expr: str) -> str | None:
    """cron 식이 유효하면 None, 아니면 한국어 오류 메시지를 반환한다."""
    if not cron_expr:
        return "실행 주기(cron)는 비워둘 수 없습니다."
    try:
        cron_mod.Cron(cron_expr)
        return None
    except ValueError as exc:
        return f"올바르지 않은 cron 형식입니다: {exc}"


async def handle_schedules_create(request: web.Request) -> web.Response:
    """POST /api/schedules — 자연어 또는 직접 입력으로 정기 작업을 등록한다."""
    body = await _read_json_body(request)
    natural_text = str(body.get("naturalText") or "").strip()
    cron_expr = str(body.get("cron") or "").strip()
    prompt_text = str(body.get("prompt") or "").strip()
    description = str(body.get("description") or "").strip()
    model = str(body.get("model") or "").strip() or None
    effort = str(body.get("effort") or "").strip() or None
    target_agent = str(body.get("targetAgent") or body.get("target_agent") or "").strip() or None
    kind = str(body.get("kind") or "prompt").strip()

    if natural_text:
        extra_args = [x for x in (os.getenv("AGENT_EXTRA_ARGS", "")).split() if x]
        res = await run_agent(
            _NL_TO_CRON_PROMPT + natural_text,
            session_id=None,
            workdir=WORKDIR,
            extra_args=extra_args,
            timeout=60,
        )
        parsed = _extract_json_obj(str(res.get("result") or ""))
        if not parsed or not parsed.get("cron") or not parsed.get("prompt"):
            return web.json_response(
                {"status": "error", "error": "자연어 요청에서 실행 주기(cron)와 작업을 추출하지 못했습니다."},
                status=400,
            )
        cron_expr = str(parsed["cron"]).strip()
        prompt_text = str(parsed["prompt"]).strip()
        description = str(parsed.get("description") or natural_text).strip()

    if not cron_expr or not prompt_text:
        return web.json_response(
            {"status": "error", "error": "실행 주기(cron)와 작업 프롬프트를 모두 입력해 주세요."},
            status=400,
        )

    if cron_err := _validate_cron_or_error(cron_expr):
        return web.json_response({"status": "error", "error": cron_err}, status=400)

    entry = schedules.add(
        chat_id=0,
        cron=cron_expr,
        prompt=prompt_text,
        description=description or prompt_text[:50],
        model=model,
        effort=effort,
        target_agent=target_agent,
        kind=kind,
    )
    await _broadcast_automation_update("schedules")
    return web.json_response({"status": "ok", "item": _format_schedule_view(entry)})


_SCHEDULE_PATCH_FIELDS = ("cron", "prompt", "description", "model", "effort", "targetAgent", "target_agent", "enabled")


async def handle_schedules_update(request: web.Request) -> web.Response:
    """PATCH/PUT /api/schedules/{id} — 정기 작업 속성 및 활성화 상태를 수정한다."""
    sched_id = request.match_info.get("id", "").strip()
    body = await _read_json_body(request)

    if not any(k in body for k in _SCHEDULE_PATCH_FIELDS):
        return web.json_response(
            {"status": "error", "error": "수정할 필드(cron, prompt, description, model, effort, enabled)가 필요합니다."},
            status=400,
        )

    updates: dict[str, Any] = {}
    if "cron" in body:
        cron_val = str(body.get("cron") or "").strip()
        if cron_err := _validate_cron_or_error(cron_val):
            return web.json_response({"status": "error", "error": cron_err}, status=400)
        updates["cron"] = cron_val

    if "prompt" in body:
        prompt_val = str(body.get("prompt") or "").strip()
        if not prompt_val:
            return web.json_response(
                {"status": "error", "error": "작업 프롬프트는 비워둘 수 없습니다."},
                status=400,
            )
        updates["prompt"] = prompt_val

    if "description" in body:
        updates["description"] = str(body.get("description") or "").strip()

    if "model" in body:
        updates["model"] = str(body.get("model") or "").strip()

    if "effort" in body:
        updates["effort"] = str(body.get("effort") or "").strip()

    if "targetAgent" in body or "target_agent" in body:
        updates["target_agent"] = str(body.get("targetAgent") or body.get("target_agent") or "").strip()

    if "enabled" in body:
        updates["enabled"] = bool(body["enabled"])

    updated = schedules.update_schedule(sched_id, **updates)
    if not updated:
        return web.json_response(
            {"status": "error", "error": "해당 스케줄을 찾을 수 없습니다."},
            status=404,
        )
    await _broadcast_automation_update("schedules")
    return web.json_response({"status": "ok", "item": _format_schedule_view(updated)})


async def handle_schedules_delete(request: web.Request) -> web.Response:
    """DELETE /api/schedules/{id} — 정기 작업 삭제."""
    sched_id = request.match_info.get("id", "").strip()
    if not schedules.remove(sched_id):
        return web.json_response(
            {"status": "error", "error": "해당 스케줄을 찾을 수 없습니다."},
            status=404,
        )
    await _broadcast_automation_update("schedules")
    return web.json_response({"status": "ok"})


async def handle_schedules_run(request: web.Request) -> web.Response:
    """POST /api/schedules/{id}/run — 특정 정기 작업을 즉시 1회 실행한다."""
    sched_id = request.match_info.get("id", "").strip()
    target = next((e for e in schedules.list_all() if e.get("id") == sched_id), None)
    if not target:
        return web.json_response(
            {"status": "error", "error": "해당 스케줄을 찾을 수 없습니다."},
            status=404,
        )

    from bot.web.server import _notify_web_chat, _trigger_schedule_in_master

    extra_args = [x for x in (os.getenv("AGENT_EXTRA_ARGS", "")).split() if x]
    timeout = int(os.getenv("AGENT_TIMEOUT", "0"))
    asyncio.create_task(
        scheduler._fire(
            None,
            target,
            workdir=WORKDIR,
            extra_args=extra_args,
            timeout=timeout,
            send_to_chat=_notify_web_chat,
            vault_log=vault_log,
            trigger_master=_trigger_schedule_in_master,
            trigger_source="manual",
        )
    )
    return web.json_response({"status": "ok", "message": "마스터 에이전트(__core__)에 스케줄 실행을 트리거했습니다."})


async def handle_burn_status(_request: web.Request) -> web.Response:
    """GET /api/burn/status — 주간 쿼터 조건 및 토큰 버닝 TODO 목록을 반환한다."""
    usage_data, _ = await burn_runner.get_agy_usage_data()
    eligible, reason, meta = burn_runner.evaluate_burn_condition(usage_data, force=False)
    tasks = burn_todo.list_all()
    is_running = any(t.get("status") == "running" for t in tasks)
    has_pending = any(
        t.get("status") == "pending" or (t.get("repeatable") and t.get("status") == "completed")
        for t in tasks
    )

    hours_left = meta.get("hours_left")
    hours_label = f"{hours_left:.1f}시간 남음" if isinstance(hours_left, (int, float)) else "-"
    weekly_pct = meta.get("weekly_pct")

    return web.json_response({
        "status": "ok",
        "eligible": eligible,
        "reason": reason,
        "groupName": meta.get("group_name") or "-",
        "weeklyPct": weekly_pct if isinstance(weekly_pct, int) else None,
        "hoursLeftLabel": hours_label,
        "pctPerHour": meta.get("pct_per_hour"),
        "intensity": meta.get("intensity"),
        "intensityLabel": meta.get("intensity_label"),
        "maxFiles": meta.get("max_files"),
        "cooldownMinutes": (int(meta["cooldown_seconds"]) // 60) if isinstance(meta.get("cooldown_seconds"), (int, float)) else None,
        "recommendedModel": meta.get("recommended_model"),
        "recommendedEffort": meta.get("recommended_effort"),
        "isRunning": is_running,
        "canRun": (not is_running) and has_pending,
        "items": [_format_burn_task_view(t) for t in tasks],
    })


async def handle_burn_todo_create(request: web.Request) -> web.Response:
    """POST /api/burn/todo — 새 토큰 버닝 개선 과제를 추가한다."""
    body = await _read_json_body(request)
    title = str(body.get("title") or "").strip()
    prompt = str(body.get("prompt") or "").strip()
    workdir_type = str(body.get("workdirType") or "repo").strip()
    if workdir_type not in ("repo", "vault"):
        workdir_type = "repo"
    try:
        priority = int(body.get("priority", 10))
    except (TypeError, ValueError):
        priority = 10

    if not title or not prompt:
        return web.json_response(
            {"status": "error", "error": "과제 제목과 실행 프롬프트를 모두 입력해 주세요."},
            status=400,
        )

    try:
        entry = burn_todo.add(
            title,
            prompt,
            workdir_type=workdir_type,
            priority=priority,
            repeatable=bool(body.get("repeatable", False)),
        )
    except burn_todo.DuplicateBurnTaskError as exc:
        return web.json_response({"status": "error", "error": str(exc)}, status=409)
    await _broadcast_automation_update("burn")
    return web.json_response({"status": "ok", "item": _format_burn_task_view(entry)})


async def handle_burn_todo_delete(request: web.Request) -> web.Response:
    """DELETE /api/burn/todo/{id} — 토큰 버닝 과제를 삭제한다."""
    task_id = request.match_info.get("id", "").strip()
    if not burn_todo.remove(task_id):
        return web.json_response(
            {"status": "error", "error": "해당 과제를 찾을 수 없습니다."},
            status=404,
        )
    await _broadcast_automation_update("burn")
    return web.json_response({"status": "ok"})


async def handle_burn_run(request: web.Request) -> web.Response:
    """POST /api/burn/run — 토큰 버닝 개선 작업을 수동 즉시 실행한다."""
    tasks = burn_todo.list_all()
    if any(t.get("status") == "running" for t in tasks):
        return web.json_response(
            {"status": "error", "error": "이미 실행 중인 토큰 버닝 작업이 있습니다."},
            status=409,
        )

    body = await _read_json_body(request)
    task_id = str(body.get("taskId") or "").strip() or None

    from bot.web.server import _notify_web_chat

    if body.get("drain"):
        model = str(body.get("model") or "").strip() or None
        try:
            floor_pct = int(body.get("floorPct", burn_runner.DRAIN_FLOOR_PCT))
        except (TypeError, ValueError):
            floor_pct = burn_runner.DRAIN_FLOOR_PCT
        start_at = str(body.get("startAt") or "").strip()
        if start_at:
            try:
                entry = burn_runner.schedule_burn_drain(start_at, model=model, floor_pct=floor_pct, task_id=task_id)
            except ValueError:
                return web.json_response({"status": "error", "error": "startAt 은 ISO8601 형식이어야 합니다."}, status=400)
            except RuntimeError as exc:
                return web.json_response({"status": "error", "error": str(exc)}, status=403)
            await _broadcast_automation_update("burn")
            return web.json_response({"status": "ok", "scheduled": entry})
        if not burn_runner.is_burn_enabled():
            return web.json_response({"status": "error", "error": "토큰 버닝 기능이 비활성화되어 있습니다."}, status=403)
        started = burn_runner.start_burn_drain(
            bot=None, chat_id=0, send_to_chat=_notify_web_chat, vault_log=vault_log,
            model=model, floor_pct=floor_pct, task_id=task_id,
        )
        if not started:
            return web.json_response({"status": "error", "error": "이미 드레인이 실행 중입니다."}, status=409)
        return web.json_response({"status": "ok", "message": "토큰 버닝 드레인을 시작했습니다."})

    async def _run_and_notify() -> None:
        try:
            await burn_runner.run_auto_burn_pipeline(
                bot=None,
                chat_id=0,
                send_to_chat=_notify_web_chat,
                force=True,
                task_id=task_id,
                vault_log=vault_log,
            )
        finally:
            await _broadcast_automation_update("burn")

    asyncio.create_task(_run_and_notify())
    return web.json_response({"status": "ok", "message": "토큰 버닝 실행을 시작했습니다."})
