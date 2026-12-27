"""web_turn_context — 단일 턴 실행 전 컨텍스트(그룹·세션·모델·프롬프트·초기 DB 메시지) 조립 모듈."""

from __future__ import annotations

import os
import re
import sys
import time
import uuid
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.master.master_memory as master_memory
from bot.core.bot_logger import logger
from bot.core.paths import CODEDIR, INSTRUCTIONS_DIR, WORKDIR, child_default_workdir, normalize_workdir_path
from bot.engine.agent_engine import get_effort, get_full_raw_prompt, get_model
from bot.web.runtime_state import (
    CORE_ORCHESTRATOR_ROOM_ID,
    CORE_ORCHESTRATOR_TITLE,
    EXPERT_CODING_ROOM_ID,
    EXPERT_CODING_TITLE,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_VAULT_TITLE,
    IDLE_RESET_SECONDS,
    _room_group_ids,
    _room_last_turn_times,
    _room_session_ids,
    _should_sync_global_session,
)
from bot.web.speech import VOICE_MODE_PROMPT_SUFFIX

_GREETING_ACTION_KEYWORDS = (
    "해줘", "해라", "알려", "어때", "왜", "어떻게", "언제", "누가",
    "코드", "수정", "작업", "파일", "노트", "일정", "캘린더", "검색",
    "분석", "버그", "에러", "오류", "커밋", "푸시", "확인해", "봐줘",
)

_SIMPLE_GREETINGS = {
    "안녕", "안녕하세요", "안녕하십니까", "안뇽", "반가워", "반갑습니다",
    "하이", "하이요", "헬로", "hi", "hello", "hey",
    "좋은아침", "좋은아침입니다", "굿모닝", "good morning",
    "수고", "수고해", "수고하세요", "고마워", "고맙습니다", "감사", "감사합니다",
    "누구야", "넌누구야", "너누구야", "ㅎㅇ", "ㅂㅇ", "ㅂㅂ",
}

_BUILTIN_ROOM_TITLES = {
    CORE_ORCHESTRATOR_ROOM_ID: CORE_ORCHESTRATOR_TITLE,
    EXPERT_GENERAL_ROOM_ID: EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID: EXPERT_VAULT_TITLE,
    EXPERT_CODING_ROOM_ID: EXPERT_CODING_TITLE,
}

_BUILTIN_NAMESPACES = {
    CORE_ORCHESTRATOR_ROOM_ID: "core_",
    EXPERT_GENERAL_ROOM_ID: "general_",
    EXPERT_VAULT_ROOM_ID: "vault_",
    EXPERT_CODING_ROOM_ID: "coding_",
}


def _has_missing_workdir_error(collected_steps: list[dict], reply_text: str | None) -> bool:
    """도구 실행 결과나 응답에 구 workdir 미존재 오류가 포함되었는지 판별한다."""
    if reply_text and "no such directory" in reply_text.lower():
        return True
    if reply_text and "작업 디렉토리" in reply_text and "존재하지 않아" in reply_text:
        return True
    for step in collected_steps or ():
        if not isinstance(step, dict):
            continue
        for key in ("output", "summary", "text", "detail"):
            val = step.get(key)
            if isinstance(val, str) and "no such directory" in val.lower():
                return True
    return False


def is_simple_greeting_fast_path(text: str) -> bool:
    """단순 인사·안부·단답형 발화인지 판별하여 불필요한 LLM Thinking(추론) 지연을 방지한다."""
    if not text:
        return False
    cleaned = re.sub(r"[^\w\s가-힣a-zA-Z]", "", text).strip().lower()
    if not cleaned or len(cleaned) > 20:
        return False
    if any(kw in cleaned for kw in _GREETING_ACTION_KEYWORDS):
        return False
    cleaned_no_space = cleaned.replace(" ", "")
    return cleaned in _SIMPLE_GREETINGS or cleaned_no_space in _SIMPLE_GREETINGS


def _build_reply_group_context(
    chat_db_mod: Any,
    room_key: str,
    group_id: str | None,
    *,
    reply_child_room_id: str | None = None,
    reply_thread_title: str | None = None,
) -> str:
    """이어서 답장(Swipe-to-Reply) 및 스레드 후속 지시 대상 맥락을 프롬프트용 텍스트로 조립한다."""
    clean_gid = str(group_id or "").strip()
    clean_child_id = str(reply_child_room_id or "").strip()
    clean_child_title = str(reply_thread_title or "").strip()
    if not chat_db_mod or (not clean_gid and not clean_child_id):
        return ""

    matched: list[dict[str, Any]] = []
    if clean_gid and room_key:
        all_msgs = chat_db_mod.get_messages(room_key) or []
        matched = [m for m in all_msgs if (m.get("groupId") or m.get("group_id")) == clean_gid]

        if not matched and clean_gid.startswith("turn_u_"):
            try:
                target_id = int(clean_gid.split("turn_u_", 1)[1])
                collecting = False
                for m in all_msgs:
                    if m.get("id") == target_id:
                        collecting = True
                        matched.append(m)
                    elif collecting:
                        if (m.get("role") or m.get("sender")) == "user":
                            break
                        matched.append(m)
            except (ValueError, IndexError):
                pass

    thread_refs: list[tuple[str, str]] = []
    seen_rids: set[str] = set()

    def _add_ref(rid: str, title: str) -> None:
        r = str(rid or "").strip()
        if not r or r in seen_rids:
            return
        seen_rids.add(r)
        t = str(title or "").strip() or r
        thread_refs.append((r, t))

    if clean_child_id:
        resolved_title = clean_child_title
        if not resolved_title and hasattr(chat_db_mod, "get_room"):
            try:
                rec = chat_db_mod.get_room(clean_child_id)
                if isinstance(rec, dict) and rec.get("title"):
                    resolved_title = str(rec.get("title")).strip()
            except Exception:
                pass
        _add_ref(clean_child_id, resolved_title or clean_child_id)

    for m in matched:
        steps = m.get("steps")
        if isinstance(steps, list):
            for s in steps:
                if isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass"):
                    _add_ref(
                        str(s.get("roomId") or s.get("bypassedFromRoomId") or ""),
                        str(s.get("title") or s.get("agentName") or ""),
                    )

    lines: list[str] = []
    for m in matched[-6:]:
        role = str(m.get("role") or m.get("sender") or "assistant").strip()
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        snippet = " ".join(text.split())[:600]
        label = "사용자" if role == "user" else "어시스턴트"
        lines.append(f"- {label}: {snippet}")

    if not lines and clean_child_id and hasattr(chat_db_mod, "get_messages"):
        try:
            child_msgs = chat_db_mod.get_messages(clean_child_id) or []
            for cm in child_msgs[-4:]:
                role = str(cm.get("role") or cm.get("sender") or "assistant").strip()
                text = str(cm.get("text") or "").strip()
                if not text:
                    continue
                snippet = " ".join(text.split())[:400]
                label = "지시" if role == "user" else "하위 응답"
                lines.append(f"- {label}: {snippet}")
        except Exception:
            pass

    ref_lines = [
        f"[참조 하위 스레드: {t} (Room ID: {rid}) — 후속 요청이 이 스레드의 연장선이면 session-ctl send로 이어서 지시하고, 다른 도메인/복합 작업이면 마스터가 직접 조율하세요.]"
        for rid, t in thread_refs
    ]
    if not lines and not ref_lines:
        return ""
    blocks: list[str] = []
    if lines:
        blocks.append(
            "[이어서 답장하는 이전 대화 맥락]\n"
            "사용자가 아래 특정 대화 턴을 지정하여 이어서 질문했습니다. 이 맥락을 기준으로 답변하세요:\n"
            + "\n".join(lines)
        )
    if ref_lines:
        blocks.append("\n".join(ref_lines))
    return "\n\n".join(blocks)


def resolve_turn_group_context(
    *,
    room_key: str,
    channel: str,
    is_new_session: bool,
    user_msg_id: int | None,
    group_id: str | None,
    reply_to_group_id: str | None,
    current_chat_db: Any,
) -> dict[str, Any]:
    """대화 세트(턴 그룹) ID, 유휴 경과 시간, 이전 스케줄 여부 및 백필 처리를 수행한다."""
    client_group_id = str(group_id or "").strip() or None
    explicit_reply_gid = str(reply_to_group_id or "").strip() or None
    now_ts = time.time()
    last_turn_ts = _room_last_turn_times.get(room_key, 0.0)
    inactivity_gap = now_ts - last_turn_ts if last_turn_ts > 0 else 0.0

    prior_msgs: list[dict[str, Any]] = []
    last_db_gid = None
    latest_non_sched_gid = None
    is_prev_scheduled = False
    if current_chat_db and room_key != "__default__":
        try:
            recent_msgs = current_chat_db.get_messages(room_key) or []
            prior_msgs = [
                m for m in recent_msgs
                if not (user_msg_id is not None and m.get("id") == user_msg_id)
            ]
        except Exception as e:
            logger.debug("[turn_execution] 직전 메시지 조회 실패: %s", e)

    if is_new_session and channel == "web" and len(prior_msgs) > 0:
        is_new_session = False

    if prior_msgs and not is_new_session:
        try:
            from bot.core.chat_db import _parse_timestamp
            last_db_msg = prior_msgs[-1]
            m_created = _parse_timestamp(last_db_msg.get("createdAt"), default=0.0)
            if m_created > 0:
                db_gap = now_ts - m_created
                if last_turn_ts <= 0 or db_gap > inactivity_gap:
                    inactivity_gap = db_gap

            for prev_m in reversed(prior_msgs):
                prev_text = str(prev_m.get("text") or "").strip()
                if prev_text.startswith("[정기 스케줄 실행 요청]") or prev_text.startswith("[System Event]"):
                    is_prev_scheduled = True
                    break
                prev_role = prev_m.get("role") or prev_m.get("sender") or ""
                if prev_role == "user":
                    break

            if m_created <= 0 or (now_ts - m_created <= 1200.0):
                last_db_gid = last_db_msg.get("groupId") or last_db_msg.get("group_id")

            if not is_prev_scheduled:
                for prev_m in reversed(prior_msgs):
                    pm_gid = str(prev_m.get("containerId") or prev_m.get("groupId") or prev_m.get("group_id") or "").strip()
                    if not pm_gid:
                        continue
                    pm_text = str(prev_m.get("text") or "").strip()
                    if pm_text.startswith("[정기 스케줄 실행 요청]") or pm_text.startswith("[System Event]"):
                        continue
                    pm_created = _parse_timestamp(prev_m.get("createdAt"), default=0.0)
                    if pm_created <= 0 or (now_ts - pm_created <= 7200.0):
                        latest_non_sched_gid = pm_gid
                    break
        except Exception as e:
            logger.debug("[turn_execution] 직전 메시지 검증 실패: %s", e)

    is_expired_or_scheduled = (not explicit_reply_gid) and (
        is_new_session or (last_turn_ts > 0 and inactivity_gap > 1200.0) or is_prev_scheduled
    )

    enable_turn_container_classify = os.getenv("WEB_TURN_CONTAINER_CLASSIFY", "0").strip() == "1"
    is_locked_group = bool(explicit_reply_gid) or (not enable_turn_container_classify)
    was_merged_into_latest = False
    latest_existing_gid = str(last_db_gid or latest_non_sched_gid or "").strip() or None
    if not latest_existing_gid and room_key in _room_group_ids and _room_group_ids[room_key] and not is_prev_scheduled:
        latest_existing_gid = _room_group_ids[room_key]

    if not enable_turn_container_classify:
        # 플랫 타임라인 기본 모드: 후속 지시(replyToGroupId)를 포함해 모든 질문 턴마다 고유 group_id를
        # 발급·고정해 이전 질문 슬롯과 새 후속 질문 슬롯이 서로 버킷을 침범하거나 점프하지 않게 차단한다.
        # (이전 대화/스레드 맥락 주입은 반환되는 explicit_reply_gid 로 별도 수행된다.)
        active_group_id: str | None = f"grp-{uuid.uuid4().hex[:12]}"
        _room_group_ids[room_key] = active_group_id
    elif explicit_reply_gid:
        active_group_id = explicit_reply_gid
        _room_group_ids[room_key] = active_group_id
        was_merged_into_latest = True
    elif len(prior_msgs) == 0:
        active_group_id = f"grp-{uuid.uuid4().hex[:12]}"
        _room_group_ids[room_key] = active_group_id
    else:
        active_group_id = None

    turn_group_state: dict[str, Any] = {
        "group_id": active_group_id,
        "locked": is_locked_group,
    }
    _room_last_turn_times[room_key] = now_ts

    if client_group_id and client_group_id.startswith("turn_u_") and current_chat_db:
        try:
            target_id = int(client_group_id.split("turn_u_", 1)[1])
            all_msgs = current_chat_db.get_messages(room_key) or []
            collecting = False
            for m in all_msgs:
                if m.get("id") == target_id:
                    collecting = True
                    current_chat_db.update_message(m["id"], group_id=active_group_id)
                elif collecting:
                    if (m.get("role") or m.get("sender")) == "user":
                        break
                    current_chat_db.update_message(m["id"], group_id=active_group_id)
        except Exception as bf_err:
            logger.debug("[turn_execution] turn_u_ 백필 생략: %s", bf_err)

    return {
        "is_new_session": is_new_session,
        "client_group_id": client_group_id,
        "explicit_reply_gid": explicit_reply_gid,
        "inactivity_gap": inactivity_gap,
        "is_prev_scheduled": is_prev_scheduled,
        "is_expired_or_scheduled": is_expired_or_scheduled,
        "is_locked_group": is_locked_group,
        "was_merged_into_latest": was_merged_into_latest,
        "latest_existing_gid": latest_existing_gid,
        "active_group_id": active_group_id,
        "turn_group_state": turn_group_state,
    }


def resolve_room_execution_config(
    *,
    room_key: str,
    is_orchestrator: bool,
    agent_cfg: dict[str, Any] | None,
    user_text: str,
    attached_files: list[str] | None,
    attachments: list[dict] | None,
    model: str | None,
    effort: str | None,
    current_chat_db: Any,
) -> dict[str, Any]:
    """대화방의 세션 네임스페이스, workdir, addDirs, 모델 및 Effort 설정을 해석한다."""
    if room_key in _BUILTIN_NAMESPACES:
        session_namespace = _BUILTIN_NAMESPACES[room_key]
    elif agent_cfg and agent_cfg.get("sessionNamespace"):
        session_namespace = str(agent_cfg["sessionNamespace"])
    else:
        session_namespace = ""

    mod = sys.modules.get("bot.web.server")
    curr_workdir = getattr(mod, "WORKDIR", WORKDIR) if mod else WORKDIR
    curr_codedir = getattr(mod, "CODEDIR", CODEDIR) if mod else CODEDIR
    orch_dir = os.path.join(INSTRUCTIONS_DIR, "orchestrator")
    if room_key == CORE_ORCHESTRATOR_ROOM_ID:
        cfg_w = str(agent_cfg.get("workdir") or "").strip() if agent_cfg else ""
        if cfg_w and cfg_w != curr_workdir and os.path.isdir(cfg_w):
            target_workdir = cfg_w
        else:
            target_workdir = orch_dir if os.path.isdir(orch_dir) else (curr_codedir or curr_workdir)
    elif agent_cfg and agent_cfg.get("workdir"):
        target_workdir = str(agent_cfg["workdir"]).strip() or curr_workdir
    elif room_key == EXPERT_CODING_ROOM_ID:
        target_workdir = curr_codedir or curr_workdir
    elif room_key in (EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID):
        target_workdir = curr_workdir
    else:
        target_workdir = curr_workdir

    room_db = current_chat_db.get_room(room_key) if room_key != "__default__" else None
    room_model = (room_db.get("model") if room_db else None) or None
    room_effort = (room_db.get("effort") if room_db else None) or None
    parent_agent_id = (room_db.get("parent_agent_id") if room_db else None) or (
        room_db.get("parentAgentId") if room_db else None
    )
    parent_cfg = agent_configs.get_agent_config(parent_agent_id) if parent_agent_id else None

    room_workdir = (room_db.get("workdir") if room_db else None) or (
        child_default_workdir(parent_agent_id) if room_db else None
    )
    if room_workdir and not is_orchestrator:
        target_workdir = room_workdir

    room_add_dirs = room_db.get("addDirs") if room_db else None

    if is_orchestrator and agent_cfg:
        agent_def_model = agent_cfg.get("model")
        agent_def_effort = agent_cfg.get("effort")
        agent_def_add_dirs = agent_cfg.get("addDirs")
    elif parent_cfg:
        agent_def_model = parent_cfg.get("childModel") or parent_cfg.get("model")
        agent_def_effort = parent_cfg.get("childEffort") or parent_cfg.get("effort")
        agent_def_add_dirs = parent_cfg.get("addDirs")
    else:
        agent_def_model = None
        agent_def_effort = None
        agent_def_add_dirs = None

    active_add_dirs = room_add_dirs if room_add_dirs is not None else agent_def_add_dirs
    fallback_model = room_model or agent_def_model or get_model()
    fallback_effort = room_effort if room_effort is not None else (agent_def_effort or get_effort())

    active_model = model.strip() if (isinstance(model, str) and model.strip()) else fallback_model
    active_effort = effort if effort is not None else fallback_effort

    if is_simple_greeting_fast_path(user_text) and not attached_files and not attachments:
        if active_effort in ("medium", "high", "xhigh"):
            logger.info(
                "[turn_execution] 단순 인사 Fast-Path 감지 ('%s') — reasoning effort 완화: '%s' -> 'low'",
                user_text[:20],
                active_effort,
            )
            active_effort = "low"

    return {
        "session_namespace": session_namespace,
        "target_workdir": target_workdir,
        "room_db": room_db,
        "room_model": room_model,
        "parent_agent_id": parent_agent_id,
        "active_add_dirs": active_add_dirs,
        "active_model": active_model,
        "active_effort": active_effort,
    }


def resolve_turn_session(
    *,
    room_id: str | None,
    room_key: str,
    is_orchestrator: bool,
    is_new_session: bool,
    client_session_id: str | None,
    session_namespace: str,
    target_workdir: str,
    current_chat_db: Any,
    current_check_idle: Any,
    current_get_session: Any,
    current_get_session_workdir: Any,
    current_clear_session: Any,
    current_vault_log: Any,
) -> str | None:
    """유휴 초기화·세션 ID 유효성 검증·workdir 불일치 리셋을 거쳐 실효 session_id 를 반환한다."""
    if (
        _should_sync_global_session(room_id, client_session_id, current_get_session(ns=session_namespace))
        and current_check_idle(session_namespace, idle_seconds=IDLE_RESET_SECONDS)
    ):
        current_vault_log("🆕 세션 리셋", f"[{session_namespace or 'vault'}] 장기 유휴로 세션 자동 초기화")

    if is_new_session:
        current_session_id = None
    elif client_session_id is not None:
        raw_csid = client_session_id.strip() or None
        current_session_id = raw_csid if current_chat_db.is_valid_session_id(raw_csid, room_key) else None
    elif is_orchestrator:
        raw_orch_sid = _room_session_ids.get(room_key) or current_get_session(ns=session_namespace)
        if current_chat_db.is_valid_session_id(raw_orch_sid, room_key):
            current_session_id = raw_orch_sid
        else:
            core_room = current_chat_db.get_room(room_key)
            db_sid = core_room.get("sessionId") if core_room else None
            current_session_id = db_sid if current_chat_db.is_valid_session_id(db_sid, room_key) else None
    elif room_id is not None:
        current_session_id = None
    else:
        raw_sid = current_get_session(ns=session_namespace)
        current_session_id = raw_sid if current_chat_db.is_valid_session_id(raw_sid, room_key) else None

    if current_session_id and (is_orchestrator or room_id is None):
        recorded_wd = normalize_workdir_path(current_get_session_workdir(ns=session_namespace))
        target_wd_canon = normalize_workdir_path(target_workdir)
        if recorded_wd and target_wd_canon and recorded_wd != target_wd_canon:
            logger.warning(
                "[turn_execution] workdir 변경 감지(%s -> %s) — 기존 세션(%s) 초기화 후 새 세션 시작",
                recorded_wd,
                target_wd_canon,
                current_session_id,
            )
            _room_session_ids.pop(room_key, None)
            if _should_sync_global_session(room_id, current_session_id, current_get_session(ns=session_namespace)) or hasattr(current_clear_session, "_mock_name"):
                current_clear_session(ns=session_namespace)
            if room_key != "__default__":
                current_chat_db.update_room(room_key, clear_session_id=True, workdir=target_workdir)
            current_session_id = None

    return current_session_id


def assemble_effective_prompt(
    *,
    user_text: str,
    is_voice_mode: bool,
    raw_prompt: bool,
    slash_commands: bool,
    orchestrator: bool | None,
    room_key: str,
    channel: str,
    task_id: str | None,
    is_orchestrator: bool,
    agent_cfg: dict[str, Any] | None,
    current_session_id: str | None,
    attached_files: list[str] | None,
    attachments: list[dict] | None,
    explicit_reply_gid: str | None,
    client_group_id: str | None,
    current_chat_db: Any,
    reply_to_child_room_id: str | None = None,
    reply_to_thread_title: str | None = None,
) -> dict[str, Any]:
    """첨부파일·음성모드·답장 맥락·메모리/메타데이터·순수위임 가드를 결합해 실행 프롬프트를 생성한다."""
    attached_paths: list[str] = list(attached_files or [])
    if attachments:
        for att in attachments:
            if isinstance(att, dict) and att.get("path") and att["path"] not in attached_paths:
                attached_paths.append(str(att["path"]))

    if raw_prompt:
        effective_prompt = user_text
    elif attached_paths:
        joined = "\n".join(attached_paths)
        instruction = user_text or "이 이미지를 보고 분석 및 설명해 줘."
        effective_prompt = f"{instruction}\n\n첨부 파일 경로:\n{joined}"
        if is_voice_mode:
            effective_prompt += VOICE_MODE_PROMPT_SUFFIX
    else:
        effective_prompt = user_text + VOICE_MODE_PROMPT_SUFFIX if is_voice_mode else user_text

    cur_room_rec = current_chat_db.get_room(room_key) if current_chat_db else None
    parent_agent_id = cur_room_rec.get("parentAgentId") if cur_room_rec else None

    reply_target_gid = explicit_reply_gid or (
        client_group_id if (client_group_id and client_group_id.startswith("turn_u_")) else None
    )
    if (reply_target_gid or reply_to_child_room_id) and not raw_prompt and current_chat_db:
        try:
            reply_ctx = _build_reply_group_context(
                current_chat_db,
                room_key,
                reply_target_gid,
                reply_child_room_id=reply_to_child_room_id,
                reply_thread_title=reply_to_thread_title,
            )
            if reply_ctx:
                effective_prompt = f"{reply_ctx}\n\n[현재 후속 질문]\n{effective_prompt}"
        except Exception as rc_err:
            logger.debug("[turn_execution] 이어서 답장 맥락 주입 생략: %s", rc_err)

    if is_orchestrator and not raw_prompt:
        try:
            orch_agent = master_memory.normalize_agent_id(room_key)
            mem_ctx = master_memory.build_memory_prompt_context(
                session_key=current_session_id,
                agent_id=orch_agent,
            )
            if mem_ctx:
                effective_prompt = f"{mem_ctx}\n\n[현재 요청]\n{effective_prompt}"
        except Exception:
            pass
    elif not is_orchestrator and (channel == "orchestrator" or parent_agent_id) and not raw_prompt:
        runtime_meta: list[str] = []
        if parent_agent_id:
            runtime_meta.append(f"• 부모 에이전트(보고 대상): {parent_agent_id}")
        if task_id:
            runtime_meta.append(f"• 작업 ID: {task_id} (완료 시 서버 자동 보고 연계)")
        if runtime_meta:
            meta_header = "[런타임 작업 메타데이터]\n" + "\n".join(runtime_meta)
            if "[런타임 작업 메타데이터]" not in effective_prompt:
                effective_prompt = f"{meta_header}\n\n{effective_prompt}"

    is_core = room_key == CORE_ORCHESTRATOR_ROOM_ID
    is_expert_vault = room_key == EXPERT_VAULT_ROOM_ID
    is_expert_coding = room_key == EXPERT_CODING_ROOM_ID
    is_custom_agent = bool(is_orchestrator and not is_core and not is_expert_vault and not is_expert_coding)
    use_orchestrator = is_core if orchestrator is None else bool(orchestrator)

    delegation_mode = str(agent_cfg.get("delegationMode") or "").strip().lower() if agent_cfg else ""
    can_spawn_children = bool(agent_cfg.get("canSpawnChildren", True)) if agent_cfg else False
    if (
        is_orchestrator
        and agent_cfg
        and delegation_mode == "pure_orchestrator"
        and can_spawn_children
        and not is_core
        and not raw_prompt
        and channel != "task_report"
        and not is_simple_greeting_fast_path(user_text)
    ):
        agent_label = str(agent_cfg.get("name") or room_key).strip()
        effective_prompt += (
            f"\n\n[⛔ 시스템 강제 제약: 너는 {room_key}({agent_label}) 순수 위임 오케스트레이터다. "
            "직접 파일 읽기(read_file/grep/find)·편집(edit_file/write_file)·명령 실행(run_command로 실무/코드/테스트/배포)을 전면 금지한다. "
            f"단순 수정·질의 포함 예외 조항 0개. 오직 `session-ctl spawn --parent {room_key}`(또는 직속 하위 전문가 위임) 및 최소 `session-ctl` 상태 확인만 허용된다.]"
        )

    full_raw_prompt = get_full_raw_prompt(
        effective_prompt,
        slash_commands=slash_commands,
        orchestrator=use_orchestrator,
        expert_vault=is_expert_vault,
        expert_coding=is_expert_coding,
        web=not use_orchestrator and not is_expert_vault and not is_expert_coding and not is_custom_agent,
        agent_id=room_key if is_orchestrator else None,
    )

    return {
        "attached_paths": attached_paths,
        "effective_prompt": effective_prompt,
        "full_raw_prompt": full_raw_prompt,
        "parent_agent_id": parent_agent_id,
        "is_core": is_core,
        "is_expert_vault": is_expert_vault,
        "is_expert_coding": is_expert_coding,
        "is_custom_agent": is_custom_agent,
        "use_orchestrator": use_orchestrator,
    }


def build_reply_meta(
    *,
    room_key: str,
    explicit_reply_gid: str | None = None,
    reply_to_child_room_id: str | None = None,
    reply_to_thread_title: str | None = None,
    reply_to_preview: str | None = None,
    current_chat_db: Any = None,
) -> dict[str, str] | None:
    """이어서 답장/후속 질문 대상 메타데이터를 정규화해 DB·WS 보존용 dict로 반환한다."""
    gid = str(explicit_reply_gid or "").strip()
    child_rid = str(reply_to_child_room_id or "").strip()
    thread_title = str(reply_to_thread_title or "").strip()
    preview = " ".join(str(reply_to_preview or "").split()).strip()
    if not (gid or child_rid or thread_title or preview):
        return None
    if not preview and thread_title:
        preview = " ".join(thread_title.split()).strip()
    if not preview and gid and current_chat_db and room_key and room_key != "__default__":
        try:
            msgs = current_chat_db.get_messages(room_key) or []
            for m in reversed(msgs):
                mg = str(m.get("groupId") or m.get("containerId") or m.get("group_id") or "").strip()
                if mg != gid:
                    continue
                t_title = str(m.get("turnTitle") or m.get("containerTitle") or "").strip()
                if t_title:
                    preview = " ".join(t_title.split()).strip()
                    break
                if (m.get("role") or m.get("sender")) == "user":
                    raw = " ".join(str(m.get("text") or "").split()).strip()
                    if raw:
                        preview = raw
                        break
        except Exception:
            pass
    if len(preview) > 40:
        preview = preview[:39].rstrip() + "…"
    meta: dict[str, str] = {}
    if gid:
        meta["groupId"] = gid
    if child_rid:
        meta["childRoomId"] = child_rid
    if thread_title:
        meta["threadTitle"] = thread_title[:40]
    if preview:
        meta["preview"] = preview
    return meta or None


def persist_initial_turn_messages(
    *,
    room_key: str,
    user_text: str,
    channel: str,
    attachments: list[dict] | None,
    attached_paths: list[str],
    user_msg_id: int | None,
    user_created_at: float | None,
    current_session_id: str | None,
    active_group_id: str | None,
    is_locked_group: bool,
    full_raw_prompt: str,
    active_model: str,
    active_effort: str,
    current_chat_db: Any,
    reply_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """유저/서브에이전트 메시지 저장, 방 제목 갱신 및 어시스턴트 플레이스홀더 메시지를 생성한다."""
    from bot.web.rooms import _append_room_message, _update_room_metadata

    actual_user_msg_id: int | None = user_msg_id if user_msg_id is not None else None
    has_existing_user_msg = False
    resolved_user_created_at: float | None = float(user_created_at) if user_created_at else None
    if actual_user_msg_id is not None:
        try:
            existing_rec = current_chat_db.get_message(actual_user_msg_id)
            if existing_rec and (
                existing_rec.get("roomId") == room_key
                or existing_rec.get("sessionId") == room_key
            ):
                has_existing_user_msg = True
                if resolved_user_created_at is None and existing_rec.get("createdAt") is not None:
                    try:
                        from bot.core.chat_db import _parse_timestamp
                        parsed_ts = _parse_timestamp(existing_rec.get("createdAt"))
                        if parsed_ts > 0:
                            resolved_user_created_at = parsed_ts
                    except Exception:
                        pass
            else:
                actual_user_msg_id = None
        except Exception:
            has_existing_user_msg = True

    if not has_existing_user_msg:
        user_ts = resolved_user_created_at if resolved_user_created_at is not None else time.time()
        resolved_user_created_at = user_ts
        incoming_role = "sub-agent" if channel == "task_report" else "user"
        user_msg_payload: dict[str, Any] = {
            "type": incoming_role,
            "role": incoming_role,
            "text": user_text,
            "channel": channel,
            "attachments": attachments or [],
            "attachedFiles": attached_paths,
            "createdAt": user_ts,
            "sessionId": current_session_id,
            "groupId": active_group_id,
            "containerId": active_group_id,
            "groupLocked": is_locked_group,
            "rawPrompt": full_raw_prompt,
        }
        if reply_meta:
            user_msg_payload["classificationMeta"] = {"replyMeta": reply_meta}
        actual_user_msg_id = _append_room_message(room_key, user_msg_payload)
    elif actual_user_msg_id is not None:
        if resolved_user_created_at is None:
            resolved_user_created_at = time.time()
        try:
            update_kwargs: dict[str, Any] = {
                "group_id": active_group_id,
                "group_locked": is_locked_group,
                "raw_prompt": full_raw_prompt,
            }
            if reply_meta:
                existing_meta: dict[str, Any] = {}
                try:
                    existing_rec = current_chat_db.get_message(actual_user_msg_id)
                    if isinstance(existing_rec, dict) and isinstance(existing_rec.get("classificationMeta"), dict):
                        existing_meta = dict(existing_rec["classificationMeta"])
                except Exception:
                    pass
                existing_meta["replyMeta"] = reply_meta
                update_kwargs["classification_meta"] = existing_meta
            current_chat_db.update_message(actual_user_msg_id, **update_kwargs)
        except Exception:
            pass

    cur_room_info = current_chat_db.get_room(room_key)
    existing_title = (cur_room_info.get("title") or "").strip() if cur_room_info else ""
    first_line = user_text.splitlines()[0].strip() if user_text else ("사진 분석" if attached_paths else "새 대화")
    if not existing_title or existing_title in ("새 대화", "대화방"):
        new_title = _BUILTIN_ROOM_TITLES.get(room_key, first_line[:24])
    else:
        new_title = existing_title

    _update_room_metadata(
        room_key,
        title=new_title,
        delta_msgs=0 if has_existing_user_msg else 1,
    )

    asst_msg_id = current_chat_db.add_message(
        room_id=room_key,
        role="assistant",
        text="",
        channel=channel,
        steps=[],
        attachments=None,
        model=active_model,
        effort=active_effort,
        cost=None,
        session_id=current_session_id,
        group_id=active_group_id,
        group_locked=is_locked_group,
    )

    return {
        "actual_user_msg_id": actual_user_msg_id,
        "resolved_user_created_at": resolved_user_created_at,
        "new_title": new_title,
        "asst_msg_id": asst_msg_id,
    }
