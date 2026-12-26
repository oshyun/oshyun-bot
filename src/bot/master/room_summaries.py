"""room_summaries — 하위 채팅방별 500자 요약본(room_summaries) 합성·동기화·역산 및 조회/갱신."""

from __future__ import annotations

import re
import time
from typing import Any

_CORE_ROOM_ID = "__core__"
_MAX_ROOM_SUMMARY_CHARS = 500
_MAX_ROOM_QUERIES = 6
_MAX_QUERY_DIGEST_CHARS = 140
_MAX_RESULT_DIGEST_CHARS = 260
_MAX_NOTE_DIGEST_CHARS = 200


def _clip_line(text: Any, limit: int) -> str:
    """공백·개행을 한 줄로 정규화하고 지정 길이 이내로 자른다."""
    s = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


def _extract_query_digest(instruction: str, title: str = "") -> str:
    """위임 지시문에서 보일러플레이트 헤더를 제거하고 핵심 질문/지시 요약을 추출한다."""
    raw_lines = [ln.strip() for ln in str(instruction or "").splitlines() if ln.strip()]
    filtered = [ln for ln in raw_lines if not re.match(r"^\[마스터[^\]]*\]$", ln)]
    chosen_lines = filtered if filtered else raw_lines
    digest = _clip_line(" ".join(chosen_lines), _MAX_QUERY_DIGEST_CHARS)
    if not digest and title:
        digest = _clip_line(title, _MAX_QUERY_DIGEST_CHARS)
    return digest


def _compose_room_summary_text(entry: dict[str, Any]) -> str:
    """채팅방 요약 레코드를 500자 하드 캡(Token Firewall) 내의 단일 요약 문자열로 합성한다."""
    custom = _clip_line(entry.get("customSummary"), _MAX_ROOM_SUMMARY_CHARS)
    if custom:
        return custom

    title = _clip_line(entry.get("title"), 60)
    queries = [str(q).strip() for q in (entry.get("queries") or []) if str(q).strip()]
    last_res = _clip_line(entry.get("lastResult"), 200)
    last_note = _clip_line(entry.get("lastNote"), 140)

    parts: list[str] = []
    if title:
        parts.append(f"[주제] {title}")

    tail_part = ""
    if last_res:
        tail_part = f"[결과] {last_res}"
    elif last_note:
        tail_part = f"[메모] {last_note}"

    if queries:
        used_chars = sum(len(p) for p in parts) + len(tail_part) + 12
        q_budget = max(60, _MAX_ROOM_SUMMARY_CHARS - used_chars - 5)
        recent_qs = _clip_line("; ".join(queries[-3:]), q_budget)
        if recent_qs:
            parts.append(f"[질문] {recent_qs}")

    if tail_part:
        parts.append(tail_part)

    return _clip_line(" | ".join(parts), _MAX_ROOM_SUMMARY_CHARS)


def _sync_room_summary_unlocked(
    data: dict[str, Any],
    *,
    room_id: str,
    session_id: str | None = None,
    title: str | None = None,
    query: str | None = None,
    result_summary: str | None = None,
    note: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    increment_task_count: bool = False,
    custom_summary: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """잠금 내부에서 `data['room_summaries'][room_id]` 를 생성 또는 누적 갱신한다."""
    rid = str(room_id or "").strip()
    ts = float(now if now is not None else time.time())
    summaries: dict[str, Any] = data.setdefault("room_summaries", {})
    existing = summaries.get(rid)
    if isinstance(existing, dict):
        entry = dict(existing)
        entry["queries"] = list(existing.get("queries") or [])
    else:
        entry = {
            "roomId": rid,
            "sessionId": "",
            "title": str(title or "").strip() or rid,
            "summary": "",
            "customSummary": "",
            "queries": [],
            "lastResult": "",
            "lastNote": "",
            "taskCount": 0,
            "lastTaskId": "",
            "lastStatus": "",
            "createdAt": ts,
            "updatedAt": ts,
        }

    clean_sid = str(session_id or "").strip()
    if clean_sid:
        entry["sessionId"] = clean_sid

    clean_title = str(title or "").strip()
    if clean_title and (clean_title != rid or not entry.get("title") or entry.get("title") == rid):
        entry["title"] = clean_title

    if query:
        q_digest = _extract_query_digest(query)
        if q_digest:
            qs = [str(q) for q in entry.get("queries", []) if str(q).strip() and str(q) != q_digest]
            qs.append(q_digest)
            entry["queries"] = qs[-_MAX_ROOM_QUERIES:]

    if result_summary is not None:
        r_digest = _clip_line(result_summary, _MAX_RESULT_DIGEST_CHARS)
        if r_digest:
            entry["lastResult"] = r_digest

    if note is not None:
        n_digest = _clip_line(note, _MAX_NOTE_DIGEST_CHARS)
        if n_digest:
            entry["lastNote"] = n_digest

    if task_id:
        entry["lastTaskId"] = str(task_id).strip()
    if status:
        entry["lastStatus"] = str(status).strip()
    if increment_task_count:
        entry["taskCount"] = int(entry.get("taskCount") or 0) + 1

    if custom_summary is not None:
        entry["customSummary"] = _clip_line(custom_summary, _MAX_ROOM_SUMMARY_CHARS)

    entry["updatedAt"] = ts
    entry["summary"] = _compose_room_summary_text(entry)
    summaries[rid] = entry
    deleted_rooms = data.get("deleted_rooms")
    if isinstance(deleted_rooms, list) and rid in deleted_rooms:
        data["deleted_rooms"] = [x for x in deleted_rooms if x != rid]
    return dict(entry)


def _is_deleted_task(task: dict[str, Any]) -> bool:
    if task.get("status") != "closed":
        return False
    for n in task.get("notes") or []:
        if isinstance(n, dict) and "대화방 삭제" in str(n.get("text") or ""):
            return True
    return False


def _backfill_room_summaries_unlocked(data: dict[str, Any]) -> None:
    """기존 `tasks` 원장에는 있으나 `room_summaries` 가 비어 있는 채팅방을 자동 역산·보충한다."""
    tasks = data.get("tasks") or {}
    summaries = data.setdefault("room_summaries", {})
    deleted_set = {str(x).strip() for x in (data.get("deleted_rooms") or []) if str(x).strip()}
    deleted_set.update(
        str(t.get("roomId") or "").strip()
        for t in tasks.values()
        if isinstance(t, dict) and _is_deleted_task(t)
    )
    missing_tasks = [
        t for t in tasks.values()
        if isinstance(t, dict)
        and str(t.get("roomId") or "").strip() not in ("", _CORE_ROOM_ID)
        and str(t.get("roomId") or "").strip() not in summaries
        and str(t.get("roomId") or "").strip() not in deleted_set
    ]
    if not missing_tasks:
        return
    missing_tasks.sort(key=lambda t: float(t.get("createdAt") or 0))
    for t in missing_tasks:
        rid = str(t.get("roomId") or "").strip()
        notes = t.get("notes") or []
        last_note = notes[-1].get("text") if notes and isinstance(notes[-1], dict) else None
        res_preview = t.get("resultPreview") or (f"오류: {t['error']}" if t.get("error") else None)
        _sync_room_summary_unlocked(
            data,
            room_id=rid,
            session_id=t.get("sessionId"),
            title=t.get("title"),
            query=t.get("instruction"),
            result_summary=res_preview,
            note=last_note,
            task_id=t.get("id"),
            status=t.get("status"),
            increment_task_count=True,
            now=float(t.get("updatedAt") or t.get("createdAt") or time.time()),
        )


def _clone_room_summary(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw)
    out["queries"] = list(raw.get("queries") or [])
    return out


def get_room_summary(room_id: str) -> dict | None:
    """특정 하위 채팅방의 관리 중인 요약본 레코드를 반환한다."""
    rid = str(room_id or "").strip()
    if not rid:
        return None
    from bot.master import master_tasks as _mt
    raw = _mt._load()["room_summaries"].get(rid)
    return _clone_room_summary(raw) if isinstance(raw, dict) else None


def list_room_summaries(*, limit: int = 100) -> list[dict]:
    """모든 하위 채팅 요약본을 최근 갱신순으로 반환한다."""
    from bot.master import master_tasks as _mt
    items = [
        _clone_room_summary(v)
        for v in _mt._load()["room_summaries"].values()
        if isinstance(v, dict)
    ]
    items.sort(key=lambda item: float(item.get("updatedAt") or 0), reverse=True)
    return items[: max(1, int(limit))]


def list_room_summaries_map(*, limit: int = 300) -> dict[str, dict]:
    """채팅방 ID → 요약본 레코드 딕셔너리 맵을 반환한다."""
    return {
        str(item.get("roomId") or "").strip(): item
        for item in list_room_summaries(limit=limit)
        if str(item.get("roomId") or "").strip()
    }


def upsert_room_summary(
    room_id: str,
    *,
    title: str | None = None,
    session_id: str | None = None,
    summary: str | None = None,
    query: str | None = None,
    result_summary: str | None = None,
    note: str | None = None,
    status: str | None = None,
) -> dict:
    """특정 채팅방의 요약본(`room_summaries`)을 명시적으로 생성 또는 갱신한다."""
    rid = str(room_id or "").strip()
    if not rid:
        raise ValueError("room_id 가 비어 있습니다.")
    from bot.master import master_tasks as _mt
    with _mt._lock:
        data = _mt._load()
        updated = _sync_room_summary_unlocked(
            data,
            room_id=rid,
            session_id=session_id,
            title=title,
            query=query,
            result_summary=result_summary,
            note=note,
            status=status,
            custom_summary=summary,
        )
        _mt._save(data)
        return _clone_room_summary(updated)
