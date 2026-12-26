"""container_turn — 대화 타임라인 내 턴 컨테이너(group_id) AI 소속 판별 및 지연 병합 모듈."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from bot.web.container_llm import (
    _call_gemini_flash_json,
    _get_owner_lock,
    _safe_confidence,
    logger,
)
from bot.web.turn_title import _clean_title, resolve_gemini_api_key

_TURN_ATTACH_CONFIDENCE_MIN = 0.65
_TURN_SPLIT_CONFIDENCE_MIN = 0.55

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
    if not (api_key or resolve_gemini_api_key()):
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

                target_msg_ids: list[int] = [
                    mid for mid in (user_msg_id, asst_msg_id) if isinstance(mid, int) and mid > 0
                ]
                try:
                    all_msgs = chat_db_mod.get_messages(room_key) or []
                    min_id = min(target_msg_ids) if target_msg_ids else 0
                    u_bound = user_msg_id if isinstance(user_msg_id, int) and user_msg_id > 0 else 0
                    a_bound = asst_msg_id if isinstance(asst_msg_id, int) and asst_msg_id > 0 else 0
                    for m in all_msgs:
                        mid = m.get("id")
                        if not isinstance(mid, int) or mid <= 0 or mid in target_msg_ids:
                            continue
                        m_gid = m.get("containerId") or m.get("groupId") or m.get("group_id")
                        if optimistic_group_id:
                            if m_gid == optimistic_group_id and mid >= min_id:
                                target_msg_ids.append(mid)
                        elif (
                            m_gid is None
                            and m.get("channel") == "thread_bypass"
                            and u_bound > 0
                            and a_bound > u_bound
                            and u_bound < mid < a_bound
                        ):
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
