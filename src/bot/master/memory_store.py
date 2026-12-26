"""memory_store — 4계층 메모리 JSON 영속화, 중복 병합, 캐스케이드 이동 및 CRUD API."""

from __future__ import annotations

import copy
import os
import threading
import uuid
from typing import Any

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import MASTER_MEMORY_FILE, resolve_state_file
from bot.master.memory_text import (
    AGENT_LABELS,
    AUTO_SUMMARY_KINDS,
    AUTO_SUMMARY_MAX_CHARS,
    CURRENT_VERSION,
    NEXT_TIER,
    PREV_TIER,
    TIER_LABELS,
    TIERS,
    _clip_text,
    _infer_item_status,
    _norm_dedup_key,
    _norm_plain,
    _now,
    _smart_clip,
    clean_memory_markdown,
    extract_clean_topic,
    extract_recent_user_interests,
    is_internal_system_noise,
    normalize_agent_id,
    normalize_category,
    strip_memory_meta_tags,
    summarize_memory_entry,
    summarize_memory_title,
)

from bot.master.memory_compaction import (  # noqa: F401
    DEFAULT_TIER_LIMITS,
    ORPHAN_IN_PROGRESS_TTL_SECONDS,
    _RE_RECURRING_SCHEDULE_TITLE,
    _build_deleted_text_matchers,
    _cascade_overflow_unlocked,
    _compact_and_dedup_unlocked,
    _dedup_recurring_and_burst_notify_unlocked,
    _demote_item_payload,
    _find_item_by_id_unlocked,
    _is_recurring_schedule_item,
    _item_matches_deleted_context,
    _pop_matching_dispatch_unlocked,
    _reconcile_task_statuses_unlocked,
    _strip_legacy_item_fields,
    _tier_chars,
    _try_merge_child_followup_unlocked,
    _try_merge_dispatch_unlocked,
    _try_merge_report_unlocked,
)

_INITIAL_MASTER_MEMORY_FILE = MASTER_MEMORY_FILE

_LEGACY_DEFAULT_ITEM_MAX: dict[str, int] = {
    "hot": 400,
    "warm": 300,
    "cold": 220,
    "freeze": 180,
}

_lock = threading.Lock()
_PROMPT_CHECKPOINT_MAX_SESSIONS = 32
_prompt_checkpoints: dict[str, dict[str, tuple[float, str]]] = {}


def _get_memory_file(agent_id: str = "master") -> str:
    """에이전트 스코프별 4계층 메모리 JSON 파일 경로를 반환한다."""
    base_file = resolve_state_file(
        module_file=MASTER_MEMORY_FILE,
        initial_file=_INITIAL_MASTER_MEMORY_FILE,
        paths_attr="MASTER_MEMORY_FILE",
        env_key="MASTER_MEMORY_FILE",
        default_filename="master_memory.json",
    )
    norm = normalize_agent_id(agent_id)
    if norm == "master":
        return base_file
    base, ext = os.path.splitext(base_file)
    return f"{base}_{norm}{ext or '.json'}"


def _default_limits() -> dict[str, dict[str, int]]:
    return copy.deepcopy(DEFAULT_TIER_LIMITS)


def _normalize_limits(raw_limits: Any, *, migrate_legacy: bool = False) -> dict[str, dict[str, int]]:
    limits = _default_limits()
    if not isinstance(raw_limits, dict):
        return limits
    for tier in TIERS:
        patch_val = raw_limits.get(tier)
        if not isinstance(patch_val, dict):
            continue
        for key in ("maxChars", "maxItems", "itemMaxChars"):
            if key in patch_val and patch_val[key] is not None:
                try:
                    val = int(patch_val[key])
                    if val > 0:
                        if migrate_legacy and key == "itemMaxChars" and val == _LEGACY_DEFAULT_ITEM_MAX.get(tier):
                            val = DEFAULT_TIER_LIMITS[tier]["itemMaxChars"]
                        limits[tier][key] = val
                except (TypeError, ValueError):
                    pass
    return limits


def _normalize_data(raw: Any, *, agent_id: str = "master") -> tuple[dict[str, Any], bool]:
    """디스크 JSON을 정규화하고 v1 레거시 포맷이면 자동 압축 마이그레이션 여부를 반환한다."""
    norm_agent = normalize_agent_id(agent_id)
    data: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    raw_version = int(data.get("version") or 0) if isinstance(raw, dict) and raw else CURRENT_VERSION
    is_legacy = bool(isinstance(raw, dict) and raw and raw_version < CURRENT_VERSION)

    raw_tiers = data.get("tiers")
    tiers: dict[str, list[dict[str, Any]]] = {}
    for tier in TIERS:
        items = raw_tiers.get(tier) if isinstance(raw_tiers, dict) else None
        if isinstance(items, list):
            tiers[tier] = [dict(it) for it in items if isinstance(it, dict) and str(it.get("text") or "").strip()]
        else:
            tiers[tier] = []
    data["tiers"] = tiers
    data["limits"] = _normalize_limits(data.get("limits"), migrate_legacy=is_legacy)

    raw_stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    data["stats"] = {
        "totalAdded": int(raw_stats.get("totalAdded") or 0),
        "cascadeCount": int(raw_stats.get("cascadeCount") or 0),
        "droppedCount": int(raw_stats.get("droppedCount") or 0),
        "lastResetAt": raw_stats.get("lastResetAt"),
        "lastCascadeAt": raw_stats.get("lastCascadeAt"),
    }
    data["version"] = CURRENT_VERSION
    data["agentId"] = norm_agent

    migrated = False
    if is_legacy and any(tiers[t] for t in TIERS):
        _compact_and_dedup_unlocked(data, agent_id=norm_agent)
        _cascade_overflow_unlocked(data)
        migrated = True

    return data, migrated


def _load_unlocked(agent_id: str = "master") -> dict[str, Any]:
    norm_agent = normalize_agent_id(agent_id)
    mem_file = _get_memory_file(norm_agent)
    raw = read_json(mem_file, {}, expect_type=dict)
    data, migrated = _normalize_data(raw, agent_id=norm_agent)
    if migrated:
        _save_unlocked(data, agent_id=norm_agent)
    return data


def _save_unlocked(data: dict[str, Any], *, now: float | None = None, agent_id: str = "master") -> None:
    norm_agent = normalize_agent_id(agent_id or data.get("agentId"))
    data["agentId"] = norm_agent
    data["updatedAt"] = float(now if now is not None else _now())
    write_json_atomic(_get_memory_file(norm_agent), data)


def _snapshot_unlocked(
    data: dict[str, Any],
    *,
    tier: str | None = None,
    limit_per_tier: int = 50,
    agent_id: str = "master",
) -> dict[str, Any]:
    target_tiers = (tier,) if tier in TIERS else TIERS
    limits = data["limits"]
    tiers_out: dict[str, dict[str, Any]] = {}
    total_items = 0
    total_chars = 0

    for t in TIERS:
        items = data["tiers"][t]
        char_count = _tier_chars(items)
        lim = limits[t]
        max_chars = int(lim["maxChars"])
        max_items = int(lim["maxItems"])
        total_items += len(items)
        total_chars += char_count
        if t not in target_tiers:
            continue
        recent_items = [dict(it) for it in reversed(items[-max(1, int(limit_per_tier)) :])]
        usage_ratio = round(char_count / max_chars, 4) if max_chars > 0 else 0.0
        tiers_out[t] = {
            "tier": t,
            "label": TIER_LABELS[t],
            "itemCount": len(items),
            "maxItems": max_items,
            "charCount": char_count,
            "maxChars": max_chars,
            "itemMaxChars": int(lim["itemMaxChars"]),
            "usageRatio": usage_ratio,
            "usagePct": min(100, round(usage_ratio * 100)),
            "items": recent_items,
        }

    norm_agent = normalize_agent_id(data.get("agentId") or agent_id)
    recent_interests = extract_recent_user_interests(
        data["tiers"]["warm"][-3:] + data["tiers"]["hot"],
        max_topics=5,
    )
    return {
        "version": CURRENT_VERSION,
        "agentId": norm_agent,
        "agentLabel": AGENT_LABELS.get(norm_agent, norm_agent),
        "tierOrder": list(TIERS),
        "tiers": tiers_out,
        "recentInterests": recent_interests,
        "limits": copy.deepcopy(limits),
        "stats": dict(data["stats"]),
        "totalItems": total_items,
        "totalChars": total_chars,
        "updatedAt": data.get("updatedAt"),
    }


def _skip_add_memory_unlocked(
    data: dict[str, Any],
    *,
    reason: str,
    target_tier: str,
    clean_kind: str,
    clean_task: str,
    clean_room: str,
    now: float,
    norm_agent: str,
) -> dict[str, Any]:
    """add_memory 조기 스킵 시 대응 dispatch 항목을 정리하고 스냅샷을 반환한다."""
    removed_disp = False
    if clean_task and clean_kind in ("notify", "task_event"):
        removed_disp = _pop_matching_dispatch_unlocked(
            data, clean_task=clean_task, clean_room=clean_room
        ) is not None
    if removed_disp:
        _save_unlocked(data, now=now, agent_id=norm_agent)
    snap = _snapshot_unlocked(data, agent_id=norm_agent)
    snap["addedItem"] = None
    snap["lastOperation"] = {
        "action": "skip",
        "reason": reason,
        "tier": target_tier,
        "cascaded": 0,
        "dropped": 0,
    }
    return snap


def _run_compact_cycle_unlocked(
    data: dict[str, Any],
    *,
    now: float,
    agent_id: str,
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any]]:
    """정합성 보정 → 압축/중복병합 → 캐스케이드 → 저장 후 스냅샷을 반환한다."""
    _reconcile_task_statuses_unlocked(data, now=now, agent_id=agent_id)
    compact_info = _compact_and_dedup_unlocked(data, now=now, agent_id=agent_id)
    cascade_info = _cascade_overflow_unlocked(data, now=now)
    _save_unlocked(data, now=now, agent_id=agent_id)
    snap = _snapshot_unlocked(data, agent_id=agent_id)
    return compact_info, cascade_info, snap


def _parse_positive_int(value: Any, *, field_label: str = "") -> int | None:
    """정수 변환 헬퍼. field_label 이 지정되면 잘못된 값에 ValueError 를 발생시킨다."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        if field_label:
            raise ValueError(f"{field_label} 는 유효한 정수여야 합니다.") from exc
        return None
    if parsed <= 0:
        if field_label:
            raise ValueError(f"{field_label} 는 1 이상이어야 합니다.")
        return None
    return parsed


def update_memory_item_text(
    item_id: str,
    new_text: str,
    *,
    llm_summarized: bool = True,
    agent_id: str = "master",
) -> bool:
    """저장된 메모리 항목의 본문을 비동기 LLM 요약본으로 제자리 갱신한다."""
    target_id = str(item_id or "").strip()
    cleaned = _smart_clip(new_text, AUTO_SUMMARY_MAX_CHARS)
    if not target_id or not cleaned:
        return False
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        loc = _find_item_by_id_unlocked(data, target_id)
        if loc is not None:
            _, _, it = loc
            it["text"] = cleaned
            it["chars"] = len(cleaned)
            if llm_summarized:
                it["llmSummarized"] = True
                it.pop("actionTaken", None)
            _save_unlocked(data, now=now, agent_id=norm_agent)
            return True
    return False


def add_memory(
    text: str,
    *,
    title: str = "",
    kind: str = "note",
    room_id: str = "",
    task_id: str = "",
    tier: str = "hot",
    limits_override: dict[str, dict[str, int]] | None = None,
    summarize: bool | None = None,
    raw_text_for_llm: str | None = None,
    filter_noise: bool | None = None,
    llm_refine: bool = True,
    agent_id: str = "master",
    user_intent: str = "",
    action_taken: str = "",
    topic: str = "",
    category: str = "",
    status: str = "",
    upsert_by_topic: bool = False,
) -> dict[str, Any]:
    """새 기억 항목을 지정 계층(기본 hot)에 추가하고 초과분을 하위 캐시로 연쇄 이동한다."""
    target_tier = str(tier or "hot").strip().lower()
    if target_tier not in TIERS:
        raise ValueError(f"지원하지 않는 메모리 계층입니다: {tier}")
    norm_agent = normalize_agent_id(agent_id)

    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        if limits_override:
            for t_name, patch_vals in limits_override.items():
                if t_name in TIERS and isinstance(patch_vals, dict):
                    for k, v in patch_vals.items():
                        if k in ("maxChars", "maxItems", "itemMaxChars"):
                            iv = _parse_positive_int(v)
                            if iv is not None:
                                data["limits"][t_name][k] = iv

        clean_kind = str(kind or "note").strip() or "note"
        clean_room = str(room_id or "").strip()
        clean_task = str(task_id or "").strip()
        item_limit = int(data["limits"][target_tier]["itemMaxChars"])
        should_summarize = (clean_kind in AUTO_SUMMARY_KINDS) if summarize is None else bool(summarize)

        summary_limit = min(item_limit, AUTO_SUMMARY_MAX_CHARS) if should_summarize else item_limit
        clean_title = summarize_memory_title(title or user_intent, kind=clean_kind, room_id=clean_room, task_id=clean_task)

        raw_input = str(text or "").strip()
        if not raw_input and action_taken:
            raw_input = str(action_taken).strip()

        if should_summarize:
            clean_text = summarize_memory_entry(
                raw_input, kind=clean_kind, title=clean_title, room_id=clean_room, task_id=clean_task, max_chars=summary_limit,
            )
        else:
            clean_text = _clip_text(raw_input, item_limit)

        inferred_status = str(status or "").strip() or _infer_item_status(clean_kind, clean_text or raw_input)
        clean_text = strip_memory_meta_tags(clean_text)
        clean_text = _smart_clip(clean_text, summary_limit if should_summarize else item_limit) if clean_text else ""

        if not clean_text:
            if should_summarize or clean_kind in AUTO_SUMMARY_KINDS:
                return _skip_add_memory_unlocked(
                    data,
                    reason="empty_meta_tag",
                    target_tier=target_tier,
                    clean_kind=clean_kind,
                    clean_task=clean_task,
                    clean_room=clean_room,
                    now=now,
                    norm_agent=norm_agent,
                )
            raise ValueError("저장할 메모리 내용이 비어 있습니다.")

        clean_topic = extract_clean_topic(topic, title=clean_title, text=clean_text)
        clean_cat = normalize_category(category, kind=clean_kind, text=clean_text, status=inferred_status)

        should_filter = should_summarize if filter_noise is None else bool(filter_noise)
        if should_filter:
            is_noise, noise_reason = is_internal_system_noise(
                clean_text, title=clean_title, kind=clean_kind, agent_id=norm_agent
            )
            if is_noise:
                return _skip_add_memory_unlocked(
                    data,
                    reason=noise_reason,
                    target_tier=target_tier,
                    clean_kind=clean_kind,
                    clean_task=clean_task,
                    clean_room=clean_room,
                    now=now,
                    norm_agent=norm_agent,
                )

        merged_item = _try_merge_report_unlocked(
            data,
            clean_kind=clean_kind,
            clean_text=clean_text,
            clean_title=clean_title,
            clean_room=clean_room,
            clean_task=clean_task,
            target_tier=target_tier,
            summary_limit=summary_limit,
            now=now,
        )
        if merged_item is None:
            merged_item = _try_merge_dispatch_unlocked(
                data,
                clean_kind=clean_kind,
                clean_text=clean_text,
                clean_title=clean_title,
                clean_room=clean_room,
                clean_task=clean_task,
                target_tier=target_tier,
                now=now,
            )
        if merged_item is None:
            merged_item = _try_merge_child_followup_unlocked(
                data,
                clean_kind=clean_kind,
                clean_text=clean_text,
                clean_title=clean_title,
                clean_room=clean_room,
                clean_task=clean_task,
                target_tier=target_tier,
                now=now,
            )
        refine_item_id: str | None = None
        if merged_item is not None:
            if clean_topic and not merged_item.get("topic"):
                merged_item["topic"] = clean_topic
            merged_item["category"] = normalize_category(
                str(merged_item.get("category") or clean_cat),
                kind=clean_kind,
                text=str(merged_item.get("text") or clean_text),
                status=str(merged_item.get("status") or inferred_status),
            )
            cascade_info = _cascade_overflow_unlocked(data, now=now)
            _save_unlocked(data, now=now, agent_id=norm_agent)
            snap = _snapshot_unlocked(data, agent_id=norm_agent)
            snap["addedItem"] = dict(merged_item)
            snap["lastOperation"] = {"action": "add", "tier": target_tier, "merged": True, **cascade_info}
            if clean_kind == "child_followup":
                refine_item_id = str(merged_item.get("id") or "") or None
        else:
            tier_list = data["tiers"][target_tier]
            norm_new = _norm_dedup_key(clean_cat, clean_text)
            dup_idx = next(
                (
                    idx
                    for idx in range(len(tier_list) - 1, -1, -1)
                    if _norm_dedup_key(
                        str(tier_list[idx].get("category") or tier_list[idx].get("kind") or "fact"),
                        str(tier_list[idx].get("text") or ""),
                    )
                    == norm_new
                ),
                None,
            )
            if dup_idx is None and upsert_by_topic and clean_topic:
                norm_topic = _norm_plain(clean_topic)
                if norm_topic:
                    dup_idx = next(
                        (
                            idx
                            for idx in range(len(tier_list) - 1, -1, -1)
                            if _norm_plain(str(tier_list[idx].get("topic") or "")) == norm_topic
                            and str(tier_list[idx].get("category") or "") == clean_cat
                        ),
                        None,
                    )
            if dup_idx is not None:
                duplicate_item = tier_list.pop(dup_idx)
                duplicate_item["text"] = clean_text
                duplicate_item["chars"] = len(clean_text)
                duplicate_item["category"] = clean_cat
                duplicate_item["status"] = inferred_status if (clean_cat == "task" or inferred_status in ("진행중", "실패")) else ""
                duplicate_item["updatedAt"] = now
                if clean_topic:
                    duplicate_item["topic"] = clean_topic
                _strip_legacy_item_fields(duplicate_item)
                tier_list.append(duplicate_item)
                item = dict(duplicate_item)
                cascade_info = {"cascaded": 0, "dropped": 0}
            else:
                _dedup_recurring_and_burst_notify_unlocked(
                    data,
                    clean_kind=clean_kind,
                    clean_text=clean_text,
                    clean_title=clean_title,
                    clean_room=clean_room,
                    target_tier=target_tier,
                    now=now,
                )
                item = {
                    "id": f"mm-{uuid.uuid4().hex[:8]}",
                    "tier": target_tier,
                    "category": clean_cat,
                    "kind": clean_kind,
                    "status": inferred_status if (clean_cat == "task" or inferred_status in ("진행중", "실패")) else "",
                    "text": clean_text,
                    "chars": len(clean_text),
                    "roomId": clean_room,
                    "taskId": clean_task,
                    "createdAt": now,
                    "updatedAt": now,
                    "movedAt": None,
                    "fromTier": None,
                    "demoteCount": 0,
                }
                if clean_topic:
                    item["topic"] = clean_topic
                tier_list.append(item)
                data["stats"]["totalAdded"] = int(data["stats"].get("totalAdded") or 0) + 1
                cascade_info = _cascade_overflow_unlocked(data, now=now)
                refine_item_id = item["id"]

            _save_unlocked(data, now=now, agent_id=norm_agent)
            snap = _snapshot_unlocked(data, agent_id=norm_agent)
            snap["addedItem"] = item
            snap["lastOperation"] = {"action": "add", "tier": target_tier, **cascade_info}

    if (
        refine_item_id
        and llm_refine
        and (summarize if summarize is not None else clean_kind in AUTO_SUMMARY_KINDS)
    ):
        from bot.master.memory_rebalance import _schedule_llm_refine
        llm_src = str(raw_text_for_llm if raw_text_for_llm is not None else text or "").strip()
        _schedule_llm_refine(
            refine_item_id,
            llm_src,
            kind=clean_kind,
            title=clean_title,
            existing_text=clean_text,
            agent_id=norm_agent,
        )
    return snap


def demote_tier(from_tier: str = "hot", *, agent_id: str = "master") -> dict[str, Any]:
    """지정 계층의 모든 항목을 즉시 하위 계층으로 내리고 초과분을 연쇄 이동한다."""
    src_tier = str(from_tier or "hot").strip().lower()
    if src_tier not in TIERS:
        raise ValueError(f"지원하지 않는 메모리 계층입니다: {from_tier}")
    norm_agent = normalize_agent_id(agent_id)
    dst_tier = NEXT_TIER[src_tier]
    now = _now()

    with _lock:
        data = _load_unlocked(norm_agent)
        if dst_tier is None:
            snap = _snapshot_unlocked(data, agent_id=norm_agent)
            snap["lastOperation"] = {"action": "demote", "fromTier": src_tier, "movedCount": 0, "cascaded": 0, "dropped": 0}
            return snap

        src_items = data["tiers"][src_tier]
        moved_count = 0
        if src_items:
            dst_item_limit = int(data["limits"][dst_tier]["itemMaxChars"])
            while src_items:
                oldest = src_items.pop(0)
                demoted = _demote_item_payload(
                    oldest,
                    from_tier=src_tier,
                    to_tier=dst_tier,
                    item_max_chars=dst_item_limit,
                    now=now,
                )
                if demoted["text"]:
                    data["tiers"][dst_tier].append(demoted)
                moved_count += 1
            data["stats"]["cascadeCount"] = int(data["stats"].get("cascadeCount") or 0) + moved_count
            data["stats"]["lastCascadeAt"] = now

        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "demote",
            "fromTier": src_tier,
            "toTier": dst_tier,
            "movedCount": moved_count,
            "cascaded": cascade_info["cascaded"] + moved_count,
            "dropped": cascade_info["dropped"],
        }
        return snap


def promote_tier(from_tier: str = "warm", *, agent_id: str = "master") -> dict[str, Any]:
    """지정 계층의 모든 항목을 즉시 상위 계층으로 올리고 초과분을 연쇄 정리한다."""
    src_tier = str(from_tier or "warm").strip().lower()
    if src_tier not in TIERS:
        raise ValueError(f"지원하지 않는 메모리 계층입니다: {from_tier}")
    dst_tier = PREV_TIER[src_tier]
    if dst_tier is None:
        raise ValueError(f"{src_tier} 계층은 최상위 계층이므로 상위로 이동할 수 없습니다.")
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        src_items = data["tiers"][src_tier]
        moved_count = 0
        if src_items:
            dst_item_limit = int(data["limits"][dst_tier]["itemMaxChars"])
            while src_items:
                item = src_items.pop(0)
                promoted = _demote_item_payload(
                    item,
                    from_tier=src_tier,
                    to_tier=dst_tier,
                    item_max_chars=dst_item_limit,
                    now=now,
                    is_promote=True,
                )
                if promoted["text"]:
                    data["tiers"][dst_tier].append(promoted)
                    moved_count += 1
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "promote",
            "fromTier": src_tier,
            "toTier": dst_tier,
            "movedCount": moved_count,
            "cascaded": cascade_info["cascaded"],
            "dropped": cascade_info["dropped"],
        }
        return snap


def move_memory_item(item_id: str, to_tier: str, *, agent_id: str = "master") -> dict[str, Any]:
    """특정 메모리 항목(item_id)을 원하는 대상 계층(to_tier)으로 자유롭게 이동한다."""
    target_id = str(item_id or "").strip()
    dst_tier = str(to_tier or "hot").strip().lower()
    if not target_id:
        raise ValueError("item_id 가 필요합니다.")
    if dst_tier not in TIERS:
        raise ValueError(f"지원하지 않는 메모리 계층입니다: {to_tier}")
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        loc = _find_item_by_id_unlocked(data, target_id)
        if loc is None:
            raise ValueError(f"해당 메모리 항목을 찾을 수 없습니다: {item_id}")
        src_tier, src_idx, _ = loc
        found_item = data["tiers"][src_tier].pop(src_idx)

        dst_item_limit = int(data["limits"][dst_tier]["itemMaxChars"])
        tier_indices = {t: idx for idx, t in enumerate(TIERS)}
        moved = _demote_item_payload(
            found_item,
            from_tier=src_tier,
            to_tier=dst_tier,
            item_max_chars=dst_item_limit,
            now=now,
            is_promote=(tier_indices[dst_tier] < tier_indices[src_tier]),
        )
        if moved["text"]:
            data["tiers"][dst_tier].append(moved)
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["movedItem"] = moved
        snap["lastOperation"] = {
            "action": "move",
            "itemId": target_id,
            "fromTier": src_tier,
            "toTier": dst_tier,
            **cascade_info,
        }
        return snap


def delete_memory_item(item_id: str, *, agent_id: str = "master") -> dict[str, Any]:
    """특정 메모리 항목(item_id)을 삭제한다."""
    target_id = str(item_id or "").strip()
    if not target_id:
        raise ValueError("item_id 가 필요합니다.")
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        loc = _find_item_by_id_unlocked(data, target_id)
        if loc is None:
            raise ValueError(f"해당 메모리 항목을 찾을 수 없습니다: {item_id}")
        src_tier, src_idx, _ = loc
        data["tiers"][src_tier].pop(src_idx)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "delete",
            "itemId": target_id,
            "fromTier": src_tier,
        }
        return snap


def compact_memory(*, agent_id: str = "master") -> dict[str, Any]:
    """기존 4계층 메모리의 비대한 항목을 일괄 요약 정제하고 중복 보고를 병합한다."""
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        compact_info, cascade_info, snap = _run_compact_cycle_unlocked(data, now=now, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "compact",
            **compact_info,
            "cascaded": cascade_info["cascaded"],
            "dropped": cascade_info["dropped"],
        }
        return snap


def rebalance_memory(*, agent_id: str = "master") -> dict[str, Any]:
    """전체 4계층 메모리의 요약 압축·중복 병합·용량 한도 리밸런싱을 수행한다."""
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        compact_info, cascade_info, snap = _run_compact_cycle_unlocked(data, now=now, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "rebalance",
            "purged": compact_info.get("purged", 0),
            "deduped": compact_info["merged"],
            "compacted": compact_info["compacted"],
            "cleaned": compact_info["cleaned"],
            "cascaded": cascade_info["cascaded"],
            "dropped": cascade_info["dropped"],
        }
        return snap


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


def clear_memory(tier: str | None = None, *, agent_id: str = "master") -> dict[str, Any]:
    """특정 계층 또는 4계층 메모리 전체를 초기화한다."""
    raw_tier = str(tier or "all").strip().lower()
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        removed_count = 0
        if raw_tier in ("", "all"):
            for t in TIERS:
                removed_count += len(data["tiers"][t])
                data["tiers"][t] = []
            data["stats"]["lastResetAt"] = now
            _prompt_checkpoints.clear()
        elif raw_tier in TIERS:
            removed_count = len(data["tiers"][raw_tier])
            data["tiers"][raw_tier] = []
            data["stats"]["lastResetAt"] = now
            if raw_tier == "hot":
                _prompt_checkpoints.clear()
        else:
            raise ValueError(f"지원하지 않는 메모리 계층입니다: {tier}")

        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {"action": "clear", "tier": raw_tier or "all", "removedCount": removed_count}
        return snap


def update_tier_limits(limits_patch: dict[str, Any], *, agent_id: str = "master") -> dict[str, Any]:
    """계층별 길이 제한을 변경하고 즉시 하위 캐시 캐스케이드를 재실행한다."""
    if not isinstance(limits_patch, dict):
        raise ValueError("limits 객체가 필요합니다.")
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    with _lock:
        data = _load_unlocked(norm_agent)
        for tier in TIERS:
            patch_vals = limits_patch.get(tier)
            if not isinstance(patch_vals, dict):
                continue
            for key in ("maxChars", "maxItems", "itemMaxChars"):
                if key in patch_vals and patch_vals[key] is not None:
                    val = _parse_positive_int(patch_vals[key], field_label=f"{tier}.{key}")
                    assert val is not None
                    data["limits"][tier][key] = val
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {"action": "set_limits", **cascade_info}
        return snap


def get_memory_snapshot(*, tier: str | None = None, limit_per_tier: int = 50, agent_id: str = "master") -> dict[str, Any]:
    """현재 4계층 메모리 스냅샷(각 계층 사용량, 항목 목록, 통계)을 반환한다."""
    target_tier = str(tier).strip().lower() if tier and str(tier).strip().lower() != "all" else None
    if target_tier is not None and target_tier not in TIERS:
        raise ValueError(f"지원하지 않는 메모리 계층입니다: {tier}")
    norm_agent = normalize_agent_id(agent_id)
    with _lock:
        data = _load_unlocked(norm_agent)
        has_in_progress = any(
            _infer_item_status(it.get("kind", ""), it.get("text", ""), it.get("status", "")) == "진행중"
            for t_name in TIERS
            for it in data["tiers"][t_name]
        )
        if has_in_progress:
            now = _now()
            if _reconcile_task_statuses_unlocked(data, now=now, agent_id=norm_agent):
                _save_unlocked(data, now=now, agent_id=norm_agent)
        return _snapshot_unlocked(data, tier=target_tier, limit_per_tier=limit_per_tier, agent_id=norm_agent)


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
