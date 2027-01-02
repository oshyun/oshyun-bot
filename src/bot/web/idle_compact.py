"""idle_compact — 마스터·전문가 에이전트 유휴 시 자동 컨텍스트 compact 백그라운드 모듈.

사용자가 일정 시간(기본 600초=10분) 이상 인터랙션이 없을 때, 각 에이전트 방
(`__core__`, `__expert_*__`, `__custom_*__`)의 활성 AGY 대화 세션에 대해
`agy conversations compact --yes <session_id>` 를 백그라운드로 1회 실행한다.

보장 사항:
1. 작업 중인 세션 방해 금지: 방이 실행 중이거나 대기열에 턴이 있으면 건너뛴다.
   또한 방 단위 락(`_get_room_queue_lock`) 내부에서 double-check 후 실행한다.
2. 사용자 요청 최우선 선점: compact 수행 도중 사용자가 해당 방에 새 턴을
   요청하면 진행 중인 compact 태스크/서브프로세스를 즉시 취소·종료한다.
3. 중복 실행 방지: `(room_id, session_id)`별로 마지막으로 compact 된 활동 시각
   (`compactedActivityTs`)을 디스크(`IDLE_COMPACT_STATE_FILE`)에 영속화하여,
   마지막 활동 이후 1회만 compact 를 실행한다.
4. 활동 시 타이머 리셋: 새 요청 적재 시 및 턴 완료 시 `record_room_activity()`로
   활동 시각을 갱신하여 타이머를 리셋한다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
import signal
import threading
import time
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.core.bot_logger import logger
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import IDLE_COMPACT_STATE_FILE
from bot.engine.agent_engine import get_last_activity, get_session
from bot.engine.agy_wrapper import _clean_agy_env, _resolve_agy_cmd
from bot.web.room_queue import _get_room_queue_lock, is_room_busy
from bot.web.runtime_state import (
    _get_mod_attr,
    _room_last_turn_times,
    _room_live_snapshots,
    _room_session_ids,
    is_shutting_down,
)


def _env_float(key: str, default: float) -> float:
    try:
        raw = os.getenv(key, "").strip()
        return float(raw) if raw else default
    except ValueError:
        return default


DEFAULT_IDLE_COMPACT_SECONDS = 600.0
DEFAULT_IDLE_COMPACT_INTERVAL = 30.0
DEFAULT_IDLE_COMPACT_TIMEOUT = 60.0
DEFAULT_FAILURE_BACKOFF_SECONDS = 600.0

_state_lock = threading.Lock()
_active_compact_tasks: dict[str, asyncio.Task[Any]] = {}
_active_compact_procs: dict[str, asyncio.subprocess.Process] = {}
_failure_cooldowns: dict[str, float] = {}


def _get_state_file() -> str:
    return _get_mod_attr("IDLE_COMPACT_STATE_FILE", IDLE_COMPACT_STATE_FILE)


def _load_compact_state() -> dict[str, dict[str, Any]]:
    with _state_lock:
        raw = read_json(_get_state_file(), {}, expect_type=dict)
        return dict(raw) if isinstance(raw, dict) else {}


def _save_compact_record(room_id: str, session_id: str, activity_ts: float, now_ts: float) -> None:
    with _state_lock:
        state_file = _get_state_file()
        data = read_json(state_file, {}, expect_type=dict)
        if not isinstance(data, dict):
            data = {}
        data[room_id] = {
            "sessionId": session_id,
            "compactedActivityTs": float(activity_ts),
            "compactedAt": float(now_ts),
        }
        write_json_atomic(state_file, data)


def _parse_ts(val: Any) -> float:
    """초/밀리초/ISO 문자열 타임스탬프를 초 단위 float 로 정규화한다."""
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        f = float(val)
        return f / 1000.0 if f > 1e12 else f
    try:
        f = float(str(val).strip())
        return f / 1000.0 if f > 1e12 else f
    except ValueError:
        pass
    try:
        s = str(val).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def record_room_activity(room_id: str | None, ts: float | None = None) -> float:
    """방의 마지막 활동 시각을 갱신하고 실패 백오프를 초기화한다."""
    room_key = str(room_id or "__default__").strip() or "__default__"
    now_ts = float(ts) if ts is not None else time.time()
    _room_last_turn_times[room_key] = now_ts
    _failure_cooldowns.pop(room_key, None)
    return now_ts


def is_agent_room_busy(room_id: str) -> bool:
    """에이전트 방이 실행 중이거나 대기열·스냅샷이 활성 상태인지 확인한다."""
    if is_room_busy(room_id):
        return True
    if _room_live_snapshots.get(room_id):
        return True
    return False


def _kill_process_group(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def cancel_idle_compact_for_room(room_id: str | None) -> bool:
    """사용자 요청 도착 시 해당 방에서 진행 중인 idle compact 를 즉시 취소·종료한다."""
    room_key = str(room_id or "__default__").strip() or "__default__"
    cancelled = False

    proc = _active_compact_procs.pop(room_key, None)
    if proc is not None and proc.returncode is None:
        _kill_process_group(proc)
        cancelled = True

    task = _active_compact_tasks.get(room_key)
    if task is not None and not task.done():
        task.cancel()
        cancelled = True

    if cancelled:
        logger.info("[idle_compact] 사용자 요청 도착 — 방(%s)의 진행 중 자동 compact 즉시 취소", room_key)
    return cancelled


def resolve_agent_session_id(room_id: str) -> str | None:
    """에이전트 방의 현재 유효한 AGY session_id 를 조회한다."""
    sid = str(_room_session_ids.get(room_id) or "").strip()
    if sid and chat_db.is_valid_session_id(sid, room_id):
        return sid

    cfg = agent_configs.get_agent_config(room_id) or {}
    ns = str(cfg.get("sessionNamespace") or "").strip()
    if ns:
        ns_sid = str(get_session(ns=ns) or "").strip()
        if ns_sid and chat_db.is_valid_session_id(ns_sid, room_id):
            return ns_sid

    room_rec = chat_db.get_room(room_id) or {}
    db_sid = str(room_rec.get("sessionId") or "").strip()
    if db_sid and chat_db.is_valid_session_id(db_sid, room_id):
        return db_sid

    return None


def resolve_room_last_activity(room_id: str) -> float:
    """에이전트 방의 마지막 활동 시각(초 단위 epoch)을 조회한다."""
    mem_ts = _room_last_turn_times.get(room_id)
    if isinstance(mem_ts, (int, float)) and mem_ts > 0:
        return float(mem_ts)

    cfg = agent_configs.get_agent_config(room_id) or {}
    ns = str(cfg.get("sessionNamespace") or "").strip()
    if ns:
        ns_ts = get_last_activity(ns=ns)
        if isinstance(ns_ts, (int, float)) and ns_ts > 0:
            return float(ns_ts)

    room_rec = chat_db.get_room(room_id) or {}
    for key in ("updatedAt", "runUpdatedAt", "lastMessageAt", "createdAt"):
        parsed = _parse_ts(room_rec.get(key))
        if parsed > 0:
            return parsed

    return 0.0


async def run_agy_conversation_compact(
    session_id: str,
    *,
    room_id: str,
    timeout: float = DEFAULT_IDLE_COMPACT_TIMEOUT,
) -> tuple[bool, str]:
    """`agy conversations compact --yes <session_id>` 를 비동기 서브프로세스로 실행한다."""
    agy_cmd = _resolve_agy_cmd()
    cmd = [agy_cmd, "conversations", "compact", "--yes", session_id]
    env = _clean_agy_env()
    env.pop("PYTHONPATH", None)

    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        _active_compact_procs[room_id] = proc
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        out_txt = (stdout_b or b"").decode("utf-8", errors="replace").strip()
        err_txt = (stderr_b or b"").decode("utf-8", errors="replace").strip()
        if proc.returncode == 0:
            return True, out_txt or "ok"
        return False, err_txt or out_txt or f"exit_code={proc.returncode}"
    except asyncio.TimeoutError:
        _kill_process_group(proc)
        return False, f"timeout({timeout}s)"
    except asyncio.CancelledError:
        _kill_process_group(proc)
        raise
    except FileNotFoundError:
        return False, f"agy_not_found({agy_cmd})"
    except Exception as exc:
        _kill_process_group(proc)
        return False, str(exc)
    finally:
        if _active_compact_procs.get(room_id) is proc:
            _active_compact_procs.pop(room_id, None)


def _needs_compact(
    room_id: str,
    session_id: str,
    last_activity: float,
    now_ts: float,
    idle_seconds: float,
    state: dict[str, dict[str, Any]],
) -> bool:
    if not session_id or last_activity <= 0:
        return False
    if (now_ts - last_activity) < idle_seconds:
        return False
    prev = state.get(room_id)
    if isinstance(prev, dict):
        prev_sid = str(prev.get("sessionId") or "").strip()
        prev_ts = float(prev.get("compactedActivityTs") or 0.0)
        if prev_sid == session_id and prev_ts >= last_activity:
            return False
    return True


async def compact_idle_agent_sessions_once(
    *,
    now: float | None = None,
    idle_seconds: float | None = None,
    timeout: float | None = None,
    failure_backoff: float = DEFAULT_FAILURE_BACKOFF_SECONDS,
) -> list[dict[str, Any]]:
    """유휴 임계치(기본 600초)를 넘긴 에이전트 방들의 컨텍스트 compact 를 1회 스윕한다."""
    if is_shutting_down():
        return []

    threshold = float(idle_seconds) if idle_seconds is not None else _env_float("IDLE_COMPACT_SECONDS", DEFAULT_IDLE_COMPACT_SECONDS)
    cmd_timeout = float(timeout) if timeout is not None else _env_float("IDLE_COMPACT_TIMEOUT", DEFAULT_IDLE_COMPACT_TIMEOUT)
    now_ts = float(now) if now is not None else time.time()

    room_ids = agent_configs.get_orchestrator_room_ids()
    state = _load_compact_state()
    compact_runner = _get_mod_attr("run_agy_conversation_compact", run_agy_conversation_compact)
    results: list[dict[str, Any]] = []
    seen_sessions: set[str] = set()

    for room_id in room_ids:
        if is_shutting_down():
            break
        if is_agent_room_busy(room_id):
            continue

        cooldown_until = _failure_cooldowns.get(room_id, 0.0)
        if cooldown_until > now_ts:
            continue

        lock = _get_room_queue_lock(room_id)
        if lock.locked():
            continue

        session_id = resolve_agent_session_id(room_id)
        if not session_id or session_id in seen_sessions:
            continue

        last_activity = resolve_room_last_activity(room_id)
        if not _needs_compact(room_id, session_id, last_activity, now_ts, threshold, state):
            continue

        async with lock:
            # 락 획득 후 재검증: 그 사이 새 턴이 들어왔거나 실행 중이면 즉시 양보
            if is_shutting_down() or is_agent_room_busy(room_id):
                continue

            cur_session_id = resolve_agent_session_id(room_id)
            cur_last_activity = resolve_room_last_activity(room_id)
            cur_now = float(now) if now is not None else time.time()
            cur_state = _load_compact_state()
            if not cur_session_id or cur_session_id in seen_sessions:
                continue
            if not _needs_compact(room_id, cur_session_id, cur_last_activity, cur_now, threshold, cur_state):
                continue

            seen_sessions.add(cur_session_id)
            compact_task = asyncio.create_task(
                compact_runner(cur_session_id, room_id=room_id, timeout=cmd_timeout)
            )
            _active_compact_tasks[room_id] = compact_task
            try:
                ok, detail = await compact_task
            except asyncio.CancelledError:
                if not compact_task.done():
                    compact_task.cancel()
                    try:
                        await compact_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if is_shutting_down():
                    raise
                logger.info("[idle_compact] 에이전트(%s) compact 태스크 취소됨", room_id)
                continue
            finally:
                if _active_compact_tasks.get(room_id) is compact_task:
                    _active_compact_tasks.pop(room_id, None)

            if ok:
                _save_compact_record(room_id, cur_session_id, cur_last_activity, cur_now)
                state[room_id] = {
                    "sessionId": cur_session_id,
                    "compactedActivityTs": cur_last_activity,
                    "compactedAt": cur_now,
                }
                _failure_cooldowns.pop(room_id, None)
                idle_elapsed = max(0.0, cur_now - cur_last_activity)
                logger.info(
                    "[idle_compact] 에이전트(%s) 세션(%s) 유휴 %.0fs 경과 — 자동 compact 완료",
                    room_id,
                    cur_session_id,
                    idle_elapsed,
                )
                results.append({
                    "roomId": room_id,
                    "sessionId": cur_session_id,
                    "ok": True,
                    "idleSeconds": idle_elapsed,
                })
            else:
                _failure_cooldowns[room_id] = cur_now + failure_backoff
                logger.warning(
                    "[idle_compact] 에이전트(%s) 세션(%s) 자동 compact 실패(%.0fs 백오프): %s",
                    room_id,
                    cur_session_id,
                    failure_backoff,
                    detail,
                )
                results.append({
                    "roomId": room_id,
                    "sessionId": cur_session_id,
                    "ok": False,
                    "error": detail,
                })

    return results


async def run_idle_compact_loop(
    *,
    interval: float | None = None,
    idle_seconds: float | None = None,
) -> None:
    """에이전트 유휴 상태(기본 600초)를 주기적으로 감시해 자동 compact 를 수행하는 루프."""
    poll_interval = max(
        5.0,
        float(interval) if interval is not None else _env_float("IDLE_COMPACT_INTERVAL", DEFAULT_IDLE_COMPACT_INTERVAL),
    )
    threshold = float(idle_seconds) if idle_seconds is not None else _env_float("IDLE_COMPACT_SECONDS", DEFAULT_IDLE_COMPACT_SECONDS)
    logger.info(
        "[idle_compact] 에이전트 유휴 자동 compact 루프 시작 (임계치=%.0fs, 주기=%.0fs)",
        threshold,
        poll_interval,
    )
    while not is_shutting_down():
        try:
            await asyncio.sleep(poll_interval)
            if is_shutting_down():
                return
            await compact_idle_agent_sessions_once(idle_seconds=threshold)
        except asyncio.CancelledError:
            logger.info("[idle_compact] 에이전트 유휴 자동 compact 루프 종료")
            return
        except Exception as exc:
            logger.warning("[idle_compact] 루프 순회 오류(계속 진행): %s", exc)
