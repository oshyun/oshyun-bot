"""web_runtime_state — 웹 실행 엔진의 모듈 전역 런타임 상태 단일 소유처(SSOT).

연결된 WebSocket 레지스트리, 룸 큐/워커/세션/라이브 피드/스냅샷, 취소 플래그,
최근 요청 기록, 종료 플래그 등 mutable 전역 상태와 주입 대상
(_master_supervisor/_master_supervisor_task/_zombie_reaper_task)의 유일한 정의처다.

⚠️ 재바인딩 금지: 아래 dict/set 전역은 다른 모듈이 from-import 로 '동일 객체' 를
공유하므로, 어느 모듈에서도 새 객체로 재바인딩해서는 안 된다(요소 조작/clear 만 허용).
상태를 읽어 만드는 live 스냅샷 직렬화/조회/브로드캐스트와 shutdown/detach,
web_server 다리(_get_mod_attr, 전역 세션 동기화 판별)도 함께 둔다.
주입 3종은 get_master_supervisor() accessor 로 읽는다(from-import 사본의
stale-None 타이밍 함정 회피). web_execution facade 의 __setattr__ 전달 프록시가
테스트 patch 와 web_server 의 런타임 주입을 이 모듈에 반영한다.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import sys
import time
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
from bot.engine.agent_engine import get_effort, get_engine, get_model, get_session, set_session
from bot.core.bot_logger import logger
from bot.master.master_supervisor import MasterSupervisor
from bot.core.paths import WEB_JOBS_FILE
from bot.web.auth import WEB_TOKEN

# 룸 ID 상수는 agent_configs(빌트인 에이전트 정의 SSOT)에서 가져온다.
from bot.core.agent_configs import CORE_ORCHESTRATOR_ROOM_ID, EXPERT_CODING_ROOM_ID, EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID

# 타이틀 상수는 agent_configs 의 AGENTS dict 리터럴 값과 동일하지만 상수로
# 노출되어 있지 않아 여기서 정의한다(출처: agent_configs.AGENTS[*].title).
CORE_ORCHESTRATOR_TITLE = "마스터 에이전트"
EXPERT_GENERAL_TITLE = "일반 대화"
EXPERT_VAULT_TITLE = "세컨브레인 에이전트"
EXPERT_CODING_TITLE = "봇개발 에이전트"
ORCHESTRATOR_ROOM_IDS = (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
)
IDLE_RESET_SECONDS = 6 * 3600

def _all_orchestrator_room_ids() -> tuple[str, ...]:
    """등록된 전체 오케스트레이터(마스터·전문가·커스텀) 방 ID 튜플을 반환한다."""
    try:
        return agent_configs.get_orchestrator_room_ids()
    except Exception:
        return ORCHESTRATOR_ROOM_IDS


def _is_orchestrator_room_id(room_id: str | None) -> bool:
    if not room_id:
        return False
    clean = str(room_id).strip()
    if clean in ORCHESTRATOR_ROOM_IDS:
        return True
    try:
        return agent_configs.is_orchestrator_room(clean)
    except Exception:
        return False


def _resolve_direct_parent_agent(
    room_id: str,
    chat_db: Any,
    master_tasks: Any,
) -> str:
    """room_id 의 직계 부모 에이전트 ID를 DB·태스크·에이전트 설정 순으로 조회한다."""
    if chat_db is not None:
        try:
            room_rec = chat_db.get_room(room_id)
            if isinstance(room_rec, dict):
                parent = str(room_rec.get("parentAgentId") or room_rec.get("parent_agent_id") or "").strip()
                if parent:
                    return parent
        except Exception as exc:
            logger.debug("[runtime_state] 룸 부모 조회 실패 (%s): %s", room_id, exc)
    if master_tasks is not None and hasattr(master_tasks, "get_task_by_room"):
        try:
            task_rec = master_tasks.get_task_by_room(room_id)
            if isinstance(task_rec, dict):
                parent = str(task_rec.get("parentAgentId") or "").strip()
                if parent:
                    return parent
        except Exception as exc:
            logger.debug("[runtime_state] 태스크 부모 조회 실패 (%s): %s", room_id, exc)
    try:
        cfg = agent_configs.get_agent_config(room_id)
        if isinstance(cfg, dict):
            return str(cfg.get("parentAgentId") or "").strip()
    except Exception as exc:
        logger.debug("[runtime_state] 에이전트 설정 부모 조회 실패 (%s): %s", room_id, exc)
    return ""


def is_dev_task_room(room_id: str | None, *, parent_agent_id: str | None = None) -> bool:
    """해당 룸이 개발 에이전트(__expert_coding__) 또는 그 하위 코딩 세션인지 판별한다."""
    clean_room = str(room_id or "").strip()
    clean_parent = str(parent_agent_id or "").strip()
    if clean_room == EXPERT_CODING_ROOM_ID or clean_parent == EXPERT_CODING_ROOM_ID:
        return True
    if not clean_room and not clean_parent:
        return False

    try:
        import bot.core.chat_db as chat_db
    except Exception:
        chat_db = None  # type: ignore[assignment]
    try:
        import bot.master.master_tasks as master_tasks
    except Exception:
        master_tasks = None  # type: ignore[assignment]

    visited: set[str] = set()
    if clean_room:
        visited.add(clean_room)

    cur_parent = clean_parent or (_resolve_direct_parent_agent(clean_room, chat_db, master_tasks) if clean_room else "")

    while cur_parent and cur_parent not in visited:
        if cur_parent == EXPERT_CODING_ROOM_ID:
            return True
        visited.add(cur_parent)
        next_parent = ""
        try:
            cfg = agent_configs.get_agent_config(cur_parent)
            if isinstance(cfg, dict):
                next_parent = str(cfg.get("parentAgentId") or "").strip()
        except Exception as exc:
            logger.debug("[runtime_state] 상위 에이전트 설정 조회 실패 (%s): %s", cur_parent, exc)
        if not next_parent and chat_db is not None:
            try:
                p_room = chat_db.get_room(cur_parent)
                if isinstance(p_room, dict):
                    next_parent = str(p_room.get("parentAgentId") or p_room.get("parent_agent_id") or "").strip()
            except Exception as exc:
                logger.debug("[runtime_state] 상위 룸 부모 조회 실패 (%s): %s", cur_parent, exc)
        cur_parent = next_parent

    return False


def filter_dev_steps(steps: list[dict[str, Any]] | None, *, is_dev_task: bool) -> list[dict[str, Any]]:
    """개발 작업은 전체 steps를 유지하고, 비개발 작업은 subagent_bypass만 보존해 Thinking/도구 상세를 제거한다."""
    if not steps:
        return []
    if is_dev_task:
        return [dict(s) for s in steps if isinstance(s, dict)]
    return [
        dict(s) for s in steps
        if isinstance(s, dict) and (s.get("kind") == "subagent_bypass" or s.get("tool") == "bypass")
    ]


def format_simple_loading_feed(raw_feed: str | None = None, *, is_streaming: bool = False) -> str:
    """비개발 작업용 단순 로딩 피드 문구를 반환한다."""
    if is_streaming:
        return "답변 작성 중…"
    text = str(raw_feed or "").strip()
    if text in ("내용 분석 및 답변 정리 중…", "답변을 정리하고 있어요…"):
        return "답변을 정리하고 있어요…"
    return "답변을 준비하고 있어요…"


def resolve_progress_feed(
    feed_text: str | None,
    steps: list[dict[str, Any]] | None,
    *,
    is_dev_task: bool,
    default_feed: str = "생각하는 중…",
) -> str:
    """watch_agent on_progress 출력을 개발/비개발 작업 정책에 맞는 단일 피드 문자열로 정규화한다."""
    last_line = ""
    if feed_text:
        lines = [ln.strip() for ln in str(feed_text).splitlines() if ln.strip()]
        if lines:
            last_line = lines[-1]
    is_streaming = last_line.startswith("💬")
    if not is_dev_task:
        return format_simple_loading_feed("답변 작성 중…" if is_streaming else None, is_streaming=is_streaming)
    if is_streaming:
        return "답변 작성 중…"
    if steps:
        last_step = steps[-1]
        if isinstance(last_step, dict) and last_step.get("status") in ("done", "error"):
            return "내용 분석 및 답변 정리 중…"
        if isinstance(last_step, dict):
            return last_step.get("title") or "도구 실행 중…"
    return last_line or default_feed
# WEB_TOKEN 은 web_auth(임시 토큰 폴백 포함)의 정의를 따른다.
# WEB_PORT 는 web_auth 에 정의가 없어(토큰 전용 모듈) 여기서 env 로 해석한다.
WEB_PORT = int(os.getenv("WEB_PORT", os.getenv("VOICE_WEB_PORT", "8765")).strip() or "8765")

_connected_websockets: set[web.WebSocketResponse] = set()
_ws_send_queues: dict[Any, asyncio.Queue[tuple[str, asyncio.Future | None]]] = {}
_ws_writer_tasks: dict[Any, asyncio.Task[Any]] = {}
_ws_closing_tasks: set[asyncio.Task[Any]] = set()
_WS_SEND_QUEUE_MAXSIZE = 256
_CANCELLED_JOBS_MAXSIZE = 512
# SSE 실시간 스트림 구독자 목록: (asyncio.Queue[dict], 허용 room_id 집합 또는 None=전체)
_sse_subscribers: set[tuple[asyncio.Queue[dict[str, Any]], frozenset[str] | None]] = set()
_SSE_STREAM_EVENT_TYPES: frozenset[str] = frozenset({
    "stream_delta",
    "stream_chunk",
    "agent_step",
    "agent_step_update",
    "progress",
    "result",
    "cancelled",
    "started",
    "queued",
    "steered",
    "error",
    "subagent_bypass_summary",
})


def register_sse_subscriber(
    room_ids: set[str] | list[str] | None = None,
    *,
    maxsize: int = 256,
) -> tuple[asyncio.Queue[dict[str, Any]], frozenset[str] | None]:
    """SSE 클라이언트 구독 큐를 등록한다."""
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
    room_filter = frozenset(str(r).strip() for r in room_ids if str(r).strip()) if room_ids else None
    entry = (q, room_filter)
    _sse_subscribers.add(entry)
    return entry


def unregister_sse_subscriber(
    entry: tuple[asyncio.Queue[dict[str, Any]], frozenset[str] | None],
) -> None:
    """SSE 클라이언트 구독 큐를 해제한다."""
    _sse_subscribers.discard(entry)
_active_watch_tasks: dict[str, asyncio.Task] = {}
_active_agent_pids: dict[str, int] = {}
_last_chat_requests: dict[str, tuple[Any, ...]] = {}
_room_queues: dict[str, asyncio.Queue] = {}
_room_workers: dict[str, asyncio.Task] = {}
_room_session_ids: dict[str, str | None] = {}
_room_group_ids: dict[str, str | None] = {}
_room_last_turn_times: dict[str, float] = {}
_room_live_feeds: dict[str, str] = {}
_room_live_snapshots: dict[str, dict[str, Any]] = {}
_user_cancelled_rooms: set[str] = set()
_steered_rooms: set[str] = set()
_reaped_rooms: set[str] = set()
_cancelled_jobs: dict[str, str] = {}
_shutting_down: bool = False


def mark_job_cancelled(
    job_id: str | None,
    reason: str = "user_cancel",
    *,
    room_key: str | None = None,
) -> None:
    """특정 job_id에 취소/steer/회수 사유를 기록한다 (job_id 부재 시 레거시 방 집합 폴백)."""
    clean_jid = str(job_id or "").strip()
    clean_reason = str(reason or "user_cancel").strip() or "user_cancel"
    if clean_jid:
        _cancelled_jobs.pop(clean_jid, None)
        _cancelled_jobs[clean_jid] = clean_reason
        while len(_cancelled_jobs) > _CANCELLED_JOBS_MAXSIZE:
            oldest_key = next(iter(_cancelled_jobs))
            _cancelled_jobs.pop(oldest_key, None)
    elif room_key:
        if clean_reason == "steer":
            _steered_rooms.add(room_key)
        elif clean_reason == "zombie_reaped":
            _reaped_rooms.add(room_key)
        else:
            _user_cancelled_rooms.add(room_key)


def consume_job_cancel_reason(
    job_id: str | None,
    *,
    room_key: str | None = None,
) -> str | None:
    """특정 job_id(및 레거시 room_key)의 취소/steer/회수 사유를 소비하며 반환한다."""
    clean_jid = str(job_id or "").strip()
    reason: str | None = None
    if clean_jid:
        reason = _cancelled_jobs.pop(clean_jid, None)
    if room_key:
        if room_key in _reaped_rooms:
            _reaped_rooms.discard(room_key)
            if reason is None:
                reason = "zombie_reaped"
        if room_key in _steered_rooms:
            _steered_rooms.discard(room_key)
            if reason is None:
                reason = "steer"
        if room_key in _user_cancelled_rooms:
            _user_cancelled_rooms.discard(room_key)
            if reason is None:
                reason = "user_cancel"
    return reason


def is_job_user_cancelled(
    job_id: str | None,
    *,
    room_key: str | None = None,
) -> bool:
    """해당 job_id(또는 레거시 room_key)가 사용자에 의해 취소되었는지 반환한다."""
    clean_jid = str(job_id or "").strip()
    if clean_jid and _cancelled_jobs.get(clean_jid) == "user_cancel":
        return True
    if room_key and room_key in _user_cancelled_rooms:
        return True
    return False


def unregister_websocket(ws: Any) -> None:
    """WebSocket 연결 및 전용 송신 큐·라이터 태스크를 정리한다."""
    _connected_websockets.discard(ws)
    _ws_send_queues.pop(ws, None)
    writer = _ws_writer_tasks.pop(ws, None)
    if writer is not None and not writer.done():
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if writer is not current:
            writer.cancel()
_master_supervisor: MasterSupervisor | None = None
_master_supervisor_task: asyncio.Task | None = None
_ws_event_seq: int = 0


def next_ws_seq() -> int:
    """프로세스 내 단조 증가하는 WebSocket 브로드캐스트 시퀀스 번호를 발급한다."""
    global _ws_event_seq
    _ws_event_seq += 1
    return _ws_event_seq

def set_shutting_down(flag: bool) -> None:
    """서버 종료/재시작 진행 중 여부를 설정한다."""
    global _shutting_down
    _shutting_down = bool(flag)

def is_shutting_down() -> bool:
    """서버가 정상 종료/재시작 중인지 반환한다."""
    return _shutting_down

async def detach_active_tasks(timeout: float = 1.5) -> int:
    """서버 종료/재시작 시 실행 중인 워커·감시 태스크를 안전하게 분리 취소(detach)한다.

    반드시 set_shutting_down(True) 및 persist_pending_room_turns() 호출 이후 실행해야 하며,
    분리 실행 중인 하위 에이전트 프로세스(pid)와 web_jobs.json은 보존된다.
    """
    current = asyncio.current_task()
    seen: set[int] = set()
    tasks_to_cancel: list[asyncio.Task] = []

    for mapping in (_room_workers, _active_watch_tasks):
        for task in list(mapping.values()):
            if isinstance(task, asyncio.Task) and task is not current and not task.done():
                tid = id(task)
                if tid not in seen:
                    seen.add(tid)
                    tasks_to_cancel.append(task)

    if not tasks_to_cancel:
        return 0

    for task in tasks_to_cancel:
        task.cancel()

    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks_to_cancel, return_exceptions=True),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning("[web_jobs] 종료 시 태스크 분리 대기 타임아웃 (%d건)", len(tasks_to_cancel))

    return len(tasks_to_cancel)

# from-import 사본이 아니라 이 모듈들의 정의처 값을 우선 조회해야 하는 모듈들.
# web_execution facade 의 patch 전달 대상과 동일한 집합이다.
_OWNER_STATE_MODULES = (
    "bot.web.runtime_state",
    "bot.web.job_recovery",
    "bot.web.stream_watch",
    "bot.web.room_queue",
    "bot.web.agent_reporting",
    "bot.web.subagent_slots",
    "bot.web.turn_context",
    "bot.web.turn_finalize",
    "bot.web.turn_execution",
    "bot.web.automation",
    "bot.web.orchestrator_state",
    "bot.web.orchestrator_similarity",
    "bot.web.orchestrator_api",
    "bot.web.orchestrator_events_api",
    "bot.web.orchestrator_fanout",
    "bot.web.orchestrator_delegation",
    "bot.web.orchestrator_dispatch",
    "bot.web.orchestrator_agents",
    "bot.web.idle_compact",
    "bot.web.rooms_storage",
    "bot.web.rooms_attachments",
    "bot.web.rooms_lifecycle",
    "bot.web.rooms_queries",
)

def _is_test_double(value: Any) -> bool:
    """테스트 더블(MagicMock/AsyncMock/Mock) 여부를 판별한다."""
    return (
        hasattr(value, "assert_called")
        or hasattr(value, "_mock_return_value")
        or hasattr(value, "mock_calls")
    )

def _get_mod_attr(attr_name: str, fallback: Any) -> Any:
    """patch된 mock 또는 정의처(소유 모듈)·bot.web.server 의 현재 속성을 조회한다.

    조회 순서:
    1. fallback 자체가 테스트 더블이면 그대로 반환한다.
    2. fallback 의 정의처가 상태 소유 모듈(_OWNER_STATE_MODULES)이면 그 모듈의
       현재 속성을 우선한다 — bot.web.server 의 from-import 사본(stale 가능)이
       정의처를 가리지 않게 단일화한다. patch 여부를 함께 보므로 소유 모듈이
       아닌 bot.web.server 만 patch 된 기존 테스트도 계속 관통된다.
    3. 그 외 심볼(엔진·rooms 등)은 기존처럼 bot.web.server 를 먼저 조회한다.
    4. 없으면 fallback 을 반환한다.
    """
    if _is_test_double(fallback):
        return fallback
    owner_mod_name = getattr(fallback, "__module__", None)
    owner_mod = sys.modules.get(owner_mod_name) if owner_mod_name in _OWNER_STATE_MODULES else None
    server_mod = sys.modules.get("bot.web.server")
    owner_val = getattr(owner_mod, attr_name, None) if owner_mod is not None else None
    server_val = getattr(server_mod, attr_name, None) if server_mod is not None else None
    if owner_mod is not None and owner_val is not None:
        # patch 우선: 소유 모듈이 patch 됐거나 server 사본이 patch 되지 않았으면
        # 정의처 값을, server 사본만 patch 됐으면(기존 테스트 호환) 그 값을 반환한다.
        if _is_test_double(owner_val) or not _is_test_double(server_val):
            return owner_val
        return server_val
    if server_mod is not None and hasattr(server_mod, attr_name):
        return server_val
    return fallback

def _should_sync_global_session(
    room_id: str | None,
    current_session_id: str | None,
    global_session_id: str | None,
) -> bool:
    """웹 대화방 턴이 전역(코어) 세션을 동기화·덮어쓰기해야 하는지 판별한다."""
    if not room_id or room_id == "__default__" or _is_orchestrator_room_id(room_id):
        return True
    if global_session_id and global_session_id in (room_id, current_session_id):
        return True
    return False

def _sync_global_session_if_needed(
    room_id: str | None,
    source_session_id: str | None,
    resolved_session_id: str,
    session_namespace: str,
) -> None:
    """전역 세션을 공유하는 방(또는 테스트 목)인 경우에만 전역 세션을 갱신한다."""
    current_set_session = _get_mod_attr("set_session", set_session)
    current_get_session = _get_mod_attr("get_session", get_session)
    if (
        _should_sync_global_session(
            room_id, source_session_id, current_get_session(ns=session_namespace)
        )
        or hasattr(current_set_session, "_mock_name")
    ):
        current_set_session(resolved_session_id, ns=session_namespace)

def _safe_float(value: Any, default: float) -> float:
    """유한 숫자 변환 실패 시 기본값을 반환한다."""
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def _safe_int(value: Any, default: int) -> int:
    """정수 변환 실패 시 기본값을 반환한다."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _serialize_queued_items(q: asyncio.Queue | None) -> list[dict[str, Any]]:
    """대기열 큐의 항목(텍스트·첨부 전용 포함)을 연속된 queuePos 로 직렬화한다."""
    if q is None or q.empty():
        return []
    raw_q = getattr(q, "_queue", None)
    if not raw_q:
        return []
    queued_items: list[dict[str, Any]] = []
    for item in list(raw_q):
        if not isinstance(item, dict):
            continue
        user_text = str(item.get("user_text") or "").strip()
        attached_files = item.get("attached_files") if isinstance(item.get("attached_files"), list) else []
        attachments = item.get("attachments") if isinstance(item.get("attachments"), list) else []
        att_count = max(len(attached_files), len(attachments))
        if not user_text and att_count <= 0:
            continue
        display_text = user_text or (f"[첨부 파일 {att_count}개]" if att_count > 1 else "[첨부 파일]")
        queued_items.append({
            "text": display_text,
            "channel": item.get("channel") or "web",
            "queuePos": len(queued_items) + 1,
            "clientMsgId": item.get("client_msg_id"),
            "userMsgId": item.get("user_msg_id"),
            "createdAt": item.get("queued_at"),
        })
    return queued_items


def _serialize_live_run_entry(r_key: str) -> dict[str, Any] | None:
    """특정 대화방 키(r_key)의 현재 진행 중 응답 스냅샷 및 대기열 상태를 직렬화한다."""
    snap = _room_live_snapshots.get(r_key)
    if snap is None:
        for k, s in list(_room_live_snapshots.items()):
            if (
                s.get("roomId") == r_key
                or s.get("sessionId") == r_key
                or _room_session_ids.get(k) == r_key
                or _room_session_ids.get(r_key) == k
            ):
                snap = s
                break
    queued_items = _serialize_queued_items(_room_queues.get(r_key))
    is_running = (
        snap is not None
        or (r_key in _active_watch_tasks and not _active_watch_tasks[r_key].done())
        or (r_key in _active_agent_pids)
    )
    if not is_running and not queued_items:
        return None

    now_ts = time.time()
    if snap is not None:
        start_ts = _safe_float(snap.get("startTimestamp"), now_ts)
        if start_ts <= 0:
            start_ts = now_ts
        target_room_id = snap.get("roomId") or r_key
        is_dev = is_dev_task_room(target_room_id)
        raw_feed = snap.get("feed") or _room_live_feeds.get(r_key) or "생각하는 중…"
        stream_txt = snap.get("streamText") or ""
        return {
            "roomId": target_room_id,
            "sessionId": snap.get("sessionId") or _room_session_ids.get(r_key),
            "jobId": snap.get("jobId") or "",
            "taskId": snap.get("taskId") or None,
            "asstMsgId": snap.get("asstMsgId"),
            "userMsgId": snap.get("userMsgId"),
            "clientMsgId": snap.get("clientMsgId"),
            "groupId": snap.get("groupId"),
            "isRunning": True,
            "userText": snap.get("userText") or "",
            "channel": snap.get("channel") or "web",
            "engine": snap.get("engine") or get_engine(),
            "model": snap.get("model") or get_model(),
            "effort": snap.get("effort") or get_effort(),
            "startedAt": _safe_int(snap.get("startedAt"), int(start_ts * 1000)),
            "userCreatedAt": snap.get("userCreatedAt"),
            "elapsedSeconds": max(0, int(now_ts - start_ts)),
            "lastActivityTime": snap.get("lastActivityTime"),
            "streamLen": len(stream_txt),
            "feed": raw_feed if is_dev else format_simple_loading_feed(raw_feed, is_streaming=bool(stream_txt)),
            "steps": filter_dev_steps(snap.get("steps"), is_dev_task=is_dev),
            "streamText": stream_txt,
            "queueCount": len(queued_items),
            "queuedMessages": queued_items,
        }

    is_dev = is_dev_task_room(r_key)
    raw_feed = _room_live_feeds.get(r_key) or "대기열 처리 중…"
    return {
        "roomId": r_key,
        "sessionId": _room_session_ids.get(r_key),
        "jobId": "",
        "groupId": None,
        "isRunning": is_running,
        "userText": "",
        "channel": "web",
        "engine": get_engine(),
        "model": get_model(),
        "effort": get_effort(),
        "startedAt": int(now_ts * 1000),
        "elapsedSeconds": 0,
        "feed": raw_feed if is_dev else format_simple_loading_feed(raw_feed, is_streaming=False),
        "steps": [],
        "streamText": "",
        "queueCount": len(queued_items),
        "queuedMessages": queued_items,
    }

def get_live_run_for_room(room_id: str | None) -> dict[str, Any] | None:
    """특정 roomId(또는 sessionId)에 해당하는 실시간 실행 상태 스냅샷을 반환한다."""
    if not room_id:
        return None
    direct = _serialize_live_run_entry(room_id)
    if direct is not None:
        return direct
    for r_key, snap in list(_room_live_snapshots.items()):
        if (
            snap.get("roomId") == room_id
            or snap.get("sessionId") == room_id
            or _room_session_ids.get(r_key) == room_id
            or _room_session_ids.get(room_id) == r_key
        ):
            return _serialize_live_run_entry(r_key)
    return None

def clear_room_live_runtime(
    room_key: str,
    *,
    job_id: str | None = None,
    pid: int | None = None,
    task: asyncio.Task | None = None,
    clear_any_task: bool = False,
) -> None:
    """특정 방의 실시간 실행 상태(스냅샷·피드·PID·감시 태스크)를 원자적으로 제거한다.

    반드시 완료 보고·status 브로드캐스트보다 먼저 호출해 build_active_runs_payload()가
    종료된 방을 실행 중으로 잘못 포함하지 않도록 한다.
    job_id가 주어지면 현재 스냅샷의 jobId가 일치할 때만 스냅샷·피드를 제거해
    후속 새 턴의 런타임 상태를 덮어쓰지 않도록 보호한다.
    """
    clean_jid = str(job_id or "").strip() if job_id else None
    snap = _room_live_snapshots.get(room_key)
    snap_jid = str(snap.get("jobId") or "").strip() if isinstance(snap, dict) else ""
    owns_snapshot = (not clean_jid) or (not snap_jid) or (snap_jid == clean_jid)

    if owns_snapshot:
        _room_live_snapshots.pop(room_key, None)
        _room_live_feeds.pop(room_key, None)

    if pid is not None:
        if _active_agent_pids.get(room_key) == pid:
            _active_agent_pids.pop(room_key, None)
    elif owns_snapshot:
        _active_agent_pids.pop(room_key, None)

    target_task = task
    if target_task is None and not clear_any_task:
        try:
            target_task = asyncio.current_task()
        except RuntimeError:
            target_task = None
    if clear_any_task and owns_snapshot:
        _active_watch_tasks.pop(room_key, None)
    elif target_task is not None and _active_watch_tasks.get(room_key) == target_task:
        _active_watch_tasks.pop(room_key, None)


def build_active_runs_payload() -> list[dict[str, Any]]:
    """현재 실행 중이거나 대기열이 존재하는 모든 대화방의 실시간 스냅샷 목록을 반환한다."""
    candidate_keys = list(
        dict.fromkeys(
            list(_room_live_snapshots.keys())
            + list(_active_watch_tasks.keys())
            + list(_active_agent_pids.keys())
            + list(_room_queues.keys())
        )
    )
    active_runs: list[dict[str, Any]] = []
    seen_identifiers: set[str] = set()
    for r_key in candidate_keys:
        entry = _serialize_live_run_entry(r_key)
        if entry is not None:
            ident = entry.get("jobId") or entry.get("roomId")
            if ident:
                if ident in seen_identifiers:
                    continue
                seen_identifiers.add(ident)
            active_runs.append(entry)
    return active_runs

async def _close_evicted_ws(
    ws: Any,
    *,
    code: int = 1013,
    message: bytes = b"slow consumer",
) -> None:
    """송신 오류·백프레셔로 퇴출된 소켓을 닫아 클라이언트가 즉시 재연결하도록 유도한다."""
    close_fn = getattr(ws, "close", None)
    if not callable(close_fn) or getattr(ws, "closed", False):
        return
    try:
        try:
            res = close_fn(code=code, message=message)
        except TypeError:
            res = close_fn()
        if inspect.isawaitable(res):
            await asyncio.wait_for(res, timeout=1.0)
    except Exception as exc:
        logger.debug("[ws] 퇴출 소켓 종료 실패: %s", exc)


def _schedule_evicted_ws_close(
    ws: Any,
    *,
    code: int = 1013,
    message: bytes = b"slow consumer",
) -> None:
    """퇴출된 WebSocket 의 비동기 종료 태스크를 이벤트 루프에 안전하게 등록한다."""
    if getattr(ws, "closed", False) or not callable(getattr(ws, "close", None)):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_close_evicted_ws(ws, code=code, message=message))
    _ws_closing_tasks.add(task)
    task.add_done_callback(_ws_closing_tasks.discard)


async def _ws_writer_loop(ws: Any, q: asyncio.Queue[tuple[str, asyncio.Future | None]]) -> None:
    """단일 WebSocket 연결의 송신 큐를 FIFO 순서대로 직렬 전송한다."""
    should_discard = False
    send_failed = False
    try:
        while True:
            payload_str, done_fut = await q.get()
            try:
                if getattr(ws, "closed", False) or ws not in _connected_websockets:
                    should_discard = True
                    if done_fut is not None and not done_fut.done():
                        done_fut.set_result(False)
                    break
                await ws.send_str(payload_str)
                if done_fut is not None and not done_fut.done():
                    done_fut.set_result(True)
            except Exception as exc:
                logger.debug("[ws] 송신 실패로 클라이언트 연결 퇴출: %s", exc)
                should_discard = True
                send_failed = True
                if done_fut is not None and not done_fut.done():
                    done_fut.set_result(False)
                break
            finally:
                q.task_done()
    except asyncio.CancelledError:
        pass
    finally:
        while not q.empty():
            try:
                _, pending_fut = q.get_nowait()
                if pending_fut is not None and not pending_fut.done():
                    pending_fut.set_result(False)
                q.task_done()
            except Exception:
                break
        if _ws_writer_tasks.get(ws) is asyncio.current_task():
            _ws_writer_tasks.pop(ws, None)
        if _ws_send_queues.get(ws) is q:
            _ws_send_queues.pop(ws, None)
        if should_discard:
            _connected_websockets.discard(ws)
            if send_failed:
                _schedule_evicted_ws_close(ws, code=1011, message=b"send failed")


def _prune_stale_ws_writers() -> None:
    """_connected_websockets에서 제거된 소켓의 잔여 송신 큐·라이터 태스크를 정리한다."""
    for ws in list(_ws_send_queues.keys()):
        if ws not in _connected_websockets or getattr(ws, "closed", False):
            unregister_websocket(ws)
    for ws in list(_ws_writer_tasks.keys()):
        if ws not in _connected_websockets or getattr(ws, "closed", False):
            unregister_websocket(ws)


async def broadcast_ws_json(message_dict: dict) -> None:
    """연결된 모든 WebSocket 및 SSE 클라이언트에 JSON 이벤트를 브로드캐스트한다."""
    payload = dict(message_dict)
    if "seq" not in payload:
        payload["seq"] = next_ws_seq()
    try:
        from bot.web.push import schedule_push_for_ws_payload
        schedule_push_for_ws_payload(payload)
    except Exception as exc:
        logger.debug("[ws] 푸시 스케줄링 실패(브로드캐스트 계속): %s", exc)

    # SSE 구독자에게 실시간 스트림 이벤트만 non-blocking fan-out (master_graph 등 대용량 메타 제외)
    if _sse_subscribers and str(payload.get("type") or "") in _SSE_STREAM_EVENT_TYPES:
        ev_room = str(payload.get("roomId") or "").strip()
        for q, room_filter in list(_sse_subscribers):
            if room_filter is not None and ev_room not in room_filter:
                continue
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                except Exception:
                    pass
                try:
                    q.put_nowait(payload)
                except Exception:
                    pass

    _prune_stale_ws_writers()
    if not _connected_websockets:
        return
    payload_str = json.dumps(payload, ensure_ascii=False)
    stale: list[Any] = []
    backpressured: list[Any] = []
    done_futs: list[asyncio.Future] = []
    loop = asyncio.get_running_loop()
    for ws in list(_connected_websockets):
        if getattr(ws, "closed", False):
            stale.append(ws)
            continue
        q = _ws_send_queues.get(ws)
        writer = _ws_writer_tasks.get(ws)
        if writer is not None and (writer.done() or writer.get_loop() is not loop):
            writer = None
            q = None
        elif q is not None and getattr(q, "_loop", loop) is not loop:
            q = None
        if q is None:
            q = asyncio.Queue(maxsize=_WS_SEND_QUEUE_MAXSIZE)
            _ws_send_queues[ws] = q
        if writer is None:
            _ws_writer_tasks[ws] = asyncio.create_task(_ws_writer_loop(ws, q))
        fut = loop.create_future()
        try:
            q.put_nowait((payload_str, fut))
            done_futs.append(fut)
        except asyncio.QueueFull:
            logger.warning("[ws] 송신 큐 포화(%d건)로 느린 클라이언트 연결 퇴출", _WS_SEND_QUEUE_MAXSIZE)
            if not fut.done():
                fut.set_result(False)
            stale.append(ws)
            backpressured.append(ws)
    for ws in stale:
        unregister_websocket(ws)
    for ws in backpressured:
        _schedule_evicted_ws_close(ws, code=1013, message=b"slow consumer")
    if done_futs:
        await asyncio.gather(
            *(asyncio.wait_for(asyncio.shield(f), timeout=0.05) for f in done_futs),
            return_exceptions=True,
        )

_zombie_reaper_task: asyncio.Task | None = None


def get_master_supervisor() -> MasterSupervisor | None:
    """주입된 마스터 슈퍼바이저를 반환한다(없으면 None).

    from-import 사본은 주입 이전 시점에 읽으면 stale-None 이 되므로,
    새 코드는 이 accessor 로 읽는다.
    """
    return _master_supervisor

def poke_master_supervisor() -> MasterSupervisor | None:
    """주입된 마스터 슈퍼바이저를 깨워 즉시 점검(poke)한다.

    supervisor 가 주입되어 있으면 .poke() 를 호출하고 그 객체를 반환하며,
    없으면 None 을 반환한다(None 분기 보일러플레이트 제거용 헬퍼).
    """
    if _master_supervisor is None:
        return None
    _master_supervisor.poke()
    return _master_supervisor
