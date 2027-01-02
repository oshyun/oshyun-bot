"""burn_drain — 주간 잔여 쿼터 하한선 도달까지 연속 실행하는 드레인 모드 스케줄러."""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any

from bot.core.paths import ROOT_DIR
from bot.engine.agent_engine import get_agy_usage_data
from bot.scheduler.burn_deploy import _SELF_RESTART_TARGETS, _trigger_service_restart
from bot.scheduler.burn_exec import execute_burn_task
from bot.scheduler.burn_quota import (
    WEEKLY_SAFETY_FLOOR_PCT,
    _extract_bucket_pct,
    _sync_quota_cache_file,
)
from bot.scheduler.burn_state import (
    _get_burn_state,
    _now_iso,
    _save_burn_state,
    acquire_burn_lock,
    build_autonomous_burn_task,
    get_active_burn_job,
    is_burn_enabled,
    refresh_burn_lock,
    release_burn_lock,
)

logger = logging.getLogger("oshyun-bot.burn_runner")

DRAIN_MODEL_DEFAULT = "gemini-4-neon"
DRAIN_FLOOR_PCT = WEEKLY_SAFETY_FLOOR_PCT
DRAIN_MIN_FLOOR_PCT = 5
DRAIN_MAX_ITERATIONS = 200
DRAIN_MAX_FAILURES = 3
DRAIN_5H_MIN_PCT = 15
DRAIN_WAIT_SEC = 600
DRAIN_MAX_WAITS = 60

_drain_task: asyncio.Task | None = None


def _mark_drain(**fields: Any) -> None:
    state = _get_burn_state()
    drain = dict(state.get("drain") or {})
    drain.update(fields)
    state["drain"] = drain
    _save_burn_state(state)


def is_drain_running() -> bool:
    return _drain_task is not None and not _drain_task.done()


async def run_burn_drain(
    *,
    bot,
    chat_id: int,
    send_to_chat,
    model: str | None = None,
    floor_pct: int = DRAIN_FLOOR_PCT,
    vault_log=None,
    max_iterations: int = DRAIN_MAX_ITERATIONS,
    prompt: str | None = None,
) -> str:
    """주간 잔여 쿼터가 floor_pct 이하가 되거나 중단 사유가 생길 때까지 자율 개선 작업을 연속 실행한다.

    반환값: 종료 사유 문자열.
    """
    eff_model = model or DRAIN_MODEL_DEFAULT
    floor = max(DRAIN_MIN_FLOOR_PCT, min(50, int(floor_pct)))

    ok_lock, lock_meta = acquire_burn_lock(session_id="burn-drain")
    if not ok_lock:
        return "lock_held"
    drain_lock_owner = str(lock_meta["owner"])

    _mark_drain(
        active=True,
        started_at=_now_iso(),
        finished_at=None,
        floor_pct=floor,
        model=eff_model,
        prompt=prompt,
        iterations=0,
        stopped_reason=None,
    )
    iterations = failures = waits = 0
    reason = "max_iterations"
    pending_restart_target: str | None = None
    try:
        while iterations < max_iterations:
            # 장시간 드레인 중 TTL 만료로 타 프로세스가 락을 회수하지 못하도록 매 반복 하트비트 갱신
            refresh_burn_lock(drain_lock_owner)

            usage, _ = await get_agy_usage_data()
            _sync_quota_cache_file(usage)
            pct = _extract_bucket_pct(usage, weekly=True)
            if pct is None:
                reason = "usage_unavailable"
                break
            _mark_drain(last_pct=pct, iterations=iterations)
            if pct <= floor:
                reason = f"weekly_floor({pct}% <= {floor}%)"
                break

            five_pct = _extract_bucket_pct(usage, weekly=False)
            busy = get_active_burn_job() is not None
            if busy or (five_pct is not None and five_pct < DRAIN_5H_MIN_PCT):
                waits += 1
                if waits > DRAIN_MAX_WAITS:
                    reason = "wait_timeout"
                    break
                await asyncio.sleep(DRAIN_WAIT_SEC if not busy else 60)
                continue

            iterations += 1
            task = build_autonomous_burn_task(prompt=prompt, iteration=iterations)
            ok = False
            res: Any = None
            try:
                res = await execute_burn_task(
                    task,
                    bot=bot,
                    chat_id=chat_id,
                    send_to_chat=send_to_chat,
                    model=eff_model,
                    vault_log=vault_log,
                    lock_owner=drain_lock_owner,
                )
                ok = isinstance(res, dict) and res.get("status") == "completed"
            except Exception:
                logger.exception("[burn_drain] 작업 실행 예외: %s", task.get("id"))
            failures = 0 if ok else failures + 1
            if failures >= DRAIN_MAX_FAILURES:
                reason = "consecutive_failures"
                break

            # 방금 병합된 코드가 자기 프로세스(web/all) 재시작을 요구하면
            # active=True 상태를 유지한 채 락을 먼저 해제하고 분리 재시작하여 재기동 후 자동 이어달리기한다.
            p_restart = res.get("pending_restart") if isinstance(res, dict) else None
            if p_restart in _SELF_RESTART_TARGETS:
                pending_restart_target = str(p_restart)
                reason = f"restart_for_deploy({pending_restart_target})"
                _mark_drain(active=True, iterations=iterations, stopped_reason=reason)
                break
    finally:
        release_burn_lock(drain_lock_owner)
        if not pending_restart_target:
            _mark_drain(active=False, finished_at=_now_iso(), iterations=iterations, stopped_reason=reason)

    if pending_restart_target:
        await _trigger_service_restart(pending_restart_target, repo_root=ROOT_DIR, detached=True)
        return reason

    try:
        await send_to_chat(
            bot,
            chat_id,
            f"🏁 **[토큰 버닝 드레인 종료]** 사유: `{reason}` · 실행 {iterations}회 · 모델 `{eff_model}`",
        )
    except Exception:
        logger.warning("[burn_drain] 종료 알림 전송 실패", exc_info=True)
    return reason


def start_burn_drain(**kwargs: Any) -> bool:
    """드레인 루프를 백그라운드로 기동한다. 비활성화됐거나 이미 실행 중이면 False."""
    global _drain_task
    if not is_burn_enabled() or is_drain_running():
        return False
    _drain_task = asyncio.create_task(run_burn_drain(**kwargs))
    return True


def schedule_burn_drain(
    start_at: str,
    *,
    model: str | None = None,
    floor_pct: int = DRAIN_FLOOR_PCT,
    prompt: str | None = None,
) -> dict[str, Any]:
    """start_at(ISO8601) 시각 이후 스케줄러 루프가 드레인을 자동 기동하도록 예약한다."""
    if not is_burn_enabled():
        raise RuntimeError("토큰 버닝 기능이 비활성화되어 있습니다.")
    datetime.datetime.fromisoformat(start_at)  # 형식 검증(ValueError 전파)
    state = _get_burn_state()
    entry = {
        "start_at": start_at,
        "model": model or DRAIN_MODEL_DEFAULT,
        "floor_pct": int(floor_pct),
        "prompt": prompt,
        "fired": False,
    }
    state["drain_schedule"] = entry
    _save_burn_state(state)
    return entry


async def maybe_start_scheduled_drain(*, bot, chat_id: int, send_to_chat, vault_log=None) -> bool:
    """예약 시각 도래 또는 재시작으로 끊긴 활성 드레인을 감지해 기동한다(매분 호출용)."""
    if not is_burn_enabled() or is_drain_running():
        return False
    state = _get_burn_state()
    sched = state.get("drain_schedule") or {}
    drain = state.get("drain") or {}
    params: dict[str, Any] | None = None

    if sched and not sched.get("fired"):
        try:
            due = datetime.datetime.fromisoformat(str(sched["start_at"]))
            if due.tzinfo is None:
                due = due.astimezone()
        except (KeyError, ValueError):
            return False
        if datetime.datetime.now().astimezone() >= due:
            sched["fired"] = True
            state["drain_schedule"] = sched
            _save_burn_state(state)
            params = sched
    elif drain.get("active"):  # 서버 재시작으로 루프만 끊긴 경우 이어서 재개
        params = drain

    if not params:
        return False
    return start_burn_drain(
        bot=bot,
        chat_id=chat_id,
        send_to_chat=send_to_chat,
        vault_log=vault_log,
        model=params.get("model"),
        floor_pct=params.get("floor_pct", DRAIN_FLOOR_PCT),
        prompt=params.get("prompt"),
    )
