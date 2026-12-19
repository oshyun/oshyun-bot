"""web_server — Flutter Web 및 실시간 대화/음성, 세컨드브레인 볼트 파일 관리 API 서버.

기능별 서브모듈로 분해되어 있으며, 하위 호환성을 위해 모든 엔드포인트와 심볼을 파사드로 재수출(Re-export)한다:
- web_auth: 비밀 토큰 게이트웨이, 세션 쿠키 서명 및 무차별 대입 방어
- web_speech: 한국어 신경망 음성 합성(edge-tts) 및 TTS 텍스트 정제
- web_vault: Obsidian 볼트 파일 탐색/읽기/쓰기/생성 REST API
- web_rooms: 대화방 인덱스(SQLite SSOT), 히스토리, 세션 관리, 첨부파일 업로드
- web_room_queue/web_job_recovery/web_turn_execution: 비동기 워커 큐(FIFO), 백그라운드 재부착 및 턴 실행기
- web_orchestrator: 총괄 에이전트(Core Orchestrator) 및 마스터 슈퍼바이저 세션 제어
"""

from __future__ import annotations

import asyncio
import fcntl
import gzip
import html
import json
import os
import re
import ssl
import subprocess
import sys
import time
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
from bot.core.paths import CHATS_DIR, CHAT_ROOMS_FILE, CODEDIR, DEFAULT_SSL_CERT_FILE, DEFAULT_SSL_KEY_FILE, JOBS_DIR, LOGS_DIR, ROOT_DIR, STATE_DIR, WEB_JOBS_FILE, WORKDIR, normalize_workdir_path

CHAT_ROOMS_BACKUP_FILE = os.path.join(STATE_DIR, "chat_rooms_backup.json")

# ── agent_engine 심볼 Re-export (테스트 mock 호환용) ──────────────────────
import bot.engine.agent_engine as agent_engine
from bot.engine.agent_engine import ENGINE_LABELS, ENGINES, clear_session, get_coding_mode, get_effort, get_engine, get_model, get_model_candidates, get_model_labels, get_session, get_session_workdir, get_supported_efforts, get_cached_agy_usage, refresh_agy_models_cache, refresh_agy_quota_cache, register_quota_update_listener, run_agy_models_refresh_loop, run_agy_quota_refresh_loop, unregister_quota_update_listener, kill_job, set_coding_mode, set_effort, set_engine, set_model, set_session, set_session_workdir, spawn_agent, update_last_activity, watch_agent

# ── 서브모듈 심볼 Re-export (100% 하위 호환성 보장) ───────────────────────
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
from bot.web.speech import AVAILABLE_TTS_VOICES, DEFAULT_TTS_VOICE, VALID_TTS_MODES, VALID_TTS_VOICE_IDS, _current_tts_mode, _current_tts_voice, clean_text_for_speech, deduplicate_speech_text, handle_tts, synthesize_edge_tts_mp3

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
from bot.web.orchestrator import _WebServerSupervisorHost, _resolve_orchestrator_target_room, handle_orchestrator_agent_delete, handle_orchestrator_agent_preview, handle_orchestrator_agent_upsert, handle_orchestrator_agents_get, handle_orchestrator_archive_session, handle_orchestrator_dispatch, handle_orchestrator_graph, handle_orchestrator_memory_get, handle_orchestrator_memory_post, handle_orchestrator_skill_post, handle_orchestrator_notify, handle_orchestrator_patrol_trigger, handle_orchestrator_read, handle_orchestrator_reset, handle_orchestrator_sessions, handle_orchestrator_summaries, handle_orchestrator_summary_update, handle_orchestrator_room_mark_read, handle_orchestrator_task_update, handle_orchestrator_tasks, handle_prompt_detail, handle_prompt_reset, handle_prompt_save, handle_prompts_list, handle_task_events_callback, reset_core_orchestrator_state

from bot.web.ws import handle_websocket

# 모듈 레벨 백그라운드 태스크 바인딩( cleanup 시 NameError 방지 ). 실제 값은 기동 시 할당되며,
# SSOT 는 web_runtime_state — 여기엔 로컬 참조만 둔다.
_master_supervisor: Any = None
_master_supervisor_task: Any = None
_scheduler_task: Any = None
_burn_recover_task: Any = None
_zombie_reaper_task: Any = None
_container_reconcile_task: Any = None
_agy_models_refresh_task: Any = None
_agy_quota_refresh_task: Any = None
_idle_compact_task: Any = None

# ── 웹 서버 기본 설정 ─────────────────────────────────────────────────────
WEB_ENABLED = os.getenv("WEB_ENABLED", os.getenv("VOICE_WEB_ENABLED", "1")).strip() != "0"
WEB_HOST = os.getenv("WEB_HOST", os.getenv("VOICE_WEB_HOST", "127.0.0.1")).strip() or "127.0.0.1"
WEB_PORT = int(os.getenv("WEB_PORT", os.getenv("VOICE_WEB_PORT", "8765")).strip() or "8765")
INTERNAL_STATIC_DIR = os.path.join(
    ROOT_DIR, "src", "bot", "web", "static"
)
DEFAULT_WEB_BUILD_DIR = INTERNAL_STATIC_DIR
WEB_STATIC_DIR = (
    os.getenv("WEB_STATIC_DIR", os.getenv("VOICE_WEB_STATIC_DIR", "")).strip() or DEFAULT_WEB_BUILD_DIR
)


def build_status_payload() -> dict:
    """현재 에이전트·모델·세션·TTS 음성 목록 상태를 담은 단일 페이로드를 생성한다."""
    current_engine = get_engine()
    current_model = get_model()
    is_coding = get_coding_mode()
    session_namespace = "coding_" if is_coding else ""
    return {
        "type": "status",
        "engine": current_engine,
        "engineLabel": ENGINE_LABELS.get(current_engine, current_engine),
        "model": current_model,
        "effort": get_effort(),
        "codingMode": is_coding,
        "sessionId": get_session(ns=session_namespace),
        "workdir": (CODEDIR or WORKDIR) if is_coding else WORKDIR,
        "vaultDir": WORKDIR,
        "codeDir": CODEDIR,
        "availableEngines": [
            {"id": engine_id, "label": ENGINE_LABELS.get(engine_id, engine_id)}
            for engine_id in ENGINES
        ],
        "availableModels": [
            {
                "id": model_id,
                "label": model_label,
                "supportedEfforts": list(get_supported_efforts(current_engine, model_id)),
            }
            for model_id, model_label in get_model_labels(current_engine).items()
        ],
        "supportedEfforts": list(get_supported_efforts(current_engine, current_model)),
        "ttsVoices": list(AVAILABLE_TTS_VOICES),
        "defaultTtsVoice": DEFAULT_TTS_VOICE,
        "ttsVoice": web_speech._current_tts_voice,
        "ttsMode": web_speech._current_tts_mode,
        "supportedTtsModes": [
            {"id": "off", "label": "사용 안 함 (기본값 · 음소거)"},
            {"id": "voice_only", "label": "음성 질문 시에만 낭독"},
            {"id": "always", "label": "항상 낭독 (텍스트 및 음성 모두)"},
        ],
        "activeRuns": build_active_runs_payload(),
        "usage": get_cached_agy_usage(allow_refresh=True),
        "agents": agent_configs.list_agent_configs(),
        "orchestratorRoomIds": list(agent_configs.get_orchestrator_room_ids()),
        "googleAuth": {
            "hasCredentials": default_google_auth.has_credentials,
            "hasToken": default_google_auth.has_token,
            "isAuthenticated": default_google_auth.is_authenticated(),
        },
    }


def get_mac_address_for_ip(ip_address: str) -> str:
    """주어진 IP에 대한 MAC 주소를 조회한다 (로컬호스트, LAN ARP 테이블, 또는 외부망 식별)."""
    if not ip_address or ip_address in ("127.0.0.1", "::1", "localhost"):
        try:
            output = subprocess.check_output(
                ["ifconfig", "en0"], stderr=subprocess.DEVNULL, text=True
            )
            match = re.search(r"ether\s+([0-9a-fA-F:]{11,17})", output)
            if match:
                parts = [p.zfill(2) for p in match.group(1).lower().split(":")]
                return ":".join(parts)
        except Exception:
            pass
        return "로컬 호스트"

    # 로컬 네트워크 기기인 경우 ARP 테이블 조회
    try:
        output = subprocess.check_output(
            ["arp", "-n", ip_address], stderr=subprocess.DEVNULL, text=True
        )
        match = re.search(r"\s+at\s+([0-9a-fA-F:]{11,17})\s+", output)
        if match:
            mac_str = match.group(1).lower()
            if "(incomplete)" not in mac_str:
                parts = [p.zfill(2) for p in mac_str.split(":")]
                return ":".join(parts)
    except Exception:
        pass

    if ip_address.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.3")):
        return "조회 불가 (LAN ARP 미등록)"

    return "외부망 접속 (WAN 라우팅에 의해 은닉)"


async def handle_status(request: web.Request) -> web.Response:
    """GET /api/status — 현재 봇 설정, 세션 상태 및 클라이언트 접속 IP/MAC 조회."""
    payload = build_status_payload()
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    real_ip = request.headers.get("X-Real-IP", "").strip()
    if forwarded:
        client_ip = forwarded.split(",")[0].strip()
    elif real_ip:
        client_ip = real_ip
    else:
        client_ip = request.remote or "알 수 없음"

    client_mac = get_mac_address_for_ip(client_ip)

    if client_ip in ("192.168.0.1", "192.168.1.1", "10.0.0.1"):
        ip_type = "nat_loopback"
        ip_desc = "iptime 공유기 게이트웨이 (내부 Wi-Fi에서 DDNS 접속 시 헤어핀 NAT SNAT 적용)"
        mac_label = f"{client_mac} (iptime 공유기)" if ":" in client_mac else client_mac
    elif client_ip in ("127.0.0.1", "::1", "localhost"):
        ip_type = "localhost"
        ip_desc = "로컬호스트 직접 접속 (서버 본체)"
        mac_label = f"{client_mac} (서버 본체)" if ":" in client_mac else client_mac
    elif client_ip.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.3")):
        ip_type = "lan"
        ip_desc = "내부 로컬 Wi-Fi / 유선 LAN 단말 직접 접속"
        mac_label = client_mac
    else:
        ip_type = "wan"
        ip_desc = "외부 공인망 / 모바일 LTE·5G 접속"
        mac_label = client_mac

    payload["clientIp"] = client_ip
    payload["clientMac"] = mac_label
    payload["ipType"] = ip_type
    payload["ipDescription"] = ip_desc
    return web.json_response(payload)


async def handle_usage(request: web.Request) -> web.Response:
    """GET /api/usage — 현재 AGY 쿼터 잔여량(5시간/주간) 요약 및 캐시 상태 반환."""
    refresh_param = request.query.get("refresh", "").lower() in ("1", "true", "yes")
    if refresh_param:
        await refresh_agy_quota_cache()
    usage = get_cached_agy_usage(allow_refresh=True)
    return web.json_response({
        "status": "ok",
        "usage": usage,
    }, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


async def handle_settings(request: web.Request) -> web.Response:
    """POST /api/settings — 엔진·모델·Effort·코딩모드 변경 및 세션 초기화."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "유효하지 않은 JSON 요청입니다."}, status=400)

    requested_engine = payload.get("engine")
    engine_changed = False
    if isinstance(requested_engine, str) and requested_engine in ENGINES:
        if requested_engine != get_engine():
            set_engine(requested_engine)
            engine_changed = True

    requested_model = payload.get("model")
    if isinstance(requested_model, str) and requested_model.strip():
        clean_model = requested_model.strip()
        curr_eng = get_engine()
        candidates = get_model_candidates(curr_eng)
        if not engine_changed or clean_model in candidates or any(clean_model.startswith(c) for c in candidates):
            set_model(clean_model)

    if "effort" in payload:
        requested_effort = payload.get("effort")
        set_effort(requested_effort if requested_effort else None)

    if "codingMode" in payload and isinstance(payload.get("codingMode"), bool):
        requested_coding = payload["codingMode"]
        if requested_coding and not CODEDIR:
            return web.json_response(
                {"error": "AGENT_CODEDIR가 설정되지 않아 코딩 모드를 켤 수 없습니다."},
                status=400,
            )
        set_coding_mode(requested_coding)

    if payload.get("resetSession"):
        session_namespace = "coding_" if get_coding_mode() else ""
        clear_session(ns=session_namespace)
        vault_log("🆕 세션 리셋", f"[웹/음성앱] {session_namespace or 'vault'} 세션 수동 초기화")

    requested_tts_voice = payload.get("ttsVoice")
    if isinstance(requested_tts_voice, str) and requested_tts_voice in VALID_TTS_VOICE_IDS:
        web_speech._current_tts_voice = requested_tts_voice

    requested_tts_mode = payload.get("ttsMode")
    if isinstance(requested_tts_mode, str) and requested_tts_mode in VALID_TTS_MODES:
        web_speech._current_tts_mode = requested_tts_mode

    resp_payload = build_status_payload()
    resp_payload["ok"] = True
    resp_payload["status"] = "ok"
    return web.json_response(resp_payload)


async def handle_client_errors(request: web.Request) -> web.Response:
    """POST /api/client-errors — 브라우저/모바일 PWA 런타임 예외, 워치독 타임아웃, 브레드크럼 수집."""
    client_ip = _get_client_ip(request)
    try:
        if request.content_type == "application/json":
            payload = await request.json()
        else:
            body_text = await request.text()
            payload = json.loads(body_text) if body_text else {}
    except Exception as exc:
        payload = {"type": "RAW_PAYLOAD_ERROR", "message": str(exc)}

    err_type = str(payload.get("type") or "CLIENT_ERROR").strip()
    msg = str(payload.get("message") or "").strip()
    url = str(payload.get("url") or "").strip()
    breadcrumbs = payload.get("breadcrumbs")
    crumbs_summary = ""
    if isinstance(breadcrumbs, list) and breadcrumbs:
        crumbs_summary = f" | 최근 {len(breadcrumbs)}건: " + json.dumps(breadcrumbs[-5:], ensure_ascii=False)

    logger.warning(
        "[client_telemetry] IP=%s | type=%s | msg=%s | url=%s%s",
        client_ip,
        err_type,
        msg,
        url,
        crumbs_summary,
    )
    return web.json_response({"ok": True})


async def handle_fallback_dashboard(request: web.Request) -> web.Response:
    """Flutter Web 빌드가 아직 준비되지 않은 환경에서 기본 상태 및 안내를 서빙한다."""
    status_data = build_status_payload()
    return web.Response(
        text=f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <link rel="alternate icon" href="/favicon.ico">
  <title>oshyun-bot Dashboard</title>
  <style>
    body {{
      background: #0B0F19; color: #F8FAFC;
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      padding: 24px; margin: 0;
    }}
    .card {{
      max-width: 600px; margin: 40px auto; background: #1E293B;
      padding: 24px; border-radius: 16px; border: 1px solid #334155;
    }}
    h1 {{ font-size: 20px; color: #38BDF8; margin-top: 0; }}
    .badge {{
      display: inline-block; background: #10B981; color: white;
      font-size: 11px; font-weight: bold; padding: 4px 10px; border-radius: 20px;
    }}
    .stat-row {{ margin: 12px 0; font-size: 14px; display: flex; justify-content: space-between; }}
    .btn {{
      display: inline-block; background: #EF4444; color: white; text-decoration: none;
      padding: 10px 16px; border-radius: 8px; font-size: 13px; font-weight: 600; border: none; cursor: pointer;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
      <h1>oshyun-bot Hub</h1>
      <span class="badge">보안 세션 활성</span>
    </div>
    <p style="color: #94A3B8; font-size: 13px;">외부 보안 게이트웨이 인증을 통과하였습니다. 시스템이 정상 가동 중입니다.</p>
    <hr style="border: 0; border-top: 1px solid #334155; margin: 16px 0;">
    <div class="stat-row"><span style="color:#94A3B8;">기본 엔진</span><span><b>{status_data.get('engineLabel')}</b> ({status_data.get('model')})</span></div>
    <div class="stat-row"><span style="color:#94A3B8;">볼트 경로</span><span><code>{status_data.get('workdir')}</code></span></div>
    <div class="stat-row"><span style="color:#94A3B8;">WebSocket 주소</span><span><code>/ws</code></span></div>
    <div class="stat-row"><span style="color:#94A3B8;">볼트 탐색 API</span><span><code>/api/vault/tree</code></span></div>
    <hr style="border: 0; border-top: 1px solid #334155; margin: 16px 0;">
    <form method="POST" action="/logout">
      <button type="submit" class="btn">세션 로그아웃</button>
    </form>
  </div>
</body>
</html>""",
        content_type="text/html",
    )


async def _trigger_schedule_in_master(schedule_entry: dict, master_prompt: str) -> None:
    """정기 작업 시점 도래/수동 실행 시 항상 마스터 에이전트(__core__) 턴을 트리거한다.

    schedule_entry 에 target_agent 가 지정되어 있어도 하위 에이전트를 직접 실행하지 않고,
    마스터(__core__)가 프롬프트 내 권장 위임 힌트를 해석해 전문화된 하위 에이전트를 트리거하고
    결과는 마스터 방(__core__)에 보고/노출되도록 일원화한다.
    """
    if not master_prompt:
        return
    import bot.core.agent_configs as agent_configs

    target_room_id = CORE_ROOM_ID
    agent_cfg = agent_configs.get_agent_config(CORE_ROOM_ID)
    room_title = (agent_cfg.get("name") if agent_cfg else None) or "마스터 오케스트레이터"
    ns = (agent_cfg.get("sessionNamespace") if agent_cfg else None) or "core_"

    chat_db.get_or_create_room(
        target_room_id,
        session_id=None,
        title=room_title,
        channel="orchestrator",
    )
    raw_sid = _room_session_ids.get(target_room_id) or get_session(ns=ns)
    target_sid = raw_sid if chat_db.is_valid_session_id(raw_sid, target_room_id) else None
    expected_wd = str((agent_cfg or {}).get("workdir") or "").strip() or WORKDIR
    recorded_wd = get_session_workdir(ns=ns)
    if target_sid and recorded_wd:
        exp_canon = normalize_workdir_path(expected_wd)
        rec_canon = normalize_workdir_path(recorded_wd)
        if exp_canon != rec_canon:
            logger.warning(
                "[scheduler] 마스터 에이전트(%s) workdir 변경 감지(%s -> %s) — 기존 세션(%s) 초기화",
                target_room_id,
                rec_canon,
                exp_canon,
                target_sid,
            )
            _room_session_ids.pop(target_room_id, None)
            clear_session(ns=ns)
            chat_db.update_room(target_room_id, clear_session_id=True, workdir=expected_wd)
            target_sid = None
    await enqueue_room_turn(
        room_id=target_room_id,
        user_text=master_prompt,
        is_voice_mode=False,
        client_session_id=target_sid,
        is_new_session=False,
        channel=scheduler.SCHEDULE_TRIGGER_CHANNEL,
    )
    sid = schedule_entry.get("id") or ""
    desc = schedule_entry.get("description") or sid or "정기 작업"
    delegated_target = str(schedule_entry.get("target_agent") or "").strip()
    delegated_cfg = (
        agent_configs.get_agent_config(delegated_target)
        if (delegated_target and delegated_target != CORE_ROOM_ID)
        else None
    )
    delegated_label = (delegated_cfg.get("name") if delegated_cfg else None) or delegated_target
    route_note = (
        f"마스터({CORE_ROOM_ID}) → {delegated_label}"
        if (delegated_target and delegated_target != CORE_ROOM_ID)
        else f"마스터({CORE_ROOM_ID})"
    )
    try:
        await broadcast_ws_json({
            "type": "scheduler_notice",
            "roomId": CORE_ROOM_ID,
            "targetAgent": delegated_target or CORE_ROOM_ID,
            "scheduleId": sid,
            "text": f"🔔 스케줄 [{desc}] → {route_note} 트리거",
        })
    except Exception:
        pass


async def _notify_web_chat(_bot: Any, _chat_id: Any, text: str) -> None:
    """정기 작업 및 토큰 버닝 결과를 웹 통합 DB(마스터 방)와 WebSocket으로 전달한다."""
    if not text:
        return
    try:
        chat_db.get_or_create_room(
            CORE_ROOM_ID,
            session_id=None,
            title="총괄 에이전트 (Core)",
            channel="orchestrator",
        )
        chat_db.add_message(
            room_id=CORE_ROOM_ID,
            role="assistant",
            text=text,
            channel="scheduler",
            session_id=None,
        )
    except Exception as exc:
        logger.warning("[scheduler] 웹 DB 기록 실패: %s", exc)
    try:
        await broadcast_ws_json({"type": "scheduler_notice", "roomId": CORE_ROOM_ID, "text": text})
    except Exception:
        pass


def create_web_app(static_dir: str | None = None) -> web.Application:
    """WebSocket·REST API 및 세컨드브레인 볼트 관리, 보안 게이트웨이 인증, 선택적 Flutter Web 정적 파일 서빙을 포함한 aiohttp 앱을 생성한다."""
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
        global _master_supervisor_task, _scheduler_task, _burn_recover_task, _zombie_reaper_task, _agy_models_refresh_task, _agy_quota_refresh_task, _container_reconcile_task, _idle_compact_task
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
        global _master_supervisor_task, _scheduler_task, _burn_recover_task, _zombie_reaper_task, _agy_models_refresh_task, _agy_quota_refresh_task, _container_reconcile_task, _idle_compact_task
        unregister_quota_update_listener(_broadcast_quota_update)
        for task in (_master_supervisor_task, _scheduler_task, _burn_recover_task, _zombie_reaper_task, _agy_models_refresh_task, _agy_quota_refresh_task, _container_reconcile_task, _idle_compact_task):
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
        web_runtime_state._master_supervisor_task = None
        web_runtime_state._zombie_reaper_task = None
        web_runtime_state.set_shutting_down(False)

    web_app.on_startup.append(_on_web_startup)
    web_app.on_shutdown.append(_on_web_shutdown)
    web_app.on_cleanup.append(_on_web_cleanup)

    # 보안 게이트웨이 인증 엔드포인트
    web_app.router.add_get("/login", handle_login_page)
    web_app.router.add_post("/login", handle_login_submit)
    web_app.router.add_post("/logout", handle_logout)

    # API 엔드포인트
    web_app.router.add_get("/api/status", handle_status)
    web_app.router.add_get("/api/usage", handle_usage)
    web_app.router.add_post("/api/settings", handle_settings)
    web_app.router.add_post("/api/client-errors", handle_client_errors)
    web_app.router.add_post("/api/session/delete", handle_api_delete_session)
    web_app.router.add_post("/api/session/batch-delete", handle_api_delete_session)
    web_app.router.add_post("/api/session/batch-archive", handle_batch_archive_chat_rooms)
    web_app.router.add_post("/api/chat/rooms/batch-archive", handle_batch_archive_chat_rooms)
    web_app.router.add_post("/api/chat/room/rename", handle_api_rename_room)
    web_app.router.add_post("/api/chat/room/settings", handle_api_room_settings)
    web_app.router.add_post("/api/chat/room/container", handle_api_room_container)
    web_app.router.add_post("/api/chat/room/cancel", handle_api_cancel_room)
    web_app.router.add_post("/api/chat/rooms/{room_id}/cancel", handle_api_cancel_room)
    web_app.router.add_post("/api/chat/message/delete", handle_api_delete_message)
    web_app.router.add_post("/api/chat/turn/delete", handle_api_delete_message)
    web_app.router.add_get("/api/tts", handle_tts)
    web_app.router.add_post("/api/tts", handle_tts)
    web_app.router.add_get("/ws", handle_websocket)

    # 사진/파일 업로드 및 첨부파일 서빙 엔드포인트
    web_app.router.add_get("/api/attachments/{filename}", handle_get_attachment)
    web_app.router.add_post("/api/upload", handle_api_upload)
    web_app.router.add_post("/api/attachments/upload", handle_api_upload)

    # 시스템 프롬프트 및 인스트럭션 투명 조회/수정/복원 REST API
    web_app.router.add_get("/api/prompts", handle_prompts_list)
    web_app.router.add_get("/api/prompts/detail", handle_prompt_detail)
    web_app.router.add_post("/api/prompts/save", handle_prompt_save)
    web_app.router.add_post("/api/prompts/reset", handle_prompt_reset)

    # 총괄 에이전트 (Core Orchestrator) 모니터 REST API
    web_app.router.add_get("/api/orchestrator/agents", handle_orchestrator_agents_get)
    web_app.router.add_post("/api/orchestrator/agents", handle_orchestrator_agent_upsert)
    web_app.router.add_post("/api/orchestrator/agents/delete", handle_orchestrator_agent_delete)
    web_app.router.add_delete("/api/orchestrator/agents/{agent_id}", handle_orchestrator_agent_delete)
    web_app.router.add_get("/api/orchestrator/agents/preview", handle_orchestrator_agent_preview)
    web_app.router.add_post("/api/orchestrator/agents/preview", handle_orchestrator_agent_preview)
    web_app.router.add_get("/api/orchestrator/sessions", handle_orchestrator_sessions)
    web_app.router.add_get("/api/orchestrator/summaries", handle_orchestrator_summaries)
    web_app.router.add_get("/api/orchestrator/session/read", handle_orchestrator_read)
    web_app.router.add_post("/api/orchestrator/session/summary", handle_orchestrator_summary_update)
    web_app.router.add_post("/api/orchestrator/dispatch", handle_orchestrator_dispatch)
    web_app.router.add_post("/api/orchestrator/notify", handle_orchestrator_notify)
    web_app.router.add_get("/api/orchestrator/graph", handle_orchestrator_graph)
    web_app.router.add_get("/api/orchestrator/memory", handle_orchestrator_memory_get)
    web_app.router.add_post("/api/orchestrator/memory", handle_orchestrator_memory_post)
    web_app.router.add_post("/api/orchestrator/skill", handle_orchestrator_skill_post)
    web_app.router.add_post("/api/orchestrator/reset", handle_orchestrator_reset)
    web_app.router.add_get("/api/orchestrator/tasks", handle_orchestrator_tasks)
    web_app.router.add_post("/api/orchestrator/task/update", handle_orchestrator_task_update)
    web_app.router.add_post("/api/orchestrator/room/mark-read", handle_orchestrator_room_mark_read)
    web_app.router.add_post("/api/orchestrator/patrol/trigger", handle_orchestrator_patrol_trigger)
    web_app.router.add_post("/api/orchestrator/session/archive", handle_orchestrator_archive_session)
    web_app.router.add_post("/api/orchestrator/containers/classify", handle_api_containers_classify)
    web_app.router.add_post("/v1/callbacks/task-events", handle_task_events_callback)
    web_app.router.add_post("/api/orchestrator/task-events", handle_task_events_callback)

    # 대화방 및 메시지 히스토리 / 백업
    web_app.router.add_get("/api/chat/rooms", handle_chat_rooms)
    web_app.router.add_get("/api/chat/rooms/search", handle_search_chat_rooms)
    web_app.router.add_post("/api/chat/rooms/archive", handle_archive_chat_room)
    web_app.router.add_post("/api/chat/rooms/{room_id}/archive", handle_archive_chat_room)
    web_app.router.add_get("/api/chat/rooms/backup", handle_chat_rooms_backup)
    web_app.router.add_post("/api/chat/rooms/backup", handle_chat_rooms_backup_save)
    web_app.router.add_get("/api/chat/history", handle_chat_history)
    web_app.router.add_get("/api/chat/container-messages", handle_chat_container_messages)

    # 정기 작업(Schedules) 및 토큰 버닝(Token Burn) 자동화 API
    web_app.router.add_get("/api/schedules", handle_schedules_list)
    web_app.router.add_post("/api/schedules", handle_schedules_create)
    web_app.router.add_patch("/api/schedules/{id}", handle_schedules_update)
    web_app.router.add_put("/api/schedules/{id}", handle_schedules_update)
    web_app.router.add_delete("/api/schedules/{id}", handle_schedules_delete)
    web_app.router.add_post("/api/schedules/{id}/run", handle_schedules_run)
    web_app.router.add_get("/api/burn/status", handle_burn_status)
    web_app.router.add_post("/api/burn/todo", handle_burn_todo_create)
    web_app.router.add_delete("/api/burn/todo/{id}", handle_burn_todo_delete)
    web_app.router.add_post("/api/burn/run", handle_burn_run)

    # 세컨드브레인 볼트 파일 관리 엔드포인트
    web_app.router.add_get("/api/vault/tree", handle_vault_tree)
    web_app.router.add_get("/api/vault/recent", handle_vault_recent)
    web_app.router.add_get("/api/vault/file", handle_vault_get_file)
    web_app.router.add_post("/api/vault/file", handle_vault_save_file)
    web_app.router.add_post("/api/vault/create", handle_vault_create_file)

    # Google OAuth2 및 Gmail 연동 API
    web_app.router.add_get("/api/google/status", handle_google_status)
    web_app.router.add_post("/api/google/credentials", handle_google_credentials)
    web_app.router.add_get("/api/google/auth/url", handle_google_auth_url)
    web_app.router.add_get("/api/google/auth/callback", handle_google_auth_callback)
    web_app.router.add_post("/api/google/auth/code", handle_google_auth_code)
    web_app.router.add_post("/api/google/disconnect", handle_google_disconnect)
    web_app.router.add_get("/api/gmail/status", handle_gmail_status)
    web_app.router.add_post("/api/gmail/sync", handle_gmail_sync)
    web_app.router.add_post("/api/gmail/trash", handle_gmail_trash)
    web_app.router.add_post("/api/schedules/ensure-gmail", handle_schedules_ensure_gmail)

    # Web Push (VAPID) 구독 및 테스트 API
    from bot.web.push import register_push_routes
    register_push_routes(web_app)

    resolved_static_dir = static_dir if static_dir is not None else WEB_STATIC_DIR
    index_html_path = os.path.join(resolved_static_dir, "index.html")
    sw_js_path = os.path.join(resolved_static_dir, "sw.js")
    manifest_json_path = os.path.join(resolved_static_dir, "manifest.json")
    if os.path.isdir(resolved_static_dir) and os.path.isfile(index_html_path):

        _index_gz_cache: dict[str, Any] = {"mtime": None, "data": b""}

        def _resolve_room_meta_for_pwa(room_id: str) -> dict[str, str]:
            """PWA 매니페스트 및 딥링크 SSR용 대화방 메타데이터 해석."""
            clean_id = str(room_id or "").strip()
            if not clean_id:
                return {"id": "", "title": "second-bot", "short_title": "second-bot"}

            special_titles = {
                CORE_ROOM_ID: "마스터 오케스트레이터",
                "__expert_general__": "일반 대화",
                "__expert_vault__": "세컨브레인 볼트",
                "__expert_coding__": "봇 개발",
            }
            if clean_id in special_titles:
                t = special_titles[clean_id]
                return {"id": clean_id, "title": t, "short_title": t[:12]}

            try:
                import bot.core.agent_configs as agent_configs
                cfg = agent_configs.get_agent_config(clean_id)
                if cfg and cfg.get("name"):
                    t = str(cfg["name"]).strip()
                    return {"id": clean_id, "title": t, "short_title": t[:12]}
            except Exception:
                pass

            try:
                r = chat_db.get_room(clean_id)
                if r and r.get("title"):
                    t = str(r["title"]).strip()
                    return {"id": clean_id, "title": t, "short_title": t[:12]}
            except Exception:
                pass

            return {"id": clean_id, "title": "대화방", "short_title": "대화방"}

        async def serve_manifest(request: web.Request) -> web.Response:
            """PWA Web App Manifest 동적 서빙.
            
            특정 room_id가 전달되면 해당 대화방 고유의 start_url, id, name, short_name을 주입하고,
            최근 활성 대화방 바로가기(shortcuts)를 동적으로 제공한다.
            """
            room_id = request.query.get("room", "").strip()
            base_manifest: dict[str, Any] = {}
            if os.path.isfile(manifest_json_path):
                try:
                    with open(manifest_json_path, "r", encoding="utf-8") as f:
                        base_manifest = json.load(f)
                except Exception:
                    pass
            if not base_manifest:
                base_manifest = {
                    "name": "second-bot Hub",
                    "short_name": "second-bot",
                    "start_url": "/",
                    "id": "/",
                    "scope": "/",
                    "display": "standalone",
                    "launch_handler": {
                        "client_mode": "focus-existing"
                    },
                    "background_color": "#FFFFFF",
                    "theme_color": "#FFFFFF",
                }

            manifest_data = dict(base_manifest)
            manifest_data.setdefault("launch_handler", {"client_mode": "focus-existing"})
            if room_id:
                meta = _resolve_room_meta_for_pwa(room_id)
                manifest_data["name"] = f"{meta['title']} - second-bot"
                manifest_data["short_name"] = meta["short_title"]
                manifest_data["start_url"] = f"/?room={room_id}"
                manifest_data["id"] = f"/?room={room_id}"

            # shortcuts 멤버: 4대 핵심 에이전트(봇개발, 세컨브레인, 일반대화, 마스터) 바로가기 보장
            if "shortcuts" not in manifest_data or not manifest_data["shortcuts"]:
                manifest_data["shortcuts"] = [
                    {
                        "name": "봇개발 에이전트",
                        "short_name": "봇개발",
                        "description": "코드 개발, 버그 수정 및 시스템 배포",
                        "url": "/?room=__expert_coding__",
                        "icons": [
                            {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                            {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                        ],
                    },
                    {
                        "name": "세컨브레인 볼트",
                        "short_name": "세컨브레인",
                        "description": "옵시디언 볼트 개인 지식 및 노트 관리",
                        "url": "/?room=__expert_vault__",
                        "icons": [
                            {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                            {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                        ],
                    },
                    {
                        "name": "일반 대화 비서",
                        "short_name": "일반 대화",
                        "description": "자유로운 일상 질의응답 및 범용 비서",
                        "url": "/?room=__expert_general__",
                        "icons": [
                            {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                            {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                        ],
                    },
                    {
                        "name": "마스터 오케스트레이터",
                        "short_name": "마스터",
                        "description": "모든 하위 에이전트 총괄 조율 및 현황",
                        "url": "/?room=__core__",
                        "icons": [
                            {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                            {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                        ],
                    },
                ]

            return web.json_response(
                manifest_data,
                content_type="application/manifest+json",
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                },
            )

        async def serve_index(request: web.Request) -> web.StreamResponse:
            no_cache_headers = {
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "Vary": "Accept-Encoding",
            }
            room_id = request.query.get("room", "").strip()
            accept_enc = request.headers.get("Accept-Encoding", "")

            # room 파라미터가 있는 경우: SSR 동적 메타 태그 및 매니페스트 링크 주입 (iOS Safari / Chrome A2HS 최적화)
            if room_id:
                try:
                    meta = _resolve_room_meta_for_pwa(room_id)
                    with open(index_html_path, "r", encoding="utf-8") as f:
                        raw_html = f.read()

                    title_esc = html.escape(meta["title"])
                    short_title_esc = html.escape(meta["short_title"])
                    room_id_esc = html.escape(room_id)

                    # 1. <title> 갱신
                    raw_html = re.sub(
                        r"<title>.*?</title>",
                        f"<title>{title_esc} - second-bot</title>",
                        raw_html,
                        count=1,
                        flags=re.IGNORECASE,
                    )
                    # 2. apple-mobile-web-app-title 갱신
                    raw_html = re.sub(
                        r'<meta\s+name=["\']apple-mobile-web-app-title["\']\s+content=["\'].*?["\']>',
                        f'<meta name="apple-mobile-web-app-title" content="{short_title_esc}">',
                        raw_html,
                        count=1,
                        flags=re.IGNORECASE,
                    )
                    # 3. manifest 링크 갱신
                    raw_html = re.sub(
                        r'<link\s+([^>]*?)rel=["\']manifest["\']([^>]*?)>',
                        f'<link id="pwa-manifest-link" rel="manifest" href="/manifest.json?room={room_id_esc}">',
                        raw_html,
                        count=1,
                        flags=re.IGNORECASE,
                    )

                    body_bytes = raw_html.encode("utf-8")
                    if "gzip" in accept_enc.lower():
                        return web.Response(
                            body=gzip.compress(body_bytes, compresslevel=6),
                            headers={
                                **no_cache_headers,
                                "Content-Type": "text/html; charset=utf-8",
                                "Content-Encoding": "gzip",
                            },
                        )
                    return web.Response(
                        body=body_bytes,
                        headers={
                            **no_cache_headers,
                            "Content-Type": "text/html; charset=utf-8",
                        },
                    )
                except Exception as ex:
                    logger.warning("PWA SSR index injection failed, falling back to static index: %s", ex)

            if "gzip" in accept_enc.lower():
                try:
                    mtime = os.path.getmtime(index_html_path)
                    if _index_gz_cache["mtime"] != mtime:
                        with open(index_html_path, "rb") as f:
                            raw_bytes = f.read()
                        _index_gz_cache["data"] = gzip.compress(raw_bytes, compresslevel=6)
                        _index_gz_cache["mtime"] = mtime
                    return web.Response(
                        body=_index_gz_cache["data"],
                        headers={
                            **no_cache_headers,
                            "Content-Type": "text/html; charset=utf-8",
                            "Content-Encoding": "gzip",
                        },
                    )
                except OSError:
                    pass

            resp = web.FileResponse(index_html_path)
            for k, v in no_cache_headers.items():
                resp.headers[k] = v
            return resp

        web_app.router.add_get("/manifest.json", serve_manifest)
        web_app.router.add_get("/api/manifest", serve_manifest)

        if os.path.isfile(sw_js_path):
            async def serve_sw(_request: web.Request) -> web.FileResponse:
                resp = web.FileResponse(sw_js_path)
                resp.headers["Content-Type"] = "application/javascript"
                resp.headers["Service-Worker-Allowed"] = "/"
                resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                return resp

            web_app.router.add_get("/sw.js", serve_sw)

        web_app.router.add_get("/", serve_index)
        web_app.router.add_get("/voice", serve_index)
        web_app.router.add_get("/voice/", serve_index)
        web_app.router.add_static("/", resolved_static_dir, show_index=False)
    else:
        web_app.router.add_get("/", handle_fallback_dashboard)
        web_app.router.add_get("/voice", handle_fallback_dashboard)
        web_app.router.add_get("/voice/", handle_fallback_dashboard)

    return web_app


def get_ssl_context() -> ssl.SSLContext | None:
    """반환된 SSL 컨텍스트 또는 SSL 미사용 시 None.
    
    WEB_SSL_ENABLED=0 이면 명시적으로 비활성화한다.
    기본적으로 DEFAULT_SSL_CERT_FILE / DEFAULT_SSL_KEY_FILE 이 존재하면
    자동으로 HTTPS 컨텍스트를 로드한다.
    """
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
