"""prompt_suggestions — 시간대(KST)별 사용자 메시지 패턴 분석 및 예상 프롬프트 추천 API."""

from __future__ import annotations

import json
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
            "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 오전 AM 스킨케어 루틴 추천해줘.",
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
            "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 피부 컨디션 기준 스킨케어 루틴 확인해줘.",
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
            "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 저녁 PM 스킨케어 루틴 추천해줘.",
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
            "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 저녁 PM 스킨케어 루틴 추천해줘.",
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
        "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 저녁 PM 스킨케어 루틴 추천해줘.",
        "keywords": ("저녁루틴", "저녁 루틴", "pm 루틴", "스킨케어", "바쿠치올", "레티날", "리들샷"),
        "slots": ("evening", "night"),
    },
    {
        "id": "skincare_am",
        "tag": "스킨케어",
        "title": "오전 스킨케어 루틴",
        "prompt": "전일(어제 AM/PM) 실제 완료 이력을 먼저 조회·대조·표시하고 오늘 오전 AM 스킨케어 루틴 추천해줘.",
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


def _extract_a2ui_context(text: str) -> dict[str, Any]:
    """응답 텍스트에서 a2ui 블록의 구조적 힌트를 추출하고 평문 본문을 분리한다."""
    raw = text or ""
    a2ui_titles: list[str] = []
    action_labels: list[str] = []
    has_selectable_steps = False
    has_actions = False

    def _collect_node(node: Any) -> None:
        nonlocal has_selectable_steps, has_actions
        if isinstance(node, list):
            for item in node:
                _collect_node(item)
            return
        if not isinstance(node, dict):
            return
        comp = str(node.get("c") or "").lower()
        data = node.get("d")
        if not isinstance(data, dict):
            return
        title = data.get("title")
        if isinstance(title, str) and title.strip():
            a2ui_titles.append(title.strip())
        if comp == "callout":
            msg = data.get("m")
            if isinstance(msg, str) and msg.strip():
                a2ui_titles.append(msg.strip()[:120])
            tags = data.get("tags")
            if isinstance(tags, list):
                a2ui_titles.extend(str(t).strip() for t in tags if str(t).strip())
        elif comp == "steps":
            if data.get("selectable"):
                has_selectable_steps = True
            items = data.get("items")
            if isinstance(items, list):
                for it in items[:5]:
                    if isinstance(it, dict) and it.get("k"):
                        a2ui_titles.append(str(it["k"]).strip())
            acts = data.get("actions")
            if isinstance(acts, list) and acts:
                has_actions = True
                for act in acts[:4]:
                    if isinstance(act, dict) and act.get("lbl"):
                        action_labels.append(str(act["lbl"]).strip())
        elif comp == "actions":
            btns = data.get("btns")
            if isinstance(btns, list) and btns:
                has_actions = True
                for btn in btns[:4]:
                    if isinstance(btn, dict) and btn.get("lbl"):
                        action_labels.append(str(btn["lbl"]).strip())

    def _replace_a2ui(match: re.Match[str]) -> str:
        body = match.group(1).strip()
        try:
            parsed = json.loads(body)
            _collect_node(parsed)
        except (ValueError, TypeError):
            pass
        return " "

    plain = re.sub(r"```a2ui\s*([\s\S]*?)```", _replace_a2ui, raw, flags=re.IGNORECASE)
    plain = re.sub(r"```[\s\S]*?```", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    return {
        "plain_text": plain,
        "titles": a2ui_titles,
        "action_labels": action_labels,
        "has_selectable_steps": has_selectable_steps,
        "has_actions": has_actions,
    }


_FOLLOWUP_DOMAIN_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "skincare",
        "tag": "스킨케어",
        "keywords": ("스킨케어", "루틴", "레티날", "리들샷", "바쿠치올", "선크림", "앰플", "토너", "크림", "피부", "장벽", "트러블", "진정"),
        "items": (
            ("루틴 완료 기록", "방금 추천한 스킨케어 루틴 완료 기록해줘."),
            ("궁합·쿨타임 체크", "현재 쿨타임 기준으로 다음번 사용 가능한 액티브 성분 알려줘."),
            ("다음 시간대 루틴", "다음 시간대(AM/PM) 스킨케어 루틴도 이어서 추천해줘."),
        ),
    },
    {
        "id": "mail",
        "tag": "메일",
        "keywords": ("메일", "미열람", "안 읽은", "안읽은", "수신함", "gmail", "뉴스레터", "발신자"),
        "items": (
            ("중요 메일만 요약", "중요 메일만 골라 핵심 내용과 필요 조치를 요약해줘."),
            ("불필요 메일 삭제", "광고·알림성 메일만 선택해서 삭제 진행할게."),
            ("읽음 처리 정리", "확인 끝난 메일은 읽음 처리하고 대기 건만 남겨줘."),
        ),
    },
    {
        "id": "calendar",
        "tag": "일정",
        "keywords": ("일정", "캘린더", "예약", "스케줄", "회의", "약속", "출장"),
        "items": (
            ("내일 일정 확인", "내일 캘린더 일정도 이어서 확인해줘."),
            ("충돌 시간대 점검", "겹치거나 빠듯한 일정이 있는지 체크해줘."),
            ("할 일 연동 정리", "일정에 맞춰 챙겨야 할 할 일 체크리스트로 정리해줘."),
        ),
    },
    {
        "id": "todo",
        "tag": "할 일",
        "keywords": ("할 일", "할일", "todo", "우선순위", "마감", "체크리스트", "미완료"),
        "items": (
            ("최우선 1개만", "지금 당장 끝내면 좋을 최우선 할 일 1개만 골라줘."),
            ("완료 항목 아카이브", "완료된 할 일 항목이 있으면 정리·아카이브해줘."),
            ("새 할 일 추가", "방금 이야기한 내용을 할 일 노트에 추가할 항목으로 정리해줘."),
        ),
    },
    {
        "id": "workout",
        "tag": "운동",
        "keywords": ("운동", "푸시업", "턱걸이", "풀업", "팔굽혀", "세트", "루틴"),
        "items": (
            ("오늘 운동 기록", "방금 말한 오늘 운동 기록을 노트에 저장해줘."),
            ("최근 7일 추이", "최근 7일 운동 기록과 누적 추이를 보여줘."),
            ("다음 목표 제안", "현재 기록 기준으로 다음 목표 세트 제안해줘."),
        ),
    },
    {
        "id": "finance_card",
        "tag": "금융 · 카드",
        "keywords": ("카드", "혜택", "실적", "고정지출", "가계부", "네이버페이", "결제", "구독", "자동납부"),
        "items": (
            ("실적·혜택 점검", "이번 달 남은 카드 실적과 놓친 혜택 체크해줘."),
            ("절감 포인트 찾기", "고정지출 중 줄이거나 정리할 수 있는 항목 알려줘."),
            ("카테고리별 비교", "최근 지출을 카테고리별로 간단히 비교해줘."),
        ),
    },
    {
        "id": "stock_invest",
        "tag": "주식 · 투자",
        "keywords": ("주식", "배당", "포트폴리오", "수익률", "etf", "매수", "매도", "종목"),
        "items": (
            ("비중 점검", "현재 포트폴리오 비중과 쏠림 여부를 점검해줘."),
            ("배당·수익 요약", "최근 배당과 누적 수익 현황만 핵심으로 요약해줘."),
            ("리밸런싱 제안", "현재 보유 기준 리밸런싱 포인트가 있는지 알려줘."),
        ),
    },
    {
        "id": "health_insurance",
        "tag": "건강 · 보험",
        "keywords": ("보험", "청구", "실손", "진료", "병원", "처방", "복약", "환급", "영수증"),
        "items": (
            ("미청구·예상환급액", "미청구 건과 약관 기준 예상환급액을 정리해줘."),
            ("필요 서류 체크", "청구에 필요한 서류 체크리스트를 알려줘."),
            ("복약 기록 확인", "최근 복약 기록과 진료 일지 동기화 상태 확인해줘."),
        ),
    },
    {
        "id": "vault_note",
        "tag": "볼트 · 노트",
        "keywords": ("볼트", "노트", "세컨브레인", "드리밍", "스크래치패드", "중복", "미분류", "위키링크"),
        "items": (
            ("중복·정리 점검", "추가로 정리하거나 통합할 중복 노트가 있는지 확인해줘."),
            ("핵심 3줄 요약", "방금 내용을 노트에 저장하기 좋게 핵심 3줄로 정리해줘."),
            ("연관 항목 확인", "이 주제와 연결된 할 일이나 최근 메모가 있는지 봐줘."),
        ),
    },
    {
        "id": "music_sheet",
        "tag": "악보",
        "keywords": ("악보", "합주", "코드", "타브", "기타", "마디", "송폼", "pdf"),
        "items": (
            ("코드·마디 검토", "코드 진행과 마디 박자 표기에 어색한 부분이 없는지 검토해줘."),
            ("가독성 배치 조정", "A4 2페이지 기준으로 줄바꿈과 여백을 더 깔끔하게 점검해줘."),
            ("연습 포인트 요약", "합주 전 체크할 핵심 연습 포인트만 요약해줘."),
        ),
    },
    {
        "id": "coding_deploy",
        "tag": "개발 · 배포",
        "keywords": ("코드", "버그", "수정", "구현", "테스트", "머지", "배포", "apk", "ota", "ui", "css", "api", "서버", "에러", "오류", "컴포넌트"),
        "items": (
            ("테스트·회귀 확인", "방금 변경의 엣지 케이스와 회귀 영향도 점검해줘."),
            ("남은 개선점 제안", "지금 구현 기준으로 바로 이어서 개선할 만한 포인트 2~3개 알려줘."),
            ("변경 요약 정리", "커밋/릴리스 노트용으로 핵심 변경 사항만 3줄 요약해줘."),
        ),
    },
    {
        "id": "food_recipe",
        "tag": "식재료 · 레시피",
        "keywords": ("식재료", "레시피", "요리", "장보기", "냉장고", "소비기한", "배달"),
        "items": (
            ("남은 재료 레시피", "현재 보유 식재료로 바로 만들 수 있는 간단 레시피 추천해줘."),
            ("장보기 목록 정리", "부족한 재료만 추려서 장보기 목록으로 정리해줘."),
            ("보관·소비기한", "먼저 소진해야 할 식재료 순서를 알려줘."),
        ),
    },
)

_GENERIC_FOLLOWUPS: tuple[tuple[str, str], ...] = (
    ("핵심 3줄 요약", "방금 내용을 핵심 3줄로만 압축해줘."),
    ("다음 액션 제안", "바로 이어서 진행할 만한 다음 액션 2~3개 제안해줘."),
    ("대안·다른 관점", "다른 접근이나 더 나은 대안이 있는지 비교해줘."),
)

_ERROR_KEYWORDS = ("오류", "에러", "실패", "안 됨", "안됨", "exception", "traceback", "failed")
_QUESTION_KEYWORDS = ("?", "할까요", "드릴까요", "원하시면", "필요 시", "진행할까요", "알려주")
_OPTIONS_KEYWORDS = ("비교", "옵션", "후보", "장단점", "추천", "선택지")


def _strip_runtime_noise(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if raw.startswith("[런타임 작업 메타데이터]"):
        marker = "[작업 지시]"
        idx = raw.find(marker)
        if idx != -1:
            raw = raw[idx + len(marker) :].strip()
    return raw


def _fetch_room_recent_messages(db_path: Path, room_id: str, limit: int = 4) -> list[dict[str, str]]:
    if not room_id or not db_path.exists():
        return []
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(str(db_path), timeout=2.0)
        except sqlite3.Error as exc:
            logger.debug("followup DB open skipped: %s", exc)
            return []
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT role, text FROM messages "
            "WHERE room_id = ? AND role IN ('user', 'assistant', 'bot') "
            "ORDER BY created_at DESC LIMIT ?",
            (room_id, max(1, min(8, int(limit)))),
        )
        rows = cur.fetchall()
        rows.reverse()
        return [
            {
                "role": "assistant" if str(r[0]) == "bot" else str(r[0]),
                "text": str(r[1] or ""),
            }
            for r in rows
            if str(r[1] or "").strip()
        ]
    except sqlite3.Error as exc:
        logger.debug("followup DB query failed: %s", exc)
        return []
    finally:
        conn.close()


def generate_followup_suggestions(
    turns: list[dict[str, Any]],
    *,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """최신 1~2턴(사용자 질문 + 최종 응답/A2UI 맥락)에서 경량 규칙 기반 후속 추천 칩 2~4개를 생성한다."""
    clamped_limit = max(MIN_LIMIT, min(MAX_LIMIT, int(limit)))
    normalized: list[dict[str, str]] = []
    for item in turns[-4:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        if role == "bot":
            role = "assistant"
        if role not in ("user", "assistant"):
            continue
        text = _strip_runtime_noise(str(item.get("text") or ""))
        if not text:
            continue
        normalized.append({"role": role, "text": text})

    if not normalized:
        return {
            "ok": True,
            "mode": "followup",
            "label": "",
            "matchCount": 0,
            "suggestions": [],
        }

    last_user_text = next(
        (m["text"] for m in reversed(normalized) if m["role"] == "user"),
        "",
    )
    last_assistant_raw = next(
        (m["text"] for m in reversed(normalized) if m["role"] == "assistant"),
        "",
    )

    a2ui_ctx = _extract_a2ui_context(last_assistant_raw)
    last_assistant_plain = str(a2ui_ctx["plain_text"])
    a2ui_hint_text = " ".join(str(t) for t in a2ui_ctx["titles"])

    combined_recent = " ".join(
        part for part in (last_user_text, last_assistant_plain[:800], a2ui_hint_text[:400]) if part
    ).lower()
    if not combined_recent.strip():
        return {
            "ok": True,
            "mode": "followup",
            "label": "",
            "matchCount": 0,
            "suggestions": [],
        }

    last_user_key = _normalize_prompt_key(last_user_text)
    suggestions: list[dict[str, Any]] = []
    seen_prompts: set[str] = {last_user_key} if last_user_key else set()
    seen_titles: set[str] = set()

    def _add(title: str, prompt: str, tag: str, source: str) -> None:
        if len(suggestions) >= clamped_limit:
            return
        t_key = _normalize_prompt_key(title)
        p_key = _normalize_prompt_key(prompt)
        if not t_key or not p_key or t_key in seen_titles or p_key in seen_prompts:
            return
        suggestions.append(
            {
                "id": f"fu-{source}-{len(suggestions)}",
                "tag": tag,
                "title": _short_title(title, max_len=20),
                "prompt": prompt.strip(),
                "source": source,
            }
        )
        seen_titles.add(t_key)
        seen_prompts.add(p_key)

    # 후보 풀 분리 후 깔끔하게 인터리빙(섞기)하여 반환
    urgent_candidates: list[tuple[str, str, str, str]] = []
    context_candidates: list[tuple[str, str, str, str]] = []
    domain_candidates: list[tuple[str, str, str, str]] = []

    # 1순위: 오류 · 선택형 A2UI 긴급 시그널
    if any(kw in last_assistant_plain.lower() for kw in _ERROR_KEYWORDS):
        urgent_candidates.append(
            ("원인 분석·바로 수정", "방금 발생한 오류의 원인을 분석하고 바로 수정해줘.", "오류 대응", "context")
        )
    elif a2ui_ctx["has_selectable_steps"]:
        urgent_candidates.append(
            ("추천 항목 일괄 처리", "방금 목록에서 우선 처리할 항목부터 정리해줘.", "후속 실행", "a2ui")
        )

    # 직전 응답 A2UI 액션 버튼 라벨 활용 (템플릿 변수 포함 항목 제외)
    for raw_lbl in a2ui_ctx["action_labels"]:
        lbl = str(raw_lbl).strip()
        if not lbl or len(lbl) > 20 or "{{" in lbl:
            continue
        context_candidates.append((lbl, f"방금 제안한 '{lbl}' 작업을 진행해줘.", "추천 액션", "a2ui"))
        if len(context_candidates) >= 2:
            break

    # 질문·비교·장문 맥락 기반 추천 액션
    if any(kw in last_assistant_plain[-200:] for kw in _QUESTION_KEYWORDS) and last_assistant_plain:
        context_candidates.append(("응, 그대로 진행해줘", "응, 제안한 대로 그대로 진행해줘.", "추천 액션", "context"))

    if (
        any(kw in last_assistant_plain for kw in _OPTIONS_KEYWORDS)
        or last_assistant_plain.count("- ") >= 2
    ):
        context_candidates.append(("가장 추천하는 1개만", "방금 내용 중 가장 추천하는 선택지 1개만 골라줘.", "압축 선택", "context"))

    if len(last_assistant_plain) > 320:
        context_candidates.append(("핵심 3줄로 요약", "방금 답변을 핵심 3줄로만 압축해줘.", "요약", "context"))

    # 2순위: 도메인 매칭 점수 상위 1~2개 도메인 (라운드 로빈으로 편중 방지)
    scored_domains: list[tuple[int, dict[str, Any]]] = []
    user_low = last_user_text.lower()
    for rule in _FOLLOWUP_DOMAIN_RULES:
        score = sum(1 for kw in rule["keywords"] if kw in combined_recent)
        score += sum(1 for kw in rule["keywords"] if kw in user_low)
        if score > 0:
            scored_domains.append((score, rule))
    scored_domains.sort(key=lambda pair: pair[0], reverse=True)

    match_count = len(scored_domains)
    top_rules = [rule for _, rule in scored_domains[:2]]
    max_items = max((len(rule["items"]) for rule in top_rules), default=0)
    for idx in range(max_items):
        for rule in top_rules:
            items = rule["items"]
            if idx < len(items):
                title, prompt = items[idx]
                domain_candidates.append((title, prompt, str(rule["tag"]), "followup"))

    # 배치: 긴급 시그널 → 대표 도메인(없으면 맥락) 1개 → 맥락 액션·도메인 추천 교차 혼합 → 범용 폴백
    if urgent_candidates:
        _add(*urgent_candidates[0])
    elif domain_candidates:
        _add(*domain_candidates.pop(0))

    max_mix = max(len(context_candidates), len(domain_candidates))
    for idx in range(max_mix):
        if len(suggestions) >= clamped_limit:
            break
        if idx < len(context_candidates):
            _add(*context_candidates[idx])
        if len(suggestions) >= clamped_limit:
            break
        if idx < len(domain_candidates):
            _add(*domain_candidates[idx])

    for title, prompt in _GENERIC_FOLLOWUPS:
        if len(suggestions) >= clamped_limit:
            break
        _add(title, prompt, "추천", "fallback")

    return {
        "ok": True,
        "mode": "followup",
        "label": "",
        "matchCount": match_count,
        "suggestions": suggestions,
    }


async def handle_prompt_followups(request: web.Request) -> web.Response:
    """GET/POST /api/prompts/followups — 최신 1~2턴 기반 후속 추천 프롬프트 반환."""
    limit = DEFAULT_LIMIT
    room_id = ""
    turns: list[dict[str, Any]] = []

    if request.method == "POST":
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "json body must be an object"}, status=400)
        raw_limit = body.get("limit")
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                return web.json_response({"ok": False, "error": "invalid limit parameter"}, status=400)
        room_id = str(body.get("roomId") or body.get("room_id") or "").strip()
        raw_turns = body.get("turns") or body.get("messages")
        if isinstance(raw_turns, list):
            turns = raw_turns
    else:
        raw_limit = request.query.get("limit")
        if raw_limit is not None and raw_limit.strip() != "":
            try:
                limit = int(raw_limit)
            except ValueError:
                return web.json_response({"ok": False, "error": "invalid limit parameter"}, status=400)
        room_id = str(request.query.get("room_id") or request.query.get("roomId") or "").strip()

    if not turns and room_id:
        turns = _fetch_room_recent_messages(Path(chat_db.CHAT_DB_FILE), room_id, limit=4)

    payload = generate_followup_suggestions(turns, limit=limit)
    return web.json_response(payload)


def register_prompt_suggestions_routes(web_app: web.Application) -> None:
    """시간대별 예상 프롬프트 및 직전 대화 기반 후속 추천 라우트를 등록한다."""
    web_app.router.add_get("/api/prompts/suggestions", handle_prompt_suggestions)
    web_app.router.add_get("/api/prompts/followups", handle_prompt_followups)
    web_app.router.add_post("/api/prompts/followups", handle_prompt_followups)
