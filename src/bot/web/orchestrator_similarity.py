"""orchestrator_similarity — 채팅방 주제 유사도 스코어링, 후보 방 수집 및 대상 방 식별자 해결."""

from __future__ import annotations

import os
import re
import time

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
from bot.web.orchestrator_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _is_orchestrator_room_id,
    _is_room_currently_running,
)
from bot.web.runtime_state import _get_mod_attr

_TOPIC_STOPWORDS = frozenset({
    "새", "신규", "대화", "대화방", "채팅", "채팅방", "작업", "작업방", "방", "세션",
    "에이전트", "하위", "마스터", "슬레이브", "테스트", "test", "샘플", "sample",
    "room", "session", "agent", "질문", "요청", "지시", "확인", "정리", "조사",
    "분석", "점검", "작성", "보고", "보고서", "가이드", "요약", "브리핑", "안내",
    "목록", "현황", "내역", "내용", "결과", "상태", "관련", "대한", "대해서", "통한",
    "위한", "대해", "최근", "현재", "전체", "주요", "상세", "간략히", "빠르게",
    "해줘", "해주세요", "알려줘", "알려주세요", "보여줘", "찾아줘", "만들어줘",
    "수정", "추가", "삭제", "업데이트", "개선", "적용", "검증", "진행", "실행",
    "완료", "처리", "방법", "기준", "규칙", "문제", "해결", "다시",
    "중인", "원인", "파악", "첨부", "이미지", "스크린샷", "캡처", "사진", "경로",
    "링크", "기존", "이전", "해당", "계속", "전부", "표시", "생성", "변경", "동작",
    "사용", "기반", "필요", "가능", "여부", "경우", "부분", "항목", "방식", "형태",
    "위치", "이후", "위해", "통해", "때문", "jpeg", "jpg", "png", "webp", "gif",
    "pdf", "json", "txt", "log", "html", "css",
})

_GENERIC_SINGLE_TOKENS = frozenset({
    "웹", "ui", "ux", "앱", "봇", "코드", "버그", "기능", "설정", "화면",
    "노트", "볼트", "옵시디언", "문서", "파일", "시스템", "서버", "오류", "에러",
    "패널", "버튼", "체크리스트", "메시지", "응답", "입력", "출력", "패치",
    "배포", "빌드", "지침", "기본값", "스크립트",
})

_KO_MULTI_SUFFIXES = (
    "해주세요", "알려주세요", "확인해줘", "정리해줘", "해결해줘",
    "으로는", "에서는", "에서", "에게", "한테", "으로", "부터", "까지",
    "처럼", "보다", "마다", "이랑", "하고", "에는", "에도", "해줘",
    "알려줘", "입니다", "합니다",
)

_SIMILAR_ROOM_THRESHOLD = 0.55
_TITLE_DISCONNECT_HISTORY_THRESHOLD = 0.72
_REAL_EPOCH_TS_MIN = 1_000_000_000.0


def _default_reuse_max_age_seconds() -> float:
    try:
        hours = float(os.getenv("ORCHESTRATOR_REUSE_MAX_AGE_HOURS", "72").strip() or "72")
    except ValueError:
        hours = 72.0
    return max(0.0, hours * 3600.0)


_SIMILAR_ROOM_MAX_AGE_SECONDS = _default_reuse_max_age_seconds()

_RE_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_RE_FILE_PATH = re.compile(
    r"(?:[A-Za-z]:\\|/(?:Users|home|var|tmp|opt|etc|Volumes)/|\.{1,2}/|data/attached_files/)[^\s,)\]'\"<>]+"
)
_RE_WORKER_BOILERPLATE = re.compile(
    r"\[(?:런타임 작업 메타데이터|봇개발 하위 워커(?: 동작)? 규칙)\][\s\S]*?(?=\[작업 지시\]|$)"
)
_RE_ATTACH_LABEL = re.compile(r"첨부\s*(?:이미지|스크린샷|파일|사진)\s*(?:\d+\s*장)?\s*[:：]?")
_RE_HEX_OR_LONG_NUM = re.compile(r"\b(?:[0-9a-f]{8,}|\d{8,})\b", re.IGNORECASE)


def _strip_noise_patterns(text: str) -> str:
    """파일 경로·URL·워커 보일러플레이트·첨부 라벨·해시 ID 등 주제와 무관한 잡음을 제거한다."""
    s = str(text or "")
    if not s:
        return ""
    s = _RE_WORKER_BOILERPLATE.sub(" ", s)
    s = _RE_URL.sub(" ", s)
    s = _RE_FILE_PATH.sub(" ", s)
    s = _RE_ATTACH_LABEL.sub(" ", s)
    s = _RE_HEX_OR_LONG_NUM.sub(" ", s)
    return s


def _strip_ko_suffix(token: str) -> str:
    """한국어 조사·어미를 제거하되, 받침 조건과 최소 길이를 검사해 원형 훼손을 막는다."""
    for suffix in _KO_MULTI_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 2:
            return token[: -len(suffix)]
    if len(token) < 3:
        return token
    last = token[-1]
    prev = token[-2]
    if "가" <= prev <= "힣":
        jong = (ord(prev) - 0xAC00) % 28
        if last in ("은", "을") and jong != 0:
            return token[:-1]
        if last in ("는", "가", "를") and jong == 0:
            return token[:-1]
        if last == "로" and jong in (0, 8):
            return token[:-1]
        if last in ("에", "의"):
            return token[:-1]
    return token


def _extract_ordered_tokens(text: str) -> list[str]:
    """텍스트에서 경로·URL·불용어·조사를 제거한 핵심 주제 토큰 리스트(순서 유지)를 추출한다."""
    if not text:
        return []
    cleaned = _strip_noise_patterns(text)
    raw_matches = re.findall(r"[가-힣a-z0-9]+", cleaned.lower())
    expanded: list[str] = []
    for tok in raw_matches:
        m = re.match(r"^([a-z0-9]{2,})([가-힣]{2,})$", tok)
        if m:
            expanded.append(m.group(1))
            expanded.append(m.group(2))
        else:
            expanded.append(tok)

    tokens: list[str] = []
    for raw in expanded:
        if raw in _TOPIC_STOPWORDS:
            continue
        stemmed = _strip_ko_suffix(raw)
        if stemmed in _TOPIC_STOPWORDS or len(stemmed) < 2:
            continue
        if stemmed.isdigit() and len(stemmed) < 4:
            continue
        tokens.append(stemmed)
    return tokens


def _extract_char_bigrams(tokens: set[str], *, exclude_generic: bool = True) -> set[str]:
    """한국어 복합어 매칭을 위해 토큰에서 2글자 바이그램 집합을 생성한다."""
    bigrams: set[str] = set()
    for tok in tokens:
        if exclude_generic and tok in _GENERIC_SINGLE_TOKENS:
            continue
        if len(tok) == 2:
            bigrams.add(tok)
        elif len(tok) >= 3:
            for idx in range(len(tok) - 1):
                bigrams.add(tok[idx : idx + 2])
    return bigrams


def _compute_set_similarity(
    set_a: set[str],
    set_b: set[str],
    bigrams_a: set[str],
    bigrams_b: set[str],
) -> float:
    """토큰 Overlap·Jaccard와 문자 바이그램 유사도를 결합해 띄어쓰기 변형에도 강건한 유사도를 반환한다."""
    if not set_a or not set_b:
        return 0.0
    common = set_a & set_b
    union = set_a | set_b
    overlap = len(common) / min(len(set_a), len(set_b))
    jaccard = len(common) / len(union) if union else 0.0
    if bigrams_a and bigrams_b:
        common_bg = bigrams_a & bigrams_b
        bg_overlap = len(common_bg) / min(len(bigrams_a), len(bigrams_b))
        bg_dice = 2.0 * len(common_bg) / (len(bigrams_a) + len(bigrams_b))
        bigram_sim = 0.5 * bg_overlap + 0.5 * bg_dice
    else:
        bigram_sim = 0.0
    token_sim = 0.65 * overlap + 0.35 * jaccard
    return max(0.55 * token_sim + 0.45 * bigram_sim, 0.85 * bigram_sim)


def _score_query_history_similarity(
    req_all_tokens: set[str],
    req_all_bg: set[str],
    room_summary: dict | None,
) -> float:
    """요청 토큰 집합과 채팅방 최근 요약본(`queries[-3:]`·`summary`) 간의 최대 유사도를 계산한다."""
    if not isinstance(room_summary, dict) or not req_all_tokens:
        return 0.0
    raw_queries = [str(q) for q in (room_summary.get("queries") or []) if q]
    history_texts: list[str] = raw_queries[-3:]
    custom_sum = str(room_summary.get("customSummary") or "").strip()
    if custom_sum:
        history_texts.append(custom_sum)
    elif room_summary.get("summary"):
        # 자동 합성 summary의 '[결과]' 본문(A2UI/JSON 잡음 포함)은 제외하고 주제·질문 요약만 비교한다.
        raw_sum = str(room_summary["summary"]).split("| [결과]")[0].strip()
        if raw_sum:
            history_texts.append(raw_sum)

    best_q_sim = 0.0
    for hist in history_texts:
        hist_tokens = set(_extract_ordered_tokens(hist))
        if not hist_tokens:
            continue
        hist_bg = _extract_char_bigrams(hist_tokens)
        common_q = (req_all_tokens & hist_tokens) - _GENERIC_SINGLE_TOKENS
        if len(common_q) < 2:
            continue
        q_sim = _compute_set_similarity(req_all_tokens, hist_tokens, req_all_bg, hist_bg)
        if q_sim > best_q_sim:
            best_q_sim = q_sim
    return best_q_sim


def _score_room_similarity(
    req_title: str,
    req_message: str,
    room: dict,
    room_tasks: list[dict] | None = None,
    room_summary: dict | None = None,
) -> float:
    """요청(제목+메시지)과 기존 채팅방(제목+프리뷰+요약본+작업이력) 간의 주제 유사도(0.0~1.0)를 계산한다."""
    req_title_list = _extract_ordered_tokens(req_title)
    room_title_raw = str(room.get("title") or "")
    room_title_list = _extract_ordered_tokens(room_title_raw)

    req_title_tokens = set(req_title_list)
    room_title_tokens = set(room_title_list)

    req_all_tokens = req_title_tokens | set(_extract_ordered_tokens(str(req_message or "")[:300]))
    room_context_parts = [room_title_raw, str(room.get("preview") or "")[:240]]
    if isinstance(room_summary, dict):
        for key, max_len in (("title", None), ("summary", None), ("lastResult", 240), ("lastNote", 160)):
            if room_summary.get(key):
                val = str(room_summary[key])
                room_context_parts.append(val[:max_len] if max_len else val)
        for q in room_summary.get("queries") or []:
            if q:
                room_context_parts.append(str(q))
    for t in (room_tasks or [])[:3]:
        if isinstance(t, dict):
            room_context_parts.append(str(t.get("title") or ""))
            room_context_parts.append(str(t.get("instruction") or "")[:200])
    room_all_tokens = set(_extract_ordered_tokens(" ".join(room_context_parts)))

    if not req_all_tokens or not room_all_tokens:
        return 0.0

    common_title = req_title_tokens & room_title_tokens
    common_all = req_all_tokens & room_all_tokens
    non_generic_title = common_title - _GENERIC_SINGLE_TOKENS
    non_generic_all = common_all - _GENERIC_SINGLE_TOKENS

    req_title_bg = _extract_char_bigrams(req_title_tokens)
    room_title_bg = _extract_char_bigrams(room_title_tokens)
    common_title_bg = req_title_bg & room_title_bg

    req_all_bg = _extract_char_bigrams(req_all_tokens)
    room_all_bg = _extract_char_bigrams(room_all_tokens)
    query_history_sim = _score_query_history_similarity(req_all_tokens, req_all_bg, room_summary)

    # 오탐(False Positive) 방지 가드:
    # 1) 핵심 비범용 토큰과 제목 바이그램이 모두 부족하면 즉시 차단
    if not non_generic_all and len(common_title_bg) < 2:
        return 0.0
    # 2) 제목-주제 단절 가드: 요청 제목과 기존 방 제목 간 핵심 토큰/바이그램 접점이 전혀 없으면
    #    최근 질의 이력과 매우 높은 일치(>= 0.72)가 아닌 한 무관한 방으로 판정해 컨텍스트 오염을 차단한다.
    title_disconnected = (
        bool(req_title_tokens)
        and bool(room_title_tokens)
        and not non_generic_title
        and len(common_title_bg) < 2
    )
    if title_disconnected:
        if query_history_sim < _TITLE_DISCONNECT_HISTORY_THRESHOLD:
            return 0.0
        return min(1.0, query_history_sim * 0.85)

    norm_req_title = " ".join(req_title_list)
    norm_room_title = " ".join(room_title_list)
    compact_req_title = "".join(req_title_list)
    compact_room_title = "".join(room_title_list)
    has_title_substance = len(non_generic_title) >= 2 or len(common_title_bg) >= 2
    if norm_req_title and norm_room_title:
        if norm_req_title == norm_room_title and (non_generic_title or len(common_title_bg) >= 2):
            return 1.0
        if (
            len(compact_req_title) >= 4
            and len(compact_room_title) >= 4
            and (compact_req_title in compact_room_title or compact_room_title in compact_req_title)
            and has_title_substance
        ):
            return 0.85

    title_sim = _compute_set_similarity(
        req_title_tokens, room_title_tokens, req_title_bg, room_title_bg
    )
    context_sim = _compute_set_similarity(
        req_all_tokens, room_all_tokens, req_all_bg, room_all_bg
    )

    if not req_title_tokens or not room_title_tokens:
        base_score = context_sim
    else:
        blended = 0.55 * title_sim + 0.45 * context_sim
        if title_sim >= 0.62:
            base_score = max(title_sim, blended)
        else:
            base_score = max(blended, 0.35 * title_sim + 0.65 * context_sim)

    return min(1.0, max(base_score, query_history_sim * 0.95))


def _collect_orchestrator_candidate_rooms(exclude_orchestrators: bool = False) -> list[dict]:
    """후보 채팅방 목록을 중복 없이 모은다. exclude_orchestrators=True 시 상설/관리형 에이전트 룸을 제외한다."""
    from bot.web.rooms import _load_chat_rooms_index
    load_index_fn = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)
    current_chat_db = _get_mod_attr("chat_db", chat_db)

    def _should_include(rid: str) -> bool:
        if not rid or rid == CORE_ORCHESTRATOR_ROOM_ID:
            return False
        if exclude_orchestrators and _is_orchestrator_room_id(rid):
            return False
        return True

    rooms = [
        r for r in load_index_fn()
        if _should_include(str(r.get("id") or r.get("roomId") or ""))
    ]
    seen_ids = {str(r.get("id") or r.get("roomId") or "") for r in rooms}
    try:
        for db_r in current_chat_db.get_rooms(limit=200):
            rid = str(db_r.get("id") or db_r.get("roomId") or "")
            if _should_include(rid) and rid not in seen_ids:
                rooms.append(db_r)
                seen_ids.add(rid)
    except Exception:
        pass
    return rooms


def _load_room_summaries_map(limit: int = 300) -> dict[str, dict]:
    """채팅방 ID → 관리 중인 요약본(`room_summaries`) 맵을 안전하게 조회한다."""
    try:
        return master_tasks.list_room_summaries_map(limit=limit)
    except Exception:
        return {}


def _find_similar_orchestrator_room(
    title: str,
    message: str = "",
    *,
    threshold: float = _SIMILAR_ROOM_THRESHOLD,
    include_running: bool = False,
    rooms: list[dict] | None = None,
    parent_agent_id: str | None = None,
    exclude_orchestrator_rooms: bool = True,
    require_messages: bool = True,
    exclude_room_ids: set[str] | frozenset[str] | None = None,
    max_age_seconds: float | None = _SIMILAR_ROOM_MAX_AGE_SECONDS,
) -> tuple[dict | None, float]:
    """기존 활성 채팅방 중 질문/주제가 가장 유사한 방과 유사도 점수를 반환한다.

    하위 워커 세션 스폰 시에는 상설/관리형 에이전트(마스터, 세컨브레인, 봇개발, 커스텀 에이전트)는
    절대로 하위 작업의 재사용 후보가 되어서는 안 되므로 exclude_orchestrator_rooms=True(기본값)로 배제한다.
    또한 parent_agent_id가 지정된 경우 동일한 부모 에이전트가 소유한 방만 재사용 후보로 제한하며,
    max_age_seconds 초과 노후 방은 신규 작업의 컨텍스트 오염 방지를 위해 후보에서 제외한다.
    """
    from bot.web.rooms import _normalize_room_ts
    candidate_rooms = (
        rooms
        if rooms is not None
        else _collect_orchestrator_candidate_rooms(exclude_orchestrators=exclude_orchestrator_rooms)
    )
    if not candidate_rooms:
        return None, 0.0

    tasks_by_room: dict[str, list[dict]] = {}
    try:
        for t in master_tasks.list_tasks(limit=200):
            t_rid = str(t.get("roomId") or "").strip()
            if t_rid:
                tasks_by_room.setdefault(t_rid, []).append(t)
    except Exception:
        pass

    room_summaries_map = _load_room_summaries_map(limit=300)
    now_ts = time.time()

    best_room: dict | None = None
    best_score = 0.0
    best_ts = -1.0

    for r in candidate_rooms:
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        if not rid or rid == CORE_ORCHESTRATOR_ROOM_ID:
            continue
        if exclude_room_ids and rid in exclude_room_ids:
            continue
        if exclude_orchestrator_rooms and _is_orchestrator_room_id(rid):
            continue
        if r.get("isArchived"):
            continue

        # 대화 메시지가 0건인 빈 방(껍데기/취소 잔여물)은 맥락이 없으므로 '기존 맥락 이어하기' 재사용 후보에서 제외
        if require_messages and not room_summaries_map.get(rid):
            msg_count = r.get("messageCount")
            if msg_count is not None and int(msg_count) <= 0:
                continue
            if Array_or_list_msgs := r.get("messages"):
                if len(Array_or_list_msgs) == 0 and msg_count is None:
                    continue

        room_parent = str(r.get("parentAgentId") or r.get("parent_agent_id") or "").strip()
        if parent_agent_id and parent_agent_id != CORE_ORCHESTRATOR_ROOM_ID:
            if room_parent != parent_agent_id:
                continue
        elif room_parent and room_parent != CORE_ORCHESTRATOR_ROOM_ID:
            continue

        ts = _normalize_room_ts(r.get("lastMessageAt") or r.get("updatedAt") or r.get("createdAt"))
        if (
            max_age_seconds is not None
            and max_age_seconds > 0
            and ts >= _REAL_EPOCH_TS_MIN
            and (now_ts - ts) > max_age_seconds
        ):
            continue

        sid = str(r.get("sessionId") or "").strip() or None
        score = _score_room_similarity(
            title,
            message,
            r,
            tasks_by_room.get(rid),
            room_summary=room_summaries_map.get(rid),
        )
        if score < threshold:
            continue

        if not include_running:
            is_run, q_size, _ = _is_room_currently_running(rid, sid)
            # 병렬 동시 실행 중인 방은 건너뛰어 임시 새 방을 생성하고, 유휴 상태일 때만 기존 단일 방 재활용
            if is_run or q_size > 0:
                continue

        if score > best_score + 1e-6 or (abs(score - best_score) <= 1e-6 and ts > best_ts):
            best_room = r
            best_score = score
            best_ts = ts

    return best_room, best_score


def _resolve_orchestrator_target_room(target: str) -> dict | None:
    """총괄 에이전트가 지정한 식별자(roomId, sessionId, 접두사, 방 제목 키워드, 또는 유사 주제)로 대상 대화방을 찾는다."""
    clean = str(target or "").strip()
    if not clean:
        return None
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    rooms = _collect_orchestrator_candidate_rooms()

    for r in rooms:
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        sid = str(r.get("sessionId") or "").strip()
        if clean in (rid, sid):
            return r
    if len(clean) >= 6:
        for r in rooms:
            rid = str(r.get("id") or r.get("roomId") or "").strip()
            sid = str(r.get("sessionId") or "").strip()
            if (rid and rid.startswith(clean)) or (sid and sid.startswith(clean)):
                return r
    clean_lower = clean.lower()
    for r in rooms:
        title = str(r.get("title") or "").strip().lower()
        if title and clean_lower in title:
            return r
    db_room = current_chat_db.get_room(clean)
    if db_room and db_room.get("id") != CORE_ORCHESTRATOR_ROOM_ID:
        return db_room
    similar_room, _ = _find_similar_orchestrator_room(
        clean,
        "",
        include_running=True,
        rooms=rooms,
        exclude_orchestrator_rooms=False,
        require_messages=False,
        max_age_seconds=None,
    )
    return similar_room
