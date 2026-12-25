"""agy_models — `agy models` CLI 기반 동적 AGY 모델 목록/effort 캐시 및 주기적 갱신."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import re
import sys
import time
from typing import Any

from bot.core.paths import STATE_DIR
from bot.engine.usage_pricing import _resolve_agy_bin

logger = logging.getLogger("oshyun-bot.agy_models")

DEFAULT_AGY_MODELS_CACHE_FILE = os.getenv(
    "AGY_MODELS_CACHE_FILE", os.path.join(STATE_DIR, "agy_models_cache.json")
)
AGY_MODELS_CACHE_TTL_SECONDS = max(
    60, int(os.getenv("AGY_MODELS_CACHE_TTL_SECONDS", str(6 * 3600)))
)

_EFFORT_ORDER: tuple[str, ...] = ("low", "medium", "high", "xhigh")
_AGY_EFFORT_SUFFIXES: tuple[str, ...] = ("-xhigh", "-high", "-medium", "-low")

FALLBACK_AGY_MODELS: dict[str, str] = {
    "gemini-helium": "Gemini Helium",
    "gemini-4-carbon": "Gemini 4 Carbon",
    "gemini-4-neon": "Gemini 4 Neon",
    "gemini-pro-orchestrator-neon": "Orchestrator (Neon)",
    "gemini-pro-orchestrator": "Orchestrator (Carbon)",
    "gemini-pro-orchestrator-argon": "Orchestrator (Argon)",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-opus-5-5": "Claude Opus 5.5",
}

FALLBACK_AGY_EFFORTS: dict[str, tuple[str, ...]] = {
    "gemini-helium": ("low", "medium", "high", "xhigh"),
    "gemini-4-neon": ("low", "medium", "high", "xhigh"),
    "gemini-4-carbon": ("low", "medium", "high"),
    "claude-sonnet-5-5": ("low", "medium", "high"),
    "claude-opus-5-5": ("low", "medium", "high"),
}

_DEPRECATED_MODEL_SUBSTRINGS: tuple[str, ...] = ("hydrogen",)


def is_deprecated_hydrogen_model(model_id: str, label: str = "") -> bool:
    """하위 호환으로 대체된 Hydrogen 계열 모델 여부를 판별한다 (대소문자 무관)."""
    mid = str(model_id or "").lower()
    lbl = str(label or "").lower()
    return any(token in mid or token in lbl for token in _DEPRECATED_MODEL_SUBSTRINGS)


def filter_deprecated_models(
    models: dict[str, str],
    efforts: dict[str, tuple[str, ...]] | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """동적·정적 모델 목록에서 Hydrogen 계열을 제거하고 타 모델(Helium 등)은 그대로 보존한다."""
    filtered_models: dict[str, str] = {}
    removed_ids: set[str] = set()
    for mid, lbl in models.items():
        if is_deprecated_hydrogen_model(mid, lbl):
            removed_ids.add(mid)
            continue
        filtered_models[mid] = lbl

    if efforts is None:
        return filtered_models, {}

    filtered_efforts = {
        mid: tuple(eff)
        for mid, eff in efforts.items()
        if mid not in removed_ids and not is_deprecated_hydrogen_model(mid)
    }
    return filtered_models, filtered_efforts

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_MODEL_LINE_RE = re.compile(r"^([a-zA-Z0-9][a-zA-Z0-9._-]*)(?:\t+|\s{2,})(.+)$")
_LABEL_EFFORT_RE = re.compile(r"\s*\((low|medium|high|xhigh)\)\s*$", re.IGNORECASE)

_cached_state: dict[str, Any] | None = None
_models_refresh_task: asyncio.Task | None = None
_models_refresh_lock: asyncio.Lock | None = None


def _get_models_refresh_lock() -> asyncio.Lock:
    global _models_refresh_lock
    if _models_refresh_lock is None:
        _models_refresh_lock = asyncio.Lock()
    return _models_refresh_lock


def strip_agy_effort_suffix(model: str) -> str:
    """AGY 모델 식별자 끝의 effort 접미사(-xhigh/-high/-medium/-low)를 제거한다."""
    for sfx in _AGY_EFFORT_SUFFIXES:
        if model.endswith(sfx):
            return model[: -len(sfx)]
    return model


def parse_agy_models_output(
    raw_text: str,
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]] | None:
    """`agy models` CLI 출력을 파싱해 (base_models, supported_efforts) 튜플을 반환한다."""
    if not raw_text or not raw_text.strip():
        return None

    models: dict[str, str] = {}
    efforts_sets: dict[str, set[str]] = {}

    for raw_line in raw_text.splitlines():
        # 스피너(\r) 및 ANSI 제어 문자 제거
        segment = raw_line.split("\r")[-1]
        clean_line = _ANSI_ESCAPE_RE.sub("", segment).strip()
        if not clean_line:
            continue

        match = _MODEL_LINE_RE.match(clean_line)
        if not match:
            continue

        model_id = match.group(1).strip()
        label = match.group(2).strip()
        if not model_id or not label:
            continue

        base = strip_agy_effort_suffix(model_id)
        if base != model_id:
            effort = model_id[len(base) + 1 :]
            base_label = _LABEL_EFFORT_RE.sub("", label).strip() or base
            models.setdefault(base, base_label)
            efforts_sets.setdefault(base, set()).add(effort)
        else:
            models.setdefault(base, label)
            efforts_sets.setdefault(base, set())

    if not models:
        return None

    efforts: dict[str, tuple[str, ...]] = {
        base: tuple(e for e in _EFFORT_ORDER if e in e_set)
        for base, e_set in efforts_sets.items()
    }
    filtered_models, filtered_efforts = filter_deprecated_models(models, efforts)
    if not filtered_models:
        return None
    return filtered_models, filtered_efforts


def _resolve_cache_file(cache_file: str | None = None) -> str:
    return cache_file or os.getenv(
        "AGY_MODELS_CACHE_FILE", DEFAULT_AGY_MODELS_CACHE_FILE
    )


def _save_cached_models(
    models: dict[str, str],
    efforts: dict[str, tuple[str, ...]],
    cache_file: str | None = None,
) -> None:
    target_file = _resolve_cache_file(cache_file)
    try:
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
        payload = {
            "timestamp": time.time(),
            "cached_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ttl": AGY_MODELS_CACHE_TTL_SECONDS,
            "models": dict(models),
            "efforts": {k: list(v) for k, v in efforts.items()},
        }
        tmp_file = f"{target_file}.tmp.{os.getpid()}"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, target_file)
    except Exception as exc:
        logger.debug("[agy_models] 캐시 저장 실패: %s", exc)


def _load_cached_models_file(cache_file: str | None = None) -> dict[str, Any] | None:
    target_file = _resolve_cache_file(cache_file)
    if not os.path.exists(target_file):
        return None
    try:
        with open(target_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return None
        models_raw = raw.get("models")
        efforts_raw = raw.get("efforts")
        if not isinstance(models_raw, dict) or not models_raw:
            return None
        models = {str(k): str(v) for k, v in models_raw.items() if k and v}
        if not models:
            return None
        efforts: dict[str, tuple[str, ...]] = {}
        if isinstance(efforts_raw, dict):
            for k, v in efforts_raw.items():
                if isinstance(v, (list, tuple)):
                    efforts[str(k)] = tuple(
                        str(e) for e in v if str(e) in _EFFORT_ORDER
                    )
        models, efforts = filter_deprecated_models(models, efforts)
        if not models:
            return None
        return {
            "timestamp": raw.get("timestamp"),
            "cached_at": raw.get("cached_at"),
            "models": models,
            "efforts": efforts,
        }
    except Exception:
        return None


def _set_memory_state(
    models: dict[str, str],
    efforts: dict[str, tuple[str, ...]],
    timestamp: float | None = None,
) -> None:
    global _cached_state
    filtered_models, filtered_efforts = filter_deprecated_models(models, efforts)
    _cached_state = {
        "timestamp": timestamp if timestamp is not None else time.time(),
        "models": filtered_models,
        "efforts": filtered_efforts,
    }


def _reset_memory_cache_for_tests() -> None:
    """테스트 격리를 위해 인메모리 캐시를 초기화한다."""
    global _cached_state
    _cached_state = None


def _is_test_runner_env() -> bool:
    return (
        "unittest" in sys.modules or "pytest" in sys.modules
    ) and os.getenv("ALLOW_AGY_TEST_REFRESH") != "1"


def _get_active_state(
    *, allow_refresh: bool = True, cache_file: str | None = None
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    global _cached_state
    target_file = _resolve_cache_file(cache_file)

    state = _cached_state
    if state is None:
        disk = _load_cached_models_file(target_file)
        if disk is not None:
            _set_memory_state(
                disk["models"],
                disk["efforts"],
                timestamp=disk.get("timestamp")
                if isinstance(disk.get("timestamp"), (int, float))
                else 0.0,
            )
            state = _cached_state

    is_expired = True
    if isinstance(state, dict):
        ts = state.get("timestamp")
        if isinstance(ts, (int, float)):
            elapsed = time.time() - ts
            if 0 <= elapsed < AGY_MODELS_CACHE_TTL_SECONDS:
                is_expired = False

    if (is_expired or state is None) and allow_refresh:
        trigger_agy_models_refresh_background(cache_file=target_file)

    if isinstance(state, dict) and state.get("models"):
        return filter_deprecated_models(state["models"], state.get("efforts") or {})

    return filter_deprecated_models(FALLBACK_AGY_MODELS, FALLBACK_AGY_EFFORTS)


def get_agy_models(
    *, allow_refresh: bool = True, cache_file: str | None = None
) -> dict[str, str]:
    """현재 사용 가능한 AGY 기본 모델 딕셔너리({id: label})를 반환한다."""
    models, _ = _get_active_state(
        allow_refresh=allow_refresh, cache_file=cache_file
    )
    return dict(models)


def get_agy_supported_efforts(
    model: str, *, allow_refresh: bool = True, cache_file: str | None = None
) -> tuple[str, ...]:
    """해당 AGY 모델이 지원하는 effort 튜플을 반환한다."""
    base = strip_agy_effort_suffix(model)
    _, efforts = _get_active_state(
        allow_refresh=allow_refresh, cache_file=cache_file
    )
    if base in efforts:
        return tuple(efforts[base])
    return FALLBACK_AGY_EFFORTS.get(base, ())


async def refresh_agy_models_cache(
    cache_file: str | None = None,
    *,
    timeout: float = 15.0,
) -> bool:
    """`agy models` CLI를 비동기 호출해 모델/effort 캐시를 갱신한다."""
    target_file = _resolve_cache_file(cache_file)
    agy_bin = _resolve_agy_bin()
    if not agy_bin:
        return False

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            agy_bin,
            "models",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError:
        logger.warning("[agy_models] `agy models` 실행 타임아웃 (%.1fs)", timeout)
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        return False
    except Exception as exc:
        logger.debug("[agy_models] `agy models` 실행 실패: %s", exc)
        return False

    stdout_txt = stdout_b.decode("utf-8", errors="replace")
    parsed = parse_agy_models_output(stdout_txt)
    if parsed is None and stderr_b:
        stderr_txt = stderr_b.decode("utf-8", errors="replace")
        parsed = parse_agy_models_output(stderr_txt)

    if parsed is None:
        logger.warning(
            "[agy_models] `agy models` 출력 파싱 실패 (rc=%s)", proc.returncode
        )
        return False

    models, efforts = parsed
    prev_models = _cached_state.get("models", {}) if isinstance(_cached_state, dict) else {}
    _save_cached_models(models, efforts, cache_file=target_file)
    _set_memory_state(models, efforts)

    if prev_models != models:
        added = [k for k in models if k not in prev_models]
        removed = [k for k in prev_models if k not in models]
        logger.info(
            "[agy_models] 모델 목록 갱신 완료 (%d종, 추가=%s, 제거=%s)",
            len(models),
            added or "없음",
            removed or "없음",
        )
    else:
        logger.debug("[agy_models] 모델 목록 캐시 갱신 완료 (%d종, 변동 없음)", len(models))
    return True


def trigger_agy_models_refresh_background(cache_file: str | None = None) -> None:
    """이벤트 루프가 활성화된 경우 백그라운드로 `agy models` 갱신을 트리거한다."""
    global _models_refresh_task
    if _is_test_runner_env():
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if _models_refresh_task is not None and not _models_refresh_task.done():
        return

    target_file = _resolve_cache_file(cache_file)

    async def _runner() -> None:
        async with _get_models_refresh_lock():
            await refresh_agy_models_cache(cache_file=target_file)

    _models_refresh_task = loop.create_task(_runner())


async def run_agy_models_refresh_loop(
    interval_seconds: float | None = None,
    cache_file: str | None = None,
) -> None:
    """주기적으로 `agy models`를 호출하여 모델 목록을 자동 갱신하는 백그라운드 루프."""
    interval = max(60.0, float(interval_seconds or AGY_MODELS_CACHE_TTL_SECONDS))
    target_file = _resolve_cache_file(cache_file)
    logger.info("[agy_models] 주기적 모델 갱신 루프 시작 (주기=%.0f초)", interval)

    disk = _load_cached_models_file(target_file)
    initial_delay = 0.0
    if isinstance(disk, dict) and isinstance(disk.get("timestamp"), (int, float)):
        elapsed = time.time() - float(disk["timestamp"])
        if 0 <= elapsed < interval:
            initial_delay = interval - elapsed

    try:
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        while True:
            async with _get_models_refresh_lock():
                await refresh_agy_models_cache(cache_file=target_file)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("[agy_models] 주기적 모델 갱신 루프 종료")
        return
