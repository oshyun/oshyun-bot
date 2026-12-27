"""prompt_suggestions — 시간대(KST)별 사용자 메시지 패턴 분석 및 예상 프롬프트 추천 API."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from bot.core import chat_db

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
DEFAULT_LIMIT = 4
MIN_LIMIT = 1
MAX_LIMIT = 6
MAX_SCAN_MESSAGES = 2000
RECENCY_WINDOW_SEC = 14 * 24 * 3600

# (slot_id, 한글 라벨, 시작 시(포함), 종료 시(미포함)) — 24시간을 감싸는 밤(22~5) 포함
_TIME_SLOTS: tuple[tuple[str, str], ...] = (
    ("morning", "아침"),
    ("lunch", "점심"),
    ("afternoon", "오후"),
    ("evening", "저녁"),
    ("night", "밤"),
)

_SLOT_LABELS: dict[str, str] = dict(_TIME_SLOTS)

# 시간대별 기본 폴백 추천 프롬프트
TIME_SLOT_DEFAULTS: dict[str, list[dict[str, str]]] = {
    "morning": [
        {
            "tag": "모닝 브리핑",
            "title": "오늘 일정·할 일 정리",
            "prompt": "오늘 캘린더 일정과 개인/업무 할 일 노트를 확인해서 우선순위별로 정리해줘.",
        },
        {
            "tag": "스킨케어",
            "title": "오전 AM 스킨케어 루틴",
            "prompt": "오늘 오전 AM 스킨케어 루틴 추천해줘.",
        },
        {
            "tag": "메일",
            "title": "미열람 메일 정리",
            "prompt": "안 읽은 메일 조회해서 중요한 것만 요약하고 정리하자.",
        },
        {
            "tag": "운동",
            "title": "오늘 운동 현황 확인",
            "prompt": "최근 운동 기록 확인해서 오늘 추천 루틴 알려줘.",
        },
    ],
    "lunch": [
        {
            "tag": "메일",
            "title": "안 읽은 메일 정리",
            "prompt": "안 읽은 메일 조회해서 카테고리별로 정리하자.",
        },
        {
            "tag": "할 일",
            "title": "오후 남은 할 일 점검",
            "prompt": "오늘 남은 개인/업무 할 일을 우선순위대로 브리핑해줘.",
        },
        {
            "tag": "금융",
            "title": "카드·고정지출 확인",
            "prompt": "최근 카드 실적과 고정지출 현황을 간단히 확인해줘.",
        },
        {
            "tag": "스킨케어",
            "title": "오늘 스킨케어 체크",
            "prompt": "오늘 피부 컨디션 기준 스킨케어 루틴 확인해줘.",
        },
    ],
    "afternoon": [
        {
            "tag": "개발",
            "title": "봇 상태·진행 작업 확인",
            "prompt": "현재 활성 에이전트와 최근 작업 진행 상황을 요약해줘.",
        },
        {
            "tag": "할 일",
            "title": "오늘 마감 할 일 체크",
            "prompt": "오늘 마감하거나 놓친 할 일이 있는지 확인해줘.",
        },
        {
            "tag": "금융",
            "title": "보험·청구 현황 점검",
            "prompt": "최근 진료기록과 보험청구 대시보드를 확인해서 미청구 건을 알려줘.",
        },
        {
            "tag": "볼트",
            "title": "최근 수정 노트 요약",
            "prompt": "세컨브레인 볼트에서 최근 수정된 노트와 미정리 메모를 요약해줘.",
        },
    ],
    "evening": [
        {
            "tag": "일정",
            "title": "내일 일정 미리 보기",
            "prompt": "내일 캘린더 일정과 챙겨야 할 할 일을 미리 정리해줘.",
        },
        {
            "tag": "스킨케어",
            "title": "저녁 PM 스킨케어 루틴",
            "prompt": "오늘 저녁 PM 스킨케어 루틴 추천해줘.",
        },
        {
            "tag": "운동",
            "title": "오늘 운동 기록 남기기",
            "prompt": "최근 운동 기록 보여주고 오늘 운동 기록할 준비해줘.",
        },
        {
            "tag": "볼트",
            "title": "오늘 대화·메모 정리",
            "prompt": "오늘 처리한 내용과 미분류 메모를 간결하게 요약해줘.",
        },
    ],
    "night": [
        {
            "tag": "스킨케어",
            "title": "저녁 스킨케어 루틴",
            "prompt": "오늘 저녁 PM 스킨케어 루틴 추천해줘.",
        },
        {
            "tag": "볼트",
            "title": "세컨브레인 정리 점검",
            "prompt": "세컨브레인 볼트에서 정리나 중복 확인이 필요한 노트가 있는지 조사해줘.",
        },
        {
            "tag": "금융",
            "title": "카드 혜택·지출 확인",
            "prompt": "카드 혜택 정리와 최근 고정지출 현황을 간단히 브리핑해줘.",
        },
        {
            "tag": "일정",
            "title": "내일 일정·할 일 브리핑",
            "prompt": "내일 일정과 우선순위가 높은 할 일을 핵심만 정리해줘.",
        },
    ],
}

# 자연어 표현 변형을 흡수하기 위한 도메인 키워드 패턴 테이블
_TOPIC_PATTERNS: tuple[dict[str, Any], ...] = (
    {
        "id": "skincare_pm",
        "tag": "스킨케어",
        "title": "저녁 스킨케어 루틴",
        "prompt": "오늘 저녁 PM 스킨케어 루틴 추천해줘.",
        "keywords": ("저녁루틴", "저녁 루틴", "pm 루틴", "스킨케어", "바쿠치올", "레티날", "리들샷"),
        "slots": ("evening", "night"),
    },
    {
        "id": "skincare_am",
        "tag": "스킨케어",
        "title": "오전 스킨케어 루틴",
        "prompt": "오늘 오전 AM 스킨케어 루틴 추천해줘.",
        "keywords": ("아침루틴", "오전루틴", "am 루틴", "선크림", "스킨케어"),
        "slots": ("morning", "lunch"),
    },
    {
        "id": "mail_cleanup",
        "tag": "메일",
        "title": "안 읽은 메일 정리",
        "prompt": "안 읽은 메일 조회해서 카테고리별로 정리하자.",
        "keywords": ("메일", "안읽은", "안 읽은", "미열람", "메일분류", "gmail"),
    },
    {
        "id": "calendar_today",
        "tag": "일정",
        "title": "오늘 일정·할 일 정리",
        "prompt": "오늘 캘린더 일정과 할 일을 확인해서 우선순위별로 정리해줘.",
        "keywords": ("일정", "캘린더", "오늘 뭐", "내일 일정", "스케줄"),
    },
    {
        "id": "todo_check",
        "tag": "할 일",
        "title": "할 일 현황 점검",
        "prompt": "개인/업무 할 일 노트를 확인해서 우선순위별로 브리핑해줘.",
        "keywords": ("할일", "할 일", "todo", "남은 거", "처리안된", "처리 안된"),
    },
    {
        "id": "workout",
        "tag": "운동",
        "title": "운동 기록·추천",
        "prompt": "최근 운동 기록을 확인하고 오늘 운동 계획을 알려줘.",
        "keywords": ("운동", "푸시업", "턱걸이", "풀업", "팔굽혀"),
    },
    {
        "id": "finance_card",
        "tag": "금융",
        "title": "카드 혜택·지출 확인",
        "prompt": "보유 카드 혜택과 최근 고정지출 현황을 간단히 알려줘.",
        "keywords": ("카드", "할인카드", "혜택", "고정지출", "가계부", "네이버페이", "실적", "자동납부"),
    },
    {
        "id": "health_insurance",
        "tag": "건강 · 보험",
        "title": "진료·보험 청구 확인",
        "prompt": "최근 진료기록과 보험청구 대시보드를 확인해서 미청구 건을 알려줘.",
        "keywords": ("보험", "청구", "실손", "진료", "병원", "처방", "약 복용", "인레이"),
    },
    {
        "id": "vault_review",
        "tag": "볼트",
        "title": "세컨브레인 정리 점검",
        "prompt": "세컨브레인 볼트에서 정리나 중복 확인이 필요한 노트를 요약해줘.",
        "keywords": ("세컨브레인", "볼트", "드리밍", "스크래치패드", "중복", "미분류", "노트"),
    },
    {
        "id": "token_burn",
        "tag": "개발",
        "title": "코드버닝·작업 상태 확인",
        "prompt": "현재 코드버닝 상태와 대기 중인 개발 작업을 확인해줘.",
        "keywords": ("코드버닝", "토큰버닝", "버닝", "머지해"),
    },
    {
        "id": "ota_deploy",
        "tag": "앱 · 배포",
        "title": "APK·OTA 배포 상태 확인",
        "prompt": "최근 APK 빌드와 OTA 배포 동기화 상태를 확인해줘.",
        "keywords": ("apk", "ota", "배포", "위젯", "android", "아이패드", "맥앱"),
    },
)

# 단순 추임새·시스템 메타데이터 필터
_NOISE_PREFIXES = (
    "[런타임",
    "[정기",
    "[자동",
    "[시스템",
    "[오류",
    "[위임",
    "**작업",
    "/",
)

_FILLER_TEXTS = {
    "안녕",
    "안녕하세요",
    "응",
    "네",
    "예",
    "아니",
    "확인",
    "고마워",
    "감사",
    "감사합니다",
    "유지해줘",
    "그대로 유지",
    "모두 구현해",
    "전부 수정해",
    "진행해",
    "진행해줘",
    "오케이",
    "ok",
    "마스터",
    "테스트",
    "ㅇㅇ",
    "ㅋㅋ",
}


def resolve_kst_time_slot(hour: int) -> tuple[str, str]:
    """KST 시각(0~23)을 (slot_id, 한글 라벨)로 변환한다."""
    h = int(hour) % 24
    if 5 <= h < 11:
        return "morning", "아침"
    if 11 <= h < 14:
        return "lunch", "점심"
    if 14 <= h < 18:
        return "afternoon", "오후"
    if 18 <= h < 22:
        return "evening", "저녁"
    return "night", "밤"


def _normalize_prompt_key(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip())
    cleaned = cleaned.rstrip(".?!~…")
    return cleaned.lower()


def _is_usable_user_prompt(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 3 or len(t) > 72:
        return False
    if "\n" in t and len(t) > 48:
        return False
    if any(t.startswith(prefix) for prefix in _NOISE_PREFIXES):
        return False
    key = _normalize_prompt_key(t)
    if not key or key in _FILLER_TEXTS or key.startswith(("http://", "https://")):
        return False
    return True


def _short_title(text: str, max_len: int = 24) -> str:
    single = re.sub(r"\s+", " ", text.strip())
    if len(single) <= max_len:
        return single
    return single[: max_len - 1].rstrip() + "…"


def _infer_tag(text: str, slot_label: str) -> str:
    low = text.lower()
    for pat in _TOPIC_PATTERNS:
        if any(kw in low for kw in pat["keywords"]):
            return str(pat["tag"])
    return f"{slot_label} 자주씀"


def _fetch_user_messages(db_path: Path) -> list[tuple[str, float]]:
    if not db_path.exists():
        return []
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(str(db_path), timeout=2.0)
        except sqlite3.Error as exc:
            logger.debug("prompt_suggestions DB open skipped: %s", exc)
            return []
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT text, created_at FROM messages "
            "WHERE role = 'user' AND created_at IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?",
            (MAX_SCAN_MESSAGES,),
        )
        return [(str(r[0] or ""), float(r[1])) for r in cur.fetchall() if r[1] is not None]
    except sqlite3.Error as exc:
        logger.debug("prompt_suggestions DB query failed: %s", exc)
        return []
    finally:
        conn.close()


def extract_time_slot_suggestions(
    *,
    hour: int | None = None,
    limit: int = DEFAULT_LIMIT,
    db_path: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """chat.db의 KST 시간대별 사용자 메시지 패턴을 분석해 추천 프롬프트를 반환한다."""
    ref_ts = float(now_ts) if now_ts is not None else time.time()
    target_hour = (
        int(hour) % 24
        if hour is not None
        else datetime.fromtimestamp(ref_ts, tz=KST).hour
    )
    slot_id, slot_label = resolve_kst_time_slot(target_hour)
    clamped_limit = max(MIN_LIMIT, min(MAX_LIMIT, int(limit)))
    target_db = Path(db_path) if db_path is not None else Path(chat_db.CHAT_DB_FILE)

    rows = _fetch_user_messages(target_db)

    exact_scores: dict[str, float] = {}
    exact_counts: Counter[str] = Counter()
    exact_display: dict[str, str] = {}
    pattern_scores: dict[str, float] = {}
    pattern_counts: Counter[str] = Counter()
    sample_count = 0

    for raw_text, created_at in rows:
        try:
            msg_hour = datetime.fromtimestamp(created_at, tz=KST).hour
        except (OSError, OverflowError, ValueError):
            continue
        msg_slot, _ = resolve_kst_time_slot(msg_hour)
        if msg_slot != slot_id:
            continue
        if not _is_usable_user_prompt(raw_text):
            continue

        sample_count += 1
        age_sec = max(0.0, ref_ts - created_at)
        weight = 1.5 if age_sec <= RECENCY_WINDOW_SEC else 1.0

        clean_text = re.sub(r"\s+", " ", raw_text.strip())
        norm_key = _normalize_prompt_key(clean_text)
        exact_counts[norm_key] += 1
        exact_scores[norm_key] = exact_scores.get(norm_key, 0.0) + weight
        exact_display.setdefault(norm_key, clean_text)

        low = clean_text.lower()
        for pat in _TOPIC_PATTERNS:
            allowed_slots = pat.get("slots")
            if allowed_slots and slot_id not in allowed_slots:
                continue
            if any(kw in low for kw in pat["keywords"]):
                pid = str(pat["id"])
                pattern_counts[pid] += 1
                pattern_scores[pid] = pattern_scores.get(pid, 0.0) + weight

    suggestions: list[dict[str, Any]] = []
    seen_prompt_keys: set[str] = set()
    seen_tags: set[str] = set()

    # 1순위: 동일 시간대에 2회 이상 실제 반복 입력한 프롬프트
    ranked_exact = sorted(
        (k for k, cnt in exact_counts.items() if cnt >= 2),
        key=lambda k: (exact_scores[k], exact_counts[k]),
        reverse=True,
    )
    for key in ranked_exact:
        if len(suggestions) >= clamped_limit:
            break
        prompt_text = exact_display[key]
        tag = _infer_tag(prompt_text, slot_label)
        suggestions.append(
            {
                "id": f"hist-{len(suggestions)}",
                "tag": tag,
                "title": _short_title(prompt_text),
                "prompt": prompt_text,
                "count": int(exact_counts[key]),
                "source": "history",
            }
        )
        seen_prompt_keys.add(key)

    # 2순위: 동일 시간대 실제 발화에서 빈출된 도메인 패턴
    pat_by_id = {str(p["id"]): p for p in _TOPIC_PATTERNS}
    ranked_patterns = sorted(
        pattern_counts.keys(),
        key=lambda pid: (pattern_scores[pid], pattern_counts[pid]),
        reverse=True,
    )
    for pid in ranked_patterns:
        if len(suggestions) >= clamped_limit:
            break
        pat = pat_by_id[pid]
        prompt_text = str(pat["prompt"])
        pkey = _normalize_prompt_key(prompt_text)
        tag = str(pat["tag"])
        if pkey in seen_prompt_keys or tag in seen_tags:
            continue
        suggestions.append(
            {
                "id": f"pat-{pid}",
                "tag": tag,
                "title": str(pat["title"]),
                "prompt": prompt_text,
                "count": int(pattern_counts[pid]),
                "source": "pattern",
            }
        )
        seen_prompt_keys.add(pkey)
        seen_tags.add(tag)

    # 3순위: 시간대별 기본 폴백 추천
    for idx, item in enumerate(TIME_SLOT_DEFAULTS.get(slot_id, TIME_SLOT_DEFAULTS["night"])):
        if len(suggestions) >= clamped_limit:
            break
        prompt_text = item["prompt"]
        pkey = _normalize_prompt_key(prompt_text)
        tag = item["tag"]
        if pkey in seen_prompt_keys or tag in seen_tags:
            continue
        suggestions.append(
            {
                "id": f"def-{slot_id}-{idx}",
                "tag": tag,
                "title": item["title"],
                "prompt": prompt_text,
                "count": 0,
                "source": "default",
            }
        )
        seen_prompt_keys.add(pkey)
        seen_tags.add(tag)

    return {
        "ok": True,
        "slot": slot_id,
        "slotLabel": slot_label,
        "hour": target_hour,
        "timezone": "Asia/Seoul",
        "sampleCount": sample_count,
        "suggestions": suggestions,
    }


async def handle_prompt_suggestions(request: web.Request) -> web.Response:
    """GET /api/prompts/suggestions — 현재(또는 지정) KST 시간대 예상 프롬프트 반환."""
    hour: int | None = None
    raw_hour = request.query.get("hour")
    if raw_hour is not None and raw_hour.strip() != "":
        try:
            hour = int(raw_hour)
            if not (0 <= hour <= 23):
                return web.json_response(
                    {"ok": False, "error": "hour must be between 0 and 23"},
                    status=400,
                )
        except ValueError:
            return web.json_response(
                {"ok": False, "error": "invalid hour parameter"},
                status=400,
            )

    limit = DEFAULT_LIMIT
    raw_limit = request.query.get("limit")
    if raw_limit is not None and raw_limit.strip() != "":
        try:
            limit = int(raw_limit)
        except ValueError:
            return web.json_response(
                {"ok": False, "error": "invalid limit parameter"},
                status=400,
            )

    payload = extract_time_slot_suggestions(hour=hour, limit=limit)
    return web.json_response(payload)


def register_prompt_suggestions_routes(web_app: web.Application) -> None:
    """시간대별 예상 프롬프트 추천 라우트를 등록한다."""
    web_app.router.add_get("/api/prompts/suggestions", handle_prompt_suggestions)
