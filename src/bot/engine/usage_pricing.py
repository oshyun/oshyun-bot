"""usage_pricing — 토큰 가격 계산, 토큰 사용량 포맷팅 및 AGY Quota 리포트 헬퍼."""

from __future__ import annotations

import asyncio
import datetime
from datetime import timedelta as _timedelta, timezone as _timezone
import inspect
import json
import logging
import os
import shutil
import sys
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

_HOME = os.path.expanduser("~")

# token 가격표 (USD per 1M tokens) — 모델명 prefix 매칭
_MODEL_PRICING: dict[str, dict[str, float]] = {
    # Anthropic Claude
    "claude-opus-5":    {"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_read": 1.50},
    "claude-opus-4":    {"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_read": 1.50},
    "claude-sonnet-5":  {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_read": 0.30},
    "claude-sonnet-4":  {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_read": 0.30},
    "claude-fable-5":   {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_read": 0.30},
    "claude-haiku-4":   {"input":  0.80, "output":  4.00, "cache_write":  1.00, "cache_read": 0.08},
    # DeepSeek V4 (공식 API, 비高峰시간)
    "deepseek-v4-flash": {"input": 0.14,  "output": 0.28,  "cache_write": 0.14,  "cache_read": 0.0028},
    "deepseek-v4-pro":   {"input": 0.435, "output": 0.87,  "cache_write": 0.435, "cache_read": 0.003625},
    "deepseek-v4":       {"input": 0.14,  "output": 0.28,  "cache_write": 0.14,  "cache_read": 0.0028},  # fallback (flash 기준)
    # Google Gemini (AGY)
    "gemini-4-neon":                  {"input": 0.20,  "output": 0.80,  "cache_write": 0.20,  "cache_read": 0.05},
    "gemini-4-carbon":                {"input": 0.20,  "output": 0.80,  "cache_write": 0.20,  "cache_read": 0.05},
    "gemini-4-argon":                 {"input": 0.20,  "output": 0.80,  "cache_write": 0.20,  "cache_read": 0.05},
    "gemini-helium":                  {"input": 0.20,  "output": 0.80,  "cache_write": 0.20,  "cache_read": 0.05},
    "gemini-4-hydrogen":              {"input": 0.20,  "output": 0.80,  "cache_write": 0.20,  "cache_read": 0.05},
    "gemini-pro-orchestrator-neon":   {"input": 1.25,  "output": 5.00,  "cache_write": 1.25,  "cache_read": 0.3125},
    "gemini-pro-orchestrator-argon":  {"input": 1.25,  "output": 5.00,  "cache_write": 1.25,  "cache_read": 0.3125},
    "gemini-pro-orchestrator-g1-pro": {"input": 1.25,  "output": 5.00,  "cache_write": 1.25,  "cache_read": 0.3125},
    "gemini-pro-orchestrator":        {"input": 1.25,  "output": 5.00,  "cache_write": 1.25,  "cache_read": 0.3125},
    "gemini-3.8-flash":               {"input": 0.15,  "output": 0.60,  "cache_write": 0.15,  "cache_read": 0.0375},
    "gemini-3.7-flash":  {"input": 0.15,  "output": 0.60,  "cache_write": 0.15,  "cache_read": 0.0375},
    "gemini-3.6-flash":  {"input": 0.15,  "output": 0.60,  "cache_write": 0.15,  "cache_read": 0.0375},
    "gemini-3.1-pro":    {"input": 1.25,  "output": 5.00,  "cache_write": 1.25,  "cache_read": 0.3125},
    # GPT OSS
    "gpt-oss-120b":      {"input": 0.15,  "output": 0.60,  "cache_write": 0.15,  "cache_read": 0.0375},
}


def fmt_cost(cost: float | None) -> str:
    """비용(USD) 표시 문자열 반환."""
    return f" (${cost:.4f})" if cost is not None else ""


def _is_deepseek_peak_hour() -> bool:
    """한국 시간 기준 DeepSeek 할증 시간 여부 (10:00~13:00, 15:00~19:00)."""
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    hour = now.hour
    return (10 <= hour < 13) or (15 <= hour < 19)


def _calc_cost(model: str | None, usage: dict) -> float:
    """토큰 개수로 직접 비용(USD) 계산. 가격표에 없으면 서버 costUSD 를 fallback."""
    if not model or not usage:
        return 0.0

    pricing = None
    for prefix, p in _MODEL_PRICING.items():
        if model.startswith(prefix):
            pricing = p
            break

    if pricing is None:
        return usage.get("costUSD") or usage.get("cost_usd") or 0.0

    peak = _is_deepseek_peak_hour() and model.startswith("deepseek")
    input_price = pricing["input"] * (2 if peak else 1)
    output_price = pricing["output"] * (2 if peak else 1)
    cache_write_price = pricing.get("cache_write", pricing["input"]) * (2 if peak else 1)
    cache_read_price = pricing.get("cache_read", 0) * (2 if peak else 1)

    in_tokens = usage.get("inputTokens") or usage.get("input_tokens") or 0
    out_tokens = usage.get("outputTokens") or usage.get("output_tokens") or 0
    cache_write_tokens = (
        usage.get("cacheCreationInputTokens")
        or usage.get("cache_write_tokens")
        or 0
    )
    cache_read_tokens = (
        usage.get("cacheReadInputTokens")
        or usage.get("cache_read_tokens")
        or 0
    )

    return (
        in_tokens * input_price / 1_000_000
        + out_tokens * output_price / 1_000_000
        + cache_write_tokens * cache_write_price / 1_000_000
        + cache_read_tokens * cache_read_price / 1_000_000
    )


def format_token_usage(usage: dict | None) -> str:
    """usage 딕셔너리로부터 읽기 쉬운 토큰 소비 요약 문자열을 생성한다."""
    if not usage:
        return "토큰 정보 없음"

    in_tokens = usage.get("inputTokens") or usage.get("input_tokens") or 0
    out_tokens = usage.get("outputTokens") or usage.get("output_tokens") or 0
    thinking_tokens = usage.get("thinkingTokens") or usage.get("thinking_tokens") or 0
    cache_read = usage.get("cacheReadInputTokens") or usage.get("cache_read_tokens") or 0
    total = usage.get("total_tokens") or (in_tokens + out_tokens + thinking_tokens + cache_read)

    parts = []
    if total:
        parts.append(f"총 {total:,} tokens")

    detail = []
    if in_tokens:
        detail.append(f"입력 {in_tokens:,}")
    if out_tokens:
        detail.append(f"출력 {out_tokens:,}")
    if thinking_tokens:
        detail.append(f"사고 {thinking_tokens:,}")
    if cache_read:
        detail.append(f"캐시 {cache_read:,}")

    if detail:
        det_str = f" ({', '.join(detail)})"
        return f"{parts[0] if parts else ''}{det_str}".strip()
    return f"{total:,} tokens" if total else "0 tokens"


def _resolve_agy_bin() -> str:
    """agy 실행 파일의 실제 경로."""
    found = shutil.which("agy") or os.path.join(_HOME, ".local", "bin", "agy")
    return os.path.realpath(found)


def _format_agy_usage_json(raw: str) -> str:
    """agy -p /usage --output-format json 의 출력을 채팅 친화적 마크다운으로 포맷팅한다."""
    try:
        res = json.loads(raw)
    except Exception:
        return f"📊 **AGY 사용량 리포트**\n\n```\n{raw}\n```"

    data = res.get("command", {}).get("data", {})
    groups = data.get("groups", [])
    if not groups:
        resp_text = res.get("response") or res.get("result", {}).get("response") or raw
        return f"📊 **AGY 사용량 리포트**\n\n```\n{str(resp_text).strip()}\n```"

    kst = _timezone(_timedelta(hours=9))
    now = datetime.datetime.now(_timezone.utc)

    def _format_rel_time(dt: datetime.datetime) -> str:
        diff = int((dt - now).total_seconds())
        if diff <= 0:
            return "곧 리셋"
        d, rem = divmod(diff, 86400)
        h, m = divmod(rem, 3600)
        if d > 0:
            return f"{d}일 {h}시간 후" if h else f"{d}일 후"
        if h > 0:
            mins = m // 60
            return f"{h}시간 {mins}분 후" if mins else f"{h}시간 후"
        mins = max(1, m // 60)
        return f"{mins}분 후"

    lines = ["📊 **AGY 사용량 리포트 (Quota)**\n"]
    for g in groups:
        g_name = g.get("name", "기타")
        lines.append(f"🔹 **{g_name}**")
        for b in g.get("buckets", []):
            b_name = b.get("name", "")
            if "weekly" in b_name.lower():
                b_label = "주간 한도"
            elif "five hour" in b_name.lower() or b.get("window") == "5h":
                b_label = "5시간 한도"
            else:
                b_label = b_name

            if b.get("disabled"):
                lines.append(f"• {b_label}: ⚪ 비활성 (주간 한도 소진)")
                continue

            frac = b.get("remaining_fraction")
            pct = int(round(frac * 100)) if frac is not None else 0
            icon = "🟢" if pct >= 50 else ("🟡" if pct >= 20 else "🔴")
            reset_raw = b.get("reset_time")
            if reset_raw:
                try:
                    dt = datetime.datetime.fromisoformat(reset_raw.replace("Z", "+00:00"))
                    time_str = dt.astimezone(kst).strftime("%m.%d %H:%M KST")
                    rel_str = _format_rel_time(dt)
                    lines.append(
                        f"• {b_label}: {icon} **{pct}%** (초기화: {time_str}, {rel_str})"
                    )
                except Exception:
                    lines.append(f"• {b_label}: {icon} **{pct}%**")
            else:
                lines.append(f"• {b_label}: {icon} **{pct}%**")
        lines.append("")

    return "\n".join(lines).strip()


async def get_agy_usage_data(timeout: int = 30) -> tuple[dict | None, str]:
    """agy CLI의 /usage 명령을 호출해 JSON 결과 딕셔너리와 원본 문자열을 반환한다."""
    agy_bin = _resolve_agy_bin()
    if not os.path.exists(agy_bin):
        return None, "⚠️ agy 실행 파일을 찾을 수 없습니다."

    cmd = [
        agy_bin,
        "-p",
        "/usage",
        "--output-format",
        "json",
        "--project",
        "oshyun-bot",
    ]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        if proc is not None:
            try:
                proc.kill()
                await proc.wait()
            except (ProcessLookupError, OSError):
                pass
        raise
    except asyncio.TimeoutError:
        if proc is not None:
            try:
                proc.kill()
                await proc.wait()
            except (ProcessLookupError, OSError):
                pass
        return None, f"⏱ AGY 사용량 조회 시간 초과 ({timeout}s)"
    except Exception as exc:
        return None, f"⚠️ AGY 사용량 조회 오류: {exc}"

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", "replace").strip()
        return None, f"⚠️ AGY 사용량 조회 실패 (코드 {proc.returncode}): {err_msg}"

    raw = stdout.decode("utf-8", "replace").strip()
    try:
        data = json.loads(raw)
        return data, raw
    except Exception:
        return None, raw


async def get_agy_usage_report(timeout: int = 30) -> str:
    """agy CLI의 /usage 명령을 호출해 현재 모델 쿼터 및 잔여량을 조회하고 포맷팅해 반환한다."""
    data, raw = await get_agy_usage_data(timeout=timeout)
    if data is None and raw.startswith(("⚠️", "⏱")):
        return raw
    return _format_agy_usage_json(raw)


DEFAULT_AGY_QUOTA_CACHE_FILE = os.getenv(
    "AGY_QUOTA_CACHE_FILE", os.path.expanduser("~/.cache/agy_quota_cache.json")
)
AGY_QUOTA_CACHE_TTL_SECONDS = 300  # 5분 캐시
AGY_QUOTA_ERROR_COOLDOWN_SECONDS = 30.0  # 실패 시 연속 재시도 방지 쿨다운

_quota_refresh_task: asyncio.Task | None = None
_quota_debounce_task: asyncio.Task | None = None
_quota_refresh_lock: asyncio.Lock | None = None
_quota_update_listeners: list[Callable[[dict[str, Any]], Any]] = []
_last_refresh_attempt_ts: float = 0.0
_last_refresh_success_ts: float = 0.0


def _get_refresh_lock() -> asyncio.Lock:
    global _quota_refresh_lock
    if _quota_refresh_lock is None:
        _quota_refresh_lock = asyncio.Lock()
    return _quota_refresh_lock


def register_quota_update_listener(callback: Callable[[dict[str, Any]], Any]) -> None:
    """쿼터 캐시가 갱신되었을 때 호출할 리스너(동기/비동기)를 등록한다."""
    if callback not in _quota_update_listeners:
        _quota_update_listeners.append(callback)


def unregister_quota_update_listener(callback: Callable[[dict[str, Any]], Any]) -> None:
    """등록된 쿼터 갱신 리스너를 제거한다."""
    if callback in _quota_update_listeners:
        _quota_update_listeners.remove(callback)


async def _notify_quota_update_listeners(usage_payload: dict[str, Any]) -> None:
    """등록된 모든 쿼터 갱신 리스너에게 최신 usage 페이로드를 전달한다."""
    for cb in list(_quota_update_listeners):
        try:
            res = cb(usage_payload)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.debug("[agy_quota] 갱신 리스너 호출 실패: %s", exc)


def _save_cached_quota(
    data: dict[str, Any],
    cache_file: str | None = None,
) -> tuple[float, str]:
    """AGY 쿼터 데이터를 ~/.cache/agy_quota_cache.json 에 원자적으로 저장한다."""
    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE
    now_ts = time.time()
    cached_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        from bot.core.json_store import write_json_atomic
        payload = {
            "timestamp": now_ts,
            "cached_at": cached_at,
            "ttl": AGY_QUOTA_CACHE_TTL_SECONDS,
            "data": data,
        }
        write_json_atomic(target_file, payload)
    except Exception:
        pass
    return now_ts, cached_at


def _load_cached_quota_file(cache_file: str | None = None) -> dict[str, Any] | None:
    """캐시 파일을 안전하게 읽어온다."""
    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE
    if not os.path.exists(target_file):
        return None
    try:
        with open(target_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _parse_quota_group_buckets(buckets: dict[str, Any]) -> dict[str, Any] | None:
    """단일 모델 그룹의 버킷 딕셔너리에서 5시간/주간 및 전체 버킷 목록을 추출한다."""
    if not isinstance(buckets, dict):
        return None

    five_hour = None
    weekly = None
    parsed_buckets: list[dict[str, Any]] = []

    for b_name, b in buckets.items():
        if not isinstance(b, dict):
            continue
        w = str(b.get("window", "")).lower()
        bn = str(b_name).lower()
        pct = b.get("pct")
        if pct is None:
            continue
        try:
            pct_val = round(float(pct), 1)
        except (ValueError, TypeError):
            continue

        reset_time = str(b.get("reset_time") or "")
        bucket_entry = {
            "name": str(b_name),
            "window": str(b.get("window") or ""),
            "pct": pct_val,
            "reset_time": reset_time,
        }
        parsed_buckets.append(bucket_entry)

        if "5h" in w or "five" in w or "5h" in bn or "five" in bn or "5 hour" in bn:
            five_hour = {"pct": pct_val, "reset_time": reset_time}
        elif "weekly" in w or "weekly" in bn or "week" in w or "week" in bn:
            weekly = {"pct": pct_val, "reset_time": reset_time}

    if not parsed_buckets:
        return None

    return {
        "five_hour": five_hour,
        "weekly": weekly,
        "buckets": parsed_buckets,
    }


def parse_quota_data_to_usage(
    data: dict[str, Any] | None,
    timestamp: float | None = None,
    cached_at: str | None = None,
    source: str = "agy CLI (/usage 캐시)",
) -> dict[str, Any] | None:
    """파싱된 쿼터 데이터({group: {bucket: {pct, window, reset_time}}})를 프론트엔드/상태 API용 객체로 변환한다."""
    if not isinstance(data, dict):
        return None

    groups: list[dict[str, Any]] = []
    primary_group: dict[str, Any] | None = None

    for g_name, buckets in data.items():
        parsed = _parse_quota_group_buckets(buckets)
        if not parsed:
            continue
        group_entry = {
            "name": str(g_name),
            "five_hour": parsed["five_hour"],
            "weekly": parsed["weekly"],
            "buckets": parsed["buckets"],
        }
        groups.append(group_entry)
        if primary_group is None and "gemini" in str(g_name).lower():
            primary_group = group_entry

    if primary_group is None and groups:
        primary_group = groups[0]

    if primary_group is None:
        return None

    five_hour = primary_group["five_hour"]
    weekly = primary_group["weekly"]

    if not five_hour and not weekly:
        return None

    parts = []
    if five_hour:
        parts.append(f"5h {round(five_hour['pct'])}%")
    if weekly:
        parts.append(f"W {round(weekly['pct'])}%")
    badge_text = " · ".join(parts)

    return {
        "five_hour": five_hour,
        "weekly": weekly,
        "badge_text": badge_text,
        "groups": groups,
        "timestamp": timestamp or time.time(),
        "cached_at": cached_at,
        "source": source,
    }


async def refresh_agy_quota_cache(
    timeout: int = 25,
    cache_file: str | None = None,
) -> dict[str, Any] | None:
    """agy -p /usage --output-format json 명령을 비동기 실행하여 캐시 파일을 갱신하고 리스너에 알린다."""
    global _last_refresh_attempt_ts, _last_refresh_success_ts
    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE
    agy_bin = _resolve_agy_bin()
    if not os.path.exists(agy_bin):
        return None

    async with _get_refresh_lock():
        _last_refresh_attempt_ts = time.time()
        cmd = [
            agy_bin,
            "-p",
            "/usage",
            "--output-format",
            "json",
            "--project",
            "oshyun-bot",
        ]
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.CancelledError:
            if proc:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            raise
        except Exception as exc:
            logger.debug("[agy_quota] /usage 실행 오류: %s", exc)
            if proc:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            return None

        if proc.returncode != 0:
            logger.debug("[agy_quota] /usage 비정상 종료: code=%s", proc.returncode)
            return None

        try:
            raw_json = json.loads(stdout.decode("utf-8", "replace"))
            groups = (
                raw_json.get("command", {}).get("data", {}).get("groups", [])
                or raw_json.get("groups", [])
            )
            result: dict[str, Any] = {}
            for g in groups:
                g_name = g.get("name", "Unknown")
                buckets: dict[str, Any] = {}
                for b in g.get("buckets", []):
                    b_name = b.get("name", b.get("id", "bucket"))
                    frac = b.get("remaining_fraction")
                    if frac is not None:
                        pct = round(frac * 100, 1)
                    else:
                        pct = b.get("pct")
                    buckets[b_name] = {
                        "pct": pct,
                        "window": b.get("window", ""),
                        "reset_time": b.get("reset_time", ""),
                    }
                result[g_name] = buckets

            if result:
                now_ts, cached_at = _save_cached_quota(result, cache_file=target_file)
                _last_refresh_success_ts = time.time()
                usage_payload = parse_quota_data_to_usage(
                    result,
                    timestamp=now_ts,
                    cached_at=cached_at,
                    source="agy CLI (/usage 캐시)",
                )
                if usage_payload:
                    await _notify_quota_update_listeners(usage_payload)
                return result
        except Exception as exc:
            logger.debug("[agy_quota] /usage JSON 파싱 오류: %s", exc)

        return None


def trigger_agy_quota_refresh_background(cache_file: str | None = None) -> None:
    """이벤트 루프가 활성화되어 있으면 백그라운드로 쿼터 갱신을 트리거한다."""
    global _quota_refresh_task
    if ("unittest" in sys.modules or "pytest" in sys.modules) and os.getenv("ALLOW_AGY_TEST_REFRESH") != "1":
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if _quota_refresh_task is not None and not _quota_refresh_task.done():
        return

    if (time.time() - _last_refresh_attempt_ts) < AGY_QUOTA_ERROR_COOLDOWN_SECONDS:
        return

    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE

    async def _runner():
        await refresh_agy_quota_cache(cache_file=target_file)

    _quota_refresh_task = loop.create_task(_runner())


def schedule_agy_quota_refresh_debounced(
    delay_seconds: float = 4.0,
    min_interval_seconds: float = 20.0,
    cache_file: str | None = None,
) -> None:
    """에이전트 턴 완료 후 디바운스(기본 4초)를 거쳐 백그라운드로 쿼터를 갱신한다."""
    global _quota_debounce_task
    if ("unittest" in sys.modules or "pytest" in sys.modules) and os.getenv("ALLOW_AGY_TEST_REFRESH") != "1":
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if _quota_debounce_task is not None and not _quota_debounce_task.done():
        _quota_debounce_task.cancel()

    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE

    async def _debounced_runner():
        try:
            await asyncio.sleep(max(0.1, delay_seconds))
            if (time.time() - _last_refresh_success_ts) < min_interval_seconds:
                return
            await refresh_agy_quota_cache(cache_file=target_file)
        except asyncio.CancelledError:
            return

    _quota_debounce_task = loop.create_task(_debounced_runner())


async def run_agy_quota_refresh_loop(
    interval_seconds: float | None = None,
    cache_file: str | None = None,
) -> None:
    """주기적으로 `agy -p /usage`를 호출하여 쿼터 캐시를 자동 동기화하는 백그라운드 루프."""
    default_interval = float(
        os.getenv("AGY_QUOTA_REFRESH_INTERVAL", str(AGY_QUOTA_CACHE_TTL_SECONDS))
    )
    interval = max(30.0, float(interval_seconds or default_interval))
    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE
    logger.info("[agy_quota] 주기적 쿼터 갱신 루프 시작 (주기=%.0f초)", interval)

    disk = _load_cached_quota_file(target_file)
    initial_delay = 0.0
    if isinstance(disk, dict) and isinstance(disk.get("timestamp"), (int, float)):
        elapsed = time.time() - float(disk["timestamp"])
        if 0 <= elapsed < interval:
            initial_delay = interval - elapsed

    try:
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        while True:
            await refresh_agy_quota_cache(cache_file=target_file)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("[agy_quota] 주기적 쿼터 갱신 루프 종료")
        return


def get_cached_agy_usage(
    allow_refresh: bool = True,
    cache_file: str | None = None,
) -> dict[str, Any] | None:
    """
    캐시 파일에서 쿼터 요약 정보를 O(1) 논블로킹으로 읽어 반환한다.
    캐시가 없거나 TTL(5분)이 만료되었으면 백그라운드 갱신을 트리거한다.
    Stale-While-Revalidate 패턴: 만료되었더라도 기존 캐시가 있으면 즉시 반환하고 갱신은 뒤에서 돈다.
    """
    target_file = cache_file or DEFAULT_AGY_QUOTA_CACHE_FILE
    cache = _load_cached_quota_file(target_file)
    data = None
    timestamp = None
    cached_at = None
    is_expired = True

    if isinstance(cache, dict):
        timestamp = cache.get("timestamp")
        data = cache.get("data")
        cached_at = cache.get("cached_at")
        if isinstance(timestamp, (int, float)):
            elapsed = time.time() - timestamp
            if 0 <= elapsed < AGY_QUOTA_CACHE_TTL_SECONDS:
                is_expired = False

    if (is_expired or data is None) and allow_refresh:
        trigger_agy_quota_refresh_background(cache_file=target_file)

    if data is not None:
        return parse_quota_data_to_usage(
            data,
            timestamp=timestamp,
            cached_at=cached_at,
            source="agy CLI (/usage 캐시)",
        )

    return None

