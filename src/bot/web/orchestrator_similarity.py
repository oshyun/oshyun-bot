"""orchestrator_similarity — 채팅방 주제 유사도 스코어링, 후보 방 수집 및 대상 방 식별자 해결."""

from __future__ import annotations

import re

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
})

_GENERIC_SINGLE_TOKENS = frozenset({
    "웹", "ui", "ux", "앱", "봇", "코드", "버그", "기능", "설정", "화면",
    "노트", "볼트", "옵시디언", "문서", "파일", "시스템", "서버", "오류", "에러",
    "패널", "버튼", "체크리스트",
})

_KO_MULTI_SUFFIXES = (
    "해주세요", "알려주세요", "확인해줘", "정리해줘", "해결해줘",
    "으로는", "에서는", "에서", "에게", "한테", "으로", "부터", "까지",
    "처럼", "보다", "마다", "이랑", "하고", "에는", "에도", "해줘",
    "알려줘", "입니다", "합니다",
)

_SIMILAR_ROOM_THRESHOLD = 0.68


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
    """텍스트에서 불용어와 조사를 제거한 핵심 주제 토큰 리스트(순서 유지)를 추출한다."""
    if not text:
        return []
    raw_matches = re.findall(r"[가-힣a-z0-9]+", str(text).lower())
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
    """요청 토큰 집합과 채팅방 요약본(`queries`·`summary`) 간의 최대 유사도를 계산한다."""
    if not isinstance(room_summary, dict) or not req_all_tokens:
        return 0.0
    history_texts: list[str] = [str(q) for q in (room_summary.get("queries") or []) if q]
    if room_summary.get("summary"):
        history_texts.append(str(room_summary["summary"]))

    best_q_sim = 0.0
    for hist in history_texts:
        hist_tokens = set(_extract_ordered_tokens(hist))
        if not hist_tokens:
            continue
        hist_bg = _extract_char_bigrams(hist_tokens)
        common_q = (req_all_tokens & hist_tokens) - _GENERIC_SINGLE_TOKENS
        common_q_bg = req_all_bg & hist_bg
        if len(common_q) < 2 and len(common_q_bg) < 2:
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

    # 오탐(False Positive) 방지 가드: 범용 단어 또는 2글자 단어 1개만 겹치는 경우 차단
    if len(non_generic_all) < 2 and len(common_title_bg) < 2:
        return 0.0
    if (
        req_title_tokens
        and room_title_tokens
        and not non_generic_title
        and len(common_title_bg) < 2
        and query_history_sim < 0.58
    ):
        if len(non_generic_all) < 3:
            return 0.0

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
) -> tuple[dict | None, float]:
    """기존 활성 채팅방 중 질문/주제가 가장 유사한 방과 유사도 점수를 반환한다.

    하위 워커 세션 스폰 시에는 상설/관리형 에이전트(마스터, 세컨브레인, 봇개발, 커스텀 에이전트)는
    절대로 하위 작업의 재사용 후보가 되어서는 안 되므로 exclude_orchestrator_rooms=True(기본값)로 배제한다.
    또한 parent_agent_id가 지정된 경우 동일한 부모 에이전트가 소유한 방만 재사용 후보로 제한한다.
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
            # 병렬 팬아웃 중 다른 작업 방에 잘못 합쳐지지 않도록 실행 중인 방은 완전 일치만 허용
            if (is_run or q_size > 0) and score < 0.95:
                continue

        ts = _normalize_room_ts(r.get("updatedAt") or r.get("createdAt"))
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
    )
    return similar_room
