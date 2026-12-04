"""container_classifier — AI(Gemini Flash) 기반 대화 턴·전문가 채팅방 컨테이너 소속 판별 및 분배 모듈.

두 계층의 컨테이너 분류를 지원하며, API 키 부재·타임아웃·저신뢰도 상황에서는
기존 시간순(20분 유휴 윈도우 / updatedAt 정렬) 및 키워드 폴백으로 안전하게 동작한다.
1. 방 내부 타임라인 턴 컨테이너(group_id): 낙관적 즉시 발송 후 비동기 판별 및 turn_reanchored 재배치.
2. 전문가 산하 하위 채팅방 컨테이너(container_id / container_title): 스폰·생성 시 주제 컨테이너 분류 및 방 재사용 판별.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import urllib.request
import uuid
from typing import Any, Awaitable, Callable

from bot.web.turn_title import (
    _DEFAULT_MODEL,
    _build_ssl_context,
    _clean_title,
    resolve_gemini_api_key,
)

logger = logging.getLogger("osh-bot.container_classifier")

_TURN_ATTACH_CONFIDENCE_MIN = 0.65
_TURN_SPLIT_CONFIDENCE_MIN = 0.55
_ROOM_REUSE_CONFIDENCE_MIN = 0.78
_ROOM_CONTAINER_CONFIDENCE_MIN = 0.65

_TURN_SYSTEM_PROMPT = (
    "당신은 대화 타임라인의 주제 컨테이너(group_id) 분류기입니다.\n"
    "새 사용자 메시지가 기존 대화 컨테이너에 이어지는 후속 대화인지('attach'), "
    "아니면 새로운 주제의 컨테이너를 시작해야 하는지('new') 판단하세요.\n"
    "판단 순서 및 규칙:\n"
    "1. [1순위: 바로 앞([직전]) 질문·답변과의 연속성] 새 메시지가 [직전] 컨테이너의 질문이나 어시스턴트 답변 내용"
    "(답변에 나온 파일·개념·원인에 대한 반문, 다른 에이전트/대상과의 비교, 추가 확인 요청 등)과 이어지는지 먼저 판단하세요. "
    "이어진다면 대상이 확장되었더라도 반드시 [직전] 컨테이너의 targetGroupId로 'attach' 하세요.\n"
    "2. [2순위: 비연속 시 분기] [직전]과 이어지지 않는 별개 주제라면 절대 [직전]에 붙이지 말고, "
    "후보 목록 중 최근(약 2시간 이내) 동일 핵심 주제·성분·작업의 이전 컨테이너(A-B-A 패턴)가 있을 때만 그 targetGroupId로 'attach' 하세요. "
    "어느 기존 컨테이너와도 이어지지 않으면 'new'를 선택하세요.\n"
    "3. [통합 컨테이너명 갱신] 'attach' 선택 시 기존 제목을 그대로 복사하지 말고, "
    "해당 컨테이너의 기존 질문들과 새 질문을 모두 아우르는 자연스러운 한국어 명사구(10~24자 이내)로 suggestedTitle을 새로 작성하세요. "
    "'new' 선택 시에는 새 질문의 핵심 주제를 10~24자 이내 한국어 명사구로 작성하세요.\n"
    "4. 반드시 아래 JSON 스키마만 출력하세요:\n"
    '{"action":"attach"|"new","targetGroupId":"<후보 groupId 또는 null>","confidence":0.0~1.0,'
    '"suggestedTitle":"<10~24자 한국어 명사구 제목>","reason":"<15자 이내 짧은 사유>"}'
)

_ROOM_SYSTEM_PROMPT = (
    "당신은 전문가 에이전트 산하 하위 채팅방의 주제 컨테이너 분류기입니다.\n"
    "새 작업 요청(제목+프롬프트)을 보고 다음 중 하나를 JSON으로 결정하세요:\n"
    "1) 'reuse_room': 기존 대기 중인 동일·연속 작업 방을 이어서 실행 (기존 방 재사용이 허용되고 의미적으로 같은 작업일 때만)\n"
    "2) 'existing_container': 새 방을 만들되 기존 주제 컨테이너(containerId) 아래에 배치\n"
    "3) 'new_container': 새 주제 컨테이너(10~24자 한국어 명사구 containerTitle)를 생성하여 배치\n"
    "판단 순서 및 규칙:\n"
    "1. [1순위: 직전 작업·질문과의 연속성] 새 요청이 [직전 하위 작업방]의 작업/결론 또는 [상위 에이전트 최근 질문 흐름]에서 "
    "이어지는 후속 확인·비교·원인 분석·개선 작업인지 먼저 판단하세요. 이어진다면 'existing_container'로 [직전 하위 작업방]의 containerId에 병합하세요.\n"
    "2. [2순위: 비연속 시 분기] 직전 작업과 이어지지 않더라도 [기존 주제 컨테이너 목록]에 동일 주제가 있으면 'existing_container', "
    "완전히 새로운 주제면 'new_container'를 선택하세요.\n"
    "3. [통합 컨테이너명 갱신] 'existing_container'로 병합할 때는 기존 컨테이너명을 단순 반복하지 말고, "
    "기존 컨테이너의 이전 작업과 이번 새 작업을 모두 아우르는 한국어 명사구(10~24자 이내)로 containerTitle을 갱신하여 출력하세요.\n"
    "반드시 아래 JSON 스키마만 출력하세요:\n"
    '{"decision":"reuse_room"|"existing_container"|"new_container",'
    '"targetRoomId":"<기존 roomId 또는 null>",'
    '"containerId":"<기존 containerId 또는 null>",'
    '"containerTitle":"<10~24자 한국어 주제명>",'
    '"confidence":0.0~1.0,"reason":"<15자 이내 짧은 사유>"}'
)


def make_container_id(title: str) -> str:
    """컨테이너 제목으로부터 안정적인 결정론적 컨테이너 ID(`ctr-<hash>`)를 생성한다."""
    norm = re.sub(r"\s+", " ", str(title or "").strip()).lower()
    if not norm:
        return f"ctr-{uuid.uuid4().hex[:8]}"
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]
    return f"ctr-{digest}"


_INTERROGATIVE_HINTS = ("뭐", "왜", "누구", "어때", "어디", "언제", "몇", "얼마", "인가", "나요", "까요", "효과")


def is_short_continuation_text(text: str) -> bool:
    """5자 이하의 단순 맞장구·재개 발화('응', '계속해' 등)인지 판별한다. 의문문·질문형은 제외한다."""
    stripped = str(text or "").strip()
    if not stripped:
        return True
    if "?" in stripped:
        return False
    cleaned = re.sub(r"[^\w가-힣a-zA-Z0-9]", "", stripped).strip()
    if len(cleaned) > 5:
        return False
    if any(hint in cleaned for hint in _INTERROGATIVE_HINTS):
        return False
    return True


def should_skip_turn_classification(
    user_text: str,
    *,
    is_new_session: bool = False,
    explicit_reply_gid: str | None = None,
    channel: str = "web",
) -> bool:
    """결정론적 가드(명시적 답장·새 세션·스케줄·단문 맞장구)에 해당하면 AI 분류를 생략한다."""
    if is_new_session or explicit_reply_gid:
        return True
    if channel in ("task_report", "master_patrol", "schedule_trigger"):
        return True
    stripped = str(user_text or "").strip()
    if not stripped:
        return True
    if stripped.startswith("[정기 스케줄 실행 요청]") or stripped.startswith("[System Event]"):
        return True
    if is_short_continuation_text(stripped):
        return True
    return False


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """LLM 출력 텍스트에서 JSON 객체를 안전하게 추출한다."""
    text = str(raw_text or "").strip()
    if not text:
        return None
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()
    if not text.startswith("{"):
        obj_match = re.search(r"\{.*\}", text, re.DOTALL)
        if obj_match:
            text = obj_match.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _call_gemini_flash_json(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = _DEFAULT_MODEL,
    timeout: float = 5.0,
    max_output_tokens: int = 256,
    api_key: str | None = None,
) -> dict[str, Any] | None:
    """Gemini Flash를 저지연 JSON 모드로 동기 호출한다."""
    key = api_key or resolve_gemini_api_key()
    if not key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_build_ssl_context(), timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        if not candidates:
            return None
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        raw_text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
        return _extract_json_object(raw_text)
    except Exception as exc:
        logger.warning("[container_classifier] Gemini 분류 호출 실패: %s", exc)
        return None


def _safe_confidence(val: Any) -> float:
    try:
        c = float(val)
        return max(0.0, min(1.0, c))
    except (TypeError, ValueError):
        return 0.0


def classify_turn_container_sync(
    user_text: str,
    candidate_groups: list[dict[str, Any]],
    *,
    current_group_id: str | None = None,
    latest_group_id: str | None = None,
    inactivity_gap: float = 0.0,
    api_key: str | None = None,
    timeout: float = 3.5,
) -> dict[str, Any] | None:
    """새 사용자 메시지가 기존 턴 컨테이너 중 어디에 속하는지 AI로 판별한다."""
    if not user_text or not candidate_groups:
        return None

    now = time.time()
    eff_latest_gid = latest_group_id or (str(candidate_groups[0].get("groupId") or "").strip() or None)
    cand_lines: list[str] = []
    valid_gids: set[str] = set()
    latest_section = ""
    for idx, g in enumerate(candidate_groups[:10], 1):
        gid = str(g.get("groupId") or "").strip()
        if not gid:
            continue
        valid_gids.add(gid)
        title = str(g.get("title") or g.get("turnTitle") or gid).strip()
        first_u = re.sub(r"\s+", " ", str(g.get("firstUserText") or "")).strip()[:150]
        recent_u = re.sub(r"\s+", " ", str(g.get("recentUserTexts") or "")).strip()[:240]
        last_t = re.sub(r"\s+", " ", str(g.get("lastText") or "")).strip()[:220]
        last_ts = float(g.get("lastCreatedAt") or 0.0)
        age_min = max(0, int((now - last_ts) / 60)) if last_ts > 0 else -1
        is_latest = bool(eff_latest_gid and gid == eff_latest_gid)
        tag = " [직전]" if is_latest else ""
        user_ctx = f" | 질문들={recent_u}" if (recent_u and recent_u != first_u) else f" | 첫질문={first_u}"
        cand_lines.append(
            f"{idx}. id={gid}{tag} | 제목={title} | 경과={age_min}분{user_ctx} | 최근={last_t}"
        )
        if is_latest:
            latest_q = recent_u or first_u
            latest_a = re.sub(r"\s+", " ", str(g.get("lastText") or "")).strip()[:300]
            latest_section = (
                f"[바로 앞(직전) 대화 컨테이너 — 1순위 연속성 판단 대상]\n"
                f"- id={gid} | 기존제목={title} | 경과={age_min}분\n"
                f"- 직전 질문들: {latest_q}\n"
                f"- 직전 답변 핵심: {latest_a}\n\n"
            )

    if not valid_gids:
        return None

    user_prompt = (
        f"{latest_section}"
        f"[새 사용자 메시지]\n{user_text.strip()[:500]}\n\n"
        f"[직전 턴 이후 경과 시간]\n{int(max(0.0, inactivity_gap) // 60)}분\n\n"
        f"[기존 대화 컨테이너 목록]\n" + "\n".join(cand_lines)
    )
    parsed = _call_gemini_flash_json(_TURN_SYSTEM_PROMPT, user_prompt, api_key=api_key, timeout=timeout)
    if not parsed:
        return None

    action = str(parsed.get("action") or "").strip().lower()
    target_gid = str(parsed.get("targetGroupId") or "").strip() or None
    confidence = _safe_confidence(parsed.get("confidence"))
    reason = str(parsed.get("reason") or "").strip()[:60]
    suggested_title = _clean_title(str(parsed.get("suggestedTitle") or ""))

    if action == "attach" and target_gid in valid_gids and confidence >= _TURN_ATTACH_CONFIDENCE_MIN:
        return {
            "action": "attach",
            "targetGroupId": target_gid,
            "confidence": round(confidence, 3),
            "reason": reason or "ai_topic_match",
            "suggestedTitle": suggested_title or None,
            "source": "ai",
        }
    if action == "new" and confidence >= _TURN_SPLIT_CONFIDENCE_MIN:
        return {
            "action": "new",
            "targetGroupId": None,
            "confidence": round(confidence, 3),
            "reason": reason or "ai_topic_shift",
            "suggestedTitle": suggested_title or None,
            "source": "ai",
        }
    return None


_owner_locks: dict[str, asyncio.Lock] = {}


def _get_owner_lock(scope: str, owner_id: str) -> asyncio.Lock:
    """동일 소유자(room_id 또는 parent_agent_id) 내 동시 분류 시 중복 컨테이너 생성을 방지하는 락."""
    key = f"{scope}:{owner_id or '__default__'}"
    lock = _owner_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _owner_locks[key] = lock
    return lock


def schedule_turn_container_classification(
    *,
    room_key: str,
    user_text: str,
    optimistic_group_id: str | None = None,
    was_merged_into_latest: bool = False,
    latest_existing_group_id: str | None = None,
    inactivity_gap: float = 0.0,
    user_msg_id: int | None = None,
    asst_msg_id: int | None = None,
    job_id: str = "",
    turn_group_state: dict[str, Any],
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None,
    room_group_ids_map: dict[str, str],
    live_snapshots_map: dict[str, dict[str, Any]],
    skip_ai_attach_fallback: bool = False,
    allow_short_continuation_attach: bool = True,
) -> None:
    """턴 시작 직후 백그라운드에서 AI 컨테이너 소속을 판별해 DB·WS를 지연 병합(Lazy Grouping)한다."""
    if not room_key or not chat_db_mod:
        return
    if not hasattr(chat_db_mod, "list_turn_groups") or not hasattr(chat_db_mod, "reassign_messages_group"):
        return

    async def _run() -> None:
        try:
            async with _get_owner_lock("turn", room_key):
                candidates = (
                    chat_db_mod.list_containers("turn", room_key, limit=10, exclude_id=None if (was_merged_into_latest or not optimistic_group_id) else optimistic_group_id)
                    if hasattr(chat_db_mod, "list_containers")
                    else chat_db_mod.list_turn_groups(
                        room_key,
                        limit=10,
                        exclude_group_id=None if (was_merged_into_latest or not optimistic_group_id) else optimistic_group_id,
                    )
                )

                decision: dict[str, Any] | None = None
                if not skip_ai_attach_fallback and candidates:
                    decision = await asyncio.to_thread(
                        classify_turn_container_sync,
                        user_text,
                        candidates,
                        current_group_id=optimistic_group_id,
                        latest_group_id=latest_existing_group_id,
                        inactivity_gap=inactivity_gap,
                    )

                final_gid = optimistic_group_id
                is_merge = False
                if decision and decision["action"] == "attach" and decision.get("targetGroupId"):
                    final_gid = decision["targetGroupId"]
                    is_merge = True
                elif decision and decision["action"] == "new":
                    if not optimistic_group_id or was_merged_into_latest:
                        final_gid = f"grp-{uuid.uuid4().hex[:12]}"
                elif not optimistic_group_id:
                    # 지연 병합(null 시작) 상태에서 AI 생략/미응답/후보 없음 시 결정론적 폴백:
                    # 오직 순수 단문 맞장구(<=5자, 비질문)이고 직전 세션 연장일 때만 직전 컨테이너에 부착하며,
                    # 새 세션·스케줄·일반 질문은 안전하게 새 컨테이너(lazy_new_container)를 생성한다.
                    can_short_attach = bool(
                        skip_ai_attach_fallback
                        and allow_short_continuation_attach
                        and is_short_continuation_text(user_text)
                        and latest_existing_group_id
                        and inactivity_gap <= 1200.0
                    )
                    if can_short_attach:
                        final_gid = latest_existing_group_id
                        is_merge = True
                        decision = {
                            "action": "attach",
                            "targetGroupId": final_gid,
                            "confidence": 0.8,
                            "reason": "short_continuation_attach",
                            "source": "deterministic",
                        }
                    else:
                        final_gid = f"grp-{uuid.uuid4().hex[:12]}"
                        decision = {
                            "action": "new",
                            "targetGroupId": None,
                            "confidence": 0.5,
                            "reason": "lazy_new_container",
                            "source": "fallback",
                        }
                elif not decision:
                    return

                if not final_gid:
                    return

                meta = {
                    "source": (decision or {}).get("source", "ai"),
                    "action": (decision or {}).get("action"),
                    "confidence": (decision or {}).get("confidence"),
                    "reason": (decision or {}).get("reason"),
                    "optimisticGroupId": optimistic_group_id,
                    "finalGroupId": final_gid,
                }

                if final_gid == optimistic_group_id:
                    if isinstance(user_msg_id, int) and user_msg_id > 0 and hasattr(chat_db_mod, "update_message"):
                        chat_db_mod.update_message(user_msg_id, classification_meta=meta, update_preview=False)
                    if decision and decision.get("suggestedTitle") and hasattr(chat_db_mod, "set_turn_title"):
                        matched_opt = next(
                            (c for c in candidates if (c.get("containerId") or c.get("groupId")) == final_gid),
                            None,
                        )
                        if not (matched_opt and (matched_opt.get("turnTitle") or matched_opt.get("containerTitle"))):
                            chat_db_mod.set_turn_title(final_gid, room_key, decision["suggestedTitle"])
                    return

                # 이 턴에 속한 모든 메시지(유저·어시스턴트·턴 중 생성된 하위 슬롯) ID 수집
                target_msg_ids: list[int] = [
                    mid for mid in (user_msg_id, asst_msg_id) if isinstance(mid, int) and mid > 0
                ]
                try:
                    all_msgs = chat_db_mod.get_messages(room_key) or []
                    min_id = min(target_msg_ids) if target_msg_ids else 0
                    for m in all_msgs:
                        mid = m.get("id")
                        if not isinstance(mid, int) or mid <= 0 or mid in target_msg_ids:
                            continue
                        m_gid = m.get("containerId") or m.get("groupId") or m.get("group_id")
                        if optimistic_group_id:
                            if m_gid == optimistic_group_id and mid >= min_id:
                                target_msg_ids.append(mid)
                        elif m_gid is None and mid >= min_id:
                            target_msg_ids.append(mid)
                except Exception:
                    pass

                moved = (
                    chat_db_mod.assign_container(
                        "turn",
                        target_msg_ids,
                        final_gid,
                        owner_id=room_key,
                        meta=meta,
                        force_unlocked_only=True,
                    )
                    if hasattr(chat_db_mod, "assign_container")
                    else chat_db_mod.reassign_messages_group(
                        target_msg_ids,
                        final_gid,
                        classification_meta=meta,
                        force_unlocked_only=True,
                    )
                )
                if moved <= 0:
                    return

                turn_group_state["group_id"] = final_gid
                if not optimistic_group_id or room_group_ids_map.get(room_key) == optimistic_group_id:
                    room_group_ids_map[room_key] = final_gid
                snap = live_snapshots_map.get(room_key)
                if isinstance(snap, dict) and snap.get("jobId") == job_id:
                    snap["groupId"] = final_gid
                    snap["containerId"] = final_gid

                # 통합/신규 컨테이너 제목 우선 갱신 (병합 시 두 질문을 아우르는 suggestedTitle 적용)
                resolved_title = None
                matched_cand = next((c for c in candidates if (c.get("containerId") or c.get("groupId")) == final_gid), None)
                if decision and decision.get("suggestedTitle"):
                    resolved_title = decision["suggestedTitle"]
                    if hasattr(chat_db_mod, "set_turn_title"):
                        chat_db_mod.set_turn_title(final_gid, room_key, resolved_title)
                elif matched_cand:
                    resolved_title = matched_cand.get("containerTitle") or matched_cand.get("turnTitle") or matched_cand.get("title")

                logger.info(
                    "[container_classifier] 턴 컨테이너 지연 병합: room=%s, %s -> %s (action=%s, merge=%s, moved=%d)",
                    room_key,
                    optimistic_group_id,
                    final_gid,
                    (decision or {}).get("action"),
                    is_merge,
                    moved,
                )

                if broadcast_fn:
                    await broadcast_fn({
                        "type": "container_assigned",
                        "scope": "turn",
                        "roomId": room_key,
                        "msgIds": target_msg_ids,
                        "oldGroupId": optimistic_group_id,
                        "newGroupId": final_gid,
                        "oldContainerId": optimistic_group_id,
                        "newContainerId": final_gid,
                        "containerId": final_gid,
                        "containerTitle": resolved_title,
                        "turnTitle": resolved_title,
                        "classificationMeta": meta,
                        "isMerge": is_merge,
                    })
        except Exception as exc:
            logger.debug("[container_classifier] 백그라운드 턴 분류 오류: %s", exc)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        pass


def fallback_room_container(
    title: str,
    message: str,
    existing_containers: list[dict[str, Any]],
    *,
    allow_new_fallback: bool = False,
) -> dict[str, Any] | None:
    """AI 미사용/실패 시 키워드 겹침 기반으로 기존 컨테이너 매칭 폴백을 수행하고 필요 시 신규 컨테이너를 생성한다."""
    clean_title = _clean_title(str(title or ""))
    req_tokens = set(re.findall(r"[가-힣a-z0-9]{2,}", f"{title} {message[:200]}".lower()))
    if existing_containers and req_tokens:
        best_ctr = None
        best_ratio = 0.0
        for ctr in existing_containers:
            cid = str(ctr.get("containerId") or "").strip()
            ctitle = str(ctr.get("containerTitle") or "").strip()
            samples = str(ctr.get("sampleTitles") or "").strip()
            if not cid or not ctitle:
                continue
            c_tokens = set(re.findall(r"[가-힣a-z0-9]{2,}", f"{ctitle} {samples}".lower()))
            if not c_tokens:
                continue
            common = req_tokens & c_tokens
            ratio = len(common) / min(len(req_tokens), len(c_tokens))
            if len(common) >= 2 or ratio >= 0.65:
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_ctr = ctr
        if best_ctr:
            return {
                "decision": "existing_container",
                "targetRoomId": None,
                "containerId": best_ctr["containerId"],
                "containerTitle": best_ctr["containerTitle"],
                "confidence": round(min(0.85, best_ratio), 3),
                "reason": "keyword_fallback",
                "source": "fallback",
            }
    if allow_new_fallback and clean_title:
        fb_title = clean_title[:24]
        return {
            "decision": "new_container",
            "targetRoomId": None,
            "containerId": make_container_id(fb_title),
            "containerTitle": fb_title,
            "confidence": 0.35,
            "reason": "title_fallback_new",
            "source": "fallback_new",
        }
    return None


def classify_room_container_sync(
    title: str,
    message: str,
    *,
    parent_agent_id: str | None = None,
    candidate_rooms: list[dict[str, Any]] | None = None,
    existing_containers: list[dict[str, Any]] | None = None,
    allow_room_reuse: bool = True,
    parent_context: str = "",
    latest_container_id: str | None = None,
    api_key: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """전문가 산하 신규 채팅방 요청의 소속 컨테이너 및 기존 방 재사용 여부를 AI로 판별한다."""
    clean_title = str(title or "").strip()
    clean_msg = str(message or "").strip()
    if not clean_title and not clean_msg:
        return None

    eligible_rooms: dict[str, dict[str, Any]] = {}
    room_lines: list[str] = []
    for idx, r in enumerate((candidate_rooms or [])[:12], 1):
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        if not rid:
            continue
        eligible_rooms[rid] = r
        r_title = str(r.get("title") or rid).strip()
        r_preview = re.sub(r"\s+", " ", str(r.get("preview") or "")).strip()[:200]
        r_cid = str(r.get("containerId") or "").strip()
        r_ctitle = str(r.get("containerTitle") or "").strip()
        ctr_str = f" | 컨테이너={r_ctitle}({r_cid})" if r_cid else ""
        latest_tag = " [직전 하위 작업방]" if idx == 1 else ""
        room_lines.append(f"{idx}. roomId={rid}{latest_tag} | 제목={r_title}{ctr_str} | 최근={r_preview}")

    eligible_containers: dict[str, dict[str, Any]] = {}
    ctr_lines: list[str] = []
    for idx, c in enumerate((existing_containers or [])[:12], 1):
        cid = str(c.get("containerId") or "").strip()
        ctitle = str(c.get("containerTitle") or "").strip()
        if not cid or not ctitle:
            continue
        eligible_containers[cid] = c
        samples = str(c.get("sampleTitles") or "").strip()[:140]
        latest_ctr_tag = " [직전 컨테이너]" if (latest_container_id and cid == latest_container_id) else ""
        ctr_lines.append(f"{idx}. containerId={cid}{latest_ctr_tag} | 이름={ctitle} | 포함방={samples}")

    parent_ctx_block = f"[상위 에이전트 최근 질문 흐름]\n{parent_context.strip()}\n\n" if parent_context and parent_context.strip() else ""
    user_prompt = (
        f"[상위 에이전트] {parent_agent_id or '__core__'}\n"
        f"[새 요청 제목] {clean_title}\n"
        f"[새 요청 본문] {clean_msg[:400]}\n"
        f"[기존 방 재사용 허용] {'예' if allow_room_reuse else '아니오(반드시 새 방)'}\n\n"
        f"{parent_ctx_block}"
        f"[기존 주제 컨테이너 목록]\n" + ("\n".join(ctr_lines) if ctr_lines else "(없음)") + "\n\n"
        f"[기존 하위 채팅방 목록]\n" + ("\n".join(room_lines) if room_lines else "(없음)")
    )

    parsed = _call_gemini_flash_json(_ROOM_SYSTEM_PROMPT, user_prompt, api_key=api_key, timeout=timeout)
    if not parsed and (api_key or resolve_gemini_api_key()):
        parsed = _call_gemini_flash_json(_ROOM_SYSTEM_PROMPT, user_prompt, api_key=api_key, timeout=timeout)
    if not parsed:
        return fallback_room_container(
            clean_title, clean_msg, existing_containers or [], allow_new_fallback=True
        )

    decision = str(parsed.get("decision") or "").strip().lower()
    target_rid = str(parsed.get("targetRoomId") or "").strip() or None
    target_cid = str(parsed.get("containerId") or "").strip() or None
    parsed_ctitle = _clean_title(str(parsed.get("containerTitle") or ""))
    confidence = _safe_confidence(parsed.get("confidence"))
    reason = str(parsed.get("reason") or "").strip()[:60]

    if (
        decision == "reuse_room"
        and allow_room_reuse
        and target_rid in eligible_rooms
        and confidence >= _ROOM_REUSE_CONFIDENCE_MIN
    ):
        matched_room = eligible_rooms[target_rid]
        inherited_cid = matched_room.get("containerId") or (target_cid if target_cid in eligible_containers else None)
        inherited_ctitle = matched_room.get("containerTitle") or (
            eligible_containers[inherited_cid]["containerTitle"]
            if inherited_cid and inherited_cid in eligible_containers
            else (parsed_ctitle or None)
        )
        return {
            "decision": "reuse_room",
            "targetRoomId": target_rid,
            "containerId": inherited_cid,
            "containerTitle": inherited_ctitle,
            "confidence": round(confidence, 3),
            "reason": reason or "ai_room_reuse",
            "source": "ai",
        }

    if decision == "existing_container":
        if (not target_cid or target_cid not in eligible_containers) and latest_container_id and latest_container_id in eligible_containers:
            target_cid = latest_container_id
        if target_cid in eligible_containers and confidence >= _ROOM_CONTAINER_CONFIDENCE_MIN:
            merged_ctitle = (parsed_ctitle[:24] if parsed_ctitle else None) or eligible_containers[target_cid]["containerTitle"]
            return {
                "decision": "existing_container",
                "targetRoomId": None,
                "containerId": target_cid,
                "containerTitle": merged_ctitle,
                "confidence": round(confidence, 3),
                "reason": reason or "ai_container_match",
                "source": "ai",
            }

    # 기존 컨테이너 중 동일 정규화 이름이 있으면 재사용
    if parsed_ctitle:
        norm_parsed = re.sub(r"\s+", " ", parsed_ctitle).strip().lower()
        for cid, c in eligible_containers.items():
            if re.sub(r"\s+", " ", str(c.get("containerTitle") or "")).strip().lower() == norm_parsed:
                return {
                    "decision": "existing_container",
                    "targetRoomId": None,
                    "containerId": cid,
                    "containerTitle": c["containerTitle"],
                    "confidence": round(max(confidence, 0.75), 3),
                    "reason": reason or "ai_container_name_match",
                    "source": "ai",
                }
        return {
            "decision": "new_container",
            "targetRoomId": None,
            "containerId": make_container_id(parsed_ctitle),
            "containerTitle": parsed_ctitle[:24],
            "confidence": round(confidence, 3),
            "reason": reason or "ai_new_container",
            "source": "ai",
        }

    return fallback_room_container(
        clean_title, clean_msg, existing_containers or [], allow_new_fallback=True
    )


_reconcile_lock: asyncio.Lock | None = None
_reconcile_failures: dict[str, tuple[int, float]] = {}
_RECONCILE_MAX_FAILURES = 3
_RECONCILE_FAILURE_COOLDOWN_SEC = 300.0


def _get_reconcile_lock() -> asyncio.Lock:
    global _reconcile_lock
    if _reconcile_lock is None:
        _reconcile_lock = asyncio.Lock()
    return _reconcile_lock


def _parse_msg_ts(raw_ts: Any) -> float:
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            from bot.core.chat_db import parse_iso_to_unix
            return parse_iso_to_unix(raw_ts)
        except Exception:
            return 0.0
    return 0.0


def _build_parent_question_context(
    chat_db_mod: Any,
    parent_agent_id: str | None,
) -> tuple[str, str | None, bool]:
    """상위 에이전트 방의 최근 2개 사용자 질문과 턴 병합 여부를 요약 반환한다."""
    if not parent_agent_id or not chat_db_mod or not hasattr(chat_db_mod, "get_messages"):
        return "", None, False
    try:
        msgs = chat_db_mod.get_messages(parent_agent_id) or []
    except Exception:
        return "", None, False

    now = time.time()
    recent_users: list[dict[str, Any]] = []
    for m in reversed(msgs):
        if (m.get("role") or m.get("sender")) != "user":
            continue
        txt = str(m.get("text") or "").strip()
        if not txt or txt.startswith("[정기 스케줄 실행 요청]") or txt.startswith("[System Event]"):
            continue
        ts = _parse_msg_ts(m.get("createdAt"))
        if ts > 0 and (now - ts) > 7200.0:
            break
        recent_users.append(m)
        if len(recent_users) >= 2:
            break

    if not recent_users:
        return "", None, False
    recent_users.reverse()

    lines: list[str] = []
    gids: list[str] = []
    shared_title: str | None = None
    for idx, m in enumerate(recent_users, 1):
        gid = str(m.get("containerId") or m.get("groupId") or m.get("group_id") or "").strip()
        if gid:
            gids.append(gid)
        t_title = str(m.get("turnTitle") or m.get("containerTitle") or "").strip()
        if t_title:
            shared_title = t_title
        snippet = re.sub(r"\s+", " ", str(m.get("text") or "")).strip()[:160]
        lines.append(f"- 질문 {idx}: {snippet}")

    is_merged = len(recent_users) >= 2 and len(gids) == 2 and gids[0] == gids[1]
    if is_merged:
        if not shared_title and hasattr(chat_db_mod, "list_turn_groups"):
            try:
                for tg in chat_db_mod.list_turn_groups(parent_agent_id, limit=10) or []:
                    if tg.get("groupId") == gids[0]:
                        shared_title = str(tg.get("turnTitle") or tg.get("title") or "").strip() or None
                        break
            except Exception:
                pass
        title_note = f" (통합 제목: {shared_title})" if shared_title else ""
        lines.append(f"※ 위 두 질문은 상위 대화창에서 동일 턴 컨테이너({gids[0]})로 이미 병합됨{title_note}")
    return "\n".join(lines), shared_title, is_merged


async def classify_and_assign_room_container(
    room_id: str,
    *,
    title: str = "",
    message: str = "",
    parent_agent_id: str | None = None,
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """단일 방에 대해 AI/폴백 컨테이너 분류를 수행하고 DB 저장 및 브로드캐스트한다."""
    if not room_id or not chat_db_mod or not hasattr(chat_db_mod, "list_expert_containers"):
        return None
    existing_room = chat_db_mod.get_room(room_id)
    if not existing_room:
        return None
    if not force and existing_room.get("containerId"):
        return None

    eff_parent = existing_room.get("parentAgentId") or parent_agent_id
    eff_title = (title or str(existing_room.get("title") or "")).strip()
    eff_msg = (message or str(existing_room.get("preview") or "")).strip()
    if not eff_msg and hasattr(chat_db_mod, "get_messages"):
        try:
            msgs = chat_db_mod.get_messages(room_id, limit=4)
            for m in msgs:
                txt = str(m.get("text") or "").strip()
                if txt and not txt.startswith("⚠️"):
                    eff_msg = txt[:400]
                    break
        except Exception:
            pass

    async with _get_owner_lock("room_topic", eff_parent or "__core__"):
        containers = (
            chat_db_mod.list_containers("room_topic", eff_parent, limit=24)
            if hasattr(chat_db_mod, "list_containers")
            else chat_db_mod.list_expert_containers(parent_agent_id=eff_parent, limit=24)
        )
        candidate_rooms: list[dict[str, Any]] = []
        if eff_parent and hasattr(chat_db_mod, "get_rooms"):
            try:
                all_rooms = chat_db_mod.get_rooms(limit=30, include_hidden=False, include_archived=False) or []
                candidate_rooms = [
                    r for r in all_rooms
                    if r.get("id") != room_id and r.get("parentAgentId") == eff_parent
                ][:6]
            except Exception:
                candidate_rooms = []

        latest_container_id: str | None = None
        if candidate_rooms:
            first_cid = str(candidate_rooms[0].get("containerId") or "").strip() or None
            first_ts = _parse_msg_ts(candidate_rooms[0].get("updatedAt"))
            if first_cid and (first_ts <= 0 or (time.time() - first_ts) <= 7200.0):
                latest_container_id = first_cid

        parent_ctx, shared_turn_title, is_parent_merged = _build_parent_question_context(chat_db_mod, eff_parent)

        res = await asyncio.to_thread(
            classify_room_container_sync,
            eff_title,
            eff_msg,
            parent_agent_id=eff_parent,
            candidate_rooms=candidate_rooms,
            existing_containers=containers,
            allow_room_reuse=False,
            parent_context=parent_ctx,
            latest_container_id=latest_container_id,
        )
        if (not res or res.get("source") == "fallback_new") and is_parent_merged and latest_container_id:
            matched_ctr = next((c for c in containers if c.get("containerId") == latest_container_id), None)
            if matched_ctr:
                res = {
                    "decision": "existing_container",
                    "targetRoomId": None,
                    "containerId": latest_container_id,
                    "containerTitle": (shared_turn_title[:24] if shared_turn_title else None) or matched_ctr["containerTitle"],
                    "confidence": 0.75,
                    "reason": "parent_turn_merged_fallback",
                    "source": "fallback",
                }
        if not res or not res.get("containerId") or not res.get("containerTitle"):
            return None

        # 직전 체크 이후 다른 경로(실시간 분류 등)에서 이미 채워졌는지 재확인 (멱등성)
        if not force:
            latest_room = chat_db_mod.get_room(room_id)
            if latest_room and latest_room.get("containerId"):
                return None

        meta = {
            "source": res.get("source", "ai"),
            "confidence": res.get("confidence"),
            "reason": res.get("reason"),
        }
        if hasattr(chat_db_mod, "assign_container"):
            chat_db_mod.assign_container(
                "room_topic",
                [room_id],
                res["containerId"],
                owner_id=eff_parent or "__core__",
                title=res["containerTitle"],
                meta=meta,
            )
        else:
            chat_db_mod.update_room(
                room_id,
                container_id=res["containerId"],
                container_title=res["containerTitle"],
                container_meta=meta,
            )
        info = {
            "roomId": room_id,
            "parentAgentId": eff_parent,
            "containerId": res["containerId"],
            "containerTitle": res["containerTitle"],
            "containerMeta": meta,
            "classificationMeta": meta,
            "isMerge": res.get("decision") == "existing_container",
        }
        if broadcast_fn:
            await broadcast_fn({"type": "container_assigned", "scope": "room_topic", **info})
        return info


def schedule_room_container_classification(
    *,
    room_id: str,
    title: str,
    message: str,
    parent_agent_id: str | None,
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None,
) -> None:
    """UI에서 직접 생성된 방 등 컨테이너 미지정 방에 대해 비동기로 주제 컨테이너를 분류·저장한다."""
    if not room_id or not chat_db_mod:
        return
    if not hasattr(chat_db_mod, "list_expert_containers"):
        return

    async def _run() -> None:
        try:
            await classify_and_assign_room_container(
                room_id,
                title=title,
                message=message,
                parent_agent_id=parent_agent_id,
                chat_db_mod=chat_db_mod,
                broadcast_fn=broadcast_fn,
                force=False,
            )
        except Exception as exc:
            logger.warning("[container_classifier] 백그라운드 방 컨테이너 분류 오류 (room=%s): %s", room_id, exc)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        pass


async def reconcile_unclassified_rooms_once(
    *,
    chat_db_mod: Any,
    is_orchestrator_fn: Callable[[str | None], bool],
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """미분류 상태인 활성 전문가 하위 채팅방을 찾아 컨테이너로 자동 분류·반영한다."""
    if not chat_db_mod or not hasattr(chat_db_mod, "get_rooms"):
        return []
    lock = _get_reconcile_lock()
    if lock.locked():
        return []
    updated: list[dict[str, Any]] = []
    now = time.time()
    async with lock:
        rooms = chat_db_mod.get_rooms(limit=200, include_hidden=False, include_archived=False)
        targets = [
            r for r in rooms
            if r.get("id")
            and not is_orchestrator_fn(r.get("id"))
            and not r.get("containerId")
        ][:limit]
        for r in targets:
            rid = str(r["id"])
            fail_cnt, last_ts = _reconcile_failures.get(rid, (0, 0.0))
            if fail_cnt >= _RECONCILE_MAX_FAILURES:
                continue
            if fail_cnt > 0 and (now - last_ts) < _RECONCILE_FAILURE_COOLDOWN_SEC:
                continue
            try:
                info = await classify_and_assign_room_container(
                    rid,
                    title=str(r.get("title") or ""),
                    message=str(r.get("preview") or ""),
                    parent_agent_id=r.get("parentAgentId"),
                    chat_db_mod=chat_db_mod,
                    broadcast_fn=broadcast_fn,
                    force=False,
                )
                if info:
                    _reconcile_failures.pop(rid, None)
                    updated.append(info)
                else:
                    _reconcile_failures[rid] = (fail_cnt + 1, time.time())
            except Exception as exc:
                _reconcile_failures[rid] = (fail_cnt + 1, time.time())
                logger.warning("[container_classifier] 미분류 방 자동 복구 실패 (room=%s): %s", rid, exc)
    if updated:
        logger.info("[container_classifier] 미분류 하위 채팅방 %d건 자동 컨테이너 분류 완료", len(updated))
    return updated


async def run_container_reconcile_loop(
    *,
    chat_db_mod: Any,
    is_orchestrator_fn: Callable[[str | None], bool],
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    interval: float = 300.0,
    initial_delay: float = 3.0,
) -> None:
    """서버 기동 직후 및 주기적으로 미분류 하위 채팅방을 자동 분류하는 백그라운드 루프."""
    try:
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        while True:
            try:
                await reconcile_unclassified_rooms_once(
                    chat_db_mod=chat_db_mod,
                    is_orchestrator_fn=is_orchestrator_fn,
                    broadcast_fn=broadcast_fn,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[container_classifier] 주기적 미분류 방 정리 루프 오류: %s", exc)
            await asyncio.sleep(max(30.0, float(interval)))
    except asyncio.CancelledError:
        pass
