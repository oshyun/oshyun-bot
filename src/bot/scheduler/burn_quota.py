"""burn_quota — AGY 쿼터 그룹 SSOT 추출, 버닝 강도 프로필 산출, 실행 조건 판정 및 캐시 동기화."""

from __future__ import annotations

import datetime
import logging
import os
import time
from typing import Any

from bot.core.json_store import write_json_atomic
from bot.scheduler.burn_state import (
    DEFAULT_BURN_MODEL,
    DEFAULT_BURN_TIMEOUT,
    is_burn_enabled,
    is_burn_running,
)

logger = logging.getLogger("oshyun-bot.burn_runner")

# 트리거 및 0% 고갈 방지 안전 기준
MIN_WEEKLY_PCT_PER_HOUR = float(os.getenv("BURN_MIN_PCT_PER_HOUR", "1.0"))
WEEKLY_SAFETY_FLOOR_PCT = int(os.getenv("BURN_WEEKLY_SAFETY_FLOOR_PCT", "10"))
FIVE_HOUR_SAFETY_FLOOR_PCT = int(os.getenv("BURN_5H_SAFETY_FLOOR_PCT", "15"))

DEFAULT_QUOTA_CACHE_FILE = os.path.expanduser("~/.cache/agy_quota_cache.json")
QUOTA_CACHE_TTL_SECONDS = 300

_INTENSITY_CONFIG: dict[str, dict[str, Any]] = {
    "light": {
        "label": "경량 범위",
        "timeout": 600,   # 10분
        "max_tasks": 1,
        "max_files": 1,
        "scope_directive": (
            "잔여 주간 쿼터 보호를 위한 경량 난이도(light) 범위입니다(모델·에포트는 최상위 품질 유지). "
            "과제 1건·단일 파일(최대 1개 파일) 범위의 저위험 개선(미사용 코드 1곳 정리, 단위 테스트 1건 보강, 문서/주석 보완 등)만 "
            "정확하게 완료·검증·커밋하고 즉시 종료하세요. 다중 파일 수정이나 대규모 탐색·리팩토링은 금지합니다."
        ),
    },
    "medium": {
        "label": "표준 범위",
        "timeout": 1500,  # 25분
        "max_tasks": 1,
        "max_files": 3,
        "scope_directive": (
            "잔여 주간 쿼터 균형을 고려한 표준 난이도(medium) 범위입니다(모델·에포트는 최상위 품질 유지). "
            "과제 1건·1~3개 파일 범위의 중간 난이도 개선(단위 테스트 확충, 함수 분리, 예외 처리 개선 등)을 "
            "높은 품질로 완료·검증·커밋하세요. 불필요한 전체 코드베이스 전수 탐색은 지양하세요."
        ),
    },
    "heavy": {
        "label": "심층 범위",
        "timeout": DEFAULT_BURN_TIMEOUT,  # 60분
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
    """남은 주간/5시간 쿼터와 시간당 잔여율을 바탕으로 작업 범위·난이도·타임아웃 프로필을 산출한다.

    모델과 에포트는 low/medium으로 하향하지 않고 항상 최상위 품질을 유지하며,
    작업 범위(파일 수·과제 수)·난이도(light/medium/heavy)·타임아웃으로 토큰 소모량을 조절한다.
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
    return {
        "intensity": tier,
        "label": cfg["label"],
        "model": DEFAULT_BURN_MODEL,
        "effort": effort,
        "timeout": timeout,
        "max_tasks": int(cfg["max_tasks"]),
        "max_files": int(cfg["max_files"]),
        "scope_directive": cfg["scope_directive"],
        "safety_floor_pct": WEEKLY_SAFETY_FLOOR_PCT,
    }


def _select_target_quota_group(usage_data: dict[str, Any] | None) -> dict[str, Any] | None:
    """AGY 사용량 응답에서 버닝 대상 쿼터 그룹(Gemini 그룹 우선, 없으면 첫 유효 그룹)을 선택한다."""
    if not isinstance(usage_data, dict):
        return None
    groups = usage_data.get("command", {}).get("data", {}).get("groups", [])
    if not isinstance(groups, list) or not groups:
        return None
    gemini_group = next(
        (g for g in groups if isinstance(g, dict) and "gemini" in str(g.get("name", "")).lower()),
        None,
    )
    if gemini_group is not None:
        return gemini_group
    return next((g for g in groups if isinstance(g, dict)), None)


def _find_group_buckets(target_group: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """단일 쿼터 그룹에서 주간 버킷과 활성 5시간 버킷을 추출한다."""
    weekly_bucket = None
    five_hour_bucket = None
    for b in target_group.get("buckets", []):
        if not isinstance(b, dict):
            continue
        w = str(b.get("window", "")).lower()
        b_name = str(b.get("name", "")).lower()
        if "weekly" in w or "weekly" in b_name:
            weekly_bucket = b
        elif ("5h" in w or "five hour" in b_name) and not b.get("disabled"):
            five_hour_bucket = b
    return weekly_bucket, five_hour_bucket


def _extract_quota_snapshot(
    usage_data: dict[str, Any] | None,
    *,
    now_utc: datetime.datetime | None = None,
) -> dict[str, Any]:
    """AGY 사용량 데이터에서 대상 그룹의 주간/5시간 잔여율과 리셋 남은 시간을 추출한다."""
    target_group = _select_target_quota_group(usage_data)
    if not target_group:
        return {}

    weekly_bucket, five_hour_bucket = _find_group_buckets(target_group)
    snap: dict[str, Any] = {"group_name": target_group.get("name")}
    if weekly_bucket:
        frac = weekly_bucket.get("remaining_fraction")
        if frac is not None:
            try:
                snap["weekly_pct"] = int(round(float(frac) * 100))
            except (TypeError, ValueError):
                pass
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
            try:
                snap["5h_pct"] = int(round(float(frac5) * 100))
            except (TypeError, ValueError):
                pass
    return snap


def _extract_bucket_pct(usage_data: dict[str, Any] | None, *, weekly: bool) -> int | None:
    """AGY 쿼터 데이터에서 대상 그룹(Gemini 우선)의 주간 또는 5시간 버킷 잔여율(%)을 추출한다."""
    target_group = _select_target_quota_group(usage_data)
    if not target_group:
        return None
    weekly_bucket, five_hour_bucket = _find_group_buckets(target_group)
    bucket = weekly_bucket if weekly else five_hour_bucket
    if not bucket:
        return None
    frac = bucket.get("remaining_fraction")
    if frac is None:
        return None
    try:
        return int(round(float(frac) * 100))
    except (TypeError, ValueError):
        return None


def _extract_weekly_pct(usage_data: dict[str, Any] | None) -> int | None:
    """AGY 쿼터 데이터에서 주간 한도 잔여율(%)을 추출한다."""
    return _extract_bucket_pct(usage_data, weekly=True)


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
    3) 진행 중인 버닝 작업·원자적 락 없음 (별도 쿨다운 없음)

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

    # 5. 원자적 락 및 진행 중 작업 검사 (이중 실행 완전 차단 — 별도 쿨다운 없음)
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
    meta["max_tasks"] = profile["max_tasks"]
    meta["max_files"] = profile["max_files"]

    return (
        True,
        f"남은 시간당 평균 {pct_per_hour:.2f}%/h (잔여 {weekly_pct}% / {hours_left:.1f}h) · {profile['label']} (최대 {profile['max_files']}파일) 조건 충족!",
        meta,
    )


def _sync_quota_cache_file(
    usage_data: dict[str, Any] | None,
    *,
    cache_file: str = DEFAULT_QUOTA_CACHE_FILE,
) -> bool:
    """AGY 사용량 응답을 ~/.cache/agy_quota_cache.json 에 원자적으로 동기화한다."""
    if not isinstance(usage_data, dict):
        return False
    groups = usage_data.get("command", {}).get("data", {}).get("groups", [])
    if not isinstance(groups, list) or not groups:
        return False
    result: dict[str, Any] = {}
    has_reset_time = False
    for g in groups:
        if not isinstance(g, dict):
            continue
        g_name = g.get("name", "Unknown")
        buckets: dict[str, Any] = {}
        for b in g.get("buckets", []):
            if not isinstance(b, dict):
                continue
            b_name = b.get("name", b.get("id", "bucket"))
            frac = b.get("remaining_fraction")
            if frac is None:
                frac = 1.0
            try:
                pct_val = round(float(frac) * 100, 1)
            except (TypeError, ValueError):
                continue
            rt = b.get("reset_time") or ""
            if rt:
                has_reset_time = True
            buckets[b_name] = {
                "pct": pct_val,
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
