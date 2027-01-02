"""memory_format — 4계층 메모리 요약·병합·잡음 판별·카테고리/주제 정규화 및 프롬프트 포맷팅."""

from __future__ import annotations

import re
from typing import Any

from bot.master.memory_text import (
    AUTO_SUMMARY_MAX_CHARS,
    CATEGORY_LABELS,
    MEMORY_CATEGORIES,
    _RE_ACTIVE_TASK_HINT,
    _RE_DEV_ACTION_OR_STATE,
    _RE_DEV_CODE_SIGNAL,
    _RE_DISPATCH_HEADER,
    _RE_DISPATCH_TAG_PREFIX,
    _RE_EMOJI_DECOR,
    _RE_LOW_SIGNAL_SEGMENT,
    _RE_META_SCHEDULER_NOISE,
    _RE_NOTIFY_HEADER,
    _RE_PROMPT_NOISE_ID,
    _RE_PROMPT_TAG,
    _RE_TASK_EVENT_HEADER,
    _RE_TASK_ID,
    _RE_TRIVIAL_CHAT_USER,
    _RE_TRUNCATED_TOPIC_FRAGMENT,
    _RE_VALUABLE_USER_RULE,
    _RE_VALUABLE_VAULT_DOMAIN,
    _TRIVIAL_ACK_REPLIES,
    _clip_text,
    _condense_segments,
    _format_id_tag,
    _is_pure_delegation_status_reply,
    _norm_plain,
    _smart_clip,
    _split_meaningful_segments,
    _strip_boilerplate,
    _strip_report_template,
    clean_memory_markdown,
    normalize_agent_id,
    summarize_user_query,
)


def _is_trivial_chat_turn(user_text: str, reply_text: str) -> bool:
    """단순 인사·맞장구·단답 확인처럼 메모리 가치가 없는 잡담 턴인지 판별한다."""
    u = str(user_text or "").strip()
    r = str(reply_text or "").strip()
    if not u or not r:
        return False
    r_plain = clean_memory_markdown(r).strip(" .!~").lower()
    if r_plain in _TRIVIAL_ACK_REPLIES:
        return True
    if len(u) <= 20 and _RE_TRIVIAL_CHAT_USER.match(u):
        if len(r) <= 60 and not _RE_TASK_ID.search(r) and not re.search(r"\d", r):
            return True
    return False


def format_dispatch_memory(
    *,
    action: str,
    room_title: str,
    room_id: str,
    task_id: str = "",
    message: str,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """디스패치(spawn/send) 내역을 상태([진행중])·ID·핵심 목표 중심의 짧은 요약문으로 생성한다."""
    _ = str(action or "spawn").strip().lower() or "spawn"
    tag = _format_id_tag("진행중", room_id, task_id)
    body = _strip_boilerplate(message, kind="dispatch")
    avail = max(24, max_chars - len(tag) - 1)
    condensed = _condense_segments(body, avail).rstrip(" ·,;:-—")
    if not condensed:
        condensed = _smart_clip(room_title or "작업 위임", avail)
    return _smart_clip(f"{tag} {condensed}", max_chars)


def _normalize_notify_status_label(status_label: str) -> str:
    label = str(status_label or "완료").strip() or "완료"
    low = label.lower()
    if label in ("성공", "완료") or low in ("done", "success", "completed"):
        return "완료"
    if label in ("실패", "오류", "중단") or low in ("failed", "aborted", "error"):
        return "실패"
    return f"보고:{label}"


def format_notify_memory(
    *,
    status_label: str = "성공",
    room_id: str = "",
    task_id: str = "",
    result_text: str = "",
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """하위 작업 보고 내역을 상태([완료]/[실패])·ID·핵심 결과/수치 중심으로 압축 생성한다."""
    label = str(status_label or "완료").strip() or "완료"
    body = str(result_text or "").strip()
    if body.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
        _, r_id, t_id, extracted_body = _strip_report_template(body)
        room_id = room_id or r_id
        task_id = task_id or t_id
        body = extracted_body
        if "중단/오류" in result_text:
            label = "실패"
    body = _strip_boilerplate(body, kind="notify")
    norm_label = _normalize_notify_status_label(label)
    tag = _format_id_tag(norm_label, room_id, task_id)
    avail = max(20, max_chars - len(tag) - 1)
    condensed = _condense_segments(body, avail)
    return _smart_clip(f"{tag} {condensed}" if condensed else tag, max_chars)


def _format_narrative_qa(q_part: str, a_part: str, *, max_chars: int) -> str:
    """질문/의도(q_part)와 답변/조치(a_part)를 기계적 Q/A 태그 없는 자연스러운 맥락 문장으로 결합한다."""
    q = " ".join(str(q_part or "").split()).strip(" ·,;:-—")
    a = " ".join(str(a_part or "").split()).strip(" ·,;:-—")
    if q and a:
        nq = _norm_plain(q)
        na = _norm_plain(a)
        if nq and na and (nq in na or na.startswith(nq)):
            return _smart_clip(a, max_chars)
        return _smart_clip(f"{q} — {a}", max_chars)
    if a:
        return _smart_clip(a, max_chars)
    if q:
        return _smart_clip(f"{q} 문의", max_chars)
    return ""


def format_child_followup_memory(
    *,
    room_id: str = "",
    room_title: str = "",
    user_text: str = "",
    result_text: str = "",
    followup_count: int = 0,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """하위 채팅방 직접 후속 대화(질문+결론)를 부모 에이전트 메모리용 단일 맥락 요약으로 압축한다."""
    tag_head = f"후속대화#{followup_count}" if followup_count > 1 else "후속대화"
    tag = _format_id_tag(tag_head, room_id)
    avail = max(24, max_chars - len(tag) - 1)

    q_clean = _strip_boilerplate(str(user_text or "").strip(), kind="turn")
    a_clean = _strip_boilerplate(str(result_text or "").strip(), kind="notify")
    q_budget = min(48, max(20, avail // 3))
    q_part = _condense_segments(q_clean, q_budget) if q_clean else ""
    a_budget = max(24, avail - (len(q_part) + 5 if q_part else 0))
    a_part = _condense_segments(a_clean, a_budget) if a_clean else ""

    body = _format_narrative_qa(q_part, a_part, max_chars=avail)
    if not body:
        body = _smart_clip(room_title or "하위 방 후속 대화", avail)
    return _smart_clip(f"{tag} {body}", max_chars)


def format_task_event_memory(
    *,
    event_type: str,
    verdict: str = "-",
    task_id: str = "",
    summary: str = "",
    missing_reason: str | None = None,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """래퍼 콜백(`task_event`) 이벤트를 간결하게 정제한다."""
    ev = str(event_type or "EVENT").strip().upper()
    vd = str(verdict or "-").strip().upper() or "-"
    tag = _format_id_tag(f"{ev}:{vd}", task_id)
    raw = str(summary or "").strip()
    if missing_reason and missing_reason not in raw:
        raw = f"{raw} · 사유: {missing_reason}" if raw else f"사유: {missing_reason}"
    avail = max(20, max_chars - len(tag) - 1)
    condensed = _condense_segments(raw, avail)
    return _smart_clip(f"{tag} {condensed}" if condensed else tag, max_chars)


def summarize_memory_entry(
    text: str,
    *,
    kind: str = "note",
    title: str = "",
    room_id: str = "",
    task_id: str = "",
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """입력 텍스트를 계층/유형에 맞춰 핵심 사실·결론·수치·ID만 남기도록 요약 정제한다."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    clean_kind = str(kind or "note").strip() or "note"
    limit = max(1, int(max_chars))

    if clean_kind == "note":
        return _clip_text(raw, limit)

    if clean_kind == "dispatch":
        m = _RE_DISPATCH_HEADER.match(raw)
        if m:
            return format_dispatch_memory(
                action=m.group(1).strip(),
                room_title=m.group(2).strip(),
                room_id=room_id or m.group(3).strip(),
                task_id=task_id,
                message=m.group(4).strip(),
                max_chars=limit,
            )
        m2 = _RE_DISPATCH_TAG_PREFIX.match(raw)
        if m2:
            inner_tag = (m2.group(1) or m2.group(2) or "spawn").strip()
            act = inner_tag.split("|", 1)[0].strip() or "spawn"
            body = raw[m2.end() :].strip()
            if title and body.startswith(title):
                body = body[len(title) :].lstrip(" —:-")
            return format_dispatch_memory(
                action=act, room_title=title, room_id=room_id, task_id=task_id, message=body, max_chars=limit,
            )
        return format_dispatch_memory(
            action="spawn", room_title=title, room_id=room_id, task_id=task_id, message=raw, max_chars=limit,
        )

    if clean_kind == "notify":
        m = _RE_NOTIFY_HEADER.match(raw)
        if m:
            if m.group(1):
                lbl = m.group(1).strip()
                r_id = room_id or m.group(2).strip()
                t_id = task_id or (m.group(3) or "").strip()
                body = m.group(6).strip()
            else:
                raw_lbl = (m.group(4) or "완료").strip()
                lbl = raw_lbl.split(":", 1)[1].strip() if raw_lbl.startswith("보고:") else raw_lbl
                if lbl == "task_report":
                    lbl = "완료"
                r_id = room_id
                t_id = task_id or (m.group(5) or "").strip()
                body = m.group(6).strip()
            return format_notify_memory(
                status_label=lbl, room_id=r_id, task_id=t_id, result_text=body, max_chars=limit,
            )
        return format_notify_memory(
            status_label="완료", room_id=room_id, task_id=task_id, result_text=raw, max_chars=limit,
        )

    if clean_kind == "child_followup":
        if raw.startswith("[후속대화") or raw.startswith("["):
            return _smart_clip(clean_memory_markdown(raw), limit)
        return format_child_followup_memory(
            room_id=room_id, room_title=title, result_text=raw, max_chars=limit,
        )

    if clean_kind == "task_event":
        m = _RE_TASK_EVENT_HEADER.match(raw)
        if m:
            return format_task_event_memory(
                event_type=m.group(1).strip(),
                verdict=m.group(2).strip(),
                task_id=task_id or (m.group(3) or "").strip(),
                summary=m.group(4).strip(),
                max_chars=limit,
            )
        return _condense_segments(raw, limit)

    if clean_kind == "turn":
        if raw.startswith(("[완료응답", "[정기점검", "[보고:")):
            tag_m = _RE_LEADING_BRACKET_TAG.match(raw)
            if tag_m:
                tag_str = tag_m.group(1)
                body = _strip_boilerplate(tag_m.group(2), kind="turn")
                avail = max(16, limit - len(tag_str) - 1)
                condensed = _condense_segments(body, avail)
                return _smart_clip(f"{tag_str} {condensed}" if condensed else tag_str, limit)

        qa_m = _RE_QA_TURN.match(raw)
        if qa_m:
            q_raw = qa_m.group(1).strip()
            a_raw = qa_m.group(2).strip()

            if q_raw.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
                _, r_id, t_id, _ = _strip_report_template(q_raw)
                r_id = room_id if (room_id and room_id != "__core__") else r_id
                t_id = task_id or t_id
                tag = _format_id_tag("완료응답", r_id, t_id)
                a_clean = _strip_boilerplate(a_raw, kind="turn")
                avail = max(20, limit - len(tag) - 1)
                condensed_a = _condense_segments(a_clean, avail)
                return _smart_clip(f"{tag} {condensed_a}" if condensed_a else tag, limit)

            if q_raw.startswith("[마스터 에이전트 정기 점검"):
                a_clean = _strip_boilerplate(a_raw, kind="turn")
                avail = max(20, limit - len("[정기점검] "))
                return _smart_clip(f"[정기점검] {_condense_segments(a_clean, avail)}", limit)

            q_budget = min(44, max(20, int(limit * 0.28)))
            q_clean = summarize_user_query(q_raw, max_chars=q_budget)
            a_clean = _strip_boilerplate(a_raw, kind="turn")
            a_budget = max(24, limit - (len(q_clean) + 4 if q_clean else 0))
            condensed_a = _condense_segments(a_clean, a_budget)
            if not condensed_a:
                condensed_a = _smart_clip(clean_memory_markdown(a_raw), a_budget)
            return _format_narrative_qa(q_clean, condensed_a, max_chars=limit)

        return _condense_segments(_strip_boilerplate(raw, kind="turn"), limit)

    return _condense_segments(raw, limit)


def _merge_texts(existing_text: str, incoming_text: str, *, max_chars: int) -> str:
    """동일 작업의 중복 보고/후속 응답을 1개 요약문으로 병합한다."""
    ext_m = _RE_LEADING_BRACKET_TAG.match(existing_text.strip())
    inc_m = _RE_LEADING_BRACKET_TAG.match(incoming_text.strip())

    tag = ext_m.group(1) if ext_m else (inc_m.group(1) if inc_m else "")
    ext_body = ext_m.group(2).strip() if ext_m else existing_text.strip()
    inc_body = inc_m.group(2).strip() if inc_m else incoming_text.strip()

    if not inc_body or inc_body in ext_body:
        return _smart_clip(existing_text, max_chars)
    if not ext_body or ext_body in inc_body:
        return _smart_clip(f"{tag} {inc_body}".strip() if tag else inc_body, max_chars)

    if ext_m and inc_m:
        tag = ext_m.group(1)
        if "[완료응답" in tag and "[보고:" in inc_m.group(1):
            tag = inc_m.group(1)

    ext_segs = _split_meaningful_segments(ext_body)
    inc_segs = _split_meaningful_segments(inc_body)
    combined: list[str] = []
    seen: set[str] = set()
    for seg in ext_segs + inc_segs:
        norm = _norm_plain(seg)
        if not norm or norm in seen or any(norm in s or s in norm for s in seen if len(s) >= 8 and len(norm) >= 8):
            continue
        seen.add(norm)
        combined.append(seg)

    body_budget = max(20, max_chars - (len(tag) + 1 if tag else 0))
    merged_body = _condense_segments(" · ".join(combined), body_budget)
    return _smart_clip(f"{tag} {merged_body}".strip() if tag else merged_body, max_chars)


def _task_ids_match(tid_a: str, tid_b: str, room_a: str = "", room_b: str = "") -> bool:
    """두 taskId 가 동일하거나(또는 동일 방의 6자 이상 prefix 관계인지) 판별한다."""
    a = str(tid_a or "").strip()
    b = str(tid_b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 8 and len(b) >= 8 and (a.startswith(b) or b.startswith(a)):
        ra = str(room_a or "").strip()
        rb = str(room_b or "").strip()
        if not ra or not rb or ra == "__core__" or rb == "__core__" or ra == rb:
            return True
    return False


def _is_generic_report_title(title: str) -> bool:
    t = str(title or "").strip()
    return (not t) or t.startswith(("보고:", "Task:", "작업:", "하위보고"))


def is_internal_system_noise(
    text: str,
    *,
    title: str = "",
    kind: str = "note",
    agent_id: str = "master",
) -> tuple[bool, str]:
    """시스템 내부 개발·버그픽스·UI 변경·테스트·스케줄 패스 등 재참조 가치가 없는 잡음인지 판별한다."""
    raw_t = str(text or "").strip()
    if not strip_memory_meta_tags(raw_t):
        return True, "empty_meta_tag"

    combined = f"{title} {raw_t}".strip()
    if not combined:
        return True, "empty"

    if _RE_META_SCHEDULER_NOISE.search(combined):
        return True, "meta_scheduler_noise"

    if kind == "turn":
        ans_body = raw_t
        qa_m = _RE_QA_TURN.match(raw_t)
        if qa_m:
            ans_body = qa_m.group(2).strip()
        elif " — " in raw_t:
            ans_body = raw_t.split(" — ", 1)[1].strip()
        elif raw_t.startswith("[스케줄:"):
            ans_body = re.sub(r"^\[스케줄:[^\]]+\]\s*", "", raw_t).strip()
        if (
            ans_body.strip(" .!~").lower() in _TRIVIAL_ACK_REPLIES
            or _is_pure_delegation_status_reply(ans_body)
        ):
            return True, "delegation_status_filler"

    norm_agent = normalize_agent_id(agent_id)
    if norm_agent == "bot_dev" or combined.startswith(("[봇개발]", "[세컨브레인]")):
        return False, ""

    if _RE_VALUABLE_USER_RULE.search(combined):
        return False, ""

    if _RE_VALUABLE_VAULT_DOMAIN.search(combined):
        return False, ""

    if _RE_ACTIVE_TASK_HINT.search(combined):
        # 마스터의 단순 turn/채팅 중 '에이전트에서 ~작업 진행 중이다' 류 중계 잡음만 걸러내고,
        # 실질 원인 분석이 포함된 복합 응답이나 dispatch/notify 추적 항목은 보존한다.
        is_agent_chatter = bool(
            kind == "turn"
            and re.search(r"(?:에이전트|전문가|하위\s*(?:작업|세션|워커))\s*에서\s*[^\n]{0,80}(?:진행\s*중|수정\s*중|추가\s*중|확인\s*중)", combined)
            and "원인" not in combined
        )
        if not is_agent_chatter:
            return False, ""

    if _RE_DEV_CODE_SIGNAL.search(combined) and _RE_DEV_ACTION_OR_STATE.search(combined):
        return True, "internal_dev_history"

    return False, ""


def _infer_item_status(kind: str, text: str, explicit_status: str = "") -> str:
    """메모리 항목의 작업 상태('진행중' | '완료' | '실패' | '')를 판별한다."""
    st = str(explicit_status or "").strip()
    if st in ("진행중", "완료", "실패"):
        return st
    k = str(kind or "").strip()
    s = str(text or "").strip()
    if s.startswith(("[실패", "[보고:실패", "[실패 보고", "[FAILED:", "[PARTIAL_SUCCESS:")):
        return "실패"
    if s.startswith(("[진행중", "[위임:", "[디스패치:", "[INTERIM_REPORT")):
        return "진행중"
    if k == "dispatch":
        return "진행중"
    if s.startswith(("[완료", "[완료응답", "[보고:성공", "[보고:완료", "[성공 보고", "[COMPLETED:")):
        return "완료"
    if k == "notify":
        return "완료"
    return ""


def _strip_prompt_noise(text: str) -> str:
    """프롬프트 주입 및 관심사 추출용으로 내부 ID·이모지·중복 공백을 제거한다."""
    s = _RE_PROMPT_NOISE_ID.sub("", str(text or ""))
    s = _RE_EMOJI_DECOR.sub(" ", s)
    return re.sub(r"\s{2,}", " ", s).strip(" ·,;:-")


_RE_QA_TURN = re.compile(r"^Q:\s*(.+?)\s*(?:→|->)\s*A:\s*(.+)$", re.DOTALL)
_RE_LEADING_BRACKET_TAG = re.compile(r"^(\[[^\]]+\])\s*(.*)$", re.DOTALL)
_RE_EXTRA_META_TAG = re.compile(
    r"^\[(?:(?:완료|진행중|실패|완료응답|후속대화(?:#\d+)?)(?:\|[^\]]*)?"
    r"|보고:[^\]]+|위임:[^\]]+|디스패치:[^\]]+|(?:성공|실패)\s*보고\s*[·|][^\]]+"
    r"|COMPLETED:[^\]]+|FAILED:[^\]]+|PARTIAL_SUCCESS:[^\]]+|INTERIM_REPORT:[^\]]+)\]\s*"
)
_CATEGORY_ALIASES: dict[str, str] = {
    "사실": "fact",
    "선호": "preference",
    "규칙": "rule",
    "결정": "decision",
    "q&a": "qa",
    "질문": "qa",
    "관심사": "interest",
    "작업": "task",
}
_RE_CAT_RULE = re.compile(r"(?:절대|항상|금지|원칙|규칙|무조건|하지\s*마|해야\s*함|유지해야)")
_RE_CAT_PREF = re.compile(r"(?:선호|좋아|싫어|취향|스타일|원함|선호함)")
_RE_CAT_DECISION = re.compile(r"(?:확정|결정|채택|하기로\s*함|폐지|도입|전환|변경함)")
_RE_CAT_INTEREST = re.compile(r"(?:궁금|관심|알아보|찾아보)")
_RE_CAT_QA = re.compile(r"^(?:Q:|질문[:\s])")


def normalize_category(
    category: str = "",
    *,
    kind: str = "",
    text: str = "",
    status: str = "",
) -> str:
    """메모리 항목의 의미론적 카테고리(fact/preference/rule/decision/qa/interest/task)를 정규화한다."""
    raw = str(category or "").strip().lower()
    raw = _CATEGORY_ALIASES.get(raw, raw)
    if raw in MEMORY_CATEGORIES:
        return raw

    k = str(kind or "").strip().lower()
    s = str(status or "").strip()
    t = str(text or "").strip()

    if k == "dispatch" or s == "진행중":
        return "task"
    if _RE_CAT_RULE.search(t):
        return "rule"
    if _RE_CAT_PREF.search(t):
        return "preference"
    if _RE_CAT_DECISION.search(t):
        return "decision"
    if _RE_CAT_INTEREST.search(t):
        return "interest"
    if _RE_CAT_QA.match(t) or " → " in t:
        return "qa"
    if k in ("notify", "task_event") and s in ("완료", "실패"):
        return "fact"
    return "fact"


def extract_clean_topic(topic: str = "", *, title: str = "", text: str = "", max_chars: int = 24) -> str:
    """메타 태그·날짜·ID·접두어를 제거한 깔끔한 주제 키워드(2~24자)를 추출한다."""
    for raw_src in (topic, title):
        cand = str(raw_src or "").strip()
        if not cand:
            continue
        cand = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", cand)
        cand = re.sub(r"^(?:보고|스케줄|정기점검|위임|후속대화)\s*:\s*", "", cand)
        cand = re.sub(r"^(?:매일|매주|매월)\s*(?:오전|오후|아침|저녁)?\s*\d{1,2}:\d{2}\s*[—\-·]?\s*", "", cand)
        cand = _RE_PROMPT_NOISE_ID.sub("", cand)
        cand = _RE_EMOJI_DECOR.sub(" ", cand)
        cand = clean_memory_markdown(cand)
        cand = " ".join(cand.split()).strip(" ·,;:-—…")
        if " · " in cand:
            cand = cand.split(" · ")[-1].strip(" ·,;:-—…")
        if (
            cand
            and not _is_generic_report_title(cand)
            and not _RE_TRUNCATED_TOPIC_FRAGMENT.match(cand)
            and cand not in ("정기점검", "하위보고", "일반대화", "메모리")
        ):
            return _smart_clip(cand, max_chars)

    # topic/title 모두 빈약하면 text 첫 구절에서 주제 힌트 추출
    t_clean = strip_memory_meta_tags(str(text or ""))
    t_clean = _strip_prompt_noise(clean_memory_markdown(t_clean))
    if not t_clean:
        return ""
    first_clause = re.split(r"[—\-\n]|(?:\s+·\s+)", t_clean, maxsplit=1)[0].strip(" ·,;:-—")
    words = first_clause.split()
    if not words:
        return ""
    cand = " ".join(words[:3])
    return _smart_clip(cand, max_chars) if len(cand) >= 2 else ""


def strip_memory_meta_tags(text: str) -> str:
    """저장·표시·주입용 본문에서 `[완료|room-...|mt-...]`, `Q:/A:`, `[후속대화|...]` 등 기계적 메타 태그를 제거한다."""
    s = str(text or "").strip()
    if not s:
        return ""
    # 앞부분 대괄호 메타태그 제거 (단, 의미 있는 도메인 태그 [세컨브레인]/[스킨케어] 등은 보존)
    while True:
        m = _RE_PROMPT_TAG.match(s) or _RE_EXTRA_META_TAG.match(s)
        if not m or m.end() <= 0:
            break
        s = s[m.end() :].strip()
    qa_m = _RE_QA_TURN.match(s)
    if qa_m:
        q_part = qa_m.group(1).strip()
        a_part = qa_m.group(2).strip()
        s = _format_narrative_qa(q_part, a_part, max_chars=AUTO_SUMMARY_MAX_CHARS)
    s = _RE_PROMPT_NOISE_ID.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·,;:-")
    return s


def extract_recent_user_interests(items: list[dict[str, Any]], *, max_topics: int = 5) -> list[str]:
    """메모리 항목 목록에서 최근 사용자의 관심사·주제 키워드를 중복 없이 추출한다."""
    topics: list[str] = []
    seen: list[str] = []
    for it in reversed(items):
        if not isinstance(it, dict):
            continue
        raw_cand = (
            str(it.get("topic") or "").strip()
            or str(it.get("userIntent") or "").strip()
            or str(it.get("taskGoal") or "").strip()
            or str(it.get("title") or "").strip()
        )
        if not raw_cand:
            continue
        cand = extract_clean_topic(raw_cand, max_chars=26)
        if not cand or len(cand) < 2 or _is_generic_report_title(cand):
            continue
        if cand in ("정기점검", "하위보고", "일반대화"):
            continue
        norm = _norm_plain(cand)
        if not norm or any(norm == s or (len(norm) >= 4 and (norm in s or s in norm)) for s in seen):
            continue
        seen.append(norm)
        topics.append(cand)
        if len(topics) >= max_topics:
            break
    return topics


def _format_prompt_memory_line(
    item: dict[str, Any],
    *,
    max_text_chars: int,
    max_title_chars: int = 24,
) -> str:
    """전 계층(HOT/WARM/COLD/FREEZE) 공통으로 `[유형/주제] 핵심 기억` 단일 포맷 1줄을 생성한다."""
    raw_text = " ".join(str(item.get("text") or "").split())
    if not raw_text:
        return ""

    body = strip_memory_meta_tags(raw_text)
    body = _strip_prompt_noise(body)

    if " · " in body:
        kept_segs = [
            seg.strip()
            for seg in body.split(" · ")
            if seg.strip() and not _RE_LOW_SIGNAL_SEGMENT.match(seg.strip())
        ]
        if kept_segs:
            body = " · ".join(kept_segs)
    elif _RE_LOW_SIGNAL_SEGMENT.match(body):
        body = ""

    body = re.sub(
        r"(?:필요하시면|원하시면)\s*[^?]*?(?:해\s*드릴까요|드릴까요|진행할까요|알려드릴까요|반영할까요)\??$",
        "",
        body,
    ).strip(" ·,;:-")

    if not body:
        return ""

    cat = normalize_category(
        str(item.get("category") or ""),
        kind=str(item.get("kind") or ""),
        text=body,
        status=str(item.get("status") or ""),
    )
    cat_label = CATEGORY_LABELS.get(cat, "사실")
    topic = extract_clean_topic(
        str(item.get("topic") or ""),
        title=str(item.get("title") or ""),
        max_chars=max_title_chars,
    )
    status = str(item.get("status") or "").strip()
    if not status and cat == "task":
        status = _infer_item_status(str(item.get("kind") or ""), raw_text)

    clipped_body = _smart_clip(body, max_text_chars)
    norm_topic = _norm_plain(topic) if topic else ""
    norm_body = _norm_plain(clipped_body)
    show_topic = bool(topic and norm_topic and norm_topic not in norm_body[: max(len(norm_topic) + 8, 28)])
    prefix = f"[{cat_label}/{topic}]" if show_topic else f"[{cat_label}]"
    status_suffix = f" ({status})" if status in ("진행중", "실패") else ""
    return f"  - {prefix} {clipped_body}{status_suffix}".rstrip()
