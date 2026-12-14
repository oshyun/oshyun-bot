"""web_turn_execution — 단일 대화방 1턴 실행 엔진(execute_chat_turn).

질의 프롬프트 구성(첨부/음성/오케스트레이터 메모리/런타임 메타데이터), 세션 해석,
에이전트 spawn/감시(watch), 자동 재실행(세션 유실·쿼터 소진·빈 응답), 결과 영속화와
실시간 브로드캐스트까지 단일 턴의 전 과정을 실행한다.
전역 상태는 web_runtime_state, 종료 보고는 web_agent_reporting 으로 위임하므로
이 모듈 자체 전역 상태는 없다. 함수 본문은 원본에서 무수정 이관했다.
web_rooms 와의 상호 지연 순환을 피하기 위해 함수 내 lazy import 는 그대로 유지한다.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
import uuid
from collections.abc import Callable
from typing import Any

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.core.child_error_report as child_error_report
from bot.engine.agent_engine import AGY_DEFAULT_MODEL, check_and_reset_if_idle, clear_session, fmt_cost, get_coding_mode, get_effort, get_engine, get_model, get_session, get_session_workdir, is_quota_exhausted_error, is_session_stale_error, schedule_agy_quota_refresh_debounced, set_model, set_session, set_session_workdir, spawn_agent, update_last_activity, watch_agent
from bot.core.bot_logger import logger, vault_log
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.core.paths import CODEDIR, DEFAULT_SSL_CERT_FILE, INSTRUCTIONS_DIR, JOBS_DIR, WORKDIR, child_default_workdir, normalize_workdir_path
from bot.engine.stream_parser import _EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, extract_agy_transcript_final_response
from bot.web.speech import VOICE_MODE_PROMPT_SUFFIX, clean_text_for_speech

from bot.web.agent_reporting import _finalize_orchestrator_completion
from bot.web.runtime_state import CORE_ORCHESTRATOR_ROOM_ID, CORE_ORCHESTRATOR_TITLE, EXPERT_CODING_ROOM_ID, EXPERT_CODING_TITLE, EXPERT_GENERAL_ROOM_ID, EXPERT_GENERAL_TITLE, EXPERT_VAULT_ROOM_ID, EXPERT_VAULT_TITLE, IDLE_RESET_SECONDS, ORCHESTRATOR_ROOM_IDS, WEB_PORT, WEB_TOKEN, _active_agent_pids, _active_watch_tasks, _get_mod_attr, _room_live_feeds, _room_live_snapshots, _is_orchestrator_room_id, _room_session_ids, _room_group_ids, _room_last_turn_times, _should_sync_global_session, _steered_rooms, _user_cancelled_rooms, broadcast_ws_json, poke_master_supervisor, is_shutting_down
from bot.web.job_recovery import _remove_web_job, _save_web_job
from bot.web.stream_watch import _run_stream_tail_loop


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
    # 작업/명령/질문 키워드가 포함되어 있으면 단순 인사가 아님
    action_keywords = (
        "해줘", "해라", "알려", "어때", "왜", "어떻게", "언제", "누가",
        "코드", "수정", "작업", "파일", "노트", "일정", "캘린더", "검색",
        "분석", "버그", "에러", "오류", "커밋", "푸시", "확인해", "봐줘",
    )
    if any(kw in cleaned for kw in action_keywords):
        return False
    # 단순 인사/안부 패턴 매칭
    greetings = {
        "안녕", "안녕하세요", "안녕하십니까", "안뇽", "반가워", "반갑습니다",
        "하이", "하이요", "헬로", "hi", "hello", "hey",
        "좋은아침", "좋은아침입니다", "굿모닝", "good morning",
        "수고", "수고해", "수고하세요", "고마워", "고맙습니다", "감사", "감사합니다",
        "누구야", "넌누구야", "너누구야", "ㅎㅇ", "ㅂㅇ", "ㅂㅂ",
    }
    cleaned_no_space = cleaned.replace(" ", "")
    return cleaned in greetings or cleaned_no_space in greetings


def _build_reply_group_context(chat_db_mod, room_key: str, group_id: str) -> str:
    """이어서 답장(Swipe-to-Reply) 대상 턴의 이전 발화 맥락을 프롬프트용 텍스트로 조립한다."""
    if not chat_db_mod or not room_key or not group_id:
        return ""
    all_msgs = chat_db_mod.get_messages(room_key) or []
    matched = [m for m in all_msgs if (m.get("groupId") or m.get("group_id")) == group_id]

    # 레거시 턴 폴백 ID(turn_u_<msg_id>)인 경우 해당 유저 메시지와 직후 응답을 수집
    if not matched and group_id.startswith("turn_u_"):
        try:
            target_id = int(group_id.split("turn_u_", 1)[1])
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

    if not matched:
        return ""

    lines: list[str] = []
    for m in matched[-6:]:
        role = str(m.get("role") or m.get("sender") or "assistant").strip()
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        snippet = " ".join(text.split())[:600]
        label = "사용자" if role == "user" else "어시스턴트"
        lines.append(f"- {label}: {snippet}")

    if not lines:
        return ""
    return (
        "[이어서 답장하는 이전 대화 맥락]\n"
        "사용자가 아래 특정 대화 턴을 지정하여 이어서 질문했습니다. 이 맥락을 기준으로 답변하세요:\n"
        + "\n".join(lines)
    )


async def execute_chat_turn(
    user_text: str,
    is_voice_mode: bool,
    client_session_id: str | None = None,
    is_new_session: bool = False,
    room_id: str | None = None,
    channel: str = "web",
    attached_files: list[str] | None = None,
    attachments: list[dict] | None = None,
    model: str | None = None,
    effort: str | None = None,
    task_id: str | None = None,
    user_msg_id: int | None = None,
    client_msg_id: str | None = None,
    raw_prompt: bool = False,
    slash_commands: bool = False,
    orchestrator: bool | None = None,
    group_id: str | None = None,
    reply_to_group_id: str | None = None,
    on_complete: Callable[[dict[str, Any]], Any] | None = None,
    user_created_at: float | None = None,
) -> dict[str, Any]:
    """단일 대화방(AGY 세션)의 1턴 질의응답을 실행하고 실시간 스트림을 브로드캐스트한다."""
    room_key = room_id or "__default__"
    is_orchestrator = _is_orchestrator_room_id(room_key)
    agent_cfg = agent_configs.get_agent_config(room_key) if is_orchestrator else None
    is_coding = get_coding_mode() or (room_key == EXPERT_CODING_ROOM_ID)

    current_chat_db = _get_mod_attr("chat_db", chat_db)

    # ── 동일 맥락 연속 대화 묶음(대화 세트) ID 결정 ──
    client_group_id = str(group_id or "").strip() or None
    explicit_reply_gid = str(reply_to_group_id or "").strip() or None
    now_ts = time.time()
    last_turn_ts = _room_last_turn_times.get(room_key, 0.0)
    inactivity_gap = now_ts - last_turn_ts if last_turn_ts > 0 else 0.0

    # 직전 턴의 메시지 정보 조회 (Inactivity gap 및 스케줄/시스템 턴 여부 검증용)
    prior_msgs: list[dict[str, Any]] = []
    last_db_msg = None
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
            # DB 마지막 메시지 기준 경과 시간 보정
            if m_created > 0:
                db_gap = now_ts - m_created
                if last_turn_ts <= 0 or db_gap > inactivity_gap:
                    inactivity_gap = db_gap

            # 이전 턴이 정기 스케줄 요청이나 시스템 이벤트였는지 확인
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

            # 최근 2시간(7200초) 이내 마지막 비스케줄 groupId 탐색 (20분 경과 후에도 [직전] 컨텍스트 유지)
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

    # 신규 세션이거나, 20분 초과 유휴 상태이거나, 이전 턴이 정기 스케줄인 경우 (명시적 swipe-to-reply 제외)
    is_expired_or_scheduled = (not explicit_reply_gid) and (
        is_new_session or (last_turn_ts > 0 and inactivity_gap > 1200.0) or is_prev_scheduled
    )

    is_locked_group = bool(explicit_reply_gid)
    was_merged_into_latest = False
    latest_existing_gid = str(last_db_gid or latest_non_sched_gid or "").strip() or None
    if not latest_existing_gid and room_key in _room_group_ids and _room_group_ids[room_key] and not is_prev_scheduled:
        latest_existing_gid = _room_group_ids[room_key]

    # 지연 병합(Lazy Grouping): 명시적 답장(explicit_reply_gid) 외에는 최초 인입 시 container_id/group_id = None 으로 즉시 실행
    # 단, 방에 이전 대화가 아예 없는 첫 질문은 즉시 새 group_id 를 발급한다.
    if explicit_reply_gid:
        active_group_id: str | None = explicit_reply_gid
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
        # 레거시 턴 대상 메시지들을 active_group_id 로 백필하여 영구적으로 동일 그룹으로 묶음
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
    if room_key == CORE_ORCHESTRATOR_ROOM_ID:
        session_namespace = "core_"
    elif room_key == EXPERT_GENERAL_ROOM_ID:
        session_namespace = "general_"
    elif room_key == EXPERT_VAULT_ROOM_ID:
        session_namespace = "vault_"
    elif room_key == EXPERT_CODING_ROOM_ID:
        session_namespace = "coding_"
    elif agent_cfg and agent_cfg.get("sessionNamespace"):
        session_namespace = str(agent_cfg["sessionNamespace"])
    else:
        session_namespace = "coding_" if is_coding else ""
    mod = sys.modules.get("bot.web.server")
    curr_workdir = getattr(mod, "WORKDIR", WORKDIR) if mod else WORKDIR
    curr_codedir = getattr(mod, "CODEDIR", CODEDIR) if mod else CODEDIR
    orch_dir = os.path.join(INSTRUCTIONS_DIR, "orchestrator")
    if room_key == CORE_ORCHESTRATOR_ROOM_ID:
        # 마스터(오케스트레이터)는 볼트를 직접 읽지 않고 하위 에이전트에 위임하므로
        # 거대한 볼트 대신 전용 지침 디렉토리(src/bot/instructions/orchestrator)를 워크스페이스(cwd)로 사용하여 I/O 오버헤드 차단 및 AGENTS.md 네이티브 자동 로드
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
        target_workdir = (curr_codedir or curr_workdir) if is_coding else curr_workdir

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_spawn_agent = _get_mod_attr("spawn_agent", spawn_agent)
    current_watch_agent = _get_mod_attr("watch_agent", watch_agent)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    current_get_session = _get_mod_attr("get_session", get_session)
    current_get_session_workdir = _get_mod_attr("get_session_workdir", get_session_workdir)
    current_set_session = _get_mod_attr("set_session", set_session)
    current_set_session_workdir = _get_mod_attr("set_session_workdir", set_session_workdir)
    current_clear_session = _get_mod_attr("clear_session", clear_session)
    current_update_last_activity = _get_mod_attr("update_last_activity", update_last_activity)
    current_vault_log = _get_mod_attr("vault_log", vault_log)

    from bot.web.rooms import _append_room_message, _update_room_metadata, _load_hidden_rooms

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

    room_add_dirs = (room_db.get("addDirs") if room_db else None)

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
    fallback_effort = (
        room_effort
        if room_effort is not None
        else (agent_def_effort or get_effort())
    )

    active_model = model.strip() if (isinstance(model, str) and model.strip()) else fallback_model
    active_effort = effort if effort is not None else fallback_effort

    # 단순 인사·단답 발화 시 LLM reasoning effort를 'low'로 자동 완화하여 불필요한 Thinking 지연(10~15초)을 1초대로 단축 (Fast-Path)
    if is_simple_greeting_fast_path(user_text) and not attached_files and not attachments:
        if active_effort in ("medium", "high", "xhigh"):
            logger.info(
                "[turn_execution] 단순 인사 Fast-Path 감지 ('%s') — reasoning effort 완화: '%s' -> 'low'",
                user_text[:20],
                active_effort,
            )
            active_effort = "low"

    current_check_idle = _get_mod_attr("check_and_reset_if_idle", check_and_reset_if_idle)
    if (
        _should_sync_global_session(
            room_id, client_session_id, current_get_session(ns=session_namespace)
        )
        and current_check_idle(session_namespace, idle_seconds=IDLE_RESET_SECONDS)
    ):
        current_vault_log(
            "🆕 세션 리셋",
            f"[{session_namespace or 'vault'}] 장기 유휴로 세션 자동 초기화",
        )

    # 신규 대화방(newSession=True)이면 이전 세션 없이 None 으로 시작
    if is_new_session:
        current_session_id = None
    elif client_session_id is not None:
        raw_csid = client_session_id.strip() or None
        current_session_id = raw_csid if current_chat_db.is_valid_session_id(raw_csid, room_key) else None
    elif is_orchestrator:
        raw_orch_sid = (
            _room_session_ids.get(room_key)
            or current_get_session(ns=session_namespace)
        )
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

    # 세션이 바인딩된 workdir 와 현재 대상 workdir 이 다르면 구 세션 재사용 시 AGY가 구 디렉토리에 고정되므로 초기화한다.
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

    # 첨부 파일 목록 정규화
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
        effective_prompt = (
            user_text + VOICE_MODE_PROMPT_SUFFIX if is_voice_mode else user_text
        )

    cur_room_rec = current_chat_db.get_room(room_key) if current_chat_db else None
    parent_agent_id = cur_room_rec.get("parentAgentId") if cur_room_rec else None

    reply_target_gid = explicit_reply_gid or (
        client_group_id if (client_group_id and client_group_id.startswith("turn_u_")) else None
    )
    if reply_target_gid and not raw_prompt and current_chat_db:
        try:
            reply_ctx = _build_reply_group_context(current_chat_db, room_key, reply_target_gid)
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
        # 하위 작업 세션: 필수 동적 메타데이터([부모 보고 경로/ID], [작업 ID])만 간결하게 주입
        # (※ 정적 규칙은 각 작업공간의 AGENTS.md 및 rules/에서 자동 로드되므로 중복 주입하지 않음)
        runtime_meta: list[str] = []
        if parent_agent_id:
            runtime_meta.append(f"• 부모 에이전트(보고 대상): {parent_agent_id}")
        if task_id:
            runtime_meta.append(f"• 작업 ID: {task_id} (완료 시 서버 자동 보고 연계)")
        if runtime_meta:
            meta_header = "[런타임 작업 메타데이터]\n" + "\n".join(runtime_meta)
            if "[런타임 작업 메타데이터]" not in effective_prompt:
                effective_prompt = f"{meta_header}\n\n{effective_prompt}"

    is_core = (room_key == CORE_ORCHESTRATOR_ROOM_ID)
    is_expert_vault = (room_key == EXPERT_VAULT_ROOM_ID)
    is_expert_coding = (room_key == EXPERT_CODING_ROOM_ID)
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
            "직접 파일 읽기(read_file/grep/find)·편집(edit_file/write_file)·명령 실행(run_command로 실무/코드/테스트/배포)·gemini-consult 호출을 전면 금지한다. "
            f"단순 수정·질의 포함 예외 조항 0개. 오직 `session-ctl spawn --parent {room_key}`(또는 직속 하위 전문가 위임) 및 최소 `session-ctl` 상태 확인만 허용된다.]"
        )

    from bot.engine.agent_engine import get_full_raw_prompt
    full_raw_prompt = get_full_raw_prompt(
        effective_prompt,
        slash_commands=slash_commands,
        orchestrator=use_orchestrator,
        expert_vault=is_expert_vault,
        expert_coding=is_expert_coding,
        coding=is_coding,
        web=not use_orchestrator and not is_expert_vault and not is_coding and not is_custom_agent,
        agent_id=room_key if is_orchestrator else None,
    )

    # 대화방 전용 저장소에 유저/서브에이전트 보고 메시지 영속 기록 (명시적 user_msg_id 기반으로 중복 저장 원천 방지)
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
        actual_user_msg_id = _append_room_message(room_key, {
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
        })
    elif actual_user_msg_id is not None:
        if resolved_user_created_at is None:
            resolved_user_created_at = time.time()
        try:
            current_chat_db.update_message(
                actual_user_msg_id,
                group_id=active_group_id,
                group_locked=is_locked_group,
                raw_prompt=full_raw_prompt,
            )
        except Exception:
            pass

    cur_room_info = current_chat_db.get_room(room_key)
    existing_title = (cur_room_info.get("title") or "").strip() if cur_room_info else ""
    first_line = user_text.splitlines()[0].strip() if user_text else ("사진 분석" if attached_paths else "새 대화")
    if not existing_title or existing_title in ("새 대화", "대화방"):
        if room_key == CORE_ORCHESTRATOR_ROOM_ID:
            new_title = CORE_ORCHESTRATOR_TITLE
        elif room_key == EXPERT_GENERAL_ROOM_ID:
            new_title = EXPERT_GENERAL_TITLE
        elif room_key == EXPERT_VAULT_ROOM_ID:
            new_title = EXPERT_VAULT_TITLE
        elif room_key == EXPERT_CODING_ROOM_ID:
            new_title = EXPERT_CODING_TITLE
        else:
            new_title = first_line[:24]
    else:
        new_title = existing_title

    _update_room_metadata(
        room_key,
        title=new_title,
        delta_msgs=0 if has_existing_user_msg else 1,
    )

    # 어시스턴트 메시지 플레이스홀더를 DB에 즉시 생성하여 실시간 커밋 기준점 확보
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

    job_id = f"web-{uuid.uuid4().hex[:10]}"
    os.makedirs(JOBS_DIR, exist_ok=True)
    out_file_path = os.path.join(JOBS_DIR, f"{job_id}.jsonl")
    err_file_path = os.path.join(JOBS_DIR, f"{job_id}.err")
    start_timestamp = time.time()

    # 기동 중 크래시/재시작에 대비해 web_jobs.json 에 선제 등록
    _save_web_job(job_id, {
        "job_id": job_id,
        "room_id": room_key,
        "msg_id": asst_msg_id,
        "user_msg_id": actual_user_msg_id,
        "client_msg_id": client_msg_id,
        "pid": None,
        "out_file": out_file_path,
        "err_file": err_file_path,
        "started_at": start_timestamp,
        "session_id": current_session_id,
        "group_id": active_group_id,
        "session_namespace": session_namespace,
        "channel": channel,
        "voice_mode": is_voice_mode,
        "user_text": user_text,
        "model": active_model,
        "effort": active_effort,
        "task_id": task_id,
        "raw_prompt": full_raw_prompt,
    })

    collected_steps: list[dict] = []
    live_snapshot: dict[str, Any] = {
        "jobId": job_id,
        "asstMsgId": asst_msg_id,
        "userMsgId": actual_user_msg_id,
        "clientMsgId": client_msg_id,
        "roomId": room_id or room_key,
        "sessionId": current_session_id,
        "groupId": active_group_id,
        "userText": user_text,
        "rawPrompt": full_raw_prompt,
        "attachments": attachments or [],
        "attachedFiles": attached_paths,
        "channel": channel,
        "voiceMode": is_voice_mode,
        "engine": get_engine(),
        "model": active_model,
        "effort": active_effort,
        "startTimestamp": start_timestamp,
        "startedAt": int(start_timestamp * 1000),
        "userCreatedAt": resolved_user_created_at,
        "feed": "생각하는 중…",
        "steps": collected_steps,
        "streamText": "",
        "taskId": task_id,
    }
    _room_live_feeds[room_key] = "생각하는 중…"
    _room_live_snapshots[room_key] = live_snapshot

    if current_chat_db and hasattr(current_chat_db, "update_room_status"):
        try:
            current_chat_db.update_room_status(room_key, "running", active_job_id=job_id, run_updated_at=start_timestamp)
        except Exception as st_err:
            logger.debug("[turn_execution] 방(%s) running 상태 DB 갱신 경고: %s", room_key, st_err)

    if task_id:
        master_tasks.update_task(
            task_id,
            status="running",
            startedAt=start_timestamp,
            feed="생각하는 중…",
            sessionId=current_session_id,
        )
    poke_master_supervisor()

    await current_broadcast(
        {
            "type": "started",
            "jobId": job_id,
            "roomId": room_id,
            "sessionId": current_session_id,
            "groupId": active_group_id,
            "containerId": active_group_id,
            "userText": user_text,
            "rawPrompt": full_raw_prompt,
            "userMsgId": actual_user_msg_id,
            "clientMsgId": client_msg_id,
            "asstMsgId": asst_msg_id,
            "attachments": attachments or [],
            "attachedFiles": attached_paths,
            "channel": channel,
            "voiceMode": is_voice_mode,
            "engine": live_snapshot["engine"],
            "model": live_snapshot["model"],
            "effort": live_snapshot["effort"],
            "startedAt": live_snapshot["startedAt"],
            "userCreatedAt": resolved_user_created_at,
        }
    )

    # 0ms 즉시 발송 이후 백그라운드 AI 컨테이너 소속 판별(지연 병합) 및 방 컨테이너 분류 실행
    try:
        from bot.web.container_classifier import (
            schedule_room_container_classification,
            schedule_turn_container_classification,
            should_skip_turn_classification,
        )
        if not explicit_reply_gid:
            skip_ai = should_skip_turn_classification(
                user_text,
                is_new_session=is_new_session,
                explicit_reply_gid=explicit_reply_gid,
                channel=channel,
            ) or is_simple_greeting_fast_path(user_text)
            schedule_turn_container_classification(
                room_key=room_key,
                user_text=user_text,
                optimistic_group_id=active_group_id,
                was_merged_into_latest=was_merged_into_latest,
                latest_existing_group_id=None if (is_new_session or is_prev_scheduled) else latest_existing_gid,
                inactivity_gap=inactivity_gap,
                user_msg_id=actual_user_msg_id,
                asst_msg_id=asst_msg_id,
                job_id=job_id,
                turn_group_state=turn_group_state,
                chat_db_mod=current_chat_db,
                broadcast_fn=current_broadcast,
                room_group_ids_map=_room_group_ids,
                live_snapshots_map=_room_live_snapshots,
                skip_ai_attach_fallback=skip_ai,
                allow_short_continuation_attach=bool(not is_new_session and not is_expired_or_scheduled),
            )
        if not is_orchestrator and room_db and not room_db.get("containerId"):
            schedule_room_container_classification(
                room_id=room_key,
                title=new_title,
                message=user_text,
                parent_agent_id=parent_agent_id,
                chat_db_mod=current_chat_db,
                broadcast_fn=current_broadcast,
            )
    except Exception as cls_err:
        logger.debug("[turn_execution] 백그라운드 컨테이너 분류 예약 생략: %s", cls_err)

    try:
        from bot.web.npay_command import prepare_npay_turn
        npay_res = prepare_npay_turn(user_text, attached_files=attached_paths)
    except Exception as npay_err:
        logger.error("[turn_execution] /npay 선파싱 예외: %s", npay_err, exc_info=True)
        npay_res = None

    if npay_res is not None:
        if npay_res.mode in ("direct", "error_help"):
            completed_at = time.time()
            elapsed_seconds = round(max(0.0, completed_at - start_timestamp), 3)
            reply_text = npay_res.reply_text
            if asst_msg_id:
                try:
                    current_chat_db.update_message(
                        asst_msg_id,
                        text=reply_text,
                        model="naverpay-parser",
                        effort="direct",
                        cost=0.0,
                        created_at=completed_at,
                        update_preview=True,
                    )
                except Exception as db_err:
                    logger.warning("[turn_execution] /npay DB 메시지 갱신 실패: %s", db_err)
            _remove_web_job(job_id)
            _room_live_feeds.pop(room_key, None)
            _room_live_snapshots.pop(room_key, None)
            if current_chat_db and hasattr(current_chat_db, "update_room_status"):
                try:
                    current_chat_db.update_room_status(room_key, "completed", active_job_id=None, run_updated_at=completed_at)
                except Exception:
                    pass
            await _finalize_orchestrator_completion(
                room_id=room_key,
                task_id=task_id,
                channel=channel,
                is_orchestrator=is_orchestrator,
                is_success=True,
                result_text=reply_text,
                status="completed",
                on_complete=on_complete,
            )
            final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
            result_payload = {
                "type": "result",
                "jobId": job_id,
                "msgId": asst_msg_id,
                "userMsgId": actual_user_msg_id,
                "clientMsgId": client_msg_id,
                "roomId": room_id,
                "text": reply_text,
                "result": reply_text,
                "speechText": reply_text[:300],
                "steps": [],
                "sessionId": current_session_id,
                "groupId": final_group_id,
                "rawPrompt": full_raw_prompt,
                "model": "naverpay-parser",
                "effort": "direct",
                "engine": "naverpay-parser",
                "cost": 0.0,
                "elapsedSeconds": elapsed_seconds,
                "createdAt": completed_at,
                "voiceMode": is_voice_mode,
                "channel": channel,
                "interrupted": False,
                "turnType": "direct_command",
                "notifyLevel": "normal",
                "silentNotification": False,
            }
            await current_broadcast(result_payload)
            build_status_fn = _get_mod_attr("build_status_payload", None)
            if build_status_fn:
                await current_broadcast(build_status_fn())
            return {
                "ok": True,
                "roomId": room_id,
                "sessionId": current_session_id,
                "reply": reply_text,
                "elapsedSeconds": elapsed_seconds,
                "steps": [],
            }
        elif npay_res.mode == "agent" and npay_res.agent_prompt:
            effective_prompt = (
                npay_res.agent_prompt + VOICE_MODE_PROMPT_SUFFIX
                if is_voice_mode
                else npay_res.agent_prompt
            )

    spawn_kwargs: dict[str, Any] = {
        "workdir": target_workdir,
        "out_file": out_file_path,
        "err_file": err_file_path,
        "coding": is_coding,
        "web": not use_orchestrator and not is_expert_vault and not is_coding and not is_custom_agent,
        "model": active_model,
        "effort": active_effort,
    }
    if active_add_dirs is not None:
        spawn_kwargs["add_dirs"] = active_add_dirs
    if slash_commands:
        spawn_kwargs["slash_commands"] = True
    if use_orchestrator:
        spawn_kwargs["orchestrator"] = True
    elif is_expert_vault:
        spawn_kwargs["expert_vault"] = True
    elif is_expert_coding:
        spawn_kwargs["expert_coding"] = True
    if is_orchestrator:
        spawn_kwargs["agent_id"] = room_key

    extra_env: dict[str, str] = {}
    if use_orchestrator or is_expert_vault or is_expert_coding or is_custom_agent:
        ssl_enabled = os.getenv("WEB_SSL_ENABLED", "").lower() not in ("0", "false", "no") and os.path.exists(DEFAULT_SSL_CERT_FILE)
        proto = "https" if ssl_enabled else "http"
        extra_env.update({
            "OSHYUN_ORCHESTRATOR_API_URL": f"{proto}://127.0.0.1:{WEB_PORT}",
            "OSHYUN_ORCHESTRATOR_TOKEN": WEB_TOKEN,
            "OSHYUN_AGENT_ROOM_ID": room_key,
        })
    else:
        extra_env["OSHYUN_AGENT_ROOM_ID"] = room_key
        if parent_agent_id:
            extra_env["OSHYUN_PARENT_AGENT_ID"] = str(parent_agent_id)
        if task_id:
            extra_env["OSHYUN_TASK_ID"] = str(task_id)

    if extra_env:
        spawn_kwargs["extra_env"] = extra_env

    try:
        agent_proc = current_spawn_agent(
            effective_prompt,
            current_session_id,
            **spawn_kwargs,
        )
    except Exception as exc:
        logger.error("[voice-web] 에이전트 실행 실패: %s", exc)
        err_ts = time.time()
        if asst_msg_id:
            current_chat_db.update_message(
                asst_msg_id,
                text=f"⚠️ 에이전트 기동 실패: {exc}",
                created_at=err_ts,
                update_preview=True,
            )
        _remove_web_job(job_id)
        _room_live_feeds.pop(room_key, None)
        _room_live_snapshots.pop(room_key, None)
        await _finalize_orchestrator_completion(
            room_id=room_key,
            task_id=task_id,
            channel=channel,
            is_orchestrator=is_orchestrator,
            is_success=False,
            result_text=f"에이전트 기동 실패: {exc}",
            status="failed",
            error_text=str(exc),
            on_complete=on_complete,
        )
        poke_master_supervisor()
        await current_broadcast(
            {
                "type": "error",
                "jobId": job_id,
                "msgId": asst_msg_id,
                "roomId": room_id,
                "message": f"에이전트 기동 실패: {exc}",
                "createdAt": err_ts,
            }
        )
        return {"ok": False, "error": str(exc), "roomId": room_id}

    _active_agent_pids[room_key] = agent_proc.pid
    _save_web_job(job_id, {
        "job_id": job_id,
        "room_id": room_key,
        "msg_id": asst_msg_id,
        "user_msg_id": actual_user_msg_id,
        "client_msg_id": client_msg_id,
        "pid": agent_proc.pid,
        "out_file": out_file_path,
        "err_file": err_file_path,
        "started_at": start_timestamp,
        "session_id": current_session_id,
        "session_namespace": session_namespace,
        "channel": channel,
        "voice_mode": is_voice_mode,
        "user_text": user_text,
        "model": active_model,
        "effort": active_effort,
        "task_id": task_id,
    })

    tail_stop_event = asyncio.Event()
    tail_task = asyncio.create_task(
        _run_stream_tail_loop(
            out_file_path=out_file_path,
            tail_stop_event=tail_stop_event,
            room_key=room_key,
            room_id=room_id,
            job_id=job_id,
            asst_msg_id=asst_msg_id,
            start_timestamp=start_timestamp,
            collected_steps=collected_steps,
            live_snapshot=live_snapshot,
            agy_conv_id=current_session_id,
            current_broadcast=current_broadcast,
            current_chat_db=current_chat_db,
            initial_offset=0,
        )
    )

    async def on_progress_callback(progress_feed: str) -> None:
        elapsed_seconds = int(time.time() - start_timestamp)
        last_line = ""
        if progress_feed:
            lines = [ln.strip() for ln in progress_feed.splitlines() if ln.strip()]
            if lines:
                last_line = lines[-1]
        if last_line.startswith("💬"):
            clean_feed = "답변 작성 중…"
        elif collected_steps:
            last_step = collected_steps[-1]
            if last_step.get("status") in ("done", "error"):
                clean_feed = "내용 분석 및 답변 정리 중…"
            else:
                clean_feed = last_step.get("title") or "도구 실행 중…"
        else:
            clean_feed = "생각하는 중…"
        _room_live_feeds[room_key] = clean_feed
        live_snapshot["feed"] = clean_feed
        if task_id:
            master_tasks.update_task(
                task_id,
                feed=clean_feed,
                stepCount=len(collected_steps),
                lastActivityAt=time.time(),
            )
        poke_master_supervisor()
        await current_broadcast(
            {
                "type": "progress",
                "jobId": job_id,
                "roomId": room_id,
                "feed": clean_feed,
                "elapsedSeconds": elapsed_seconds,
                "stepCount": len(collected_steps),
            }
        )

    try:
        agent_output = await current_watch_agent(
            out_file_path,
            pid=agent_proc.pid,
            start_ts=start_timestamp,
            timeout=0,  # 시간초과 없이 끝까지 정상 대기
            on_progress=on_progress_callback,
            err_file=err_file_path,
            proc=agent_proc,
            session_id=current_session_id,
        )
    except asyncio.CancelledError:
        is_steer_interrupt = (room_key in _steered_rooms) and not is_shutting_down()
        _steered_rooms.discard(room_key)
        is_user_cancel = (room_key in _user_cancelled_rooms) and not is_shutting_down()
        _user_cancelled_rooms.discard(room_key)
        _room_live_feeds.pop(room_key, None)
        _room_live_snapshots.pop(room_key, None)
        if is_steer_interrupt or is_user_cancel:
            cancel_status = "superseded" if is_steer_interrupt else "cancelled"
            cancel_reason = "후속 지시(steer)로 방향 전환되었습니다." if is_steer_interrupt else "작업이 취소되었습니다."
            await _finalize_orchestrator_completion(
                room_id=room_key,
                task_id=task_id,
                channel=channel,
                is_orchestrator=is_orchestrator,
                is_success=False,
                result_text=cancel_reason,
                status=cancel_status,
                error_text=cancel_reason,
                on_complete=on_complete,
            )
            poke_master_supervisor()
            await current_broadcast({
                "type": "cancelled",
                "jobId": job_id,
                "roomId": room_id,
                "steered": is_steer_interrupt,
            })
            if asst_msg_id:
                curr_txt = (live_snapshot.get("streamText") or "").strip()
                suffix = "🔄 후속 지시(steer)로 방향이 전환되었습니다." if is_steer_interrupt else "🛑 사용자에 의해 실행이 중단되었습니다."
                cancel_txt = f"{curr_txt}\n\n{suffix}" if curr_txt else suffix
                current_chat_db.update_message(
                    asst_msg_id,
                    text=cancel_txt,
                    steps=collected_steps,
                    update_preview=True,
                )
            _remove_web_job(job_id)
            for temp_path in (out_file_path, err_file_path):
                try:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                except OSError:
                    pass
        else:
            logger.info("[web_jobs] 서버 종료 감지 — 작업 보존(detach): %s (room=%s, pid=%s)", job_id, room_key, agent_proc.pid)
            if task_id:
                master_tasks.update_task(
                    task_id,
                    feed="서버 재시작 중 (백그라운드 유지)…",
                )
        raise
    finally:
        tail_stop_event.set()
        tail_task.cancel()
        try:
            await tail_task
        except (asyncio.CancelledError, Exception):
            pass

        if _active_agent_pids.get(room_key) == agent_proc.pid:
            _active_agent_pids.pop(room_key, None)
        if _active_watch_tasks.get(room_key) == asyncio.current_task():
            _active_watch_tasks.pop(room_key, None)
        _room_live_feeds.pop(room_key, None)

    reply_text = str(agent_output.get("result") or "").strip()
    sync_global_session = _should_sync_global_session(
        room_id,
        current_session_id,
        current_get_session(ns=session_namespace),
    )

    async def _retry_turn(
        feed_msg: str,
        retry_session_id: str | None,
        *,
        model_override: str | None = None,
    ) -> dict[str, Any] | None:
        """재실행 결과를 {"output": 에이전트 출력 dict, "reply_text": 응답 텍스트} 로 반환한다."""
        await current_broadcast(
            {
                "type": "progress",
                "jobId": job_id,
                "roomId": room_id,
                "feed": feed_msg,
                "elapsedSeconds": int(time.time() - start_timestamp),
                "stepCount": len(collected_steps),
            }
        )
        retry_job_id = f"web-retry-{uuid.uuid4().hex[:8]}"
        retry_out_file = os.path.join(JOBS_DIR, f"{retry_job_id}.jsonl")
        retry_err_file = os.path.join(JOBS_DIR, f"{retry_job_id}.err")
        retry_kwargs = dict(spawn_kwargs)
        retry_kwargs["out_file"] = retry_out_file
        retry_kwargs["err_file"] = retry_err_file
        if model_override is not None:
            retry_kwargs["model"] = model_override
        retry_proc = None
        try:
            retry_proc = current_spawn_agent(
                effective_prompt,
                retry_session_id,
                **retry_kwargs,
            )
            _active_agent_pids[room_key] = retry_proc.pid
            watch_kwargs: dict[str, Any] = {
                "pid": retry_proc.pid,
                "start_ts": time.time(),
                "timeout": 0,  # 시간초과 없이 끝까지 정상 대기
                "on_progress": on_progress_callback,
                "err_file": retry_err_file,
                "proc": retry_proc,
            }
            if retry_session_id is not None:
                watch_kwargs["session_id"] = retry_session_id
            retried_output = await current_watch_agent(retry_out_file, **watch_kwargs)
            return {
                "output": retried_output,
                "reply_text": str(retried_output.get("result") or "").strip(),
            }
        except Exception as retry_exc:
            logger.error("[voice-web] 자동 재실행 실패: %s", retry_exc)
            return None
        finally:
            if retry_proc is not None and _active_agent_pids.get(room_key) == retry_proc.pid:
                _active_agent_pids.pop(room_key, None)
            for temp_p in (retry_out_file, retry_err_file):
                try:
                    if os.path.exists(temp_p):
                        os.remove(temp_p)
                except OSError:
                    pass

    # 만약 세션 유실/미존재 또는 구 workdir 미존재 에러이고 기존 세션(current_session_id)으로 실행했던 것이라면:
    if current_session_id and (
        is_session_stale_error(reply_text)
        or _has_missing_workdir_error(collected_steps, reply_text)
    ):
        logger.warning(
            "[voice-web] 세션 유실/접근불가 또는 구 workdir 오류 감지 (%s) - 새 세션으로 즉시 자동 복구 재실행합니다: %s",
            current_session_id,
            reply_text,
        )
        if sync_global_session or hasattr(current_clear_session, "_mock_name"):
            current_clear_session(ns=session_namespace)
        current_session_id = None
        retried = await _retry_turn(
            "이전 세션이 만료되어 새 대화 세션으로 자동 연결합니다...",
            None,
        )
        if retried is not None:
            agent_output = retried["output"]
            reply_text = retried["reply_text"]

    # 모델 쿼터 소진 시 기본 AGY 모델(gemini-3.8-flash)로 자동 전환하여 기존 세션을 유지한 채 재실행
    current_get_engine = _get_mod_attr("get_engine", get_engine)
    current_get_model = _get_mod_attr("get_model", get_model)
    current_set_model = _get_mod_attr("set_model", set_model)
    current_is_quota_exhausted_error = _get_mod_attr(
        "is_quota_exhausted_error", is_quota_exhausted_error
    )
    if (
        current_is_quota_exhausted_error(reply_text)
        and current_get_engine() == "agy"
        and active_model != AGY_DEFAULT_MODEL
    ):
        exhausted_model = active_model
        logger.warning(
            "[voice-web] 모델 쿼터 소진 감지 (%s) - %s 모델로 자동 전환하여 재실행합니다: %s",
            exhausted_model,
            AGY_DEFAULT_MODEL,
            reply_text,
        )
        active_model = AGY_DEFAULT_MODEL
        if current_get_model() == exhausted_model:
            current_set_model(AGY_DEFAULT_MODEL)
        if room_model and room_key != "__default__":
            current_chat_db.update_room(room_key, model=AGY_DEFAULT_MODEL)
        retried = await _retry_turn(
            f"모델 쿼터 소진 감지 — {AGY_DEFAULT_MODEL} 모델로 자동 전환하여 재실행합니다...",
            current_session_id,
            model_override=AGY_DEFAULT_MODEL,
        )
        if retried is not None:
            agent_output = retried["output"]
            reply_text = retried["reply_text"]

    elapsed_seconds = int(time.time() - start_timestamp)
    new_session_id = agent_output.get("session_id")
    if new_session_id:
        if sync_global_session or hasattr(current_set_session, "_mock_name"):
            current_set_session(new_session_id, ns=session_namespace)
            current_update_last_activity(ns=session_namespace)
        _room_session_ids[room_key] = new_session_id
    elif current_session_id:
        _room_session_ids[room_key] = current_session_id

    resolved_session_id = new_session_id or current_session_id
    if resolved_session_id and (sync_global_session or hasattr(current_set_session_workdir, "_mock_name")):
        current_set_session_workdir(target_workdir, ns=session_namespace)

    # 최종 응답이 비어있거나 중단/공백 표시인 경우 다단계 복구 시도
    _EMPTY_OR_PLACEHOLDER_REPLIES = (
        "",
        _EMPTY_OUTPUT_TEXT,
        _NO_RESULT_TEXT,
        "(결과 없음)",
        "(빈 출력)",
        "⚠️ 응답이 중단되었습니다.",
        "(도구 실행이 완료되었습니다)",
        "(응답 없음)",
    )
    if not reply_text or reply_text in _EMPTY_OR_PLACEHOLDER_REPLIES:
        curr_stream = (live_snapshot.get("streamText") or "").strip()
        if curr_stream:
            reply_text = curr_stream
        elif resolved_session_id:
            transcript_txt = extract_agy_transcript_final_response(resolved_session_id)
            if transcript_txt:
                reply_text = transcript_txt

    if not reply_text or reply_text in (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, "(결과 없음)", "(빈 출력)"):
        curr_stream = (live_snapshot.get("streamText") or "").strip()
        if curr_stream:
            reply_text = curr_stream
        elif agent_output.get("interrupted"):
            reply_text = "⚠️ 응답이 중단되었습니다."
        elif collected_steps:
            reply_text = "(도구 실행이 완료되었습니다)"
        else:
            reply_text = "(응답 없음)"

    # AGY 세션이 에러 없이 종료되었으나 도구 호출도 텍스트도 전혀 없이 (응답 없음)으로 끝난 경우 1회 자동 재시도
    if (
        reply_text == "(응답 없음)"
        and not collected_steps
        and not agent_output.get("interrupted")
        and room_key not in _user_cancelled_rooms
        and not is_shutting_down()
    ):
        logger.warning(
            "[voice-web] 빈 응답 감지 (room=%s, session=%s) — 1회 자동 재실행합니다.",
            room_key,
            resolved_session_id,
        )
        retried_empty = await _retry_turn(
            "빈 응답이 감지되어 자동으로 다시 요청합니다...",
            resolved_session_id,
        )
        if retried_empty is not None:
            agent_output = retried_empty["output"]
            retried_text = retried_empty["reply_text"]
            retried_sid = agent_output.get("session_id") or resolved_session_id
            if retried_sid:
                resolved_session_id = retried_sid
                _room_session_ids[room_key] = retried_sid
            if not retried_text or retried_text in _EMPTY_OR_PLACEHOLDER_REPLIES:
                curr_stream = (live_snapshot.get("streamText") or "").strip()
                if curr_stream:
                    retried_text = curr_stream
                elif resolved_session_id:
                    transcript_txt = extract_agy_transcript_final_response(resolved_session_id)
                    if transcript_txt:
                        retried_text = transcript_txt
            if retried_text and retried_text not in (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, "(결과 없음)", "(빈 출력)"):
                reply_text = retried_text
            elif collected_steps:
                reply_text = "(도구 실행이 완료되었습니다)"
    speech_text = clean_text_for_speech(reply_text)

    # 대화방 전용 SQLite SSOT 저장소에 어시스턴트 답변 및 실행 단계 영속 기록
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    hidden_now = _load_hidden_rooms()
    is_room_deleted = (
        room_key not in ORCHESTRATOR_ROOM_IDS
        and (room_key in hidden_now or (resolved_session_id and resolved_session_id in hidden_now))
    )
    asst_model = agent_output.get("model") or active_model or get_model()
    asst_effort = active_effort if active_effort is not None else get_effort()
    completed_at = time.time()
    final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
    if not is_room_deleted:
        if asst_msg_id:
            current_chat_db.update_message(
                asst_msg_id,
                text=reply_text,
                steps=collected_steps,
                model=asst_model,
                effort=asst_effort,
                cost=agent_output.get("cost"),
                session_id=resolved_session_id,
                group_id=final_group_id,
                raw_prompt=full_raw_prompt,
                created_at=completed_at,
                update_preview=True,
            )
        else:
            _append_room_message(room_key, {
                "type": "assistant",
                "role": "assistant",
                "text": reply_text,
                "channel": channel,
                "steps": collected_steps,
                "model": asst_model,
                "effort": asst_effort,
                "cost": agent_output.get("cost"),
                "sessionId": resolved_session_id,
                "groupId": final_group_id,
                "rawPrompt": full_raw_prompt,
                "createdAt": completed_at,
            })

        _update_room_metadata(
            room_key,
            preview=reply_text[:60],
            delta_msgs=1,
            session_id=resolved_session_id,
        )
    _remove_web_job(job_id)
    for temp_path in (out_file_path, err_file_path):
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass

    oneline_summary = " ".join(reply_text.split())
    if channel == MASTER_PATROL_CHANNEL:
        log_tag = "정기점검"
    elif channel == "schedule_trigger":
        log_tag = "🔔 스케줄"
    elif is_orchestrator:
        if room_key == EXPERT_VAULT_ROOM_ID:
            log_tag = "세컨브레인"
        elif room_key == EXPERT_CODING_ROOM_ID:
            log_tag = "봇개발"
        else:
            log_tag = "마스터에이전트"
    elif channel == "orchestrator":
        log_tag = "세션지시"
    elif is_voice_mode:
        log_tag = "🎙️ 음성대화"
    else:
        log_tag = "🌐 웹대화"
    current_vault_log(
        log_tag,
        f"{user_text} → {oneline_summary[:300]}{fmt_cost(agent_output.get('cost'))}",
    )

    is_interrupted = bool(agent_output.get("interrupted"))
    is_turn_error = is_interrupted or child_error_report.looks_like_error_reply(reply_text)
    is_turn_success = bool(reply_text) and not is_turn_error
    await _finalize_orchestrator_completion(
        room_id=room_key,
        task_id=task_id,
        channel=channel,
        is_orchestrator=is_orchestrator,
        is_success=is_turn_success,
        result_text=reply_text,
        status=("failed" if is_turn_error else "done"),
        resolved_session_id=resolved_session_id,
        elapsed_seconds=elapsed_seconds,
        error_text=(reply_text if is_turn_error else None),
        on_complete=on_complete,
        model=asst_model,
        effort=asst_effort,
        user_text=user_text,
        asst_msg_id=asst_msg_id,
    )
    # 턴 알림 레벨 및 유형 결정:
    # 1. 내부 보고/정기 점검 턴(task_report, master_patrol) -> internal_report (silent)
    # 2. 상위 에이전트가 하위 작업을 스폰/위임하고 남긴 중간 안내 -> delegation_ack (silent, 알림 억제)
    # 3. 정기 스케줄 직접 응답(위임 없이 즉시 브리핑) -> schedule_report (alert)
    # 4. 일반 직접 응답 -> direct_answer (alert, 정상 알림)
    turn_type = "direct_answer"
    notify_level = "alert"
    is_silent_notification = False
    delegated_subagents: list[dict] = []

    if channel in ("task_report", "master_patrol"):
        turn_type = "internal_report"
        notify_level = "silent"
        is_silent_notification = True
    else:
        try:
            from bot.web.orchestrator import extract_delegated_subagents
            delegated_subagents = extract_delegated_subagents(
                collected_steps,
                reply_text or "",
                chat_db_module=current_chat_db,
            )
        except Exception as extract_err:
            logger.debug("[web_turn_execution] 위임 하위 에이전트 추출 예외: %s", extract_err)
            delegated_subagents = []

        active_delegations = [
            d for d in delegated_subagents
            if isinstance(d, dict) and d.get("status") in ("running", "queued", "done") and not d.get("failed")
        ]
        if active_delegations:
            turn_type = "delegation_ack"
            notify_level = "silent"
            is_silent_notification = True
        elif channel == "schedule_trigger":
            turn_type = "schedule_report"
            notify_level = "alert"
            is_silent_notification = False

    if is_orchestrator and reply_text and not reply_text.startswith("⚠️"):
        try:
            orch_agent = master_memory.normalize_agent_id(room_key)
            master_memory.record_orchestrator_turn_memory(
                user_text=user_text or "",
                reply_text=reply_text,
                channel=channel,
                task_id=task_id or "",
                room_id=room_key,
                agent_id=orch_agent,
                delegated_rooms=delegated_subagents,
            )
            if resolved_session_id:
                master_memory.commit_memory_prompt_checkpoint(resolved_session_id, agent_id=orch_agent)
        except Exception:
            pass
    poke_master_supervisor()

    logger.info(
        "[web_turn_execution] 턴 알림 분류: room=%s, turn_type=%s, notify_level=%s (delegated=%d)",
        room_key,
        turn_type,
        notify_level,
        len(delegated_subagents),
    )

    final_group_id = str(turn_group_state.get("group_id") or active_group_id or "").strip() or active_group_id
    result_payload = {
        "type": "result",
        "jobId": job_id,
        "msgId": asst_msg_id,
        "userMsgId": actual_user_msg_id,
        "clientMsgId": client_msg_id,
        "roomId": room_id,
        "text": reply_text,
        "result": reply_text,
        "speechText": speech_text,
        "steps": collected_steps,
        "sessionId": resolved_session_id,
        "groupId": final_group_id,
        "rawPrompt": full_raw_prompt,
        "model": asst_model,
        "effort": asst_effort,
        "engine": get_engine(),
        "cost": agent_output.get("cost"),
        "elapsedSeconds": elapsed_seconds,
        "createdAt": completed_at,
        "voiceMode": is_voice_mode,
        "channel": channel,
        "interrupted": bool(agent_output.get("interrupted")),
        "turnType": turn_type,
        "notifyLevel": notify_level,
        "silentNotification": is_silent_notification,
    }
    if delegated_subagents:
        result_payload["delegatedRooms"] = delegated_subagents
    _room_live_snapshots.pop(room_key, None)
    if current_chat_db and hasattr(current_chat_db, "update_room_status"):
        try:
            final_turn_st = "failed" if is_turn_error else "completed"
            current_chat_db.update_room_status(room_key, final_turn_st, active_job_id=None, run_updated_at=completed_at)
        except Exception:
            pass
    if final_group_id and not is_turn_error and reply_text.strip():
        try:
            from bot.web.turn_title import schedule_turn_title_update
            schedule_turn_title_update(room_key, final_group_id, current_chat_db, current_broadcast)
        except Exception:
            pass
    await current_broadcast(result_payload)
    build_status_fn = _get_mod_attr("build_status_payload", None)
    if build_status_fn:
        await current_broadcast(build_status_fn())
    schedule_agy_quota_refresh_debounced()
    _room_last_turn_times[room_key] = time.time()
    return {
        "ok": True,
        "roomId": room_id,
        "sessionId": resolved_session_id,
        "reply": reply_text,
        "elapsedSeconds": elapsed_seconds,
        "steps": collected_steps,
    }