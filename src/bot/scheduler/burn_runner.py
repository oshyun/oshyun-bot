"""burn_runner — 주간 잔여 쿼터 토큰 버닝 개선 실행기.

다음 주간 리셋 시각 기준 남은 시간당 평균 주간 토큰이 1.0%/h 이상이고 안전 하한선(>10%)을
초과할 때(또는 수동 트리거 시) 남은 토큰량에 맞춰 작업 강도(light/medium/heavy)를
자동 조절해 격리된 Git 워크트리에서 개선 작업을 실행하고 결과를 웹 채팅으로 보고한다.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import time
import uuid
from typing import Any

from bot.engine.agent_engine import detached_pid_alive, format_token_usage, get_agy_usage_data, get_engine, get_model, get_supported_efforts, spawn_agent, watch_agent
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import BURN_LOCK_FILE, BURN_STATE_FILE, JOBS_DIR, ROOT_DIR, WORKDIR

logger = logging.getLogger("oshyun-bot.burn_runner")

# 토큰 버닝 기본 제한시간: 1시간 (3600초) · 기본 모델(상위 모델 고정)
DEFAULT_BURN_TIMEOUT = int(os.getenv("BURN_TIMEOUT", "3600"))
DEFAULT_BURN_MODEL = os.getenv("BURN_MODEL", "gemini-4-neon")

# 트리거 및 0% 고갈 방지 안전 기준
MIN_WEEKLY_PCT_PER_HOUR = float(os.getenv("BURN_MIN_PCT_PER_HOUR", "1.0"))
WEEKLY_SAFETY_FLOOR_PCT = int(os.getenv("BURN_WEEKLY_SAFETY_FLOOR_PCT", "10"))
FIVE_HOUR_SAFETY_FLOOR_PCT = int(os.getenv("BURN_5H_SAFETY_FLOOR_PCT", "15"))
# BURN_COOLDOWN_SECONDS 를 명시 지정하면 티어별 동적 쿨다운 대신 해당 값을 사용
_ENV_COOLDOWN_OVERRIDE = os.getenv("BURN_COOLDOWN_SECONDS")
BURN_COOLDOWN_SECONDS = int(_ENV_COOLDOWN_OVERRIDE) if _ENV_COOLDOWN_OVERRIDE is not None else 0

_INTENSITY_CONFIG: dict[str, dict[str, Any]] = {
    "light": {
        "label": "경량 범위(저빈도)",
        "timeout": 600,           # 10분
        "cooldown_seconds": 10800,  # 3시간
        "max_tasks": 1,
        "max_files": 1,
        "scope_directive": (
            "잔여 주간 쿼터 보호를 위한 경량 난이도(light) 범위입니다(모델·에포트는 최상위 품질 유지). "
            "과제 1건·단일 파일(최대 1개 파일) 범위의 저위험 개선(미사용 코드 1곳 정리, 단위 테스트 1건 보강, 문서/주석 보완 등)만 "
            "정확하게 완료·검증·커밋하고 즉시 종료하세요. 다중 파일 수정이나 대규모 탐색·리팩토링은 금지합니다."
        ),
    },
    "medium": {
        "label": "표준 범위(중빈도)",
        "timeout": 1500,          # 25분
        "cooldown_seconds": 5400,  # 1시간 30분
        "max_tasks": 1,
        "max_files": 3,
        "scope_directive": (
            "잔여 주간 쿼터 균형을 고려한 표준 난이도(medium) 범위입니다(모델·에포트는 최상위 품질 유지). "
            "과제 1건·1~3개 파일 범위의 중간 난이도 개선(단위 테스트 확충, 함수 분리, 예외 처리 개선 등)을 "
            "높은 품질로 완료·검증·커밋하세요. 불필요한 전체 코드베이스 전수 탐색은 지양하세요."
        ),
    },
    "heavy": {
        "label": "심층 범위(고빈도)",
        "timeout": DEFAULT_BURN_TIMEOUT,  # 60분
        "cooldown_seconds": 3000,         # 50분 (매시 정각 허용)
        "max_tasks": 2,
        "max_files": 10,
        "scope_directive": (
            "주간 잔여 쿼터가 충분한 심층 난이도(heavy) 범위입니다(모델·에포트 최상위 품질 유지). "
            "다중 파일 구조적 리팩토링, 테스트 커버리지 확충, 정적 감사 등 심층 개선을 수행하고 전체 검증 후 커밋하세요."
        ),
    },
}


def _pick_top_effort(supported_efforts: tuple[str, ...] | list[str] | None) -> str:
    """low/medium 강도를 사용하지 않고 모델이 지원하는 최상위 강도(high/max 등)를 반환한다."""
    if not supported_efforts:
        return "high"
    return list(supported_efforts)[-1]


def compute_burn_profile(
    weekly_pct: float | int | None,
    *,
    five_h_pct: float | int | None = None,
    pct_per_hour: float | None = None,
    supported_efforts: tuple[str, ...] | list[str] | None = None,
    default_timeout: int = DEFAULT_BURN_TIMEOUT,
) -> dict[str, Any]:
    """남은 주간/5시간 쿼터와 시간당 잔여율을 바탕으로 작업 범위·난이도·쿨다운 프로필을 산출한다.

    모델과 에포트는 low/medium으로 하향하지 않고 항상 최상위 품질을 유지하며,
    작업 범위(파일 수·과제 수)·난이도(light/medium/heavy)·타임아웃·실행 빈도(쿨다운)로 토큰 소모량을 조절한다.
    """
    if weekly_pct is None:
        tier = "light"
    else:
        w = float(weekly_pct)
        f5 = float(five_h_pct) if five_h_pct is not None else 100.0
        pph = float(pct_per_hour) if pct_per_hour is not None else 2.0

        if w <= WEEKLY_SAFETY_FLOOR_PCT + 15 or f5 < 35.0 or pph < 1.5:
            tier = "light"
        elif w <= WEEKLY_SAFETY_FLOOR_PCT + 40 or f5 < 60.0 or pph < 3.0:
            tier = "medium"
        else:
            tier = "heavy"

    cfg = _INTENSITY_CONFIG[tier]
    effort = _pick_top_effort(supported_efforts)
    base_timeout = int(cfg["timeout"])
    timeout = min(int(default_timeout), base_timeout) if default_timeout > 0 else base_timeout
    cooldown_sec = BURN_COOLDOWN_SECONDS if BURN_COOLDOWN_SECONDS > 0 else int(cfg["cooldown_seconds"])
    return {
        "intensity": tier,
        "label": cfg["label"],
        "model": DEFAULT_BURN_MODEL,
        "effort": effort,
        "timeout": timeout,
        "cooldown_seconds": cooldown_sec,
        "max_tasks": int(cfg["max_tasks"]),
        "max_files": int(cfg["max_files"]),
        "scope_directive": cfg["scope_directive"],
        "safety_floor_pct": WEEKLY_SAFETY_FLOOR_PCT,
    }


def _extract_quota_snapshot(
    usage_data: dict[str, Any] | None,
    *,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """AGY 사용량 데이터에서 대상 그룹의 주간/5시간 잔여율과 리셋 남은 시간을 추출한다."""
    if not usage_data:
        return {}
    groups = usage_data.get("command", {}).get("data", {}).get("groups", [])
    if not groups:
        return {}

    target_group = next((g for g in groups if "gemini" in g.get("name", "").lower()), None) or groups[0]
    weekly_bucket = None
    five_hour_bucket = None
    for b in target_group.get("buckets", []):
        w = str(b.get("window", "")).lower()
        b_name = str(b.get("name", "")).lower()
        if "weekly" in w or "weekly" in b_name:
            weekly_bucket = b
        elif ("5h" in w or "five hour" in b_name) and not b.get("disabled"):
            five_hour_bucket = b

    snap: dict[str, Any] = {"group_name": target_group.get("name")}
    if weekly_bucket:
        frac = weekly_bucket.get("remaining_fraction")
        if frac is not None:
            snap["weekly_pct"] = int(round(float(frac) * 100))
        reset_raw = weekly_bucket.get("reset_time")
        if reset_raw:
            snap["reset_time"] = reset_raw
            try:
                reset_dt = datetime.datetime.fromisoformat(str(reset_raw).replace("Z", "+00:00"))
                if reset_dt.tzinfo is None:
                    reset_dt = reset_dt.replace(tzinfo=datetime.timezone.utc)
                now = now_utc or datetime.datetime.now(datetime.timezone.utc)
                diff_sec = (reset_dt - now).total_seconds()
                snap["diff_sec"] = diff_sec
                snap["hours_left"] = diff_sec / 3600.0
                if diff_sec > 0 and "weekly_pct" in snap:
                    snap["pct_per_hour"] = round(snap["weekly_pct"] / snap["hours_left"], 2)
            except Exception as exc:
                snap["reset_parse_error"] = str(exc)

    if five_hour_bucket:
        frac5 = five_hour_bucket.get("remaining_fraction")
        if frac5 is not None:
            snap["5h_pct"] = int(round(float(frac5) * 100))
    return snap


def _get_burn_state() -> dict[str, Any]:
    return read_json(
        BURN_STATE_FILE,
        {"last_burned_cycle": None, "last_run_at": None, "active_job": None, "history": []},
        expect_type=dict,
    )


def _save_burn_state(state: dict[str, Any]) -> None:
    write_json_atomic(BURN_STATE_FILE, state, indent=2)


# 원자적 실행 락 기본 TTL (기본 버닝 타임아웃 + 10분 여유) 및 손상 락 회수 유예(초)
BURN_LOCK_MAX_TTL = int(os.getenv("BURN_LOCK_MAX_TTL", str(max(DEFAULT_BURN_TIMEOUT + 600, 4200))))
_CORRUPT_LOCK_GRACE_SEC = 5.0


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
    try:
        os.unlink(stale_tmp)
    except OSError:
        pass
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
        "acquired_at_iso": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "max_ttl": int(max_ttl),
    }

    for _attempt in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            existing = _read_lock_file(path)
            stale, stale_reason = _is_lock_stale(path, existing, max_ttl=max_ttl)
            if not stale:
                return False, (existing if isinstance(existing, dict) else {"reason": stale_reason})
            if _reclaim_stale_lock_atomic(path):
                logger.warning("[burn_lock] stale 락 안전 회수 완료: %s (%s)", path, stale_reason)
            continue

        try:
            raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        return True, payload

    existing = _read_lock_file(path) or {}
    return False, existing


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
    """현재 실행 중인 토큰 버닝 작업(active_job 또는 활성 원자적 락)이 있는지 여부를 반환한다."""
    if get_active_burn_job() is not None:
        return True
    return bool(get_burn_lock_status().get("locked"))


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


def build_autonomous_burn_task(
    *,
    prompt: str | None = None,
    title: str | None = None,
    workdir_type: str = "repo",
    iteration: int = 1,
) -> dict[str, Any]:
    """burn_todo.json 없이 실측 기반으로 개선 주제를 자율 선정하는 버닝 작업 명세를 생성한다."""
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


_FALSY = frozenset({"0", "false", "off", "no"})


def is_burn_enabled() -> bool:
    """토큰 버닝 전역 활성 여부 (환경변수 BURN__ENABLED/BURN_ENABLED 또는 burn_state.json enabled)."""
    raw = os.getenv("BURN__ENABLED")
    if raw is None:
        raw = os.getenv("BURN_ENABLED")
    if raw is not None and raw.strip().lower() in _FALSY:
        return False
    return _get_burn_state().get("enabled") is not False


def evaluate_burn_condition(
    usage_data: dict[str, Any] | None,
    *,
    force: bool = False,
    now_utc: datetime.datetime | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """AGY 쿼터 상태를 분석하여 토큰 버닝 실행 조건 충족 여부를 판정한다.

    트리거 기준:
    1) 다음 주간 리셋 시각까지 남은 시간당 평균 주간 토큰 >= 1.0%/h (새벽 시간대 제한 없음)
    2) 주간 잔여 쿼터 > 안전 하한선(10%) 및 5시간 한도 >= 15% (0% 고갈 방지)
    3) 진행 중인 버닝 작업이 없고 직전 실행 쿨다운 경과

    반환값: (should_burn, reason, meta)
    """
    if not is_burn_enabled():
        return False, "토큰 버닝 기능이 비활성화되어 있습니다.", {}

    if force:
        return True, "사용자 수동 강제 실행", {}

    if not usage_data:
        return False, "AGY 사용량 데이터가 없습니다.", {}

    snap = _extract_quota_snapshot(usage_data, now_utc=now_utc)
    if not snap:
        return False, "쿼터 그룹 정보를 찾을 수 없습니다.", {}

    if "weekly_pct" not in snap:
        return False, "주간 한도 버킷을 찾을 수 없습니다.", {}

    reset_raw = snap.get("reset_time")
    if not reset_raw:
        return False, "리셋 시간 정보가 없습니다.", {}

    if "reset_parse_error" in snap:
        return False, f"리셋 시간 파싱 실패: {snap['reset_parse_error']}", {}

    weekly_pct: int = snap["weekly_pct"]
    diff_sec: float = snap["diff_sec"]
    hours_left: float = snap["hours_left"]
    five_h_pct: int | None = snap.get("5h_pct")

    meta: dict[str, Any] = {
        "group_name": snap.get("group_name"),
        "weekly_pct": weekly_pct,
        "hours_left": hours_left,
        "reset_time": reset_raw,
    }
    if five_h_pct is not None:
        meta["5h_pct"] = five_h_pct

    # 1. 리셋 시간 검사
    if diff_sec <= 0:
        return False, "이미 리셋 시각이 지났습니다.", meta

    pct_per_hour = weekly_pct / hours_left
    meta["pct_per_hour"] = round(pct_per_hour, 2)

    # 2. 주간 잔여 안전 하한선 검사 (0% 고갈 방지)
    if weekly_pct <= WEEKLY_SAFETY_FLOOR_PCT:
        return (
            False,
            f"주간 잔여 쿼터가 {weekly_pct}%로 안전 하한선({WEEKLY_SAFETY_FLOOR_PCT}%) 이하라 0% 고갈 방지를 위해 보류합니다.",
            meta,
        )

    # 3. 남은 시간당 평균 주간 토큰 검사 (>= 1.0%/h)
    if pct_per_hour < MIN_WEEKLY_PCT_PER_HOUR:
        return (
            False,
            f"남은 시간당 평균 주간 토큰이 {pct_per_hour:.2f}%/h (잔여 {weekly_pct}% / {hours_left:.1f}h)로 기준({MIN_WEEKLY_PCT_PER_HOUR:.1f}%/h 이상) 미만입니다.",
            meta,
        )

    # 4. 5시간 한도 버퍼 검사 (최소 15% 이상 확보)
    if five_h_pct is not None and five_h_pct < FIVE_HOUR_SAFETY_FLOOR_PCT:
        return (
            False,
            f"5시간 한도 잔여율이 {five_h_pct}%로 부족하여 봇 기본 동작을 위해 보류합니다.",
            meta,
        )

    # 5. 진행 중 작업 및 티어별 동적 쿨다운 검사 (잔여량이 적을수록 실행 빈도 자동 감소)
    if is_burn_running():
        return False, "이미 실행 중인 토큰 버닝 작업이 있습니다.", meta

    profile = compute_burn_profile(
        weekly_pct,
        five_h_pct=five_h_pct,
        pct_per_hour=pct_per_hour,
    )
    meta["intensity"] = profile["intensity"]
    meta["intensity_label"] = profile["label"]
    meta["recommended_model"] = profile["model"]
    meta["recommended_effort"] = profile["effort"]
    meta["recommended_timeout"] = profile["timeout"]
    meta["cooldown_seconds"] = profile["cooldown_seconds"]
    meta["max_tasks"] = profile["max_tasks"]
    meta["max_files"] = profile["max_files"]

    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    state = _get_burn_state()
    last_run_raw = state.get("last_run_at")
    cooldown_sec = int(profile["cooldown_seconds"])
    if last_run_raw and cooldown_sec > 0:
        try:
            last_dt = datetime.datetime.fromisoformat(str(last_run_raw).strip().replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=datetime.timezone.utc)
            elapsed = (now - last_dt.astimezone(datetime.timezone.utc)).total_seconds()
            if 0 <= elapsed < cooldown_sec:
                remain_min = max(1, int((cooldown_sec - elapsed + 59) // 60))
                return (
                    False,
                    f"직전 버닝 실행 후 동적 쿨다운({cooldown_sec // 60}분 · {profile['label']}) 중입니다 (약 {remain_min}분 후 재점검).",
                    meta,
                )
        except Exception:
            pass

    return (
        True,
        f"남은 시간당 평균 {pct_per_hour:.2f}%/h (잔여 {weekly_pct}% / {hours_left:.1f}h) · {profile['label']} (최대 {profile['max_files']}파일 · 쿨다운 {cooldown_sec // 60}분) 조건 충족!",
        meta,
    )


DEFAULT_QUOTA_CACHE_FILE = os.path.expanduser("~/.cache/agy_quota_cache.json")
QUOTA_CACHE_TTL_SECONDS = 300


def _sync_quota_cache_file(
    usage_data: dict[str, Any] | None,
    *,
    cache_file: str = DEFAULT_QUOTA_CACHE_FILE,
) -> bool:
    """AGY 사용량 응답을 ~/.cache/agy_quota_cache.json 에 원자적으로 동기화한다."""
    if not isinstance(usage_data, dict):
        return False
    groups = usage_data.get("command", {}).get("data", {}).get("groups", [])
    if not groups:
        return False
    result: dict[str, Any] = {}
    has_reset_time = False
    for g in groups:
        g_name = g.get("name", "Unknown")
        buckets: dict[str, Any] = {}
        for b in g.get("buckets", []):
            b_name = b.get("name", b.get("id", "bucket"))
            frac = b.get("remaining_fraction", 1.0)
            rt = b.get("reset_time") or ""
            if rt:
                has_reset_time = True
            buckets[b_name] = {
                "pct": round(float(frac) * 100, 1),
                "window": b.get("window", ""),
                "reset_time": rt,
            }
        result[g_name] = buckets
    if not result or not has_reset_time:
        return False
    try:
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        payload = {
            "timestamp": time.time(),
            "cached_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "ttl": QUOTA_CACHE_TTL_SECONDS,
            "data": result,
        }
        write_json_atomic(cache_file, payload, indent=2)
        return True
    except Exception as exc:
        logger.warning("[burn_runner] 쿼터 캐시 동기화 실패: %s", exc)
        return False


def _detect_restart_target(changed_files: list[str]) -> str | None:
    """변경된 파일 목록을 분석해 필요한 서비스 재시작 대상을 결정한다."""
    if not changed_files:
        return None
    if any(
        f.endswith(("acp_daemon.py", "agy_acp.py")) or "/acp_daemon.py" in f or "/agy_acp.py" in f
        for f in changed_files
    ):
        return "all"
    needs_cal = any("calendar_sync" in f or "gcal" in f for f in changed_files)
    needs_web = any(
        f.startswith("src/bot/") and not f.startswith("src/bot/google/")
        for f in changed_files
    )
    if needs_web:
        return "web"
    if needs_cal:
        return "cal"
    return None


async def _run_exec(cmd: list[str], *, cwd: str | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    return (
        int(proc.returncode or 0),
        out.decode("utf-8", "replace").strip(),
        err.decode("utf-8", "replace").strip(),
    )


async def _finalize_and_deploy_repo_worktree(
    *,
    title: str,
    branch_name: str,
    wt_path: str,
    repo_root: str = ROOT_DIR,
) -> dict[str, Any]:
    """완료된 워크트리 변경을 main에 병합, 워크트리 제거, origin/main 푸시 및 서비스 재시작/OTA 배포까지 완결한다."""
    info: dict[str, Any] = {
        "merged": False,
        "pushed": False,
        "restarted": None,
        "ota_published": False,
        "worktree_removed": False,
        "changed_files": [],
        "error": None,
    }

    rc_cnt, cnt_out, _ = await _run_exec(["git", "-C", wt_path, "rev-list", "--count", "main..HEAD"])
    ahead = int(cnt_out) if rc_cnt == 0 and cnt_out.isdigit() else 0
    if ahead == 0:
        # 변경 커밋이 없으면 빈 워크트리/브랜치만 정리
        rc_rm, _, _ = await _run_exec(["git", "-C", repo_root, "worktree", "remove", "--force", wt_path])
        await _run_exec(["git", "-C", repo_root, "branch", "-D", branch_name])
        info["worktree_removed"] = rc_rm == 0
        return info

    _, files_out, _ = await _run_exec(["git", "-C", wt_path, "diff", "--name-only", "main..HEAD"])
    changed_files = [ln.strip() for ln in files_out.splitlines() if ln.strip()]
    info["changed_files"] = changed_files

    # android/ 변경 시 OTA APK 자동 빌드·동기화 검증 및 버전 커밋
    if any(f.startswith("android/") for f in changed_files):
        pub_script = os.path.join(wt_path, "scripts", "publish_apk.sh")
        chk_script = os.path.join(wt_path, "scripts", "check_ota_sync.sh")
        if os.path.exists(pub_script):
            rc_pub, _, err_pub = await _run_exec(
                [pub_script, "--bump", "patch", "--notes", f"auto-burn: {title}"],
                cwd=wt_path,
            )
            if rc_pub != 0:
                info["error"] = f"OTA APK 배포 실패: {err_pub[:200]}"
                return info
            if os.path.exists(chk_script):
                rc_chk, _, err_chk = await _run_exec([chk_script], cwd=wt_path)
                if rc_chk != 0:
                    info["error"] = f"OTA 정합성 검증 실패: {err_chk[:200]}"
                    return info
            # version.properties 변경분 커밋
            _, st_out, _ = await _run_exec(["git", "-C", wt_path, "status", "--porcelain", "android/version.properties"])
            if st_out:
                await _run_exec(["git", "-C", wt_path, "add", "android/version.properties"])
                await _run_exec(["git", "-C", wt_path, "commit", "-m", f"chore(android): auto-burn OTA 버전 반영 ({title})"])
            info["ota_published"] = True

    # main 병합 (충돌 시 main 보호를 위해 즉시 merge --abort)
    rc_merge, _, err_merge = await _run_exec(["git", "-C", repo_root, "merge", "--no-edit", branch_name])
    if rc_merge != 0:
        await _run_exec(["git", "-C", repo_root, "merge", "--abort"])
        info["error"] = f"main 병합 충돌/실패: {err_merge[:200]}"
        return info
    info["merged"] = True

    # 워크트리 및 머지된 브랜치 정리
    rc_rm, _, _ = await _run_exec(["git", "-C", repo_root, "worktree", "remove", "--force", wt_path])
    await _run_exec(["git", "-C", repo_root, "branch", "-d", branch_name])
    info["worktree_removed"] = rc_rm == 0

    # 원격 푸시
    rc_push, _, err_push = await _run_exec(["git", "-C", repo_root, "push", "origin", "main"])
    if rc_push != 0:
        info["error"] = f"git push origin main 실패: {err_push[:200]}"
        return info
    info["pushed"] = True

    # 필요한 서비스 재시작
    restart_target = _detect_restart_target(changed_files)
    if restart_target:
        restart_script = os.path.join(repo_root, "scripts", "restart.sh")
        if os.path.exists(restart_script):
            cmd = [restart_script] if restart_target == "all" else [restart_script, restart_target]
            rc_rst, _, err_rst = await _run_exec(cmd, cwd=repo_root)
            if rc_rst == 0:
                info["restarted"] = restart_target
            else:
                logger.warning("[burn_runner] 서비스 재시작(%s) 실패: %s", restart_target, err_rst)
    return info


def _extract_weekly_pct(usage_data: dict[str, Any] | None) -> int | None:
    """AGY 쿼터 데이터에서 주간 한도 잔여율(%)을 추출한다."""
    pct = _extract_bucket_pct(usage_data, weekly=True)
    return int(round(pct)) if pct is not None else None


async def _finish_burn_task(
    task: dict[str, Any],
    *,
    bot,
    chat_id: int,
    send_to_chat,
    agent_output: str,
    workdir_type: str,
    branch_name: str | None,
    wt_path: str | None,
    token_usage: dict[str, Any] | None = None,
    cost: float | None = None,
    initial_weekly_pct: int | None = None,
    vault_log=None,
    session_id_override: str | None = None,
    failed: bool = False,
) -> dict[str, Any]:
    """버닝 작업 완료 후 Git 커밋/diff 검증, 토큰 사용량 집계 및 결과 리포트를 발송한다."""
    task_id = task["id"]
    title = task.get("title", task_id)
    session_id = session_id_override or task.get("session_id", "")
    diff_summary = ""
    commit_hash = ""

    # 완료 시점 쿼터 잔여율 조회 및 캐시 파일 동기화
    final_usage_data, _ = await get_agy_usage_data()
    _sync_quota_cache_file(final_usage_data)
    final_weekly_pct = _extract_weekly_pct(final_usage_data)

    wt_exists = bool(wt_path and os.path.exists(wt_path))
    effective_wt_path = wt_path if wt_exists else None
    deploy_info: dict[str, Any] | None = None

    # 1. repo 작업인 경우 커밋, diff 확인 후 main 병합·푸시·서비스 재시작까지 완결
    if workdir_type == "repo" and wt_exists and wt_path:
        if not failed:
            # 혹시 에이전트가 커밋을 빼먹었을 경우 자동 커밋
            status_proc = await asyncio.create_subprocess_exec(
                "git", "-C", wt_path, "status", "--porcelain",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            s_out, _ = await status_proc.communicate()
            if s_out.strip():
                add_proc = await asyncio.create_subprocess_exec(
                    "git", "-C", wt_path, "add", "-A",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                _, add_err = await add_proc.communicate()
                if add_proc.returncode != 0:
                    logger.warning(
                        "[burn_runner] git add 실패 (rc=%s): %s",
                        add_proc.returncode,
                        add_err.decode("utf-8", "replace").strip(),
                    )
                else:
                    commit_proc = await asyncio.create_subprocess_exec(
                        "git", "-C", wt_path, "commit", "-m", f"feat(auto-burn): {title}",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    _, commit_err = await commit_proc.communicate()
                    if commit_proc.returncode != 0:
                        logger.warning(
                            "[burn_runner] git commit 실패 (rc=%s): %s",
                            commit_proc.returncode,
                            commit_err.decode("utf-8", "replace").strip(),
                        )

        # diff --stat 확인
        diff_proc = await asyncio.create_subprocess_exec(
            "git", "-C", wt_path, "diff", "--stat", "origin/main",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        d_out, _ = await diff_proc.communicate()
        diff_summary = d_out.decode("utf-8", "replace").strip()

        # 최근 커밋 해시
        rev_proc = await asyncio.create_subprocess_exec(
            "git", "-C", wt_path, "rev-parse", "--short", "HEAD",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        r_out, _ = await rev_proc.communicate()
        commit_hash = r_out.decode("utf-8", "replace").strip()

        # 성공 시 main 병합 → 워크트리 제거 → git push origin main → 필요한 서비스 재시작/OTA 배포
        if not failed and branch_name:
            deploy_info = await _finalize_and_deploy_repo_worktree(
                title=title,
                branch_name=branch_name,
                wt_path=wt_path,
            )
            if deploy_info.get("worktree_removed"):
                effective_wt_path = None
            if deploy_info.get("error"):
                logger.warning("[burn_runner] 자동 머지/배포 오류: %s", deploy_info["error"])

    # 2. 토큰 사용량 포맷팅
    token_str = format_token_usage(token_usage)

    # 3. 상태 갱신 (실패 여부 반영 및 삭제된 stale wt_path 정리)
    final_status = "failed" if failed else "completed"
    deploy_tag = ""
    if deploy_info:
        if deploy_info.get("merged") and deploy_info.get("pushed"):
            deploy_tag = " [main 병합·푸시 완료]"
        elif deploy_info.get("error"):
            deploy_tag = f" [배포 보류: {deploy_info['error'][:80]}]"
    summary_text = (
        f"실패 - {agent_output[:160]}"
        if failed
        else f"브랜치 {branch_name} ({commit_hash}){deploy_tag} - {token_str}"
    )
    _set_active_burn_job(None)
    _append_burn_history({
        "id": task_id,
        "title": title,
        "status": final_status,
        "session_id": session_id,
        "branch_name": branch_name,
        "wt_path": effective_wt_path,
        "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "summary": summary_text,
        "token_usage": token_usage,
        "cost": cost,
        "deploy": deploy_info,
    })

    # 4. 결과 리포트 전송
    header_line = (
        f"❌ **[토큰 버닝 실패] {title}**\n"
        if failed
        else f"✅ **[토큰 버닝 완료] {title}**\n"
    )
    report_lines = [
        header_line,
        f"• **세션 ID**: `{session_id}`",
        f"• 🪙 **사용한 토큰량**: **{token_str}**",
    ]
    if cost:
        report_lines.append(f"• 💰 **추정 비용**: ${cost:.4f}")
    if initial_weekly_pct is not None and final_weekly_pct is not None:
        delta = initial_weekly_pct - final_weekly_pct
        delta_str = f"(-{delta}%p 소진)" if delta > 0 else "(소진량 미미)"
        report_lines.append(f"• 📊 **주간 쿼터 변화**: {initial_weekly_pct}% → **{final_weekly_pct}%** {delta_str}")
    elif final_weekly_pct is not None:
        report_lines.append(f"• 📊 **주간 쿼터 잔여**: **{final_weekly_pct}%**")

    if workdir_type == "repo":
        report_lines.append(f"• **브랜치/커밋**: `{branch_name}` (`{commit_hash}`)")
        if deploy_info:
            deploy_parts: list[str] = []
            if deploy_info.get("merged"):
                deploy_parts.append("main 병합 완료")
            if deploy_info.get("pushed"):
                deploy_parts.append("origin/main 푸시 완료")
            if deploy_info.get("ota_published"):
                deploy_parts.append("Android OTA 배포 완료")
            if deploy_info.get("restarted"):
                deploy_parts.append(f"서비스 재시작({deploy_info['restarted']})")
            if deploy_info.get("error"):
                deploy_parts.append(f"⚠️ {deploy_info['error']}")
            if deploy_parts:
                report_lines.append(f"• 🚀 **배포 상태**: {' · '.join(deploy_parts)}")
        if effective_wt_path:
            report_lines.append(f"• **워크트리 경로**: `{effective_wt_path}`")
        if diff_summary:
            report_lines.append(f"• **변경 통계**:\n```\n{diff_summary}\n```")
    else:
        report_lines.append("• **볼트 작업 실패**\n" if failed else "• **볼트 작업 완료**\n")

    report_lines.append(f"**[에이전트 요약 보고]**\n{agent_output[:1500]}")
    final_report = "\n".join(report_lines)

    await send_to_chat(bot, chat_id, final_report)
    if vault_log:
        log_icon = "❌ 토큰버닝 실패" if failed else "✅ 토큰버닝 완료"
        vault_log(log_icon, f"{title} ({token_str}, 커밋: {commit_hash or final_status})")

    return {
        "status": final_status,
        "task_id": task_id,
        "session_id": session_id,
        "branch_name": branch_name,
        "wt_path": effective_wt_path,
        "deploy": deploy_info,
        "token_usage": token_usage,
        "token_summary": token_str,
        "summary": summary_text,
    }


async def execute_burn_task(
    task: dict[str, Any],
    *,
    bot,
    chat_id: int,
    send_to_chat,
    model: str | None = None,
    vault_log=None,
    timeout: int = DEFAULT_BURN_TIMEOUT,
    force: bool = False,
    lock_owner: str | None = None,
) -> dict[str, Any]:
    """선정된 개선 작업을 원자적 락 보호 하에 분리 세션(spawn_agent)으로 실행하고 결과를 보고한다."""
    task_id = task["id"]
    title = task.get("title", task_id)
    workdir_type = task.get("workdir_type", "repo")
    prompt = task.get("prompt", "").strip()

    effective_model = model or task.get("model") or DEFAULT_BURN_MODEL or get_model()
    timestamp_slug = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    session_id = f"burn-{task_id}-{timestamp_slug}"

    acquired_here = False
    active_lock_owner = lock_owner
    if not active_lock_owner:
        ok_lock, lock_meta = acquire_burn_lock(session_id=session_id)
        if not ok_lock:
            logger.info("[burn_lock] 이미 다른 버닝 프로세스가 락 보유 중 — 이중 실행 차단: %s", lock_meta)
            return {"status": "skipped", "reason": "burn_lock_held", "lock": lock_meta}
        acquired_here = True
        active_lock_owner = str(lock_meta["owner"])

    try:
        return await _execute_burn_task_locked(
            task,
            task_id=task_id,
            title=title,
            workdir_type=workdir_type,
            prompt=prompt,
            effective_model=effective_model,
            timestamp_slug=timestamp_slug,
            session_id=session_id,
            bot=bot,
            chat_id=chat_id,
            send_to_chat=send_to_chat,
            vault_log=vault_log,
            timeout=timeout,
            force=force,
        )
    finally:
        if acquired_here and active_lock_owner:
            release_burn_lock(active_lock_owner)


async def _execute_burn_task_locked(
    task: dict[str, Any],
    *,
    task_id: str,
    title: str,
    workdir_type: str,
    prompt: str,
    effective_model: str,
    timestamp_slug: str,
    session_id: str,
    bot,
    chat_id: int,
    send_to_chat,
    vault_log=None,
    timeout: int = DEFAULT_BURN_TIMEOUT,
    force: bool = False,
) -> dict[str, Any]:

    # 시작 전 주간/5시간 쿼터 잔여율 측정·캐시 동기화 및 작업 범위 자동 조절
    init_usage_data, _ = await get_agy_usage_data()
    _sync_quota_cache_file(init_usage_data)
    snap = _extract_quota_snapshot(init_usage_data)
    initial_weekly_pct = snap.get("weekly_pct")
    if initial_weekly_pct is None:
        initial_weekly_pct = _extract_weekly_pct(init_usage_data)
    initial_5h_pct = snap.get("5h_pct")
    pct_per_hour = snap.get("pct_per_hour")

    # 0% 고갈 방지 안전 가드 (강제 실행이 아닐 때 안전 하한선 이하면 즉시 중단)
    if not force and initial_weekly_pct is not None and initial_weekly_pct <= WEEKLY_SAFETY_FLOOR_PCT:
        msg = (
            f"🛡️ **[토큰 버닝 안전 중단]** 주간 잔여 쿼터({initial_weekly_pct}%)가 "
            f"안전 하한선({WEEKLY_SAFETY_FLOOR_PCT}%) 이하라 0% 고갈 방지를 위해 실행을 중단했습니다."
        )
        await send_to_chat(bot, chat_id, msg)
        return {"status": "skipped", "reason": "weekly_safety_floor", "weekly_pct": initial_weekly_pct}

    cur_engine = get_engine()
    supported_efforts = get_supported_efforts(cur_engine, effective_model)
    profile = compute_burn_profile(
        initial_weekly_pct,
        five_h_pct=initial_5h_pct,
        pct_per_hour=pct_per_hour,
        supported_efforts=supported_efforts,
        default_timeout=timeout,
    )
    effective_effort = profile["effort"]
    effective_timeout = profile["timeout"]

    wt_path = None
    branch_name = None
    target_workdir = WORKDIR

    if workdir_type == "repo":
        branch_name = f"auto-burn-{task_id}-{timestamp_slug}"
        wt_path = os.path.abspath(os.path.join(ROOT_DIR, "..", f"oshyun-bot-wt-{branch_name}"))
        target_workdir = wt_path

        # 1. 격리 워크트리 생성
        logger.info("토큰 버닝 워크트리 생성: %s (branch: %s)", wt_path, branch_name)
        add_proc = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            ROOT_DIR,
            "worktree",
            "add",
            "-b",
            branch_name,
            wt_path,
            "HEAD",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, add_err = await add_proc.communicate()
        if add_proc.returncode != 0:
            err_msg = add_err.decode("utf-8", "replace").strip()
            _set_active_burn_job(None)
            _append_burn_history({
                "id": task_id,
                "title": title,
                "status": "failed",
                "session_id": session_id,
                "branch_name": branch_name,
                "wt_path": None,
                "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "summary": f"워크트리 생성 실패: {err_msg}",
            })
            await send_to_chat(
                bot,
                chat_id,
                f"⚠️ **[토큰 버닝 실패]** 워크트리 생성 중 오류가 발생했습니다:\n`{err_msg}`",
            )
            return {"status": "failed", "error": err_msg}

    # 2. 에이전트 프롬프트 구성 (남은 토큰량 기반 난이도·범위 안전 지침 주입)
    quota_note = (
        f"현재 주간 잔여 쿼터: {initial_weekly_pct}% (안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}%, 0% 고갈 금지)"
        if initial_weekly_pct is not None
        else f"안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}% 준수 (0% 고갈 금지)"
    )
    wrapped_prompt = (
        f"[토큰 버닝 자동 개선 지침 — 난이도·범위: {profile['label']} | 최대 {profile['max_tasks']}과제 · {profile['max_files']}파일]\n"
        f"당신은 프로젝트를 점검하고 개선하는 시니어 엔지니어링 에이전트입니다.\n"
        f"현재 작업 디렉토리: {target_workdir}\n"
        f"{quota_note}\n"
        f"[범위·난이도 가드레일] {profile['scope_directive']}\n"
    )
    if workdir_type == "repo":
        wrapped_prompt += (
            f"이 디렉토리는 안전하게 분리된 Git 워크트리(브랜치: {branch_name})입니다.\n"
            f"완료 후 반드시 단위 테스트(`PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests`) 통과를 확인하고 변경사항을 커밋하세요.\n"
            f"커밋된 결과는 러너가 자동으로 main 병합 → git push origin main → 서비스 재시작(android/ 변경 시 OTA 포함)까지 배포합니다.\n"
            f"절대 main 브랜치나 워크트리 외부를 직접 수정하지 마세요.\n\n"
        )
    wrapped_prompt += f"[개선 목표]\n{prompt}\n\n[결과 보고]\n작업한 상세 내역과 변경된 파일 목록을 정리해 주세요."

    # 3. 분리 세션(spawn_agent)으로 프로세스 분리 실행 및 영속화
    out_file = os.path.join(JOBS_DIR, f"{session_id}.jsonl")
    err_file = os.path.join(JOBS_DIR, f"{session_id}.err")

    proc = spawn_agent(
        wrapped_prompt,
        None,  # 새 독립 세션
        workdir=target_workdir,
        out_file=out_file,
        err_file=err_file,
        model=effective_model,
        effort=effective_effort,
        sandbox=(workdir_type != "repo"),
    )

    _set_active_burn_job({
        "id": task_id,
        "title": title,
        "prompt": prompt,
        "status": "running",
        "session_id": session_id,
        "pid": proc.pid,
        "out_file": out_file,
        "err_file": err_file,
        "branch_name": branch_name,
        "wt_path": wt_path,
        "workdir_type": workdir_type,
        "started_at": datetime.datetime.now().astimezone().isoformat(),
    })

    # 4. 사용자 알림: 버닝 작업 시작 (세션 ID 및 자동 강도 명시)
    quota_line = (
        f"• **잔여 쿼터**: 주간 {initial_weekly_pct}%"
        + (f" ({pct_per_hour:.2f}%/h)" if pct_per_hour is not None else "")
        + f" · 안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}%\n"
        if initial_weekly_pct is not None
        else ""
    )
    start_msg = (
        f"🔥 **[토큰 버닝] 프로젝트 개선 작업 시작**\n\n"
        f"• **과제**: {title}\n"
        f"• **세션 ID**: `{session_id}` (PID: `{proc.pid}`)\n"
        f"• **작업공간**: `{'Git 워크트리 (' + (branch_name or '') + ')' if workdir_type == 'repo' else 'Obsidian 볼트'}`\n"
        f"{quota_line}"
        f"• **적용 모델/범위**: `{effective_model}` (에포트: **{effective_effort.upper()}** 고정) · **{profile['label']}** (최대 {profile['max_files']}파일)\n"
        f"• **제한 시간**: {effective_timeout // 60}분 ({effective_timeout}초)\n"
        f"• 백그라운드에서 개선을 수행합니다..."
    )
    await send_to_chat(bot, chat_id, start_msg)
    if vault_log:
        vault_log("🔥 토큰버닝 시작", f"{title} (세션: {session_id}, PID: {proc.pid}) [{profile['intensity']}/{effective_effort}]")

    # 5. watch_agent 로 출력 파일 tail 및 결과 도출
    run_res = None
    run_failed = False
    try:
        run_res = await watch_agent(
            out_file,
            pid=proc.pid,
            start_ts=time.time(),
            timeout=effective_timeout,
            err_file=err_file,
            proc=proc,
        )
        agent_output = run_res.get("result", "")
        if run_res.get("is_error") or str(agent_output).startswith(("⚠️", "실행 중 예외")):
            run_failed = True
    except Exception as exc:
        logger.exception("토큰 버닝 에이전트 실행 실패: %s", exc)
        agent_output = f"실행 중 예외 발생: {exc}"
        run_failed = True

    return await _finish_burn_task(
        task,
        bot=bot,
        chat_id=chat_id,
        send_to_chat=send_to_chat,
        agent_output=agent_output,
        workdir_type=workdir_type,
        branch_name=branch_name,
        wt_path=wt_path,
        token_usage=run_res.get("usage") if isinstance(run_res, dict) else None,
        cost=run_res.get("cost") if isinstance(run_res, dict) else None,
        initial_weekly_pct=initial_weekly_pct,
        vault_log=vault_log,
        session_id_override=session_id,
        failed=run_failed,
    )


async def run_auto_burn_pipeline(
    *,
    bot,
    chat_id: int,
    send_to_chat,
    force: bool = False,
    prompt: str | None = None,
    title: str | None = None,
    workdir_type: str = "repo",
    vault_log=None,
) -> bool:
    """토큰 버닝 파이프라인 전체를 검사하고 조건 충족 시 실측 기반 자율 개선 작업을 실행한다."""
    usage_data, _ = await get_agy_usage_data()
    should_burn, reason, meta = evaluate_burn_condition(usage_data, force=force)

    if not should_burn:
        logger.info("토큰 버닝 미발동: %s", reason)
        if force:
            await send_to_chat(bot, chat_id, f"ℹ️ 토큰 버닝을 시작할 수 없습니다: {reason}")
        return False

    task = build_autonomous_burn_task(prompt=prompt, title=title, workdir_type=workdir_type)

    # 최근 실행 시각 갱신 (force 가 아닐 때만 쿨다운 상태 기록)
    if not force:
        state = _get_burn_state()
        if meta.get("reset_time"):
            state["last_burned_cycle"] = meta["reset_time"]
        state["last_run_at"] = datetime.datetime.now().astimezone().isoformat()
        _save_burn_state(state)

    # 실행
    asyncio.create_task(
        execute_burn_task(
            task,
            bot=bot,
            chat_id=chat_id,
            send_to_chat=send_to_chat,
            vault_log=vault_log,
            force=force,
        )
    )
    return True


async def recover_stuck_burn_tasks(
    *,
    bot,
    chat_id: int,
    send_to_chat,
    vault_log=None,
) -> int:
    """봇 재시작 시 burn_state.json 의 active_job(running)을 감지하여,
    1) 기존 세션 프로세스가 살아있으면 watch_agent 로 모니터링을 재개하고,
    2) 프로세스가 실행되고 있지 않으면 커밋 보존 완료 또는 자동 재트리거한다.
    """
    if not is_burn_enabled():
        return 0
    active_job = get_active_burn_job()
    if not active_job:
        return 0

    t = dict(active_job)
    tid = t.get("id", "auto")
    title = t.get("title", tid)
    session_id = t.get("session_id", "미부여")
    pid = t.get("pid")
    out_file = t.get("out_file")
    err_file = t.get("err_file")
    wt_path = t.get("wt_path")
    branch_name = t.get("branch_name")
    workdir_type = t.get("workdir_type", "repo")

    logger.warning(
        "중단/미완료 토큰 버닝 작업 감지: [%s] %s (세션: %s, PID: %s)",
        tid, title, session_id, pid,
    )

    is_alive = detached_pid_alive(pid) if pid else False

    # 경우 1: 기존 세션으로 여전히 실행 중인 프로세스가 있는 경우 -> 모니터링 재개
    if is_alive and out_file and os.path.exists(out_file):
        logger.info("기존 세션 프로세스 생존 확인 (PID: %s) — 모니터링 재개", pid)
        msg = (
            f"🏃 **[토큰 버닝 모니터링 재개]** 재시작 전 실행 중이던 작업이 백그라운드에서 계속 실행 중입니다.\n"
            f"• **과제**: {title}\n"
            f"• **세션 ID**: `{session_id}` (PID: `{pid}`)\n"
            f"• 완료 시 결과를 이어서 보고합니다."
        )
        await send_to_chat(bot, chat_id, msg)

        async def _resume_watcher(
            curr_task=t,
            curr_out_file=out_file,
            curr_pid=pid,
            curr_err_file=err_file,
            curr_workdir_type=workdir_type,
            curr_branch_name=branch_name,
            curr_wt_path=wt_path,
        ):
            run_res = None
            resume_start_ts = time.time()
            raw_started = curr_task.get("started_at")
            if isinstance(raw_started, (int, float)) and float(raw_started) > 0:
                resume_start_ts = min(resume_start_ts, float(raw_started))
            elif isinstance(raw_started, str) and raw_started.strip():
                try:
                    parsed_dt = datetime.datetime.fromisoformat(raw_started.strip().replace("Z", "+00:00"))
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=datetime.timezone.utc)
                    resume_start_ts = min(resume_start_ts, parsed_dt.timestamp())
                except Exception:
                    pass
            run_failed = False
            try:
                run_res = await watch_agent(
                    curr_out_file,
                    pid=curr_pid,
                    start_ts=resume_start_ts,
                    timeout=DEFAULT_BURN_TIMEOUT,
                    err_file=curr_err_file,
                )
                agent_output = run_res.get("result", "") if isinstance(run_res, dict) else ""
                if isinstance(run_res, dict) and (
                    run_res.get("is_error")
                    or (run_res.get("returncode") not in (None, 0))
                    or bool(run_res.get("error"))
                ):
                    run_failed = True
            except Exception as exc:
                agent_output = f"재개 감시 중 오류 발생: {exc}"
                run_failed = True

            await _finish_burn_task(
                curr_task,
                bot=bot,
                chat_id=chat_id,
                send_to_chat=send_to_chat,
                agent_output=agent_output,
                workdir_type=curr_workdir_type,
                branch_name=curr_branch_name,
                wt_path=curr_wt_path,
                token_usage=run_res.get("usage") if isinstance(run_res, dict) else None,
                cost=run_res.get("cost") if isinstance(run_res, dict) else None,
                vault_log=vault_log,
                failed=run_failed,
            )

        asyncio.create_task(_resume_watcher())
        if vault_log:
            vault_log("🔄 버닝 복구/재개", f"{title} (세션: {session_id})")
        return 1

    # 경우 2: 기존 세션으로 실행되고 있는 게 없는 경우 -> 커밋 확인 또는 자동 재트리거
    has_commit = False
    commit_hash = ""
    if wt_path and os.path.exists(wt_path):
        c_proc = await asyncio.create_subprocess_exec(
            "git", "-C", wt_path, "log", "origin/main..HEAD", "--oneline",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        c_out, _ = await c_proc.communicate()
        commits = c_out.decode("utf-8", "replace").strip()
        if commits:
            has_commit = True
            commit_hash = commits.splitlines()[0]

    if has_commit and branch_name:
        summary = f"브랜치 {branch_name} ({commit_hash}) - 재시작 전 커밋 보존됨"
        _set_active_burn_job(None)
        _append_burn_history({
            "id": tid,
            "title": title,
            "status": "completed",
            "session_id": session_id,
            "branch_name": branch_name,
            "wt_path": wt_path if os.path.exists(wt_path) else None,
            "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "summary": summary,
        })
        msg = (
            f"ℹ️ **[토큰 버닝 복구]** 재시작 전 커밋 완료된 작업이 발견되어 완료 처리되었습니다.\n"
            f"• **과제**: {title}\n"
            f"• **세션 ID**: `{session_id}`\n"
            f"• **보존 브랜치**: `{branch_name}` (`{commit_hash}`)"
        )
        await send_to_chat(bot, chat_id, msg)
    else:
        if wt_path and os.path.exists(wt_path):
            rm_proc = await asyncio.create_subprocess_exec(
                "git", "-C", ROOT_DIR, "worktree", "remove", "--force", wt_path,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, rm_err = await rm_proc.communicate()
            if rm_proc.returncode != 0:
                logger.warning(
                    "[burn_runner] git worktree remove 실패 (rc=%s): %s",
                    rm_proc.returncode,
                    rm_err.decode("utf-8", "replace").strip(),
                )
        if branch_name:
            br_proc = await asyncio.create_subprocess_exec(
                "git", "-C", ROOT_DIR, "branch", "-D", branch_name,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, br_err = await br_proc.communicate()
            if br_proc.returncode != 0:
                logger.warning(
                    "[burn_runner] git branch -D 실패 (rc=%s): %s",
                    br_proc.returncode,
                    br_err.decode("utf-8", "replace").strip(),
                )

        _set_active_burn_job(None)
        msg = (
            f"🔄 **[토큰 버닝 자동 재트리거]** 기존 세션(`{session_id}`, PID: `{pid or 'N/A'}`)으로 실행 중인 프로세스가 없어, **작업을 자동으로 다시 시작(트리거)합니다.**\n"
            f"• **과제**: {title}"
        )
        await send_to_chat(bot, chat_id, msg)

        asyncio.create_task(
            run_auto_burn_pipeline(
                bot=bot,
                chat_id=chat_id,
                send_to_chat=send_to_chat,
                force=True,
                prompt=t.get("prompt"),
                title=title,
                workdir_type=workdir_type,
                vault_log=vault_log,
            )
        )

    if vault_log:
        vault_log("🔄 버닝 복구/재트리거", f"{title} (세션: {session_id})")

    return 1


# ─── 드레인 모드: 주간 잔여 쿼터가 floor 이하가 될 때까지 개선 작업을 연속 실행 ───

DRAIN_MODEL_DEFAULT = "gemini-4-neon"
DRAIN_FLOOR_PCT = WEEKLY_SAFETY_FLOOR_PCT
DRAIN_MIN_FLOOR_PCT = 5
DRAIN_MAX_ITERATIONS = 200
DRAIN_MAX_FAILURES = 3
DRAIN_5H_MIN_PCT = 15
DRAIN_WAIT_SEC = 600
DRAIN_MAX_WAITS = 60

_drain_task: asyncio.Task | None = None


def _extract_bucket_pct(usage_data: dict[str, Any] | None, *, weekly: bool) -> int | None:
    """AGY 쿼터 데이터에서 주간(weekly=True) 또는 5시간 버킷의 잔여율(%)을 추출한다."""
    if not usage_data:
        return None
    for g in usage_data.get("command", {}).get("data", {}).get("groups", []):
        for b in g.get("buckets", []):
            w = str(b.get("window", "")).lower()
            name = str(b.get("name", "")).lower()
            is_weekly = "weekly" in w or "weekly" in name
            is_5h = "5h" in w or "five hour" in name
            if (weekly and is_weekly) or (not weekly and is_5h and not b.get("disabled")):
                frac = b.get("remaining_fraction")
                if frac is not None:
                    return int(round(frac * 100))
    return None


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
    now_iso = lambda: datetime.datetime.now().astimezone().isoformat(timespec="seconds")  # noqa: E731

    ok_lock, lock_meta = acquire_burn_lock(session_id="burn-drain")
    if not ok_lock:
        return "lock_held"
    drain_lock_owner = str(lock_meta["owner"])

    _mark_drain(
        active=True, started_at=now_iso(), finished_at=None, floor_pct=floor, model=eff_model,
        prompt=prompt, iterations=0, stopped_reason=None,
    )
    iterations = failures = waits = 0
    reason = "max_iterations"
    try:
        while iterations < max_iterations:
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
    finally:
        release_burn_lock(drain_lock_owner)
        _mark_drain(active=False, finished_at=now_iso(), iterations=iterations, stopped_reason=reason)
    try:
        await send_to_chat(
            bot, chat_id,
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
    start_at: str, *, model: str | None = None, floor_pct: int = DRAIN_FLOOR_PCT, prompt: str | None = None,
) -> dict[str, Any]:
    """start_at(ISO8601) 시각 이후 스케줄러 루프가 드레인을 자동 기동하도록 예약한다."""
    if not is_burn_enabled():
        raise RuntimeError("토큰 버닝 기능이 비활성화되어 있습니다.")
    datetime.datetime.fromisoformat(start_at)  # 형식 검증(ValueError 전파)
    state = _get_burn_state()
    entry = {
        "start_at": start_at, "model": model or DRAIN_MODEL_DEFAULT,
        "floor_pct": int(floor_pct), "prompt": prompt, "fired": False,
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
        bot=bot, chat_id=chat_id, send_to_chat=send_to_chat, vault_log=vault_log,
        model=params.get("model"), floor_pct=params.get("floor_pct", DRAIN_FLOOR_PCT),
        prompt=params.get("prompt"),
    )
