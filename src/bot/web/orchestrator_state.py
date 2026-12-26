"""orchestrator_state — 오케스트레이터 핵심 상수, 슈퍼바이저 호스트, 방 수명주기·초기화 및 상태 기록."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
from bot.core.bot_logger import logger, vault_log
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import AGY_BRAIN_DIR, MASTER_STATE_FILE
from bot.engine.agent_engine import clear_session, get_session
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL, build_graph as build_master_graph
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor

CORE_ORCHESTRATOR_ROOM_ID = "__core__"
CORE_ORCHESTRATOR_TITLE = "마스터 에이전트"
EXPERT_GENERAL_ROOM_ID = "__expert_general__"
EXPERT_GENERAL_TITLE = "일반 대화"
EXPERT_VAULT_ROOM_ID = "__expert_vault__"
EXPERT_VAULT_TITLE = "세컨브레인 에이전트"
EXPERT_CODING_ROOM_ID = "__expert_coding__"
EXPERT_CODING_TITLE = "봇개발 에이전트"
ORCHESTRATOR_ROOM_IDS = (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
)
_master_state_lock = threading.Lock()
_bg_skill_tasks: set[asyncio.Task[Any]] = set()


async def parse_json_dict(request: web.Request, *, allow_empty: bool = False) -> tuple[dict[str, Any] | None, web.Response | None]:
    """요청 본문을 JSON dict로 파싱하고, 실패 시 표준 400 응답을 반환한다."""
    try:
        payload = await request.json()
    except Exception:
        if allow_empty:
            return {}, None
        return None, web.json_response({"ok": False, "error": "유효하지 않은 JSON 요청입니다."}, status=400)
    if not isinstance(payload, dict):
        if allow_empty:
            return {}, None
        return None, web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)
    return payload, None


def _all_orchestrator_room_ids() -> tuple[str, ...]:
    """등록된 전체 오케스트레이터(마스터·전문가·커스텀) 방 ID 튜플을 반환한다."""
    try:
        return agent_configs.get_orchestrator_room_ids()
    except Exception:
        return ORCHESTRATOR_ROOM_IDS


def _is_orchestrator_room_id(room_id: str | None) -> bool:
    """주어진 room_id가 오케스트레이터 또는 전문가 에이전트 방인지 판별한다."""
    if not room_id:
        return False
    clean = str(room_id).strip()
    return clean in ORCHESTRATOR_ROOM_IDS or clean in _all_orchestrator_room_ids()


class _WebServerSupervisorHost:
    """MasterSupervisor 와 web_server 내부 상태를 잇는 어댑터."""

    def snapshot(self) -> dict[str, Any]:
        from bot.web.rooms import _load_chat_rooms_index
        from bot.web.runtime_state import build_active_runs_payload
        load_index_fn = _get_mod_attr("_load_chat_rooms_index", _load_chat_rooms_index)
        build_payload_fn = _get_mod_attr("build_active_runs_payload", build_active_runs_payload)
        return {
            "rooms": load_index_fn(),
            "liveRuns": build_payload_fn(),
        }

    def core_busy(self) -> bool:
        from bot.web.runtime_state import _active_watch_tasks, _active_agent_pids, _room_queues
        task = _active_watch_tasks.get(CORE_ORCHESTRATOR_ROOM_ID)
        is_running = (task is not None and not task.done()) or (CORE_ORCHESTRATOR_ROOM_ID in _active_agent_pids)
        q = _room_queues.get(CORE_ORCHESTRATOR_ROOM_ID)
        has_queue = q is not None and not q.empty()
        return is_running or has_queue

    async def enqueue_patrol(self, prompt: str) -> asyncio.Future:
        from bot.web.room_queue import enqueue_room_turn
        from bot.web.runtime_state import _room_session_ids
        enqueue_fn = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        await enqueue_fn(
            room_id=CORE_ORCHESTRATOR_ROOM_ID,
            user_text=prompt,
            is_voice_mode=False,
            client_session_id=_room_session_ids.get(CORE_ORCHESTRATOR_ROOM_ID) or get_session(ns="core_"),
            is_new_session=False,
            channel=MASTER_PATROL_CHANNEL,
            result_future=fut,
        )
        return fut

    async def broadcast(self, message: dict) -> None:
        from bot.web.runtime_state import broadcast_ws_json
        broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
        await broadcast_fn(message)

    async def notify_task(self, task: dict) -> None:
        from bot.web.agent_reporting import _notify_master_agent
        notify_fn = _get_mod_attr("_notify_master_agent", _notify_master_agent)
        ok = task.get("status") == "done"
        text = (task.get("resultPreview") if ok else task.get("error")) or task.get("status") or ""
        await notify_fn(str(task.get("roomId") or ""), task["id"], str(text), is_success=ok)

    def latest_reply(self, room_id: str | None, since_ts: float) -> str | None:
        if not room_id:
            return None
        current_chat_db = _get_mod_attr("chat_db", chat_db)
        try:
            from bot.web.rooms import _normalize_room_ts

            msgs: list[dict[str, Any]] = []
            if hasattr(current_chat_db, "get_messages_page"):
                page = current_chat_db.get_messages_page(room_id, limit=20)
                if isinstance(page, dict) and isinstance(page.get("messages"), list):
                    msgs = page["messages"]
            if not msgs and hasattr(current_chat_db, "get_messages"):
                raw_msgs = current_chat_db.get_messages(room_id)
                if isinstance(raw_msgs, list):
                    msgs = raw_msgs

            min_ts = float(since_ts or 0)
            for m in reversed(msgs):
                if not isinstance(m, dict):
                    continue
                if m.get("role") != "assistant" or not m.get("text"):
                    continue
                if min_ts > 0:
                    msg_ts = _normalize_room_ts(m.get("createdAt"))
                    if msg_ts < min_ts:
                        continue
                return str(m["text"])
        except Exception:
            pass
        return None


def _format_updated_at(ts: Any) -> str:
    """타임스탬프를 `YYYY-MM-DD HH:MM` 포맷 문자열로 변환한다."""
    from bot.web.rooms import _normalize_room_ts
    norm = _normalize_room_ts(ts)
    if norm <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(norm))


def _is_room_currently_running(room_id: str, session_id: str | None = None) -> tuple[bool, int, str]:
    """해당 방(또는 세션 ID)이 현재 실행 중인지, 대기열 수, 실시간 피드 문자열을 반환한다."""
    from bot.web.runtime_state import _active_watch_tasks, _active_agent_pids, _room_queues, _room_live_feeds
    keys = [k for k in (room_id, session_id) if k]
    for k in keys:
        t = _active_watch_tasks.get(k)
        q = _room_queues.get(k)
        q_size = q.qsize() if q is not None else 0
        is_run = (t is not None and not t.done()) or (k in _active_agent_pids)
        if is_run or q_size > 0:
            return is_run, q_size, _room_live_feeds.get(k, "실행 중…")
    return False, 0, ""


def _get_master_state_file() -> str:
    """테스트 패치 호환성을 보장하면서 master_state.json 경로를 반환한다."""
    from bot.core.paths import MASTER_STATE_FILE as _DEFAULT_STATE_FILE

    if MASTER_STATE_FILE != _DEFAULT_STATE_FILE:
        return MASTER_STATE_FILE
    return _get_mod_attr("MASTER_STATE_FILE", MASTER_STATE_FILE)


def _record_master_state_event(event_record: dict[str, Any]) -> None:
    """래퍼 콜백 이벤트를 `master_state.json` 에 원자적으로 영속 기록한다."""
    state_file = _get_master_state_file()
    task_id = str(event_record.get("task_id") or "")
    with _master_state_lock:
        data = read_json(state_file, {}, expect_type=dict)
        if not isinstance(data.get("tasks"), dict):
            data["tasks"] = {}
        if not isinstance(data.get("events"), list):
            data["events"] = []
        data["tasks"][task_id] = event_record
        data["events"] = (data["events"] + [event_record])[-100:]
        write_json_atomic(state_file, data)


def ensure_orchestrator_room(
    room_id: str,
    current_chat_db: Any = None,
    *,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    """총괄 에이전트 및 전문가/커스텀 에이전트 대화방이 chat_db 에 항상 존재하도록 보장한다."""
    db = current_chat_db or _get_mod_attr("chat_db", chat_db)
    clean_rid = str(room_id or "").strip()
    cfg = agent_configs.get_agent_config(clean_rid)
    builtin_titles = {
        EXPERT_GENERAL_ROOM_ID: EXPERT_GENERAL_TITLE,
        EXPERT_VAULT_ROOM_ID: EXPERT_VAULT_TITLE,
        EXPERT_CODING_ROOM_ID: EXPERT_CODING_TITLE,
    }
    if cfg:
        title = str(cfg.get("title") or cfg.get("name") or clean_rid)
        rid = str(cfg["id"])
        workdir = str(cfg.get("workdir") or "").strip() or None
        eff_model = model if model is not None else cfg.get("model")
        eff_effort = effort if effort is not None else cfg.get("effort")
    elif clean_rid in builtin_titles:
        title = builtin_titles[clean_rid]
        rid = clean_rid
        workdir = None
        eff_model, eff_effort = model, effort
    else:
        title = CORE_ORCHESTRATOR_TITLE
        rid = CORE_ORCHESTRATOR_ROOM_ID
        workdir = None
        eff_model, eff_effort = model, effort
    return db.get_or_create_room(
        rid,
        session_id=None,
        title=title,
        channel="web",
        model=eff_model,
        effort=eff_effort,
        workdir=workdir,
    )


def ensure_core_orchestrator_room(
    current_chat_db: Any = None,
    *,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    """총괄 에이전트(`__core__`) 대화방이 chat_db 에 항상 존재하도록 보장한다."""
    return ensure_orchestrator_room(CORE_ORCHESTRATOR_ROOM_ID, current_chat_db, model=model, effort=effort)


def _resolve_agent_reset_meta(target_rid: str) -> tuple[str, str, str]:
    """대상 오케스트레이터 방 ID에 대한 (session_ns, memory_agent_id, display_name)을 해석한다."""
    cfg = agent_configs.get_agent_config(target_rid)
    builtin_map = {
        EXPERT_GENERAL_ROOM_ID: ("general_", "general", "일반 대화"),
        EXPERT_VAULT_ROOM_ID: ("vault_", "vault", "세컨브레인"),
        EXPERT_CODING_ROOM_ID: ("coding_", "coding", "봇개발"),
        CORE_ORCHESTRATOR_ROOM_ID: ("core_", "master", "총괄"),
    }
    if target_rid in builtin_map:
        ns, agent_id, default_name = builtin_map[target_rid]
        return ns, agent_id, (cfg.get("name") if cfg else None) or default_name
    ns = str((cfg or {}).get("sessionNamespace") or f"{target_rid.strip('_')}_")
    agent_id = str((cfg or {}).get("memoryScope") or f"custom_{target_rid.strip('_')}")
    agent_name = str((cfg or {}).get("name") or target_rid)
    return ns, agent_id, agent_name


def _cleanup_agent_sessions_and_jobs(target_rid: str, ns: str, old_sids: list[str]) -> None:
    """초기화 대상 에이전트의 실행 중인 잡, 세션 맵, CLI 세션 파일을 정리한다."""
    from bot.engine.agent_engine import kill_job
    from bot.engine.engine_settings import delete_session_files
    from bot.web.job_recovery import _load_web_jobs, _remove_web_job
    from bot.web.room_queue import cancel_active_run
    from bot.web.runtime_state import _room_session_ids

    cancel_run_fn = _get_mod_attr("cancel_active_run", cancel_active_run)
    load_jobs_fn = _get_mod_attr("_load_web_jobs", _load_web_jobs)
    remove_job_fn = _get_mod_attr("_remove_web_job", _remove_web_job)
    kill_job_fn = _get_mod_attr("kill_job", kill_job)
    clear_session_fn = _get_mod_attr("clear_session", clear_session)

    mod = sys.modules.get("bot.web.server")
    ws_session_map = getattr(mod, "_room_session_ids", None) if mod else None

    if cancel_run_fn:
        cancel_run_fn(target_rid)

    _room_session_ids.pop(target_rid, None)
    if isinstance(ws_session_map, dict):
        ws_session_map.pop(target_rid, None)

    if load_jobs_fn and remove_job_fn:
        try:
            jobs_data = load_jobs_fn()
        except Exception:
            jobs_data = {}
        old_sid_set = set(old_sids)
        for jid, jrec in list(jobs_data.items()):
            if not isinstance(jrec, dict):
                continue
            j_rid = str(jrec.get("room_id") or "").strip()
            j_sid = str(jrec.get("session_id") or "").strip()
            if j_rid == target_rid or (j_sid and j_sid in old_sid_set):
                j_pid = jrec.get("pid")
                if j_pid and kill_job_fn:
                    kill_job_fn(j_pid)
                remove_job_fn(jid)

    clear_session_fn(ns=ns)
    for sid in old_sids:
        try:
            delete_session_files(sid)
        except Exception:
            pass


def _apply_reset_memory_and_graph(
    target_rid: str,
    agent_id: str,
    agent_name: str,
    mode: str,
    clear_done_tasks: bool,
    supervisor: Any,
) -> tuple[dict[str, Any], int, dict[str, Any]]:
    """초기화 시 4계층 메모리 정책 적용, 완료 태스크 정리, 그래프 스냅샷 생성을 수행한다."""
    vault_log_fn = _get_mod_attr("vault_log", vault_log)

    if mode == "cascade":
        memory_snap = master_memory.demote_tier("hot", agent_id=agent_id)
    elif mode == "clear":
        memory_snap = master_memory.clear_memory("all", agent_id=agent_id)
    else:
        memory_snap = master_memory.get_memory_snapshot(limit_per_tier=25, agent_id=agent_id)

    cleared_tasks = (
        master_tasks.clear_terminal_tasks()
        if (clear_done_tasks and target_rid == CORE_ORCHESTRATOR_ROOM_ID)
        else 0
    )
    vault_log_fn(
        f"🧹 {agent_name} 초기화",
        f"[{agent_name} 에이전트] 대화 초기화 완료 (memoryMode={mode}, clearedTasks={cleared_tasks})",
    )

    if target_rid == CORE_ORCHESTRATOR_ROOM_ID and supervisor is not None:
        supervisor.poke()
        try:
            snap = supervisor.host.snapshot()
            graph = build_master_graph(
                rooms=snap.get("rooms") or [],
                live_runs=snap.get("liveRuns") or [],
                tasks=master_tasks.list_tasks(include_closed=True, limit=100),
                patrol=master_tasks.get_patrol_state(),
                now=time.time(),
            )
        except Exception:
            graph = {"memory": memory_snap}
    else:
        graph = {"memory": memory_snap}

    return memory_snap, cleared_tasks, graph


async def reset_core_orchestrator_state(
    *,
    target_room_id: str = CORE_ORCHESTRATOR_ROOM_ID,
    memory_mode: str = "keep",
    clear_done_tasks: bool = False,
) -> dict[str, Any]:
    """마스터 에이전트(`__core__`) 또는 전문가/커스텀 에이전트 대화·세션을 초기화하고 4계층 메모리 정리 정책을 적용한다."""
    target_rid = str(target_room_id or CORE_ORCHESTRATOR_ROOM_ID).strip()
    if not _is_orchestrator_room_id(target_rid):
        target_rid = CORE_ORCHESTRATOR_ROOM_ID

    ns, agent_id, agent_name = _resolve_agent_reset_meta(target_rid)

    mode = str(memory_mode or "keep").strip().lower()
    if mode == "none":
        mode = "keep"
    if mode not in ("cascade", "clear", "keep"):
        raise ValueError(f"지원하지 않는 memoryMode 입니다: {memory_mode}")

    from bot.web.runtime_state import _room_session_ids, broadcast_ws_json

    current_chat_db = _get_mod_attr("chat_db", chat_db)
    broadcast_fn = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    supervisor = get_master_supervisor()

    try:
        old_row = current_chat_db.get_room(target_rid)
    except Exception:
        old_row = None

    old_model = (old_row or {}).get("model")
    old_effort = (old_row or {}).get("effort")

    mod = sys.modules.get("bot.web.server")
    ws_session_map = getattr(mod, "_room_session_ids", None) if mod else None
    old_sids: list[str] = []
    for cand in (
        (old_row or {}).get("sessionId"),
        _room_session_ids.get(target_rid),
        ws_session_map.get(target_rid) if isinstance(ws_session_map, dict) else None,
        get_session(ns=ns),
    ):
        sid = str(cand or "").strip()
        if sid and sid not in old_sids:
            old_sids.append(sid)

    _cleanup_agent_sessions_and_jobs(target_rid, ns, old_sids)

    try:
        if hasattr(current_chat_db, "clear_room_messages"):
            current_chat_db.clear_room_messages(target_rid)
        else:
            current_chat_db.delete_room(target_rid, hard_delete=True)
    except Exception as exc:
        logger.warning("[orchestrator] %s 초기화 중 DB 처리 실패: %s", target_rid, exc)
    room_row = ensure_orchestrator_room(target_rid, current_chat_db, model=old_model, effort=old_effort)

    memory_snap, cleared_tasks, graph = _apply_reset_memory_and_graph(
        target_rid, agent_id, agent_name, mode, clear_done_tasks, supervisor
    )

    if broadcast_fn:
        await broadcast_fn({
            "type": "session_reset",
            "roomId": target_rid,
            "memoryMode": mode,
            "clearedTasks": cleared_tasks,
            "memory": memory_snap,
            "room": room_row,
        })
        if target_rid == CORE_ORCHESTRATOR_ROOM_ID:
            await broadcast_fn({
                "type": "master_graph",
                "graph": graph if isinstance(graph, dict) else {"memory": memory_snap},
            })
            build_status_fn = _get_mod_attr("build_status_payload", None)
            if build_status_fn:
                await broadcast_fn(build_status_fn())

    return {
        "ok": True,
        "roomId": target_rid,
        "memoryMode": mode,
        "clearedTasks": cleared_tasks,
        "room": room_row,
        "memory": memory_snap,
    }
