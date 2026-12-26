"""web_server — 웹 앱 조립, 백그라운드 태스크 수명주기, SSL 및 서버 기동 진입점.

기능별 서브모듈로 분해되어 있으며, 하위 호환성을 위해 모든 엔드포인트와 심볼을 파사드로 재수출(Re-export)한다:
- web.auth: 비밀 토큰 게이트웨이, 세션 쿠키 서명 및 무차별 대입 방어
- web.speech: 한국어 신경망 음성 합성(edge-tts) 및 TTS 텍스트 정제
- web.vault: Obsidian 볼트 파일 탐색/읽기/쓰기/생성 REST API
- web.rooms: 대화방 인덱스(SQLite SSOT), 히스토리, 세션 관리, 첨부파일 업로드
- web.room_queue / web.job_recovery / web.turn_execution: 비동기 워커 큐, 재부착 및 턴 실행
- web.orchestrator: 총괄 에이전트(Core Orchestrator) 및 마스터 슈퍼바이저 세션 제어
- web.system_handlers / web.routes / web.pwa_ssr: 상태·설정 API, 라우팅 및 PWA SSR 서빙
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import ssl
import sys
from typing import Any

# macOS 환경에서 aiohttp FileResponse sendfile 커널 버그(헤더 누락 및 HTTP/0.9 전송 현상) 방지
os.environ.setdefault("AIOHTTP_NOSENDFILE", "1")

from aiohttp import web, web_fileresponse
web_fileresponse.NOSENDFILE = True

import bot.scheduler.burn_runner as burn_runner
import bot.core.chat_db as chat_db
import bot.scheduler.scheduler as scheduler
import bot.core.schedules as schedules
from bot.core.bot_logger import logger, setup_web_logger, vault_log
from bot.master.master_supervisor import CORE_ROOM_ID, MASTER_PATROL_CHANNEL, MasterSupervisor
from bot.core.paths import CHATS_DIR, CHAT_ROOMS_FILE, CODEDIR, DEFAULT_SSL_CERT_FILE, DEFAULT_SSL_KEY_FILE, JOBS_DIR, LOGS_DIR, ROOT_DIR, STATE_DIR, WEB_JOBS_FILE, WORKDIR

CHAT_ROOMS_BACKUP_FILE = os.path.join(STATE_DIR, "chat_rooms_backup.json")

# ── agent_engine 심볼 Re-export (테스트 mock 호환용) ──────────────────────
import bot.engine.agent_engine as agent_engine
from bot.engine.agent_engine import ENGINE_LABELS, ENGINES, clear_session, get_effort, get_engine, get_model, get_model_candidates, get_model_labels, get_session, get_session_workdir, get_supported_efforts, get_cached_agy_usage, refresh_agy_models_cache, refresh_agy_quota_cache, register_quota_update_listener, run_agy_models_refresh_loop, run_agy_quota_refresh_loop, unregister_quota_update_listener, kill_job, set_effort, set_engine, set_model, set_session, set_session_workdir, spawn_agent, update_last_activity, watch_agent

# ── 서브모듈 심볼 Re-export (100% 하위호환성 보장) ───────────────────────
from bot.web.auth import (
    AUTH_COOKIE_NAME,
    AUTH_MAX_FAILURES,
    WEB_AUTH_REQUIRED,
    WEB_TOKEN,
    _create_session_cookie_value,
    _failed_auth_attempts,
    _get_client_ip,
    auth_middleware,
    cors_middleware,
    handle_login_page,
    handle_login_submit,
    handle_logout,
)

import bot.web.speech as web_speech
from bot.web.speech import AVAILABLE_TTS_VOICES, DEFAULT_TTS_VOICE, DOMAIN_TERM_CORRECTIONS, DomainTermRule, VALID_TTS_MODES, VALID_TTS_VOICE_IDS, _current_tts_mode, _current_tts_voice, clean_text_for_speech, correct_speech_domain_terms, deduplicate_speech_text, ensure_speech_question_mark, handle_tts, synthesize_edge_tts_mp3

from bot.web.vault import _resolve_vault_absolute_path, handle_vault_create_file, handle_vault_get_file, handle_vault_recent, handle_vault_save_file, handle_vault_tree

from bot.web.google import handle_gmail_status, handle_gmail_sync, handle_gmail_trash, handle_google_auth_callback, handle_google_auth_code, handle_google_auth_url, handle_google_credentials, handle_google_disconnect, handle_google_status, handle_schedules_ensure_gmail
from bot.google.google_auth import default_google_auth

import bot.web.job_recovery as web_job_recovery
import bot.web.runtime_state as web_runtime_state
from bot.web.job_recovery import _load_web_jobs, _recover_web_jobs, _remove_web_job, _save_web_job
from bot.web.room_queue import cancel_active_run, enqueue_room_turn
from bot.web.runtime_state import _active_agent_pids, _active_watch_tasks, _connected_websockets, _last_chat_requests, _room_live_feeds, _room_live_snapshots, _room_queues, _room_session_ids, _room_workers, broadcast_ws_json, build_active_runs_payload, set_shutting_down
from bot.web.stream_watch import _format_tool_step_info, extract_stream_events_from_line
from bot.web.turn_execution import execute_chat_turn

from bot.web.automation import handle_burn_run, handle_burn_status, handle_burn_todo_create, handle_burn_todo_delete, handle_schedules_create, handle_schedules_delete, handle_schedules_list, handle_schedules_run, handle_schedules_update
from bot.web.rooms import CORE_ORCHESTRATOR_TITLE, HIDDEN_ROOMS_FILE, _append_room_message, _load_chat_rooms_index, _load_hidden_rooms, _load_room_messages, _save_hidden_room, _update_room_metadata, handle_api_cancel_room, handle_api_containers_classify, handle_api_delete_message, handle_api_delete_session, handle_api_rename_room, handle_api_room_container, handle_api_room_settings, handle_api_upload, handle_chat_container_messages, handle_chat_history, handle_chat_rooms, handle_chat_rooms_backup, handle_chat_rooms_backup_save, handle_get_attachment, handle_archive_chat_room, handle_batch_archive_chat_rooms, handle_search_chat_rooms

import bot.core.agent_configs as agent_configs
from bot.web.orchestrator import _WebServerSupervisorHost, _resolve_orchestrator_target_room, handle_orchestrator_agent_delete, handle_orchestrator_agent_preview, handle_orchestrator_agent_upsert, handle_orchestrator_agents_get, handle_orchestrator_archive_session, handle_orchestrator_dispatch, handle_orchestrator_fanout, handle_orchestrator_graph, handle_orchestrator_memory_get, handle_orchestrator_memory_post, handle_orchestrator_skill_post, handle_orchestrator_notify, handle_orchestrator_patrol_trigger, handle_orchestrator_read, handle_orchestrator_reset, handle_orchestrator_sessions, handle_orchestrator_summaries, handle_orchestrator_summary_update, handle_orchestrator_room_mark_read, handle_orchestrator_task_update, handle_orchestrator_tasks, handle_prompt_detail, handle_prompt_reset, handle_prompt_save, handle_prompts_list, handle_task_events_callback, reset_core_orchestrator_state

from bot.web.ws import handle_stream_sse, handle_websocket
from bot.web.pwa_ssr import register_static_and_pwa_routes
from bot.web.routes import register_api_routes
from bot.web.system_handlers import (
    _notify_web_chat,
    _trigger_schedule_in_master,
    build_status_payload,
    get_mac_address_for_ip,
    handle_client_errors,
    handle_fallback_dashboard,
    handle_settings,
    handle_status,
    handle_usage,
)

# 모듈 레벨 백그라운드 태스크 바인딩( cleanup 시 NameError 방지 ).
_master_supervisor: Any = None
_master_supervisor_task: Any = None
_scheduler_task: Any = None
_burn_recover_task: Any = None
_zombie_reaper_task: Any = None
_container_reconcile_task: Any = None
_agy_models_refresh_task: Any = None
_agy_quota_refresh_task: Any = None
_idle_compact_task: Any = None
_app_update_watch_task: Any = None

# ── 웹 서버 기본 설정 ─────────────────────────────────────────────────────
WEB_ENABLED = os.getenv("WEB_ENABLED", os.getenv("VOICE_WEB_ENABLED", "1")).strip() != "0"
WEB_HOST = os.getenv("WEB_HOST", os.getenv("VOICE_WEB_HOST", "127.0.0.1")).strip() or "127.0.0.1"
WEB_PORT = int(os.getenv("WEB_PORT", os.getenv("VOICE_WEB_PORT", "8765")).strip() or "8765")
INTERNAL_STATIC_DIR = os.path.join(ROOT_DIR, "src", "bot", "web", "static")
DEFAULT_WEB_BUILD_DIR = INTERNAL_STATIC_DIR
WEB_STATIC_DIR = (
    os.getenv("WEB_STATIC_DIR", os.getenv("VOICE_WEB_STATIC_DIR", "")).strip() or DEFAULT_WEB_BUILD_DIR
)


def create_web_app(static_dir: str | None = None) -> web.Application:
    """WebSocket·REST API, 볼트 관리, 보안 게이트웨이 인증 및 정적/PWA 서빙을 포함한 aiohttp 앱을 생성한다."""
    try:
        chat_db.init_db()
    except Exception as exc:
        logger.warning("[chat_db] init_db 실패: %s", exc)

    for worker in list(_room_workers.values()):
        if not worker.done():
            worker.cancel()
    _connected_websockets.clear()
    _active_watch_tasks.clear()
    _active_agent_pids.clear()
    _last_chat_requests.clear()
    _room_queues.clear()
    _room_workers.clear()
    _room_session_ids.clear()
    _room_live_feeds.clear()
    _room_live_snapshots.clear()

    global _master_supervisor
    _master_supervisor = MasterSupervisor(
        _WebServerSupervisorHost(),
        tick_seconds=int(os.getenv("MASTER_TICK_SECONDS", "5")),
        interval_seconds=int(os.getenv("MASTER_PATROL_INTERVAL", "0")),
        stall_seconds=int(os.getenv("MASTER_STALL_SECONDS", "900")),
    )
    web_runtime_state._master_supervisor = _master_supervisor

    web_app = web.Application(middlewares=[cors_middleware, auth_middleware])

    def _is_test_runner_env() -> bool:
        return (
            ("unittest" in sys.modules or "pytest" in sys.modules)
            and os.getenv("OSHYUN_TEST_ENABLE_BACKGROUND_LOOPS") != "1"
        )

    async def _broadcast_quota_update(usage_payload: dict) -> None:
        try:
            await broadcast_ws_json({"type": "usage_updated", "usage": usage_payload})
        except Exception:
            pass

    async def _on_web_startup(_app: web.Application) -> None:
        global _master_supervisor_task, _scheduler_task, _burn_recover_task, _zombie_reaper_task, _agy_models_refresh_task, _agy_quota_refresh_task, _container_reconcile_task, _idle_compact_task, _app_update_watch_task
        web_runtime_state.set_shutting_down(False)
        register_quota_update_listener(_broadcast_quota_update)
        is_test_env = _is_test_runner_env()
        if not is_test_env:
            try:
                await _recover_web_jobs()
            except Exception as exc:
                logger.error("[web_jobs] 시작 시 작업 복구 실패: %s", exc)

            _zombie_reaper_task = asyncio.create_task(
                web_job_recovery.run_zombie_reaper_loop(
                    interval=float(os.getenv("ZOMBIE_REAPER_INTERVAL", "60.0")),
                    max_inactive_seconds=float(os.getenv("ZOMBIE_MAX_INACTIVE_SECONDS", "900.0")),
                    max_elapsed_seconds=float(os.getenv("ZOMBIE_MAX_ELAPSED_SECONDS", "1800.0")),
                )
            )
            web_runtime_state._zombie_reaper_task = _zombie_reaper_task

            if _master_supervisor is not None:
                _master_supervisor_task = asyncio.create_task(_master_supervisor.run_forever())
                web_runtime_state._master_supervisor_task = _master_supervisor_task

            _agy_models_refresh_task = asyncio.create_task(run_agy_models_refresh_loop())
            _agy_quota_refresh_task = asyncio.create_task(run_agy_quota_refresh_loop())

            from bot.web.container_classifier import run_container_reconcile_loop
            _container_reconcile_task = asyncio.create_task(
                run_container_reconcile_loop(
                    chat_db_mod=chat_db,
                    is_orchestrator_fn=web_runtime_state._is_orchestrator_room_id,
                    broadcast_fn=web_runtime_state.broadcast_ws_json,
                )
            )

            from bot.web import idle_compact
            _idle_compact_task = asyncio.create_task(idle_compact.run_idle_compact_loop())

            from bot.web import app_update
            _app_update_watch_task = asyncio.create_task(
                app_update.run_app_update_watch_loop(
                    interval=float(os.getenv("APP_UPDATE_WATCH_INTERVAL", "30.0"))
                )
            )

        if not is_test_env and os.getenv("WEB_SCHEDULER_ENABLED", "1") != "0":
            try:
                schedules.ensure_default_burn_schedule()
            except Exception as exc:
                logger.warning("[schedules] 기본 토큰 버닝 스케줄 시드 실패: %s", exc)
            extra_args = [x for x in (os.getenv("AGENT_EXTRA_ARGS", "")).split() if x]
            timeout = int(os.getenv("AGENT_TIMEOUT", "0"))
            _scheduler_task = asyncio.create_task(
                scheduler.run_scheduler(
                    None,
                    workdir=WORKDIR,
                    extra_args=extra_args,
                    timeout=timeout,
                    send_to_chat=_notify_web_chat,
                    vault_log=vault_log,
                    trigger_master=_trigger_schedule_in_master,
                )
            )
            _burn_recover_task = asyncio.create_task(
                burn_runner.recover_stuck_burn_tasks(
                    bot=None,
                    chat_id=0,
                    send_to_chat=_notify_web_chat,
                    vault_log=vault_log,
                )
            )

    async def _on_web_shutdown(_app: web.Application) -> None:
        web_runtime_state.set_shutting_down(True)
        if not _is_test_runner_env():
            try:
                web_job_recovery.persist_pending_room_turns()
            except Exception as exc:
                logger.warning("[web_jobs] 종료 시 대기열 저장 경고: %s", exc)
        try:
            detached = await web_runtime_state.detach_active_tasks()
            if detached:
                logger.info("[web_jobs] 종료 시 활성 태스크 %d건 안전 분리(detach)", detached)
        except Exception as exc:
            logger.warning("[web_jobs] 종료 시 태스크 분리 경고: %s", exc)

    async def _on_web_cleanup(_app: web.Application) -> None:
        global _master_supervisor_task, _scheduler_task, _burn_recover_task, _zombie_reaper_task, _agy_models_refresh_task, _agy_quota_refresh_task, _container_reconcile_task, _idle_compact_task, _app_update_watch_task
        unregister_quota_update_listener(_broadcast_quota_update)
        for task in (
            _master_supervisor_task,
            _scheduler_task,
            _burn_recover_task,
            _zombie_reaper_task,
            _agy_models_refresh_task,
            _agy_quota_refresh_task,
            _container_reconcile_task,
            _idle_compact_task,
            _app_update_watch_task,
        ):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        _master_supervisor_task = None
        _scheduler_task = None
        _burn_recover_task = None
        _zombie_reaper_task = None
        _agy_models_refresh_task = None
        _agy_quota_refresh_task = None
        _container_reconcile_task = None
        _idle_compact_task = None
        _app_update_watch_task = None
        web_runtime_state._master_supervisor_task = None
        web_runtime_state._zombie_reaper_task = None
        web_runtime_state.set_shutting_down(False)

    web_app.on_startup.append(_on_web_startup)
    web_app.on_shutdown.append(_on_web_shutdown)
    web_app.on_cleanup.append(_on_web_cleanup)

    server_mod = sys.modules[__name__]
    register_api_routes(web_app, server_mod)

    resolved_static_dir = static_dir if static_dir is not None else WEB_STATIC_DIR
    register_static_and_pwa_routes(web_app, resolved_static_dir, server_mod.handle_fallback_dashboard)

    return web_app


def get_ssl_context() -> ssl.SSLContext | None:
    """SSL 컨텍스트를 반환한다 (WEB_SSL_ENABLED=0 이거나 인증서 부재 시 None)."""
    enabled_val = os.getenv("WEB_SSL_ENABLED", "").strip().lower()
    if enabled_val in ("0", "false", "no"):
        return None

    cert_path = os.getenv("WEB_SSL_CERT", "").strip() or DEFAULT_SSL_CERT_FILE
    key_path = os.getenv("WEB_SSL_KEY", "").strip() or DEFAULT_SSL_KEY_FILE

    if not os.path.exists(cert_path) or not os.path.exists(key_path):
        if enabled_val in ("1", "true", "yes"):
            logger.warning("WEB_SSL_ENABLED=1 설정되었으나 인증서/키 파일이 없습니다: cert=%s, key=%s", cert_path, key_path)
        return None

    try:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        logger.info("SSL/TLS 인증서 로드 성공 (HTTPS 활성화): cert=%s", cert_path)
        return ctx
    except Exception as exc:
        logger.error("SSL 컨텍스트 초기화 실패: %s", exc)
        return None


async def start_web_server(
    host: str = WEB_HOST,
    port: int = WEB_PORT,
    ssl_context: ssl.SSLContext | None = None,
) -> web.AppRunner | None:
    """웹 서버(bot.web.server) 이벤트 루프 안에서 비차단으로 WebSocket/HTTP 서버를 기동한다."""
    if not WEB_ENABLED:
        logger.info("WEB_ENABLED=0 — 웹 API 서버 기동을 건너뜁니다.")
        return None

    if ssl_context is None:
        ssl_context = get_ssl_context()

    web_app = create_web_app()
    runner = web.AppRunner(web_app, access_log=None)
    await runner.setup()
    try:
        site = web.TCPSite(runner, host=host, port=port, ssl_context=ssl_context)
        await site.start()
        proto = "https" if ssl_context else "http"
        ws_proto = "wss" if ssl_context else "ws"
        logger.info("웹 API 서버 기동 완료: %s://%s:%d (WS: %s://%s:%d/ws)", proto, host, port, ws_proto, host, port)
        return runner
    except OSError as exc:
        logger.warning("웹 API 서버 포트(%s:%d) 바인딩 실패(무시): %s", host, port, exc)
        await runner.cleanup()
        return None


_instance_lock_file = None


def _acquire_instance_lock() -> bool:
    """오직 하나의 웹 서버(bot.web.server) 프로세스만 실행되도록 OS 레벨 배타적 파일 락을 획득한다."""
    global _instance_lock_file
    lock_path = os.path.join(LOGS_DIR, "web.lock")
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        _instance_lock_file = open(lock_path, "w")
        fcntl.flock(_instance_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _instance_lock_file.write(f"{os.getpid()}\n")
        _instance_lock_file.flush()
        return True
    except (BlockingIOError, OSError):
        return False


def main() -> None:
    """단독 프로세스로 웹 API 서버를 실행한다."""
    if not WEB_ENABLED:
        logger.info("WEB_ENABLED=0 — 웹 API 서버 기동을 건너뜁니다.")
        sys.exit(0)

    if not _acquire_instance_lock():
        logger.error("이미 다른 web_server 인스턴스가 실행 중입니다. 중복 실행을 방지하기 위해 종료합니다.")
        sys.exit(1)

    web_log = setup_web_logger()
    ssl_ctx = get_ssl_context()
    proto = "https" if ssl_ctx else "http"
    web_log.info("웹 API 서버 시작 (독립 프로세스 모드): %s://%s:%d", proto, WEB_HOST, WEB_PORT)
    web_app = create_web_app()
    web.run_app(web_app, host=WEB_HOST, port=WEB_PORT, ssl_context=ssl_ctx, access_log=None, shutdown_timeout=2.0)


if __name__ == "__main__":
    main()
