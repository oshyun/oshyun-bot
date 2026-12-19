"""orchestrator_delegation — 실행 단계(steps)에서 하위 에이전트 위임 추출 및 턴 알림 분류 모듈."""

from __future__ import annotations

import re
from typing import Any

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.web.orchestrator_state import _is_orchestrator_room_id
from bot.web.runtime_state import _get_mod_attr


def _is_valid_subagent_room_id(rid: str) -> bool:
    """하위 에이전트 roomId 형식(room-...) 유효성을 검사한다."""
    if not rid:
        return False
    clean = rid.strip()
    if _is_orchestrator_room_id(clean):
        return False
    return bool(re.match(r"^room-[a-zA-Z0-9_\-]+$", clean))


def _normalize_subagent_title(title: str) -> str:
    """비교·병합을 위해 하위 에이전트 제목의 따옴표/대괄호/공백을 정규화한다."""
    s = str(title or "").strip()
    s = re.sub(r"^[\"\'\[\]]+|[\"\'\[\]]+$", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _parse_delegation_step(idx: int, step: dict[str, Any], raw_steps: list[dict]) -> dict[str, Any] | None:
    """단일 실행 step(및 인접 tool_result)에서 session-ctl spawn/send 위임 후보를 추출한다."""
    title = str(step.get("title") or "")
    detail = str(step.get("detail") or "")
    output = str(step.get("output") or "")

    next_result_text = ""
    for j in range(idx + 1, min(idx + 3, len(raw_steps))):
        next_s = raw_steps[j]
        if isinstance(next_s, dict) and next_s.get("kind") == "tool_result":
            next_result_text += "\n" + str(next_s.get("detail") or next_s.get("output") or "")

    combined = f"{title}\n{detail}\n{output}\n{next_result_text}"

    cmd_line = ""
    for line in detail.splitlines():
        stripped = line.strip()
        if stripped.startswith("$ "):
            cmd_line = stripped[2:].strip()
            break
    if not cmd_line:
        cmd_line = detail.splitlines()[0].strip() if detail.strip() else title

    if re.search(r"(?:^|\s)(?:--help|-h)(?:\s|$)", f"{title}\n{cmd_line}"):
        return None

    is_spawn = "session-ctl spawn" in combined or title.startswith("session-ctl spawn")
    is_send = "session-ctl send" in combined or title.startswith("session-ctl send")
    if not (is_spawn or is_send):
        return None

    extracted_room_id = ""
    extracted_title = ""

    m_bracket = re.search(
        r'\[([^\]]+)\]\s*\((?:Room\s+)?ID:\s*(room-[a-zA-Z0-9_\-]+)',
        combined,
        re.IGNORECASE,
    )
    if m_bracket:
        extracted_title = m_bracket.group(1).strip()
        extracted_room_id = m_bracket.group(2).strip()

    if not extracted_room_id:
        m_rid = re.search(
            r'(?:Room\s+ID|roomId|room_id)["\']?\s*[:=]\s*["\']?(room-[a-zA-Z0-9_\-]+)',
            combined,
            re.IGNORECASE,
        )
        if m_rid:
            extracted_room_id = m_rid.group(1).strip()

    if not extracted_title:
        m_jtitle = re.search(r'"title"\s*:\s*"([^"]+)"', combined)
        if m_jtitle:
            extracted_title = m_jtitle.group(1).strip()

    cmd_source = cmd_line if "session-ctl" in cmd_line else title
    if is_spawn and not extracted_title:
        m_spawn_cmd = re.search(
            r'session-ctl\s+spawn\s+(?:--[a-zA-Z0-9_-]+(?:\s+[^\s"\'\-]+)?\s+)*(?:["\']([^"\']+)["\']|(\S+))',
            cmd_source,
        )
        if m_spawn_cmd:
            extracted_title = (m_spawn_cmd.group(1) or m_spawn_cmd.group(2) or "").strip()
        elif ":" in title and "spawn" in title:
            extracted_title = title.split(":", 1)[1].strip()

    if is_send:
        m_send_cmd = re.search(
            r'session-ctl\s+send\s+(?:--[a-zA-Z0-9_-]+(?:\s+[^\s"\'\-]+)?\s+)*(?:["\']([^"\']+)["\']|(\S+))',
            cmd_source,
        )
        tgt = ""
        if m_send_cmd:
            tgt = (m_send_cmd.group(1) or m_send_cmd.group(2) or "").strip()
        elif ":" in title and "send" in title:
            tgt = title.split(":", 1)[1].strip()
        if tgt:
            if tgt.startswith("room-"):
                if not extracted_room_id:
                    extracted_room_id = tgt
            elif not extracted_title:
                extracted_title = tgt

    if not extracted_room_id and extracted_title and re.match(r"^\(\d+줄\)", extracted_title):
        return None

    if extracted_room_id and not _is_valid_subagent_room_id(extracted_room_id):
        extracted_room_id = ""

    res_output = f"{output}\n{next_result_text}".strip()
    cmd_failed = False
    cmd_err_msg = ""
    if step.get("status") == "error":
        cmd_failed = True
        cmd_err_msg = str(step.get("error") or step.get("detail") or "도구 실행 실패")[:100]
    elif res_output:
        if re.search(r"Command exited with code\s+[1-9]", res_output):
            cmd_failed = True
            m_err = re.search(r"Command output:\s*(.*)", res_output, re.DOTALL)
            cmd_err_msg = (m_err.group(1).strip() if m_err else "명령어 비정상 종료")[:100]
        elif any(
            err_word in res_output
            for err_word in ("⚠️ 세션 목록 조회 실패", "⚠️ 작업 원장 조회 실패", "API 연결 실패", "세션 생성 실패", "세션 지시 실패")
        ):
            cmd_failed = True
            cmd_err_msg = res_output.split("\n", 1)[0][:100]

    return {
        "room_id": extracted_room_id,
        "title": extracted_title,
        "failed": cmd_failed,
        "err_msg": cmd_err_msg,
        "step_status": step.get("status") or "done",
        "step_index": idx,
    }


def _enrich_delegation_candidates_from_db(candidates: list[dict[str, Any]], db: Any) -> None:
    """DB 조회로 누락된 room_id 또는 title 을 후보 리스트에 보강한다."""
    if db is None:
        return
    try:
        rooms = db.get_rooms(limit=100, include_hidden=True) if hasattr(db, "get_rooms") else db.list_rooms(include_hidden=True)
        for cand in candidates:
            if not cand["room_id"] and cand["title"]:
                clean_cand_title = cand["title"].strip()
                cand_norm = _normalize_subagent_title(clean_cand_title)
                for r in rooms:
                    r_id = r.get("id") or ""
                    if not _is_valid_subagent_room_id(r_id):
                        continue
                    r_title = (r.get("title") or "").strip()
                    if r_title == clean_cand_title or _normalize_subagent_title(r_title) == cand_norm:
                        cand["room_id"] = r_id
                        cand["title"] = r_title
                        break

            if cand["room_id"] and (not cand["title"] or cand["title"] == cand["room_id"]):
                for r in rooms:
                    if r.get("id") == cand["room_id"] and r.get("title"):
                        cand["title"] = r["title"]
                        break
    except Exception:
        pass


def _group_delegation_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """동일한 room_id 또는 정규화 제목을 가진 위임 후보들을 단일 그룹으로 병합한다."""
    groups: list[dict[str, Any]] = []
    for cand in candidates:
        r_id = cand["room_id"]
        title_str = cand["title"]
        norm_title = _normalize_subagent_title(title_str)

        matched_group = None
        for g in groups:
            if (r_id and g["room_id"] and r_id == g["room_id"]) or (
                norm_title and g["norm_title"] and norm_title == g["norm_title"]
            ):
                matched_group = g
                break

        if matched_group is not None:
            if not matched_group["room_id"] and r_id:
                matched_group["room_id"] = r_id
            if not matched_group["title"] and title_str:
                matched_group["title"] = title_str
                matched_group["norm_title"] = norm_title
            matched_group["candidates"].append(cand)
        else:
            groups.append({
                "room_id": r_id,
                "title": title_str,
                "norm_title": norm_title,
                "candidates": [cand],
            })
    return groups


def _resolve_delegation_group_status(
    group: dict[str, Any],
    exec_mod: Any,
    tasks_mod: Any,
) -> tuple[str, str]:
    """위임 그룹의 현재 실행/완료/오류 상태와 사유 문자열을 판정한다."""
    final_rid = group["room_id"]
    status = "done"
    reason = "정상 완료"

    if exec_mod is not None and final_rid:
        try:
            is_busy_fn = getattr(exec_mod, "is_room_busy", None)
            if callable(is_busy_fn) and is_busy_fn(final_rid):
                return "running", "백그라운드 실행 중"
        except Exception:
            pass

    if tasks_mod is not None and final_rid:
        try:
            for t in tasks_mod.list_tasks(include_closed=True, limit=50):
                if t.get("roomId") != final_rid:
                    continue
                t_status = t.get("status")
                if t_status in ("queued", "running", "stalled"):
                    return "running", t.get("feed") or "실행 중..."
                if t_status in ("failed", "lost"):
                    status, reason = "error", t.get("error") or "작업 실패"
                    break
                if t_status == "cancelled":
                    status, reason = "error", t.get("error") or "작업 취소됨"
                    break
                if t_status == "done":
                    status, reason = "done", "정상 완료"
                    break
        except Exception:
            pass

    if not any(not c["failed"] for c in group["candidates"]):
        status = "error"
        reason = next((c["err_msg"] for c in reversed(group["candidates"]) if c["err_msg"]), "명령 실행 오류")

    return status, reason


def extract_delegated_subagents(
    steps: list[dict] | None,
    text: str = "",
    *,
    chat_db_module: Any = None,
    master_tasks_module: Any = None,
    web_exec_module: Any = None,
) -> list[dict[str, Any]]:
    """마스터/전문가 에이전트의 실행 단계(steps) 및 본문에서 위임된 하위 에이전트 목록을 추출한다."""
    raw_steps = steps if isinstance(steps, list) else []
    if not raw_steps:
        return []

    db = chat_db_module or _get_mod_attr("chat_db", chat_db)
    tasks_mod = master_tasks_module or _get_mod_attr("master_tasks", master_tasks)
    try:
        import bot.web.room_queue as room_queue
        exec_mod = web_exec_module or room_queue
    except Exception:
        exec_mod = web_exec_module

    candidates: list[dict[str, Any]] = []
    for idx, s in enumerate(raw_steps):
        if not isinstance(s, dict):
            continue
        parsed = _parse_delegation_step(idx, s, raw_steps)
        if parsed is not None:
            candidates.append(parsed)

    if not candidates:
        return []

    _enrich_delegation_candidates_from_db(candidates, db)
    groups = _group_delegation_candidates(candidates)

    delegated: list[dict[str, Any]] = []
    for g in groups:
        final_rid = g["room_id"]
        final_title = g["title"] or final_rid or "하위 에이전트"
        if _is_orchestrator_room_id(final_rid) or _is_orchestrator_room_id(g["title"]) or _is_orchestrator_room_id(final_title):
            continue
        if not final_rid and not g["title"]:
            continue

        status, reason = _resolve_delegation_group_status(g, exec_mod, tasks_mod)
        clean_final_rid = final_rid if _is_valid_subagent_room_id(final_rid) else ""
        delegated.append({
            "roomId": clean_final_rid,
            "title": final_title,
            "status": status,
            "reason": reason,
        })

    return delegated


def classify_turn_notification(
    channel: str,
    steps: list[dict] | None,
    reply_text: str,
    *,
    chat_db_module: Any = None,
    extract_fn: Any = None,
) -> tuple[str, str, bool, list[dict[str, Any]]]:
    """턴 결과의 알림 유형(turnType), 알림 레벨(notifyLevel), 침묵 여부 및 위임 목록을 결정한다."""
    if channel in ("task_report", "master_patrol"):
        return "internal_report", "silent", True, []

    delegated_subagents: list[dict[str, Any]] = []
    extractor = extract_fn or extract_delegated_subagents
    try:
        delegated_subagents = extractor(
            steps,
            reply_text or "",
            chat_db_module=chat_db_module,
        ) or []
    except Exception as extract_err:
        logger.debug("[orchestrator_delegation] 위임 하위 에이전트 추출 예외: %s", extract_err)
        delegated_subagents = []

    active_delegations = [
        d for d in delegated_subagents
        if isinstance(d, dict) and d.get("status") in ("running", "queued", "done") and not d.get("failed")
    ]
    if active_delegations:
        return "delegation_ack", "silent", True, delegated_subagents
    if channel == "schedule_trigger":
        return "schedule_report", "alert", False, delegated_subagents
    return "direct_answer", "alert", False, delegated_subagents
