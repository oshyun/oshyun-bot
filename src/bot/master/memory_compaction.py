"""memory_compaction — 4계층 메모리 중복 병합, 캐스케이드 강등, 상태 동기화 및 삭제 매칭 순수 로직."""

from __future__ import annotations

import re
import uuid
from typing import Any

from bot.master.memory_text import (
    AUTO_SUMMARY_KINDS,
    AUTO_SUMMARY_MAX_CHARS,
    CURRENT_VERSION,
    NEXT_TIER,
    TIERS,
    _RE_DISPATCH_TAG_PREFIX,
    _RE_LEADING_BRACKET_TAG,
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
    extract_clean_topic,
    format_notify_memory,
    is_internal_system_noise,
    normalize_category,
    strip_memory_meta_tags,
    summarize_memory_entry,
    summarize_memory_title,
    summarize_user_query,
)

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


def _tier_chars(items: list[dict[str, Any]]) -> int:
    return sum(len(str(it.get("text") or "")) for it in items)


def _item_topic_or_title(item: dict[str, Any]) -> str:
    """v6 항목의 topic을 우선 반환하고 레거시 title을 폴백으로 조회한다."""
    return str(item.get("topic") or item.get("title") or "").strip()


def _sync_item_topic(
    item: dict[str, Any],
    *,
    clean_title: str,
    text: str,
    existing_topic: str,
) -> str:
    """비제네릭 제목으로 v6 topic을 갱신하거나 기존 topic/레거시 title을 보존한다."""
    if clean_title and not _is_generic_report_title(clean_title):
        new_topic = extract_clean_topic("", title=clean_title, text=text)
        if new_topic:
            item["topic"] = new_topic
            return new_topic
    if not item.get("topic") and existing_topic:
        item["topic"] = existing_topic
    return str(item.get("topic") or existing_topic or "").strip()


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
            _strip_legacy_item_fields(it)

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
                    if (
                        (not keeper.get("topic") or id(keeper) in generic_topic_items)
                        and clean_topic
                        and id(it) not in generic_topic_items
                    ):
                        keeper["topic"] = clean_topic
                        generic_topic_items.discard(id(keeper))
                    merged += 1
                    continue

                for d_idx in range(len(seen_dispatch_by_task) - 1, -1, -1):
                    d_tid, d_rid, d_tier, d_it = seen_dispatch_by_task[d_idx]
                    if _task_ids_match(task_id, d_tid, room_id, d_rid):
                        if (not it.get("topic") or id(it) in generic_topic_items) and d_it.get("topic"):
                            it["topic"] = d_it["topic"]
                            generic_topic_items.discard(id(it))
                        target_list = new_items if d_tier == t else data["tiers"][d_tier]
                        if d_it in target_list:
                            target_list.remove(d_it)
                        seen_dispatch_by_task.pop(d_idx)
                        merged += 1

            norm_key = _norm_dedup_key(clean_cat, new_text)
            if norm_key in seen_texts:
                merged += 1
                continue
            is_recurring = _is_recurring_schedule_item(clean_topic or new_title, new_text) or (
                bool(new_title) and _is_recurring_schedule_item(new_title, new_text)
            )
            if (
                t in ("hot", "warm")
                and kind == "notify"
                and room_id.startswith("room-")
                and clean_topic
                and not is_recurring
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
                and is_recurring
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
            cand_title = _item_topic_or_title(cand)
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
            _sync_item_topic(cand, clean_title=clean_title, text=clean_text, existing_topic=cand_title)
            _strip_legacy_item_fields(cand)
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
                if _is_recurring_schedule_item(_item_topic_or_title(cand), str(cand.get("text") or "")):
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
        and _norm_plain(_item_topic_or_title(cand)) == norm_title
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
                it.get("taskGoal") or _item_topic_or_title(it) or _RE_DISPATCH_TAG_PREFIX.sub("", str(it.get("text") or ""))
            ).strip()

            def _apply_notify(status_label: str, result_text: str) -> None:
                tag_budget = len(rid) + len(tid) + 20
                raw_notify = format_notify_memory(
                    status_label=status_label,
                    room_id=rid,
                    task_id=tid,
                    result_text=result_text,
                    max_chars=item_limit + tag_budget,
                )
                clean_body = strip_memory_meta_tags(raw_notify)
                if not clean_body:
                    clean_body = str(result_text or goal or status_label).strip()
                clean_body = _smart_clip(clean_body, item_limit)
                it["kind"] = "notify"
                it["status"] = status_label
                it["category"] = normalize_category(
                    str(it.get("category") or ""),
                    kind="notify",
                    text=clean_body,
                    status=status_label,
                )
                existing_topic = _item_topic_or_title(it)
                resolved_topic = extract_clean_topic(
                    str(it.get("topic") or ""),
                    title=existing_topic or goal,
                    text=clean_body,
                )
                if resolved_topic:
                    it["topic"] = resolved_topic
                it["text"] = clean_body
                it["chars"] = len(clean_body)
                it["updatedAt"] = now
                _strip_legacy_item_fields(it)
                report_items_by_tid[tid] = it
                if tier_name == "hot":
                    tier_items.append(tier_items.pop(idx))

            existing_rep = report_items_by_tid.get(tid)
            has_other_report = existing_rep is not None and existing_rep is not it

            if t_status == "done":
                if has_other_report:
                    assert existing_rep is not None
                    existing_topic = _item_topic_or_title(existing_rep)
                    it_topic = _item_topic_or_title(it)
                    if (
                        (not existing_topic or _is_generic_report_title(existing_topic))
                        and it_topic
                        and not _is_generic_report_title(it_topic)
                    ):
                        existing_rep["topic"] = it_topic
                        _strip_legacy_item_fields(existing_rep)
                    tier_items.pop(idx)
                else:
                    _apply_notify("완료", str(task.get("resultPreview") or "").strip() or goal or "작업 완료")
                changed = True
            elif t_status in ("failed", "aborted"):
                if has_other_report:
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
                if is_dispatch_like and (task_age > 3600 or has_other_report):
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
                merged_text = clean_text
            else:
                merged_text = _merge_texts(str(cand.get("text") or ""), clean_text, max_chars=summary_limit)
            cand["status"] = _infer_item_status(cand_kind, merged_text, cand.get("status", ""))
            stripped_merged = strip_memory_meta_tags(merged_text)
            cand["text"] = _smart_clip(stripped_merged or merged_text, summary_limit)
            cand["chars"] = len(cand["text"])
            cand["updatedAt"] = now
            if len(clean_task) > len(str(cand.get("taskId") or "")):
                cand["taskId"] = clean_task

            cand_topic = _sync_item_topic(
                cand,
                clean_title=clean_title,
                text=cand["text"],
                existing_topic=_item_topic_or_title(cand),
            )

            stale_disp = _pop_matching_dispatch_unlocked(data, clean_task=clean_task, clean_room=clean_room)
            if stale_disp is not None and (not cand_topic or _is_generic_report_title(cand_topic)):
                d_topic = _item_topic_or_title(stale_disp)
                if d_topic and not _is_generic_report_title(d_topic):
                    cand["topic"] = d_topic
            _strip_legacy_item_fields(cand)

            if search_tier != target_tier and target_tier == "hot":
                # _pop_matching_dispatch_unlocked가 동일 티어 리스트(items)를 수정할 수 있으므로 객체 동일성으로 위치를 재확인
                cur_idx = next((i for i, it in enumerate(items) if it is cand), None)
                if cur_idx is not None:
                    items.pop(cur_idx)
                cand["tier"] = target_tier
                cand["fromTier"] = search_tier
                cand["movedAt"] = now
                data["tiers"][target_tier].append(cand)
            return cand

    if clean_kind == "notify" or (clean_kind == "turn" and clean_text.startswith("[완료응답")):
        disp = _pop_matching_dispatch_unlocked(data, clean_task=clean_task, clean_room=clean_room)
        if disp is not None:
            resolved_title = clean_title
            d_title = _item_topic_or_title(disp)
            if (not resolved_title or _is_generic_report_title(resolved_title)) and d_title and not _is_generic_report_title(d_title):
                resolved_title = d_title

            final_text = clean_text
            if ("실행 추적이 끊겼고" in final_text or "작업 중단됨" in final_text) and d_title and d_title not in final_text:
                m_tag = _RE_LEADING_BRACKET_TAG.match(final_text)
                if m_tag:
                    final_text = _smart_clip(f"{m_tag.group(1)} {d_title} — {m_tag.group(2)}", summary_limit)
                else:
                    final_text = _smart_clip(f"{d_title} — {final_text}", summary_limit)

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
            clipped_body = _smart_clip(clean_body, summary_limit)
            folded = {
                "id": disp.get("id") or f"mm-{uuid.uuid4().hex[:8]}",
                "tier": target_tier,
                "category": final_cat,
                "kind": clean_kind,
                "status": final_status if (final_cat == "task" or final_status in ("진행중", "실패")) else "",
                "text": clipped_body,
                "chars": len(clipped_body),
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
            _strip_legacy_item_fields(cand)
            if search_tier != target_tier and target_tier == "hot":
                items.pop(idx)
                cand["tier"] = target_tier
                cand["movedAt"] = now
                cand["fromTier"] = search_tier
                data["tiers"][target_tier].append(cand)
            return cand
    return None


def _strip_legacy_item_fields(item: dict[str, Any]) -> None:
    """레거시 메모리 항목 키(title/userIntent/actionTaken)를 제거한다."""
    item.pop("title", None)
    item.pop("userIntent", None)
    item.pop("actionTaken", None)


def _find_item_by_id_unlocked(
    data: dict[str, Any],
    target_id: str,
) -> tuple[str, int, dict[str, Any]] | None:
    """4계층 전체에서 item_id 가 일치하는 (tier, index, item) 을 반환한다."""
    for t in TIERS:
        for idx, it in enumerate(data["tiers"][t]):
            if it.get("id") == target_id:
                return t, idx, it
    return None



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
    it_title = _item_topic_or_title(it)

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


