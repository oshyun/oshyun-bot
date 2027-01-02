"""orchestrator_delegation — 실행 단계(steps)에서 하위 에이전트 위임 추출 및 턴 알림 분류 모듈."""

from __future__ import annotations

import json
import os
import re
import shlex
from typing import Any

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger
from bot.web.orchestrator_state import _is_orchestrator_room_id
from bot.web.runtime_state import _get_mod_attr

_SKIP_STEP_KINDS = frozenset({"tool_result", "thinking", "thought", "reasoning"})

_SESSION_CTL_INVOCATION_RE = re.compile(
    r"(?:^|[;&|]\s*|&&\s*|\|\|\s*)"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)*"
    r"(?:[^\s\"';&|]*/)?session-ctl\s+(spawn|send|fanout)\b"
)
_SESSION_CTL_TITLE_RE = re.compile(r"^\s*session-ctl\s+(spawn|send|fanout)\b")

_SESSION_CTL_VALUE_FLAGS = frozenset({
    "--parent",
    "--effort",
    "--model",
    "--container",
    "--origin",
    "--batch-id",
    "--group-id",
    "--aggregate-prompt",
    "--mode",
    "--timeout",
    "--interval",
    "--task-id",
    "--room-id",
    "--tasks-json",
})
_SESSION_CTL_BOOL_FLAGS = frozenset({
    "--force-new",
    "--async",
    "--wait",
    "--notify",
    "-n",
    "--json",
    "--steer",
    "--queue",
    "--aggregate",
    "--help",
    "-h",
})
_SHELL_STOP_TOKENS = frozenset({";", "&&", "||", "|", ">", ">>", "2>&1"})
_CLI_ERROR_MARKERS = (
    "⚠️ 세션 목록 조회 실패",
    "⚠️ 작업 원장 조회 실패",
    "⚠️ 세션 메시지 전송 실패",
    "⚠️ 신규 세션 스폰 실패",
    "⚠️ Fan-out 병렬 발주 실패",
    "API 연결 실패",
    "세션 생성 실패",
    "세션 지시 실패",
)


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


def _extract_command_line(title: str, detail: str) -> str:
    """step의 detail/title에서 실제 실행 명령 줄을 추출한다."""
    for line in detail.splitlines():
        stripped = line.strip()
        if stripped.startswith("$ "):
            return stripped[2:].strip()
    if detail.strip():
        return detail.splitlines()[0].strip()
    return title.strip()


def _detect_session_ctl_subcommand(title: str, cmd_line: str) -> str | None:
    """실제 session-ctl spawn/send/fanout 명령 호출 여부를 판별해 서브커맨드명을 반환한다."""
    m_cmd = _SESSION_CTL_INVOCATION_RE.search(cmd_line)
    if m_cmd:
        return m_cmd.group(1)
    m_title = _SESSION_CTL_TITLE_RE.search(title)
    if m_title:
        return m_title.group(1)
    return None


def _tokenize_shell_line(cmd_source: str) -> list[str]:
    """shlex로 명령 줄을 토큰화하고 닫히지 않은 따옴표가 있으면 안전한 정규식 폴백으로 분리한다."""
    try:
        return shlex.split(cmd_source)
    except ValueError:
        raw_tokens = re.findall(r'"([^"]*)"|\'([^\']*)\'|(\S+)', cmd_source)
        return [a or b or c for a, b, c in raw_tokens if (a or b or c)]


def _extract_session_ctl_positional(cmd_source: str, subcmd: str) -> str:
    """session-ctl <subcmd> 명령 줄에서 플래그(하이픈·따옴표 포함 값)를 건너뛰고 첫 위치 인자를 추출한다."""
    if not cmd_source:
        return ""
    tokens = _tokenize_shell_line(cmd_source)
    start_idx = -1
    for i, tok in enumerate(tokens):
        if os.path.basename(tok) == "session-ctl" and i + 1 < len(tokens) and tokens[i + 1] == subcmd:
            start_idx = i + 2
            break
    if start_idx < 0:
        return ""

    k = start_idx
    while k < len(tokens):
        tok = tokens[k]
        if tok in _SHELL_STOP_TOKENS:
            break
        if tok == "--":
            return tokens[k + 1].strip() if (k + 1 < len(tokens)) else ""
        if tok.startswith("-"):
            if "=" in tok:
                k += 1
                continue
            if tok in _SESSION_CTL_VALUE_FLAGS:
                k += 2
                continue
            if tok in _SESSION_CTL_BOOL_FLAGS:
                k += 1
                continue
            # 알 수 없는 옵션은 플래그 자체만 건너뛴다.
            k += 1
            continue
        return tok.strip()
    return ""


def _collect_adjacent_tool_results(idx: int, raw_steps: list[dict]) -> str:
    """현재 tool_call step 직후의 연속된 tool_result 출력만 수집한다(다른 tool_call 경계에서 중단)."""
    parts: list[str] = []
    for j in range(idx + 1, min(idx + 3, len(raw_steps))):
        next_s = raw_steps[j]
        if not isinstance(next_s, dict):
            break
        if str(next_s.get("kind") or "").strip().lower() != "tool_result":
            break
        text = str(next_s.get("detail") or next_s.get("output") or "")
        if text:
            parts.append(text)
    return "\n".join(parts)


def _detect_step_command_failure(step: dict[str, Any], res_output: str) -> tuple[bool, str]:
    """step 상태 및 명령 출력을 검사해 실패 여부와 요약 오류 메시지를 반환한다."""
    if step.get("status") == "error":
        return True, str(step.get("error") or step.get("detail") or "도구 실행 실패")[:100]
    if res_output:
        if re.search(r"Command exited with code\s+[1-9]", res_output):
            m_err = re.search(r"Command output:\s*(.*)", res_output, re.DOTALL)
            return True, (m_err.group(1).strip() if m_err else "명령어 비정상 종료")[:100]
        if any(err_word in res_output for err_word in _CLI_ERROR_MARKERS):
            return True, res_output.split("\n", 1)[0][:100]
    return False, ""


def _extract_fanout_candidates(
    idx: int,
    step: dict[str, Any],
    combined: str,
    cmd_failed: bool,
    cmd_err_msg: str,
) -> list[dict[str, Any]]:
    """session-ctl fanout 단일 step 출력(텍스트/JSON)에서 복수의 하위 방 후보를 추출한다."""
    extracted: list[tuple[str, str]] = []
    seen_rids: set[str] = set()

    for m in re.finditer(r"[•*-]\s*\[([^\]]+)\]\s*room=(room-[a-zA-Z0-9_\-]+)", combined):
        r_title = m.group(1).strip()
        r_id = m.group(2).strip()
        if _is_valid_subagent_room_id(r_id) and r_id not in seen_rids:
            seen_rids.add(r_id)
            extracted.append((r_id, r_title))

    if not extracted:
        decoder = json.JSONDecoder()
        pos = 0
        while True:
            brace_idx = combined.find("{", pos)
            if brace_idx < 0:
                break
            try:
                obj, end_idx = decoder.raw_decode(combined, brace_idx)
            except Exception:
                pos = brace_idx + 1
                continue
            pos = max(end_idx, brace_idx + 1)
            tasks = obj.get("tasks") if isinstance(obj, dict) else None
            if not isinstance(tasks, list):
                continue
            for item in tasks:
                if not isinstance(item, dict):
                    continue
                r_id = str(item.get("roomId") or item.get("room_id") or "").strip()
                r_title = str(item.get("title") or "").strip()
                if _is_valid_subagent_room_id(r_id) and r_id not in seen_rids:
                    seen_rids.add(r_id)
                    extracted.append((r_id, r_title))

    step_status = step.get("status") or "done"
    if extracted:
        return [
            {
                "room_id": r_id,
                "title": r_title,
                "failed": cmd_failed,
                "err_msg": cmd_err_msg,
                "step_status": step_status,
                "step_index": idx,
            }
            for r_id, r_title in extracted
        ]
    if cmd_failed:
        return [{
            "room_id": "",
            "title": "병렬 발주(fanout)",
            "failed": True,
            "err_msg": cmd_err_msg or "Fan-out 발주 실패",
            "step_status": step_status,
            "step_index": idx,
        }]
    return []


def _parse_delegation_step_entries(
    idx: int,
    step: dict[str, Any],
    raw_steps: list[dict],
) -> list[dict[str, Any]]:
    """단일 실행 step(및 직후 연속 tool_result)에서 session-ctl spawn/send/fanout 위임 후보 목록을 추출한다."""
    step_kind = str(step.get("kind") or "").strip().lower()
    if step_kind in _SKIP_STEP_KINDS:
        return []

    title = str(step.get("title") or "")
    detail = str(step.get("detail") or "")
    output = str(step.get("output") or "")
    cmd_line = _extract_command_line(title, detail)

    if re.search(r"(?:^|\s)(?:--help|-h)(?:\s|$)", f"{title}\n{cmd_line}"):
        return []

    subcmd = _detect_session_ctl_subcommand(title, cmd_line)
    if subcmd is None:
        return []

    next_result_text = _collect_adjacent_tool_results(idx, raw_steps)
    combined = f"{title}\n{detail}\n{output}\n{next_result_text}"
    res_output = f"{output}\n{next_result_text}".strip()
    cmd_failed, cmd_err_msg = _detect_step_command_failure(step, res_output)

    if subcmd == "fanout":
        return _extract_fanout_candidates(idx, step, combined, cmd_failed, cmd_err_msg)

    is_spawn = subcmd == "spawn"
    is_send = subcmd == "send"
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
        extracted_title = _extract_session_ctl_positional(cmd_source, "spawn")
        if not extracted_title and ":" in title and "spawn" in title:
            extracted_title = title.split(":", 1)[1].strip()

    if is_send:
        tgt = _extract_session_ctl_positional(cmd_source, "send")
        if not tgt and ":" in title and "send" in title:
            tgt = title.split(":", 1)[1].strip()
        if tgt:
            if tgt.startswith("room-"):
                if not extracted_room_id:
                    extracted_room_id = tgt
            elif not extracted_title:
                extracted_title = tgt

    if not extracted_room_id and extracted_title and re.match(r"^\(\d+줄\)", extracted_title):
        return []

    if extracted_room_id and not _is_valid_subagent_room_id(extracted_room_id):
        extracted_room_id = ""

    return [{
        "room_id": extracted_room_id,
        "title": extracted_title,
        "failed": cmd_failed,
        "err_msg": cmd_err_msg,
        "step_status": step.get("status") or "done",
        "step_index": idx,
    }]


def _parse_delegation_step(idx: int, step: dict[str, Any], raw_steps: list[dict]) -> dict[str, Any] | None:
    """하위 호환 단일 후보 파서 래퍼."""
    entries = _parse_delegation_step_entries(idx, step, raw_steps)
    return entries[0] if entries else None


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


def _resolve_task_status_record(task_rec: dict[str, Any]) -> tuple[str, str] | None:
    """단일 master_tasks 레코드를 위임 칩 상태와 사유 문자열로 변환한다."""
    t_status = task_rec.get("status")
    if t_status in ("queued", "running", "stalled"):
        return "running", task_rec.get("feed") or "실행 중..."
    if t_status in ("failed", "lost"):
        return "error", task_rec.get("error") or "작업 실패"
    if t_status == "cancelled":
        return "error", task_rec.get("error") or "작업 취소됨"
    if t_status in ("done", "superseded", "closed"):
        return "done", "정상 완료"
    return None


def _resolve_delegation_group_status(
    group: dict[str, Any],
    exec_mod: Any,
    tasks_mod: Any,
) -> tuple[str, str]:
    """위임 그룹의 현재 실행/완료/오류 상태와 사유 문자열을 판정한다."""
    # 이번 턴의 모든 위임 호출이 실패했다면 대상 방의 기존 실행/완료 상태가 오류를 가리지 않도록 즉시 오류 반환한다.
    if not any(not c["failed"] for c in group["candidates"]):
        reason = next((c["err_msg"] for c in reversed(group["candidates"]) if c["err_msg"]), "명령 실행 오류")
        return "error", reason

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
            matched_task: dict[str, Any] | None = None
            get_latest_fn = getattr(tasks_mod, "get_latest_room_task", None)
            if callable(get_latest_fn):
                cand_task = get_latest_fn(final_rid)
                if isinstance(cand_task, dict) and cand_task.get("roomId") == final_rid:
                    matched_task = cand_task
            if matched_task is None:
                for t in tasks_mod.list_tasks(include_closed=True, limit=50):
                    if isinstance(t, dict) and t.get("roomId") == final_rid:
                        matched_task = t
                        break
            if matched_task is not None:
                resolved = _resolve_task_status_record(matched_task)
                if resolved is not None:
                    status, reason = resolved
        except Exception:
            pass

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
        parsed_entries = _parse_delegation_step_entries(idx, s, raw_steps)
        if parsed_entries:
            candidates.extend(parsed_entries)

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
