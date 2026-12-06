"""memory_context — 오케스트레이터 턴 메모리 기록, 태스크 상태 동기화 및 프롬프트 컨텍스트 빌더."""

from __future__ import annotations

import logging
import re
from typing import Any

from bot.master.memory_store import (
    _PROMPT_CHECKPOINT_MAX_SESSIONS,
    _load_unlocked,
    _lock,
    _prompt_checkpoints,
    _save_unlocked,
    _snapshot_unlocked,
    add_memory,
)
from bot.master.memory_text import (
    AGENT_DOMAIN_TAGS,
    AGENT_LABELS,
    AUTO_SUMMARY_MAX_CHARS,
    AUTO_SUMMARY_TITLE_CHARS,
    TIERS,
    _RE_DISPATCH_TAG_PREFIX,
    _condense_segments,
    _extract_delegation_info,
    _format_id_tag,
    _format_prompt_memory_line,
    _infer_item_status,
    _is_trivial_chat_turn,
    _merge_texts,
    _norm_plain,
    _now,
    _strip_boilerplate,
    _strip_report_template,
    format_notify_memory,
    normalize_agent_id,
    summarize_user_query,
)

logger = logging.getLogger(__name__)


def record_orchestrator_turn_memory(
    *,
    user_text: str,
    reply_text: str,
    channel: str = "web",
    task_id: str = "",
    room_id: str = "__core__",
    agent_id: str | None = None,
    upward_report_to_master: bool = True,
    delegated_rooms: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """마스터 또는 전문가 에이전트 턴 결과를 맥락에 맞게 정제·병합하여 메모리에 저장한다."""
    reply_clean = str(reply_text or "").strip()
    if not reply_clean or reply_clean.startswith("⚠️"):
        return None

    resolved_agent = normalize_agent_id(agent_id or room_id)
    user_str = str(user_text or "").strip()
    ch = str(channel or "web").strip()

    def _maybe_upward_report(summary_text: str, title_str: str) -> None:
        """하위 전문가 에이전트의 중요 결과를 마스터 메모리 WARM 티어로 1줄 상향 보고한다."""
        if not upward_report_to_master or resolved_agent == "master":
            return
        tag = AGENT_DOMAIN_TAGS.get(resolved_agent, f"[{resolved_agent}]")
        upward_text = f"{tag} {summary_text}".strip()
        try:
            add_memory(
                upward_text,
                title=f"{tag} {title_str}".strip(),
                kind="turn",
                room_id=room_id,
                task_id=task_id,
                tier="warm",
                summarize=True,
                filter_noise=False,
                agent_id="master",
            )
        except Exception as exc:
            logger.debug("[master_memory] 마스터 상향 보고 생략: %s", exc)

    def _return_if_added(snap: dict[str, Any]) -> dict[str, Any] | None:
        if snap.get("addedItem") is None:
            return None
        added = snap["addedItem"]
        if ch == "task_report" or user_str.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
            _maybe_upward_report(str(added.get("text") or ""), str(added.get("title") or ""))
        return snap

    if ch == "master_patrol" or user_str.startswith("[마스터 에이전트 정기 점검"):
        a_summary = _condense_segments(_strip_boilerplate(reply_clean, kind="turn"), AUTO_SUMMARY_MAX_CHARS - 8)
        if not a_summary or ("이상 없음" in a_summary and len(a_summary) < 40):
            return None
        return _return_if_added(add_memory(
            f"[정기점검] {a_summary}",
            title="정기점검",
            kind="turn",
            room_id=room_id,
            task_id=task_id,
            summarize=True,
            agent_id=resolved_agent,
        ))

    if ch == "schedule_trigger" or user_str.startswith("[정기 스케줄 실행 요청]"):
        desc_match = re.search(r"^- 설명:\s*(.+)$", user_str, re.MULTILINE)
        sched_desc = (desc_match.group(1).strip() if desc_match else "") or "정기 스케줄"
        a_body = _strip_boilerplate(reply_clean, kind="turn")
        a_condensed = _condense_segments(a_body, max(24, AUTO_SUMMARY_MAX_CHARS - len(sched_desc) - 8))
        return _return_if_added(add_memory(
            f"[스케줄:{sched_desc}] {a_condensed}" if a_condensed else f"[스케줄:{sched_desc}] 실행 완료",
            title=f"스케줄: {sched_desc[:32]}",
            kind="turn",
            room_id=room_id,
            task_id=task_id,
            summarize=True,
            agent_id=resolved_agent,
        ))

    if ch == "task_report" or user_str.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
        r_title, extracted_rid, extracted_tid, _ = _strip_report_template(user_str)
        resolved_tid = str(task_id or extracted_tid or "").strip()
        resolved_rid = extracted_rid or ""
        tag = _format_id_tag("완료응답", resolved_rid, resolved_tid)
        a_body = _strip_boilerplate(reply_clean, kind="turn")
        a_condensed = _condense_segments(a_body, max(24, AUTO_SUMMARY_MAX_CHARS - len(tag) - 1))
        title_str = r_title or (f"보고: {resolved_tid}" if resolved_tid else "하위보고")
        return _return_if_added(add_memory(
            f"{tag} {a_condensed}" if a_condensed else tag,
            title=title_str,
            kind="turn",
            room_id=resolved_rid or room_id,
            task_id=resolved_tid,
            summarize=True,
            agent_id=resolved_agent,
        ))

    if _is_trivial_chat_turn(user_str, reply_clean):
        return None

    q_summary = summarize_user_query(user_str, max_chars=44)
    delegated_rid, delegated_desc, has_extra_answer = _extract_delegation_info(reply_clean)
    delegated_list = [d for d in (delegated_rooms or []) if isinstance(d, dict)]
    delegated_rids = [str(d.get("roomId") or "").strip() for d in delegated_list if str(d.get("roomId") or "").strip()]
    if delegated_rid and delegated_rid not in delegated_rids:
        delegated_rids.append(delegated_rid)

    is_delegation_turn = bool(delegated_list or delegated_rid or delegated_desc)
    if is_delegation_turn and not has_extra_answer:
        merged_snap = _try_merge_delegation_turn(
            resolved_agent, q_summary, delegated_rids, delegated_desc, delegated_list
        )
        if merged_snap is not None:
            return merged_snap
        if delegated_list:
            return None

    a_clean = _strip_boilerplate(reply_clean, kind="turn")
    if (delegated_rid or delegated_desc) and not has_extra_answer:
        del_label = f"위임({delegated_rid})" if delegated_rid else "위임"
        a_summary = _condense_segments(f"{del_label} {delegated_desc}", 95)
    else:
        a_budget = max(40, AUTO_SUMMARY_MAX_CHARS - (len(q_summary) + 8 if q_summary else 0))
        a_summary = _condense_segments(a_clean, a_budget)

    turn_text = f"Q: {q_summary} → A: {a_summary}" if q_summary else a_summary
    snap = add_memory(
        turn_text,
        title=q_summary[:AUTO_SUMMARY_TITLE_CHARS] if q_summary else f"{AGENT_LABELS.get(resolved_agent, '에이전트')} 응답",
        kind="turn",
        room_id=room_id,
        task_id=task_id,
        summarize=True,
        raw_text_for_llm=reply_clean,
        agent_id=resolved_agent,
    )
    if snap.get("addedItem") is None:
        return None
    return snap


def _try_merge_delegation_turn(
    resolved_agent: str,
    q_summary: str,
    delegated_rids: list[str],
    delegated_desc: str,
    delegated_list: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """단순 위임 확인 응답을 직전 dispatch 메모리 항목에 병합한다."""
    now = _now()
    with _lock:
        data = _load_unlocked(resolved_agent)
        recent_dispatches = [
            it
            for it in data["tiers"]["hot"]
            if it.get("kind") == "dispatch" and now - float(it.get("createdAt") or 0) <= 300
        ]
        matched_cands: list[dict[str, Any]] = []
        if delegated_rids:
            for cand in reversed(recent_dispatches):
                if str(cand.get("roomId") or "").strip() in delegated_rids and cand not in matched_cands:
                    matched_cands.append(cand)
        if not matched_cands and recent_dispatches:
            desc_norm = _norm_plain(delegated_desc)
            titles_norm = [_norm_plain(str(d.get("title") or "")) for d in delegated_list if d.get("title")]
            for cand in reversed(recent_dispatches):
                if now - float(cand.get("createdAt") or 0) > 120:
                    continue
                title_norm = _norm_plain(str(cand.get("title") or ""))
                if (title_norm and desc_norm and (title_norm in desc_norm or desc_norm in title_norm)) or (
                    title_norm and any(tn and (tn in title_norm or title_norm in tn) for tn in titles_norm)
                ):
                    matched_cands.append(cand)
                    break
            if not matched_cands and len(recent_dispatches) == 1 and (now - float(recent_dispatches[0].get("createdAt") or 0) <= 90):
                matched_cands.append(recent_dispatches[0])

        if not matched_cands:
            return None

        cand_limit = min(int(data["limits"]["hot"]["itemMaxChars"]), AUTO_SUMMARY_MAX_CHARS)
        for cand in matched_cands:
            if q_summary and q_summary not in str(cand.get("text") or ""):
                merged_txt = _merge_texts(
                    str(cand.get("text") or ""),
                    f"요청: {q_summary}",
                    max_chars=cand_limit,
                )
                cand["text"] = merged_txt
                cand["chars"] = len(merged_txt)
            cand["status"] = _infer_item_status("dispatch", str(cand.get("text") or ""), "진행중")
            cand["updatedAt"] = now
        _save_unlocked(data, now=now, agent_id=resolved_agent)
        snap = _snapshot_unlocked(data, agent_id=resolved_agent)
        snap["addedItem"] = dict(matched_cands[0])
        snap["lastOperation"] = {"action": "add", "tier": "hot", "merged": True, "cascaded": 0, "dropped": 0}
        return snap


def _item_fingerprint(item: dict[str, Any]) -> tuple[float, str]:
    return (float(item.get("updatedAt") or 0), str(item.get("text") or ""))


def _select_prompt_hot_items(hot_list: list[dict[str, Any]], max_hot: int) -> list[dict[str, Any]]:
    """프롬프트 주입용 HOT 항목 선택 시 `[진행중]` 작업을 우선 포함하고 나머지는 최신순으로 채운다."""
    limit = max(0, int(max_hot))
    if limit == 0 or len(hot_list) <= limit:
        return hot_list[-limit:] if limit > 0 else []
    active = [
        it
        for it in hot_list
        if _infer_item_status(it.get("kind", ""), it.get("text", ""), it.get("status", "")) == "진행중"
    ]
    if not active:
        return hot_list[-limit:]
    active_ids = {it.get("id") for it in active}
    recent_rest = [it for it in hot_list if it.get("id") not in active_ids]
    rem = max(0, limit - len(active))
    selected_ids = {it.get("id") for it in (active[:limit] + (recent_rest[-rem:] if rem else []))}
    return [it for it in hot_list if it.get("id") in selected_ids]


def commit_memory_prompt_checkpoint(session_key: str | None, *, max_hot: int = 6, agent_id: str = "master") -> None:
    """해당 세션에 현재 HOT 컨텍스트가 주입·반영되었음을 기록해 다음 턴부터 변경분만 주입하게 한다."""
    skey = str(session_key or "").strip()
    if not skey:
        return
    norm_agent = normalize_agent_id(agent_id)
    with _lock:
        data = _load_unlocked(norm_agent)
        hot_items = _select_prompt_hot_items(data["tiers"]["hot"], max_hot)
        snap = {
            str(it.get("id") or ""): _item_fingerprint(it)
            for it in hot_items
            if it.get("id")
        }
        _prompt_checkpoints.pop(skey, None)
        _prompt_checkpoints[skey] = snap
        while len(_prompt_checkpoints) > _PROMPT_CHECKPOINT_MAX_SESSIONS:
            oldest_key = next(iter(_prompt_checkpoints))
            _prompt_checkpoints.pop(oldest_key, None)


def reconcile_task_statuses(*, agent_id: str = "master") -> bool:
    """HOT 메모리에 남아있는 `[진행중]` 작업 항목을 `master_tasks` 원장 상태와 대조해 `[완료]`/`[실패]`로 갱신한다."""
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    try:
        from bot.master import master_tasks
    except Exception:
        return False

    with _lock:
        data = _load_unlocked(norm_agent)
        hot_items = data["tiers"]["hot"]
        changed = False
        item_limit = min(int(data["limits"]["hot"]["itemMaxChars"]), AUTO_SUMMARY_MAX_CHARS)

        for idx in range(len(hot_items) - 1, -1, -1):
            it = hot_items[idx]
            st = _infer_item_status(it.get("kind", ""), it.get("text", ""), it.get("status", ""))
            if st != "진행중":
                continue
            tid = str(it.get("taskId") or "").strip()
            if not tid:
                continue
            try:
                task = master_tasks.get_task(tid)
            except Exception:
                task = None
            if not isinstance(task, dict):
                continue

            t_status = str(task.get("status") or "").strip().lower()
            rid = str(it.get("roomId") or task.get("roomId") or "").strip()
            goal = str(it.get("taskGoal") or it.get("title") or _RE_DISPATCH_TAG_PREFIX.sub("", str(it.get("text") or ""))).strip()
            item_changed = False
            if t_status == "done":
                res_preview = str(task.get("resultPreview") or "").strip()
                new_text = format_notify_memory(
                    status_label="완료",
                    room_id=rid,
                    task_id=tid,
                    result_text=res_preview or goal or "작업 완료",
                    max_chars=item_limit,
                )
                it["kind"] = "notify"
                it["status"] = "완료"
                it["text"] = new_text
                it["chars"] = len(new_text)
                it["updatedAt"] = now
                item_changed = True
            elif t_status in ("failed", "aborted"):
                err_msg = str(task.get("error") or task.get("resultPreview") or "작업 중단됨").strip()
                summary = f"{goal} — {err_msg}" if goal and goal not in err_msg else err_msg
                new_text = format_notify_memory(
                    status_label="실패",
                    room_id=rid,
                    task_id=tid,
                    result_text=summary,
                    max_chars=item_limit,
                )
                it["kind"] = "notify"
                it["status"] = "실패"
                it["text"] = new_text
                it["chars"] = len(new_text)
                it["updatedAt"] = now
                item_changed = True
            if item_changed:
                hot_items.append(hot_items.pop(idx))
                changed = True

        if changed:
            _save_unlocked(data, now=now, agent_id=norm_agent)
        return changed


def build_memory_prompt_context(
    *,
    max_hot: int = 6,
    max_warm: int = 3,
    session_key: str | None = None,
    agent_id: str = "master",
) -> str:
    """마스터 또는 전문가 에이전트 턴 프롬프트에 주입할 컴팩트 4계층 메모리 컨텍스트를 생성한다."""
    skey = str(session_key or "").strip()
    norm_agent = normalize_agent_id(agent_id)
    try:
        reconcile_task_statuses(agent_id=norm_agent)
    except Exception:
        pass
    with _lock:
        data = _load_unlocked(norm_agent)
        seen_hot = _prompt_checkpoints.get(skey) if skey else None

    tiers = data["tiers"]
    hot_items = _select_prompt_hot_items(tiers["hot"], max_hot)
    warm_items = tiers["warm"][-max(0, int(max_warm)) :]
    cold_count = len(tiers["cold"])
    freeze_count = len(tiers["freeze"])

    if not any(tiers[t] for t in TIERS):
        return ""

    label = AGENT_LABELS.get(norm_agent, "에이전트")

    if seen_hot is not None:
        changed_hot = [
            it
            for it in hot_items
            if seen_hot.get(str(it.get("id") or "")) != _item_fingerprint(it)
        ]
        if not changed_hot:
            return ""
        delta_lines = [f"[{label} 메모리 갱신 (HOT 변경분)]"]
        for it in changed_hot:
            line = _format_prompt_memory_line(it, max_text_chars=115, max_title_chars=28)
            if line:
                delta_lines.append(line)
        return "\n".join(delta_lines) if len(delta_lines) > 1 else ""

    lines = [
        f"[{label} 4계층 메모리]",
        f"• 현황: HOT {len(tiers['hot'])} | WARM {len(tiers['warm'])} | COLD {cold_count} | FREEZE {freeze_count}",
    ]
    if hot_items:
        lines.append("• HOT (즉각 활성 컨텍스트):")
        for it in hot_items:
            line = _format_prompt_memory_line(it, max_text_chars=115, max_title_chars=28)
            if line:
                lines.append(line)
    if warm_items:
        lines.append("• WARM (최근 하위 이동 요약):")
        for it in warm_items:
            line = _format_prompt_memory_line(it, max_text_chars=75, max_title_chars=24)
            if line:
                lines.append(line)
    if cold_count or freeze_count:
        lines.append(f"• 장기(`cold`/`freeze`) 조회: `session-ctl memory --agent {norm_agent} --tier cold` 또는 `--tier freeze`")
    return "\n".join(lines)
