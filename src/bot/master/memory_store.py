"""memory_store — 4계층 메모리 JSON 영속화, 중복 병합, 캐스케이드 이동 및 CRUD API."""

from __future__ import annotations

import copy
import os
import re
import threading
import uuid
from typing import Any

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import MASTER_MEMORY_FILE, resolve_state_file
from bot.master.memory_text import (
    AGENT_LABELS,
    AUTO_SUMMARY_KINDS,
    AUTO_SUMMARY_MAX_CHARS,
    AUTO_SUMMARY_TITLE_CHARS,
    CURRENT_VERSION,
    MEMORY_CATEGORIES,
    NEXT_TIER,
    PREV_TIER,
    TIER_LABELS,
    TIERS,
    _RE_DISPATCH_TAG_PREFIX,
    _RE_ROOM_ID,
    _RE_TASK_ID,
    _clip_text,
    _condense_segments,
    _infer_item_status,
    _is_generic_report_title,
    _merge_texts,
    _norm_dedup_key,
    _norm_plain,
    _now,
    _smart_clip,
    _strip_boilerplate,
    _task_ids_match,
    clean_memory_markdown,
    extract_clean_topic,
    extract_recent_user_interests,
    format_notify_memory,
    is_internal_system_noise,
    normalize_agent_id,
    normalize_category,
    strip_memory_meta_tags,
    summarize_memory_entry,
    summarize_memory_title,
    summarize_user_query,
)

_INITIAL_MASTER_MEMORY_FILE = MASTER_MEMORY_FILE
ORPHAN_IN_PROGRESS_TTL_SECONDS = 6 * 3600
_RE_RECURRING_SCHEDULE_TITLE = re.compile(
    r"^(?:매일\s+|매주\s+|매월\s+|스케줄:)"
    r"|(?:정기\s*스케줄|모닝\s*종합\s*브리핑|문서\s*고도화\(드리밍\)|수신\s*메일\s*사전\s*정리|맞춤\s*로테이션\s*스킨케어|맞춤\s*스킨케어)"
)

DEFAULT_TIER_LIMITS: dict[str, dict[str, int]] = {
    "hot": {"maxChars": 1500, "maxItems": 8, "itemMaxChars": 220},
    "warm": {"maxChars": 3000, "maxItems": 16, "itemMaxChars": 180},
    "cold": {"maxChars": 6000, "maxItems": 32, "itemMaxChars": 160},
    "freeze": {"maxChars": 15000, "maxItems": 100, "itemMaxChars": 140},
}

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


def _tier_chars(items: list[dict[str, Any]]) -> int:
    return sum(len(str(it.get("text") or "")) for it in items)


def _demote_item_payload(
    item: dict[str, Any],
    *,
    from_tier: str,
    to_tier: str,
    item_max_chars: int,
    now: float,
    is_promote: bool = False,
) -> dict[str, Any]:
    """항목을 다른 계층으로 이동할 때 길이 클리핑 및 이동 메타데이터를 갱신한다."""
    moved = dict(item)
    clipped = _smart_clip(moved.get("text") or "", item_max_chars)
    moved["text"] = clipped
    moved["chars"] = len(clipped)
    moved["tier"] = to_tier
    moved["fromTier"] = from_tier
    moved["movedAt"] = now
    moved["updatedAt"] = now
    if is_promote:
        moved["promoteCount"] = int(moved.get("promoteCount") or 0) + 1
    else:
        moved["demoteCount"] = int(moved.get("demoteCount") or 0) + 1
    return moved


def _compact_and_dedup_unlocked(
    data: dict[str, Any],
    *,
    now: float | None = None,
    agent_id: str = "master",
) -> dict[str, int]:
    """모든 계층의 비대 항목을 정제·요약하고 동일 작업/유사 중복 항목을 병합한다."""
    ts = float(now if now is not None else _now())
    limits = data["limits"]
    compacted = 0
    merged = 0
    cleaned = 0
    purged = 0
    seen_texts: set[str] = set()
    seen_recurring_rooms: set[str] = set()
    seen_room_topics: set[tuple[str, str]] = set()
    report_entries: list[tuple[str, str, str, dict[str, Any]]] = []
    seen_dispatch_by_task: list[tuple[str, str, str, dict[str, Any]]] = []
    generic_topic_items: set[int] = set()

    def _find_matching_report(tid: str, rid: str) -> tuple[str, dict[str, Any]] | None:
        for r_tid, r_rid, r_tier, r_it in report_entries:
            if _task_ids_match(tid, r_tid, rid, r_rid):
                return r_tier, r_it
        return None

    for t in TIERS:
        items = data["tiers"][t]
        lim = limits[t]
        item_max = int(lim["itemMaxChars"])
        new_items: list[dict[str, Any]] = []

        for raw_it in reversed(items):
            it = dict(raw_it)
            kind = str(it.get("kind") or "note").strip() or "note"
            raw_text = str(it.get("text") or "").strip()
            if not raw_text:
                cleaned += 1
                continue

            room_id = str(it.get("roomId") or "").strip()
            task_id = str(it.get("taskId") or "").strip()
            all_tids = _RE_TASK_ID.findall(raw_text) + _RE_TASK_ID.findall(str(it.get("title") or ""))
            if all_tids:
                longest_tid = max(all_tids, key=len)
                if not task_id or (longest_tid.startswith(task_id) and len(longest_tid) > len(task_id)):
                    task_id = longest_tid
                    it["taskId"] = task_id
            if not room_id or room_id == "__core__":
                m_rid = _RE_ROOM_ID.search(raw_text)
                if m_rid and (kind != "turn" or "[하위 작업" in raw_text or "[완료응답" in raw_text):
                    room_id = m_rid.group(1)
                    if kind != "turn":
                        it["roomId"] = room_id

            target_cap = min(item_max, AUTO_SUMMARY_MAX_CHARS) if kind in AUTO_SUMMARY_KINDS else item_max
            legacy_title = str(it.get("title") or it.get("userIntent") or "").strip()
            new_title = summarize_memory_title(
                legacy_title, kind=kind, room_id=room_id, task_id=task_id,
            )
            if kind in AUTO_SUMMARY_KINDS:
                new_text = summarize_memory_entry(
                    raw_text, kind=kind, title=new_title, room_id=room_id, task_id=task_id, max_chars=target_cap,
                )
            else:
                new_text = _clip_text(raw_text, target_cap)

            inferred_status = str(it.get("status") or "").strip() or _infer_item_status(kind, new_text or raw_text)
            clean_body = strip_memory_meta_tags(new_text)
            if not clean_body:
                clean_body = strip_memory_meta_tags(raw_text)
            new_text = _smart_clip(clean_body, target_cap) if clean_body else ""

            if not new_text:
                purged += 1
                cleaned += 1
                continue

            is_noise, _ = is_internal_system_noise(new_text, title=new_title, kind=kind, agent_id=agent_id)
            if is_noise:
                purged += 1
                cleaned += 1
                continue

            clean_topic = extract_clean_topic(
                str(it.get("topic") or ""),
                title=new_title,
                text=new_text,
            )
            if not it.get("topic") and (not new_title or _is_generic_report_title(new_title)):
                generic_topic_items.add(id(it))
            clean_cat = normalize_category(
                str(it.get("category") or ""),
                kind=kind,
                text=new_text,
                status=inferred_status,
            )

            if new_text != raw_text or "title" in it or "userIntent" in it or "actionTaken" in it:
                compacted += 1

            it["category"] = clean_cat
            if clean_topic:
                it["topic"] = clean_topic
            else:
                it.pop("topic", None)
            it["status"] = inferred_status if (clean_cat == "task" or inferred_status in ("진행중", "실패")) else ""
            it["text"] = new_text
            it["chars"] = len(new_text)
            it["tier"] = t
            it.pop("title", None)
            it.pop("userIntent", None)
            it.pop("actionTaken", None)

            if kind == "dispatch" and task_id:
                rep_match = _find_matching_report(task_id, room_id)
                if rep_match is not None:
                    _, keeper = rep_match
                    if clean_topic and (not keeper.get("topic") or id(keeper) in generic_topic_items):
                        keeper["topic"] = clean_topic
                        generic_topic_items.discard(id(keeper))
                    merged += 1
                    continue

            is_report_like = bool(
                task_id
                and kind in ("notify", "task_event", "turn")
            )
            if is_report_like:
                rep_match = _find_matching_report(task_id, room_id)
                if rep_match is not None:
                    _, keeper = rep_match
                    keeper_cap = min(int(limits[keeper["tier"]]["itemMaxChars"]), AUTO_SUMMARY_MAX_CHARS)
                    keeper["text"] = _merge_texts(keeper["text"], new_text, max_chars=keeper_cap)
                    keeper["chars"] = len(keeper["text"])
                    keeper["updatedAt"] = max(float(keeper.get("updatedAt") or 0), float(it.get("updatedAt") or ts))
                    if len(task_id) > len(str(keeper.get("taskId") or "")):
                        keeper["taskId"] = task_id
                    if not keeper.get("topic") and clean_topic:
                        keeper["topic"] = clean_topic
                    merged += 1
                    continue

                for d_idx in range(len(seen_dispatch_by_task) - 1, -1, -1):
                    d_tid, d_rid, d_tier, d_it = seen_dispatch_by_task[d_idx]
                    if _task_ids_match(task_id, d_tid, room_id, d_rid):
                        if not it.get("topic") and d_it.get("topic"):
                            it["topic"] = d_it["topic"]
                        target_list = new_items if d_tier == t else data["tiers"][d_tier]
                        if d_it in target_list:
                            target_list.remove(d_it)
                        seen_dispatch_by_task.pop(d_idx)
                        merged += 1

            norm_key = _norm_dedup_key(clean_cat, new_text)
            if norm_key in seen_texts:
                merged += 1
                continue
            if (
                t in ("hot", "warm")
                and kind == "notify"
                and room_id.startswith("room-")
                and clean_topic
                and not _is_recurring_schedule_item(new_title, new_text)
            ):
                rt_key = (room_id, _norm_plain(clean_topic))
                if rt_key[1] and rt_key in seen_room_topics:
                    merged += 1
                    continue
                if rt_key[1]:
                    seen_room_topics.add(rt_key)
            if (
                t in ("hot", "warm")
                and kind == "notify"
                and room_id.startswith("room-")
                and _is_recurring_schedule_item(new_title, new_text)
            ):
                if room_id in seen_recurring_rooms:
                    merged += 1
                    continue
                seen_recurring_rooms.add(room_id)
            seen_texts.add(norm_key)

            if is_report_like:
                report_entries.append((task_id, room_id, t, it))
            elif kind == "dispatch" and task_id:
                seen_dispatch_by_task.append((task_id, room_id, t, it))

            new_items.append(it)

        data["tiers"][t] = list(reversed(new_items))

    data["version"] = CURRENT_VERSION
    return {"compacted": compacted, "merged": merged, "cleaned": cleaned, "purged": purged}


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


def _cascade_overflow_unlocked(data: dict[str, Any], *, now: float | None = None) -> dict[str, int]:
    """모든 계층(hot → warm → cold → freeze)의 길이/개수 초과분을 하위 캐시로 연쇄 이동한다."""
    ts = float(now if now is not None else _now())
    limits = data["limits"]
    tiers = data["tiers"]
    stats = data["stats"]
    moved_counts: dict[str, int] = {t: 0 for t in TIERS}
    dropped = 0

    for tier in TIERS:
        items = tiers[tier]
        tier_lim = limits[tier]
        max_chars = int(tier_lim["maxChars"])
        max_items = int(tier_lim["maxItems"])
        next_tier = NEXT_TIER[tier]

        while len(items) > max_items or _tier_chars(items) > max_chars:
            pop_idx = 0
            if tier == "hot":
                for idx, cand in enumerate(items):
                    if _infer_item_status(cand.get("kind", ""), cand.get("text", ""), cand.get("status", "")) != "진행중":
                        pop_idx = idx
                        break
            oldest = items.pop(pop_idx)
            if next_tier is not None:
                next_lim = limits[next_tier]
                demoted = _demote_item_payload(
                    oldest,
                    from_tier=tier,
                    to_tier=next_tier,
                    item_max_chars=int(next_lim["itemMaxChars"]),
                    now=ts,
                )
                if demoted["text"]:
                    tiers[next_tier].append(demoted)
                moved_counts[tier] += 1
                stats["cascadeCount"] = int(stats.get("cascadeCount") or 0) + 1
                stats["lastCascadeAt"] = ts
            else:
                dropped += 1
                stats["droppedCount"] = int(stats.get("droppedCount") or 0) + 1

    return {
        "cascaded": sum(moved_counts.values()),
        "dropped": dropped,
    }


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


def _is_recurring_schedule_item(title: str, text: str) -> bool:
    """매일/정기 스케줄 반복 알림 항목인지 판별한다."""
    t = str(title or "").strip()
    s = str(text or "").strip()
    return bool(_RE_RECURRING_SCHEDULE_TITLE.search(t) or s.startswith("[스케줄:"))


def _try_merge_dispatch_unlocked(
    data: dict[str, Any],
    *,
    clean_kind: str,
    clean_text: str,
    clean_title: str,
    clean_room: str,
    clean_task: str,
    target_tier: str,
    now: float,
) -> dict[str, Any] | None:
    """동일 작업(taskId/roomId/주제)의 기존 `[진행중]` dispatch가 있으면 제자리 갱신해 중복 적재를 막는다."""
    if clean_kind != "dispatch":
        return None
    norm_new = _norm_dedup_key("dispatch", clean_text)
    norm_new_title = _norm_plain(clean_title)
    for search_tier in ("hot", "warm"):
        items = data["tiers"][search_tier]
        for idx in range(len(items) - 1, -1, -1):
            cand = items[idx]
            if cand.get("kind") != "dispatch":
                continue
            if _infer_item_status("dispatch", str(cand.get("text") or ""), str(cand.get("status") or "")) != "진행중":
                continue
            cand_tid = str(cand.get("taskId") or "").strip()
            cand_rid = str(cand.get("roomId") or "").strip()
            cand_title = str(cand.get("title") or "").strip()
            same_task = bool(clean_task and cand_tid and _task_ids_match(cand_tid, clean_task, cand_rid, clean_room))
            same_room_topic = bool(
                clean_room
                and cand_rid == clean_room
                and (
                    (norm_new_title and _norm_plain(cand_title) == norm_new_title)
                    or _norm_dedup_key("dispatch", str(cand.get("text") or "")) == norm_new
                )
            )
            same_text = len(norm_new) >= 16 and _norm_dedup_key("dispatch", str(cand.get("text") or "")) == norm_new
            if not (same_task or same_room_topic or same_text):
                continue

            cand["text"] = clean_text
            cand["chars"] = len(clean_text)
            cand["status"] = "진행중"
            cand["updatedAt"] = now
            if clean_task:
                cand["taskId"] = clean_task
            if clean_room:
                cand["roomId"] = clean_room
            if clean_title and (_is_generic_report_title(cand_title) or not _is_generic_report_title(clean_title)):
                cand["title"] = clean_title
            if search_tier != target_tier:
                items.pop(idx)
                cand["tier"] = target_tier
                cand["fromTier"] = search_tier
                cand["movedAt"] = now
                data["tiers"][target_tier].append(cand)
            return cand
    return None


def _dedup_recurring_and_burst_notify_unlocked(
    data: dict[str, Any],
    *,
    clean_kind: str,
    clean_text: str,
    clean_title: str,
    clean_room: str,
    target_tier: str,
    now: float,
) -> None:
    """정기 스케줄 notify 중복 교체 및 단일 방의 HOT 도배 방지를 수행한다."""
    if clean_kind != "notify" or not clean_room.startswith("room-"):
        return
    if _is_recurring_schedule_item(clean_title, clean_text):
        for search_tier in ("hot", "warm"):
            items = data["tiers"][search_tier]
            for idx in range(len(items) - 1, -1, -1):
                cand = items[idx]
                if cand.get("kind") != "notify" or str(cand.get("roomId") or "").strip() != clean_room:
                    continue
                if _is_recurring_schedule_item(str(cand.get("topic") or cand.get("title") or ""), str(cand.get("text") or "")):
                    items.pop(idx)
        return

    if target_tier != "hot":
        return
    norm_title = _norm_plain(clean_title)
    if not norm_title:
        return
    hot_items = data["tiers"]["hot"]
    same_topic_indices = [
        idx
        for idx, cand in enumerate(hot_items)
        if cand.get("kind") == "notify"
        and str(cand.get("roomId") or "").strip() == clean_room
        and _norm_plain(str(cand.get("topic") or cand.get("title") or "")) == norm_title
    ]
    if len(same_topic_indices) >= 2:
        warm_lim = int(data["limits"]["warm"]["itemMaxChars"])
        for idx in reversed(same_topic_indices[:-1]):
            oldest = hot_items.pop(idx)
            demoted = _demote_item_payload(
                oldest,
                from_tier="hot",
                to_tier="warm",
                item_max_chars=warm_lim,
                now=now,
            )
            if demoted["text"]:
                data["tiers"]["warm"].append(demoted)


def _reconcile_task_statuses_unlocked(
    data: dict[str, Any],
    *,
    now: float,
    agent_id: str = "master",
) -> bool:
    """전체 계층의 `[진행중]` 항목을 `master_tasks` 원장 및 고아 만료 기준과 대조해 갱신·정리한다."""
    try:
        from bot.master import master_tasks
    except Exception:
        return False

    report_items_by_tid: dict[str, dict[str, Any]] = {}
    for tier_name in TIERS:
        for cand in data["tiers"][tier_name]:
            c_kind = str(cand.get("kind") or "")
            c_tid = str(cand.get("taskId") or "").strip()
            if c_tid and (
                c_kind in ("notify", "task_event")
                or (c_kind == "turn" and str(cand.get("text") or "").startswith(("[완료응답", "[보고:")))
            ):
                report_items_by_tid[c_tid] = cand

    changed = False
    for tier_name in TIERS:
        tier_items = data["tiers"][tier_name]
        item_limit = min(int(data["limits"][tier_name]["itemMaxChars"]), AUTO_SUMMARY_MAX_CHARS)

        for idx in range(len(tier_items) - 1, -1, -1):
            it = tier_items[idx]
            st = _infer_item_status(it.get("kind", ""), it.get("text", ""), it.get("status", ""))
            if st != "진행중":
                continue

            tid = str(it.get("taskId") or "").strip()
            if not tid:
                m_tid = _RE_TASK_ID.search(str(it.get("text") or ""))
                if m_tid:
                    tid = m_tid.group(1)
                    it["taskId"] = tid

            task: dict[str, Any] | None = None
            if tid:
                try:
                    task = master_tasks.get_task(tid)
                except Exception:
                    task = None

            is_dispatch_like = bool(it.get("kind") == "dispatch" or str(it.get("text") or "").startswith("[진행중"))

            if not isinstance(task, dict):
                item_age = now - float(it.get("updatedAt") or it.get("createdAt") or now)
                if not tid and str(it.get("kind") or "") == "turn" and item_age >= 1800:
                    tier_items.pop(idx)
                    changed = True
                elif item_age >= ORPHAN_IN_PROGRESS_TTL_SECONDS:
                    if is_dispatch_like:
                        tier_items.pop(idx)
                    else:
                        it["status"] = ""
                    changed = True
                continue

            t_status = str(task.get("status") or "").strip().lower()
            rid = str(it.get("roomId") or task.get("roomId") or "").strip()
            goal = str(
                it.get("taskGoal") or it.get("title") or _RE_DISPATCH_TAG_PREFIX.sub("", str(it.get("text") or ""))
            ).strip()

            def _apply_notify(status_label: str, result_text: str) -> None:
                new_text = format_notify_memory(
                    status_label=status_label,
                    room_id=rid,
                    task_id=tid,
                    result_text=result_text,
                    max_chars=item_limit,
                )
                it["kind"] = "notify"
                it["status"] = status_label
                it["text"] = new_text
                it["chars"] = len(new_text)
                it["updatedAt"] = now
                report_items_by_tid[tid] = it
                if tier_name == "hot":
                    tier_items.append(tier_items.pop(idx))

            if t_status == "done":
                existing_rep = report_items_by_tid.get(tid)
                if existing_rep is not None:
                    if _is_generic_report_title(existing_rep.get("title") or "") and not _is_generic_report_title(str(it.get("title") or "")):
                        existing_rep["title"] = it["title"]
                    tier_items.pop(idx)
                else:
                    _apply_notify("완료", str(task.get("resultPreview") or "").strip() or goal or "작업 완료")
                changed = True
            elif t_status in ("failed", "aborted"):
                if tid in report_items_by_tid:
                    tier_items.pop(idx)
                else:
                    err_msg = str(task.get("error") or task.get("resultPreview") or "작업 중단됨").strip()
                    summary = f"{goal} — {err_msg}" if goal and goal not in err_msg else err_msg
                    _apply_notify("실패", summary)
                changed = True
            elif t_status in ("cancelled", "superseded", "closed"):
                if is_dispatch_like:
                    tier_items.pop(idx)
                    changed = True
            elif t_status == "lost":
                task_age = now - float(task.get("finishedAt") or task.get("updatedAt") or task.get("createdAt") or now)
                if is_dispatch_like and (task_age > 3600 or tid in report_items_by_tid):
                    tier_items.pop(idx)
                else:
                    err_msg = str(task.get("error") or "실행 추적 유실").strip()
                    summary = f"{goal} — {err_msg}" if goal and goal not in err_msg else err_msg
                    _apply_notify("실패", summary)
                changed = True

    return changed


def _pop_matching_dispatch_unlocked(
    data: dict[str, Any],
    *,
    clean_task: str,
    clean_room: str,
) -> dict[str, Any] | None:
    """hot/warm 에서 동일 taskId 의 대기 중 dispatch 항목을 찾아 꺼낸다."""
    if not clean_task:
        return None
    for search_tier in ("hot", "warm"):
        items = data["tiers"][search_tier]
        for idx in range(len(items) - 1, -1, -1):
            cand = items[idx]
            if cand.get("kind") != "dispatch":
                continue
            if _task_ids_match(cand.get("taskId") or "", clean_task, cand.get("roomId") or "", clean_room):
                return items.pop(idx)
    return None


def _try_merge_report_unlocked(
    data: dict[str, Any],
    *,
    clean_kind: str,
    clean_text: str,
    clean_title: str,
    clean_room: str,
    clean_task: str,
    target_tier: str,
    summary_limit: int,
    now: float,
) -> dict[str, Any] | None:
    """동일 taskId 를 가진 완료 보고/후속 응답이 있으면 기존 항목 또는 대기 dispatch 에 병합한다."""
    if not clean_task:
        return None
    is_report_item = clean_kind in ("notify", "task_event", "turn")
    if not is_report_item:
        return None

    for search_tier in ("hot", "warm"):
        items = data["tiers"][search_tier]
        for idx in range(len(items) - 1, -1, -1):
            cand = items[idx]
            if not _task_ids_match(cand.get("taskId") or "", clean_task, cand.get("roomId") or "", clean_room):
                continue
            cand_kind = str(cand.get("kind") or "")
            if cand_kind not in ("notify", "task_event") and not (
                cand_kind == "turn" and str(cand.get("text") or "").startswith("[완료응답")
            ):
                continue

            if clean_kind == "task_event" and cand_kind == "task_event":
                cand["text"] = clean_text
            else:
                cand["text"] = _merge_texts(str(cand.get("text") or ""), clean_text, max_chars=summary_limit)
            cand["chars"] = len(cand["text"])
            cand["status"] = _infer_item_status(cand_kind, cand["text"], cand.get("status", ""))
            cand["updatedAt"] = now
            if len(clean_task) > len(str(cand.get("taskId") or "")):
                cand["taskId"] = clean_task
            if clean_title and (_is_generic_report_title(cand.get("title") or "") or not _is_generic_report_title(clean_title)):
                cand["title"] = clean_title

            stale_disp = _pop_matching_dispatch_unlocked(data, clean_task=clean_task, clean_room=clean_room)
            if stale_disp is not None and _is_generic_report_title(cand.get("title") or ""):
                d_title = str(stale_disp.get("title") or "").strip()
                if not _is_generic_report_title(d_title):
                    cand["title"] = d_title

            if search_tier != target_tier and target_tier == "hot":
                items.pop(idx)
                cand["tier"] = target_tier
                cand["movedAt"] = now
                data["tiers"][target_tier].append(cand)
            return cand

    if clean_kind == "notify" or (clean_kind == "turn" and clean_text.startswith("[완료응답")):
        disp = _pop_matching_dispatch_unlocked(data, clean_task=clean_task, clean_room=clean_room)
        if disp is not None:
            resolved_title = clean_title
            d_title = str(disp.get("title") or "").strip()
            if _is_generic_report_title(resolved_title) and not _is_generic_report_title(d_title):
                resolved_title = d_title

            final_text = clean_text
            if ("실행 추적이 끊겼고" in final_text or "작업 중단됨" in final_text) and d_title and d_title not in final_text:
                m_tag = re.match(r"^(\[[^\]]+\])\s*(.*)$", final_text, re.DOTALL)
                if m_tag:
                    final_text = _smart_clip(f"{m_tag.group(1)} {d_title} — {m_tag.group(2)}", summary_limit)

            clean_body = strip_memory_meta_tags(final_text)
            if not clean_body:
                return None
            clean_topic = extract_clean_topic(
                str(disp.get("topic") or ""),
                title=resolved_title,
                text=clean_body,
            )
            final_status = _infer_item_status(clean_kind, final_text)
            final_cat = normalize_category(
                str(disp.get("category") or ""),
                kind=clean_kind,
                text=clean_body,
                status=final_status,
            )
            folded = {
                "id": disp.get("id") or f"mm-{uuid.uuid4().hex[:8]}",
                "tier": target_tier,
                "category": final_cat,
                "kind": clean_kind,
                "status": final_status if (final_cat == "task" or final_status in ("진행중", "실패")) else "",
                "text": _smart_clip(clean_body, summary_limit),
                "chars": len(_smart_clip(clean_body, summary_limit)),
                "roomId": clean_room or disp.get("roomId") or "",
                "taskId": clean_task,
                "createdAt": disp.get("createdAt") or now,
                "updatedAt": now,
                "movedAt": now if disp.get("tier") != target_tier else disp.get("movedAt"),
                "fromTier": disp.get("tier") if disp.get("tier") != target_tier else disp.get("fromTier"),
                "demoteCount": int(disp.get("demoteCount") or 0),
            }
            if clean_topic:
                folded["topic"] = clean_topic
            data["tiers"][target_tier].append(folded)
            return folded

    return None


def _try_merge_child_followup_unlocked(
    data: dict[str, Any],
    *,
    clean_kind: str,
    clean_text: str,
    clean_title: str,
    clean_room: str,
    clean_task: str,
    target_tier: str,
    now: float,
) -> dict[str, Any] | None:
    """동일 하위 방(roomId)의 후속 대화 메모리 항목을 제자리 갱신(Upsert)해 HOT 도배를 차단한다."""
    if clean_kind != "child_followup" or not clean_room:
        return None
    search_tiers = ("hot", "warm") if target_tier == "hot" else (target_tier, "hot")
    seen_tiers: list[str] = []
    for st in search_tiers:
        if st in TIERS and st not in seen_tiers:
            seen_tiers.append(st)

    for search_tier in seen_tiers:
        items = data["tiers"][search_tier]
        for idx in range(len(items) - 1, -1, -1):
            cand = items[idx]
            if str(cand.get("kind") or "") != "child_followup":
                continue
            if str(cand.get("roomId") or "").strip() != clean_room:
                continue
            clean_followup_body = strip_memory_meta_tags(clean_text)
            if not clean_followup_body:
                return None
            cand["text"] = clean_followup_body
            cand["chars"] = len(clean_followup_body)
            cand["updatedAt"] = now
            cand["followupCount"] = int(cand.get("followupCount") or 1) + 1
            if clean_task and not cand.get("taskId"):
                cand["taskId"] = clean_task
            new_topic = extract_clean_topic(str(cand.get("topic") or ""), title=clean_title, text=clean_followup_body)
            if new_topic:
                cand["topic"] = new_topic
            cand["category"] = normalize_category(str(cand.get("category") or ""), kind=clean_kind, text=clean_followup_body)
            cand.pop("title", None)
            cand.pop("userIntent", None)
            cand.pop("actionTaken", None)
            if search_tier != target_tier and target_tier == "hot":
                items.pop(idx)
                cand["tier"] = target_tier
                cand["movedAt"] = now
                cand["fromTier"] = search_tier
                data["tiers"][target_tier].append(cand)
            return cand
    return None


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
        for t in TIERS:
            for it in data["tiers"][t]:
                if it.get("id") == target_id:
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
                    data["limits"][t_name].update(
                        {k: int(v) for k, v in patch_vals.items() if k in ("maxChars", "maxItems", "itemMaxChars") and int(v) > 0}
                    )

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
                    "reason": "empty_meta_tag",
                    "tier": target_tier,
                    "cascaded": 0,
                    "dropped": 0,
                }
                return snap
            raise ValueError("저장할 메모리 내용이 비어 있습니다.")

        clean_topic = extract_clean_topic(topic, title=clean_title, text=clean_text)
        clean_cat = normalize_category(category, kind=clean_kind, text=clean_text, status=inferred_status)

        should_filter = should_summarize if filter_noise is None else bool(filter_noise)
        if should_filter:
            is_noise, noise_reason = is_internal_system_noise(
                clean_text, title=clean_title, kind=clean_kind, agent_id=norm_agent
            )
            if is_noise:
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
                    "reason": noise_reason,
                    "tier": target_tier,
                    "cascaded": 0,
                    "dropped": 0,
                }
                return snap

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
                duplicate_item.pop("title", None)
                duplicate_item.pop("userIntent", None)
                duplicate_item.pop("actionTaken", None)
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
        found_item: dict[str, Any] | None = None
        src_tier: str | None = None
        for t in TIERS:
            for idx, it in enumerate(data["tiers"][t]):
                if it.get("id") == target_id:
                    found_item = data["tiers"][t].pop(idx)
                    src_tier = t
                    break
            if found_item is not None:
                break
        if found_item is None or src_tier is None:
            raise ValueError(f"해당 메모리 항목을 찾을 수 없습니다: {item_id}")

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
        deleted = False
        src_tier = None
        for t in TIERS:
            for idx, it in enumerate(data["tiers"][t]):
                if it.get("id") == target_id:
                    data["tiers"][t].pop(idx)
                    deleted = True
                    src_tier = t
                    break
            if deleted:
                break
        if not deleted:
            raise ValueError(f"해당 메모리 항목을 찾을 수 없습니다: {item_id}")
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
        _reconcile_task_statuses_unlocked(data, now=now, agent_id=norm_agent)
        compact_info = _compact_and_dedup_unlocked(data, now=now, agent_id=norm_agent)
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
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
        _reconcile_task_statuses_unlocked(data, now=now, agent_id=norm_agent)
        compact_info = _compact_and_dedup_unlocked(data, now=now, agent_id=norm_agent)
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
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

        def _locate(target_id: str) -> tuple[str, int, dict[str, Any]] | None:
            for t in TIERS:
                for idx, it in enumerate(data["tiers"][t]):
                    if it.get("id") == target_id:
                        return t, idx, it
            return None

        for op in operations:
            if not isinstance(op, dict):
                continue
            act = str(op.get("action") or "").strip().lower()
            eid = str(op.get("id") or op.get("itemId") or "").strip()
            if not eid:
                continue
            loc = _locate(eid)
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
                it.pop("title", None)
                it.pop("userIntent", None)
                it.pop("actionTaken", None)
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
            for t in TIERS:
                for idx, it in enumerate(data["tiers"][t]):
                    if it.get("id") == target_id:
                        matched_tier, matched_idx = t, idx
                        break
                if matched_tier is not None:
                    break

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
            item.pop("title", None)
            item.pop("userIntent", None)
            item.pop("actionTaken", None)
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
                    val = int(patch_vals[key])
                    if val <= 0:
                        raise ValueError(f"{tier}.{key} 는 1 이상이어야 합니다.")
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


def _build_deleted_text_matchers(deleted_texts: list[str] | None) -> tuple[list[str], list[str], list[str]]:
    """삭제된 메시지 텍스트 목록으로부터 (전체정규화, 핵심정규화, 질의요약정규화) 매칭 후보를 생성한다."""
    full_norms: list[str] = []
    snippet_norms: list[str] = []
    query_norms: list[str] = []
    for raw in deleted_texts or []:
        s = str(raw or "").strip()
        if not s:
            continue
        fn = _norm_plain(s)
        if fn and fn not in full_norms:
            full_norms.append(fn)
        stripped = _strip_boilerplate(s, kind="turn")
        condensed = _condense_segments(stripped, AUTO_SUMMARY_MAX_CHARS)
        for cand in (stripped, condensed):
            cn = _norm_plain(cand)
            if cn and cn not in snippet_norms:
                snippet_norms.append(cn)
        q_sum = _norm_plain(summarize_user_query(s, max_chars=44))
        if q_sum and q_sum not in query_norms:
            query_norms.append(q_sum)
    return full_norms, snippet_norms, query_norms


def _item_matches_deleted_context(
    it: dict[str, Any],
    *,
    clean_room: str,
    is_same_agent_room: bool,
    task_id_set: set[str],
    child_room_set: set[str],
    full_norms: list[str],
    snippet_norms: list[str],
    query_norms: list[str],
    timestamps: list[float],
    all_messages_deleted: bool,
) -> bool:
    """단일 메모리 항목이 삭제된 메시지/턴 컨텍스트와 연관되는지 판별한다."""
    it_kind = str(it.get("kind") or "").strip()
    it_rid = str(it.get("roomId") or "").strip()
    it_tid = str(it.get("taskId") or "").strip()
    it_text = str(it.get("text") or "")
    it_title = str(it.get("title") or "")

    # 1. taskId 직접 매칭 (항목 필드 또는 본문 내 태스크 ID)
    found_tids = {it_tid} if it_tid else set()
    found_tids.update(_RE_TASK_ID.findall(it_text))
    found_tids.update(_RE_TASK_ID.findall(it_title))
    found_tids.discard("")
    if task_id_set and found_tids:
        for ft in found_tids:
            for target_tid in task_id_set:
                if _task_ids_match(ft, target_tid, it_rid, ""):
                    return True

    # 2. 방 전체 메시지가 삭제된 경우 해당 방 귀속 메모리 일괄 제거
    if all_messages_deleted and clean_room and it_rid == clean_room:
        if not is_same_agent_room or it_kind in ("turn", "child_followup"):
            return True

    # 3. 다른 방의 무관한 항목은 텍스트 매칭에서 제외
    relevant_rooms = set(child_room_set)
    if clean_room:
        relevant_rooms.add(clean_room)
    if it_rid and relevant_rooms and it_rid not in relevant_rooms:
        return False

    # 4. 본문/제목 기반 텍스트 매칭 (turn, child_followup, notify, dispatch)
    it_norm_text = _norm_plain(it_text)
    it_norm_title = _norm_plain(it_title)
    if not it_norm_text and not it_norm_title:
        return False

    for needle in snippet_norms + full_norms:
        if len(needle) >= 12 and (needle in it_norm_text or (it_norm_title and needle in it_norm_title)):
            return True

    core_body = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", it_text).strip()
    qa_parts: list[str] = []
    if "→ A:" in core_body:
        q_part, a_part = core_body.split("→ A:", 1)
        qa_parts.append(re.sub(r"^Q:\s*", "", q_part).strip())
        qa_parts.append(a_part.strip())
    elif core_body:
        qa_parts.append(core_body)

    for part in qa_parts:
        p_norm = _norm_plain(part)
        if len(p_norm) >= 10 and any(p_norm in fn or fn in p_norm for fn in full_norms):
            return True

    # 짧은 질의/응답에 대해서는 동일 방 + 생성시각 근접성(±300초)까지 함께 확인
    it_ts = float(it.get("createdAt") or it.get("updatedAt") or 0)
    near_ts = any(abs(it_ts - ts) <= 300.0 for ts in timestamps) if (timestamps and it_ts > 0) else False
    if near_ts and (not it_rid or it_rid in relevant_rooms):
        for qn in query_norms:
            if len(qn) >= 4 and ((it_norm_title and qn in it_norm_title) or qn in it_norm_text):
                return True
        for part in qa_parts:
            p_norm = _norm_plain(part)
            if len(p_norm) >= 4 and any(p_norm == fn or (len(fn) >= 4 and fn in p_norm) for fn in full_norms):
                return True

    return False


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
