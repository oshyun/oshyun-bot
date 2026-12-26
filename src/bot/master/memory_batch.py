"""memory_batch — 4계층 메모리 배치 작업, 추출 Upsert 및 삭제 메시지 연동 정리."""

from __future__ import annotations

import uuid
from typing import Any

from bot.master.memory_compaction import (
    _build_deleted_text_matchers,
    _cascade_overflow_unlocked,
    _find_item_by_id_unlocked,
    _item_matches_deleted_context,
    _strip_legacy_item_fields,
)
from bot.master.memory_store import (
    _load_unlocked,
    _lock,
    _prompt_checkpoints,
    _save_unlocked,
    _snapshot_unlocked,
)
from bot.master.memory_text import (
    AUTO_SUMMARY_MAX_CHARS,
    TIERS,
    _norm_dedup_key,
    _norm_plain,
    _now,
    _smart_clip,
    clean_memory_markdown,
    extract_clean_topic,
    is_internal_system_noise,
    normalize_agent_id,
    normalize_category,
    strip_memory_meta_tags,
)


def apply_memory_batch(operations: list[dict[str, Any]], *, agent_id: str = "master") -> dict[str, Any]:
    """마스터 또는 전문가 에이전트가 전달한 delete/update/move 배치 작업을 원자적으로 적용한다."""
    if not isinstance(operations, list):
        raise ValueError("operations 리스트가 필요합니다.")
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    deleted_cnt = 0
    updated_cnt = 0
    moved_cnt = 0

    with _lock:
        data = _load_unlocked(norm_agent)

        for op in operations:
            if not isinstance(op, dict):
                continue
            act = str(op.get("action") or "").strip().lower()
            eid = str(op.get("id") or op.get("itemId") or "").strip()
            if not eid:
                continue
            loc = _find_item_by_id_unlocked(data, eid)
            if loc is None:
                continue
            cur_tier, idx, it = loc

            if act in ("delete", "remove"):
                data["tiers"][cur_tier].pop(idx)
                deleted_cnt += 1
                continue

            if act == "update":
                new_text = op.get("text")
                if new_text is not None:
                    cleaned = _smart_clip(
                        strip_memory_meta_tags(clean_memory_markdown(str(new_text))) or clean_memory_markdown(str(new_text)),
                        AUTO_SUMMARY_MAX_CHARS,
                    )
                    if cleaned:
                        it["text"] = cleaned
                        it["chars"] = len(cleaned)
                        it["llmSummarized"] = True
                if op.get("category") is not None:
                    it["category"] = normalize_category(str(op.get("category") or ""), kind=str(it.get("kind") or ""), text=str(it.get("text") or ""))
                if op.get("status") is not None:
                    it["status"] = str(op.get("status") or "").strip()
                new_topic = op.get("topic") if op.get("topic") is not None else op.get("title")
                if new_topic is not None and str(new_topic).strip():
                    cleaned_topic = extract_clean_topic(str(new_topic).strip(), text=str(it.get("text") or ""))
                    if cleaned_topic:
                        it["topic"] = cleaned_topic
                _strip_legacy_item_fields(it)
                it["updatedAt"] = now
                updated_cnt += 1

            target_tier = str(op.get("tier") or op.get("toTier") or "").strip().lower()
            if act in ("move", "update") and target_tier in TIERS and target_tier != cur_tier:
                data["tiers"][cur_tier].pop(idx)
                it["fromTier"] = cur_tier
                it["movedAt"] = now
                it["tier"] = target_tier
                data["tiers"][target_tier].append(it)
                moved_cnt += 1

        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "batch",
            "deleted": deleted_cnt,
            "updated": updated_cnt,
            "moved": moved_cnt,
            "cascaded": cascade_info["cascaded"],
            "dropped": cascade_info["dropped"],
        }
        return snap


def upsert_extracted_memory(
    *,
    text: str,
    category: str = "fact",
    topic: str = "",
    tier: str = "hot",
    status: str = "",
    target_id: str = "",
    room_id: str = "",
    task_id: str = "",
    agent_id: str = "master",
    llm_summarized: bool = True,
) -> dict[str, Any] | None:
    """채팅 내용 분석으로 추출된 단일 의미 메모리(fact/preference/rule/decision/qa/interest/task)를 Upsert한다."""
    norm_agent = normalize_agent_id(agent_id)
    target_tier = str(tier or "hot").strip().lower()
    if target_tier not in TIERS:
        target_tier = "hot"

    clean_body = _smart_clip(strip_memory_meta_tags(clean_memory_markdown(text)), AUTO_SUMMARY_MAX_CHARS)
    if not clean_body or len(clean_body) < 4:
        return None

    clean_status = str(status or "").strip()
    clean_cat = normalize_category(category, text=clean_body, status=clean_status)
    clean_topic = extract_clean_topic(topic, text=clean_body)
    is_noise, _ = is_internal_system_noise(clean_body, title=clean_topic, kind=clean_cat, agent_id=norm_agent)
    if is_noise:
        return None

    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        cap = min(int(data["limits"][target_tier]["itemMaxChars"]), AUTO_SUMMARY_MAX_CHARS)
        final_text = _smart_clip(clean_body, cap)

        # 1) 명시적 target_id가 있으면 해당 항목 제자리 갱신
        matched_tier: str | None = None
        matched_idx: int = -1
        if target_id:
            loc = _find_item_by_id_unlocked(data, target_id)
            if loc is not None:
                matched_tier, matched_idx, _ = loc

        # 2) 동일 (category, topic) 또는 동일 텍스트 중복이 HOT/WARM에 있으면 제자리 갱신
        if matched_tier is None:
            norm_topic = _norm_plain(clean_topic) if clean_topic else ""
            norm_new = _norm_dedup_key(clean_cat, final_text)
            for t in ("hot", "warm"):
                items = data["tiers"][t]
                for idx in range(len(items) - 1, -1, -1):
                    cand = items[idx]
                    cand_norm = _norm_dedup_key(str(cand.get("category") or "fact"), str(cand.get("text") or ""))
                    if cand_norm == norm_new:
                        matched_tier, matched_idx = t, idx
                        break
                    cand_topic = _norm_plain(str(cand.get("topic") or ""))
                    if norm_topic and cand_topic and cand_topic == norm_topic and str(cand.get("category") or "") == clean_cat:
                        matched_tier, matched_idx = t, idx
                        break
                if matched_tier is not None:
                    break

        if matched_tier is not None and matched_idx >= 0:
            item = data["tiers"][matched_tier].pop(matched_idx)
            item["text"] = final_text
            item["chars"] = len(final_text)
            item["category"] = clean_cat
            item["status"] = clean_status if (clean_cat == "task" or clean_status in ("진행중", "실패")) else ""
            if clean_topic:
                item["topic"] = clean_topic
            if room_id:
                item["roomId"] = room_id
            if task_id:
                item["taskId"] = task_id
            item["updatedAt"] = now
            item["llmSummarized"] = bool(llm_summarized)
            _strip_legacy_item_fields(item)
            if matched_tier != target_tier and target_tier == "hot":
                item["fromTier"] = matched_tier
                item["movedAt"] = now
                item["tier"] = target_tier
                data["tiers"][target_tier].append(item)
            else:
                item["tier"] = matched_tier
                data["tiers"][matched_tier].append(item)
            cascade_info = _cascade_overflow_unlocked(data, now=now)
            _save_unlocked(data, now=now, agent_id=norm_agent)
            snap = _snapshot_unlocked(data, agent_id=norm_agent)
            snap["addedItem"] = dict(item)
            snap["lastOperation"] = {"action": "upsert", "merged": True, "tier": item["tier"], **cascade_info}
            return snap

        item = {
            "id": f"mm-{uuid.uuid4().hex[:8]}",
            "tier": target_tier,
            "category": clean_cat,
            "kind": "turn",
            "status": clean_status if (clean_cat == "task" or clean_status in ("진행중", "실패")) else "",
            "text": final_text,
            "chars": len(final_text),
            "roomId": room_id,
            "taskId": task_id,
            "createdAt": now,
            "updatedAt": now,
            "movedAt": None,
            "fromTier": None,
            "demoteCount": 0,
            "llmSummarized": bool(llm_summarized),
        }
        if clean_topic:
            item["topic"] = clean_topic
        data["tiers"][target_tier].append(item)
        data["stats"]["totalAdded"] = int(data["stats"].get("totalAdded") or 0) + 1
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["addedItem"] = dict(item)
        snap["lastOperation"] = {"action": "upsert", "merged": False, "tier": target_tier, **cascade_info}
        return snap


def remove_memories_for_deleted_messages(
    *,
    room_id: str,
    agent_ids: list[str] | None = None,
    task_ids: list[str] | None = None,
    child_room_ids: list[str] | None = None,
    deleted_texts: list[str] | None = None,
    timestamps: list[float] | None = None,
    all_messages_deleted: bool = False,
) -> dict[str, Any]:
    """삭제된 메시지/턴과 연관된 4계층 메모리(HOT/WARM/COLD/FREEZE) 항목을 안전하게 제거한다."""
    clean_room = str(room_id or "").strip()
    task_id_set = {str(t).strip() for t in (task_ids or []) if str(t).strip()}
    child_room_set = {str(r).strip() for r in (child_room_ids or []) if str(r).strip()}
    ts_list = [float(t) for t in (timestamps or []) if isinstance(t, (int, float)) and float(t) > 0]
    full_norms, snippet_norms, query_norms = _build_deleted_text_matchers(deleted_texts)

    if not any((task_id_set, child_room_set, full_norms, all_messages_deleted)):
        return {"removedCount": 0, "removedByScope": {}, "removedByTier": {}}

    scopes: list[str] = []
    for raw_aid in (agent_ids or ["master"]):
        try:
            norm = normalize_agent_id(raw_aid)
        except ValueError:
            continue
        if norm not in scopes:
            scopes.append(norm)
    if "master" not in scopes:
        scopes.append("master")

    room_norm_scope: str | None = None
    try:
        room_norm_scope = normalize_agent_id(clean_room)
    except ValueError:
        room_norm_scope = None

    total_removed = 0
    removed_by_scope: dict[str, int] = {}
    removed_by_tier: dict[str, int] = {t: 0 for t in TIERS}
    now = _now()

    with _lock:
        for norm_agent in scopes:
            data = _load_unlocked(norm_agent)
            scope_removed = 0
            is_same_agent_room = bool(room_norm_scope and room_norm_scope == norm_agent)
            for tier_name in TIERS:
                items = data["tiers"][tier_name]
                kept: list[dict[str, Any]] = []
                for it in items:
                    if _item_matches_deleted_context(
                        it,
                        clean_room=clean_room,
                        is_same_agent_room=is_same_agent_room,
                        task_id_set=task_id_set,
                        child_room_set=child_room_set,
                        full_norms=full_norms,
                        snippet_norms=snippet_norms,
                        query_norms=query_norms,
                        timestamps=ts_list,
                        all_messages_deleted=all_messages_deleted,
                    ):
                        scope_removed += 1
                        total_removed += 1
                        removed_by_tier[tier_name] += 1
                    else:
                        kept.append(it)
                if len(kept) != len(items):
                    data["tiers"][tier_name] = kept
            if scope_removed > 0:
                _save_unlocked(data, now=now, agent_id=norm_agent)
                removed_by_scope[norm_agent] = scope_removed
        if total_removed > 0:
            _prompt_checkpoints.clear()

    return {
        "removedCount": total_removed,
        "removedByScope": removed_by_scope,
        "removedByTier": removed_by_tier,
    }
