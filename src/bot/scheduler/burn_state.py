"""burn_state — 토큰 버닝 원자적 POSIX 락, 영속 상태/이력 관리 및 자율 과제 생성."""

from __future__ import annotations

import datetime
import json
import logging
import os
import time
import uuid
from typing import Any

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import BURN_LOCK_FILE, BURN_STATE_FILE
from bot.engine.agent_engine import detached_pid_alive

logger = logging.getLogger("oshyun-bot.burn_runner")

# 토큰 버닝 기본 제한시간: 1시간 (3600초) · 기본 모델(상위 모델 고정)
DEFAULT_BURN_TIMEOUT = int(os.getenv("BURN_TIMEOUT", "3600"))
DEFAULT_BURN_MODEL = os.getenv("BURN_MODEL", "gemini-4-neon")

# 원자적 실행 락 기본 TTL (기본 버닝 타임아웃 + 10분 여유) 및 손상 락 회수 유예(초)
BURN_LOCK_MAX_TTL = int(os.getenv("BURN_LOCK_MAX_TTL", str(max(DEFAULT_BURN_TIMEOUT + 600, 4200))))
_CORRUPT_LOCK_GRACE_SEC = 5.0
_FALSY = frozenset({"0", "false", "off", "no"})


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _write_exclusive_json(path: str, payload: dict[str, Any]) -> None:
    """POSIX O_CREAT|O_EXCL 로 배타적 생성 후 JSON을 fsync까지 기록한다."""
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)


def _get_burn_state() -> dict[str, Any]:
    return read_json(
        BURN_STATE_FILE,
        {"last_burned_cycle": None, "last_run_at": None, "active_job": None, "history": []},
        expect_type=dict,
    )


def _save_burn_state(state: dict[str, Any]) -> None:
    write_json_atomic(BURN_STATE_FILE, state, indent=2)


def _is_pid_alive(pid: Any) -> bool:
    """PID가 현재 OS에서 살아있는 프로세스인지 판별한다."""
    try:
        p = int(pid)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    try:
        os.kill(p, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _read_lock_file(lock_file: str) -> dict[str, Any] | None:
    try:
        with open(lock_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _is_lock_stale(
    lock_file: str,
    info: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
    max_ttl: int = BURN_LOCK_MAX_TTL,
) -> tuple[bool, str]:
    """기존 락 파일이 회수 가능한 stale 상태인지 판정한다."""
    now = time.time() if now_ts is None else now_ts
    if not isinstance(info, dict):
        try:
            mtime = os.path.getmtime(lock_file)
            if now - mtime < _CORRUPT_LOCK_GRACE_SEC:
                return False, "initializing"
        except FileNotFoundError:
            return True, "missing"
        return True, "corrupted"

    pid = info.get("pid")
    if not _is_pid_alive(pid):
        return True, f"dead_pid({pid})"

    acquired_at = info.get("acquired_at")
    eff_ttl = int(info.get("max_ttl") or max_ttl)
    if isinstance(acquired_at, (int, float)) and eff_ttl > 0 and (now - float(acquired_at)) >= eff_ttl:
        return True, f"ttl_expired({int(now - float(acquired_at))}s >= {eff_ttl}s)"

    return False, "live"


def _reclaim_stale_lock_atomic(lock_file: str) -> bool:
    """stale 락 파일을 원자적 rename 후 삭제하여 경합 없이 안전 회수한다."""
    stale_tmp = f"{lock_file}.stale.{os.getpid()}.{time.time_ns()}"
    try:
        os.rename(lock_file, stale_tmp)
    except FileNotFoundError:
        return False
    except OSError:
        return False
    _safe_unlink(stale_tmp)
    return True


def get_burn_lock_status(
    *,
    lock_file: str | None = None,
    now_ts: float | None = None,
    max_ttl: int = BURN_LOCK_MAX_TTL,
) -> dict[str, Any]:
    """현재 버닝 원자적 락 상태를 조회한다 (live / stale / unlocked)."""
    path = lock_file or BURN_LOCK_FILE
    if not os.path.exists(path):
        return {"locked": False, "stale": False, "reason": "unlocked"}
    info = _read_lock_file(path)
    stale, reason = _is_lock_stale(path, info, now_ts=now_ts, max_ttl=max_ttl)
    now = time.time() if now_ts is None else now_ts
    age_sec = (
        max(0, int(now - float(info["acquired_at"])))
        if isinstance(info, dict) and isinstance(info.get("acquired_at"), (int, float))
        else None
    )
    return {
        "locked": not stale,
        "stale": stale,
        "reason": reason,
        "owner": info.get("owner") if isinstance(info, dict) else None,
        "pid": info.get("pid") if isinstance(info, dict) else None,
        "session_id": info.get("session_id") if isinstance(info, dict) else None,
        "age_sec": age_sec,
    }


def acquire_burn_lock(
    *,
    owner: str | None = None,
    session_id: str | None = None,
    lock_file: str | None = None,
    max_ttl: int = BURN_LOCK_MAX_TTL,
) -> tuple[bool, dict[str, Any]]:
    """POSIX O_CREAT|O_EXCL 기반 원자적 락을 획득한다.

    - 동시 실행 요청이 몰려도 커널 수준에서 단 1개만 성공한다.
    - 죽은 PID·TTL 만료·손상된 stale 락은 원자적 rename으로 안전 회수 후 재시도한다.
    반환값: (획득여부, 락정보dict)
    """
    path = lock_file or BURN_LOCK_FILE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    owner_id = owner or f"burn-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    now = time.time()
    payload = {
        "owner": owner_id,
        "pid": os.getpid(),
        "session_id": session_id or owner_id,
        "acquired_at": now,
        "acquired_at_iso": _now_iso(),
        "max_ttl": int(max_ttl),
    }

    for _attempt in range(3):
        try:
            _write_exclusive_json(path, payload)
        except FileExistsError:
            existing = _read_lock_file(path)
            stale, stale_reason = _is_lock_stale(path, existing, max_ttl=max_ttl)
            if not stale:
                return False, (existing if isinstance(existing, dict) else {"reason": stale_reason})
            if _reclaim_stale_lock_atomic(path):
                logger.warning("[burn_lock] stale 락 안전 회수 완료: %s (%s)", path, stale_reason)
            continue
        return True, payload

    existing = _read_lock_file(path) or {}
    return False, existing


def refresh_burn_lock(
    owner: str,
    *,
    lock_file: str | None = None,
    max_ttl: int = BURN_LOCK_MAX_TTL,
) -> bool:
    """소유자(owner) 일치 검증 후 원자적 락의 acquired_at(하트비트)을 갱신한다.

    장시간 연속 실행되는 드레인 루프가 TTL 만료로 오인되어 타 프로세스에 회수되는 것을 방지한다.
    """
    path = lock_file or BURN_LOCK_FILE
    if not owner or not os.path.exists(path):
        return False
    info = _read_lock_file(path)
    if not isinstance(info, dict) or info.get("owner") != owner:
        return False
    updated = dict(info)
    updated["acquired_at"] = time.time()
    updated["heartbeat_at_iso"] = _now_iso()
    updated["max_ttl"] = int(max_ttl)
    tmp_path = f"{path}.hb.{os.getpid()}.{time.time_ns()}"
    try:
        _write_exclusive_json(tmp_path, updated)
        latest = _read_lock_file(path)
        if not isinstance(latest, dict) or latest.get("owner") != owner:
            _safe_unlink(tmp_path)
            return False
        os.replace(tmp_path, path)
        return True
    except OSError as exc:
        logger.warning("[burn_lock] 락 하트비트 갱신 실패: %s", exc)
        _safe_unlink(tmp_path)
        return False


def release_burn_lock(owner: str, *, lock_file: str | None = None) -> bool:
    """소유자(owner) 일치 검증 후 원자적 락을 해제한다."""
    path = lock_file or BURN_LOCK_FILE
    if not owner or not os.path.exists(path):
        return False
    info = _read_lock_file(path)
    if not isinstance(info, dict) or info.get("owner") != owner:
        return False
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("[burn_lock] 락 해제 실패: %s", exc)
        return False


def get_active_burn_job() -> dict[str, Any] | None:
    """burn_state.json 에 기록된 현재 실행 중(running) 버닝 작업 상태를 반환한다."""
    job = _get_burn_state().get("active_job")
    if isinstance(job, dict) and job.get("status") == "running":
        return job
    return None


def is_burn_running() -> bool:
    """현재 실행 중인 토큰 버닝 작업(활성 원자적 락 또는 생존 중인 active_job)이 있는지 여부를 반환한다."""
    if get_burn_lock_status().get("locked"):
        return True
    active_job = get_active_burn_job()
    if active_job is None:
        return False
    pid = active_job.get("pid")
    if pid is None:
        return True
    return bool(detached_pid_alive(pid))


def _set_active_burn_job(job: dict[str, Any] | None) -> None:
    state = _get_burn_state()
    state["active_job"] = job
    _save_burn_state(state)


def _append_burn_history(entry: dict[str, Any], *, max_items: int = 20) -> None:
    state = _get_burn_state()
    hist = list(state.get("history") or [])
    hist.append(entry)
    state["history"] = hist[-max_items:]
    _save_burn_state(state)


def is_burn_enabled() -> bool:
    """토큰 버닝 전역 활성 여부 (환경변수 BURN__ENABLED/BURN_ENABLED 또는 burn_state.json enabled)."""
    raw = os.getenv("BURN__ENABLED")
    if raw is None:
        raw = os.getenv("BURN_ENABLED")
    if raw is not None and raw.strip().lower() in _FALSY:
        return False
    return _get_burn_state().get("enabled") is not False


def build_autonomous_burn_task(
    *,
    prompt: str | None = None,
    title: str | None = None,
    workdir_type: str = "repo",
    iteration: int = 1,
) -> dict[str, Any]:
    """실측 기반으로 개선 주제를 자율 선정하는 버닝 작업 명세를 생성한다."""
    clean_wt = workdir_type if workdir_type in ("repo", "vault") else "repo"
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        if clean_wt == "vault":
            clean_prompt = (
                "Obsidian 볼트의 _bot/컨텍스트.md 인박스와 최근 수정 노트를 실측 점검하여 "
                "가장 시급한 지식 정리·링크 복구·구조 개선 1건을 자율 선정해 수행하라."
            )
        else:
            clean_prompt = (
                "현재 코드베이스를 실측 점검하여 가장 가치가 높은 개선 과제 1건을 자율 선정·실행하라.\n"
                "1) 먼저 `PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests` 로 실패·불안정 테스트가 있는지 확인하고 있으면 최우선 수정하라.\n"
                "2) 테스트가 모두 통과하면 `git log -n 10 --oneline`과 비대 모듈(`wc -l`), 예외 처리, 데드코드, 테스트 커버리지 공백을 실측해 주어진 범위·파일 수 가드레일 안에서 가장 효과가 큰 개선을 선정하라.\n"
                "3) 라이트 테마 토큰 준수·shell=True 금지 등 프로젝트 규칙을 지키고, 완료 후 단위 테스트 통과를 검증해 커밋하라."
            )
    clean_title = str(title or "").strip() or (
        f"실측 기반 자율 개선 #{iteration}" if clean_wt == "repo" else f"볼트 자율 정돈 #{iteration}"
    )
    return {
        "id": f"auto-{uuid.uuid4().hex[:6]}",
        "title": clean_title,
        "prompt": clean_prompt,
        "workdir_type": clean_wt,
    }
