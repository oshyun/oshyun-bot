"""web_system_handlers — 상태·사용량·설정·클라이언트 에러·스케줄 트리거·폴백 대시보드 핸들러."""

from __future__ import annotations

import asyncio
from datetime import datetime
import ipaddress
import json
import re
import subprocess
from typing import Any

from aiohttp import web

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.scheduler.scheduler as scheduler
import bot.web.speech as web_speech
from bot.core.bot_logger import logger, vault_log
from bot.core.paths import CODEDIR, WORKDIR, normalize_workdir_path
from bot.engine.agent_engine import (
    ENGINE_LABELS,
    ENGINES,
    clear_session,
    get_cached_agy_usage,
    get_effort,
    get_engine,
    get_model,
    get_model_candidates,
    get_model_labels,
    get_session,
    get_session_workdir,
    get_supported_efforts,
    refresh_agy_quota_cache,
    set_effort,
    set_engine,
    set_model,
)
from bot.google.google_auth import default_google_auth
from bot.master.master_supervisor import CORE_ROOM_ID
from bot.web.auth import _get_client_ip
from bot.web.runtime_state import (
    _get_mod_attr,
    _room_session_ids,
    broadcast_ws_json,
    build_active_runs_payload,
)
from bot.web.room_queue import enqueue_room_turn
from bot.web.speech import AVAILABLE_TTS_VOICES, DEFAULT_TTS_VOICE, VALID_TTS_MODES, VALID_TTS_VOICE_IDS


def _parse_burn_started_at_ms(active_job: dict[str, Any] | None, lock_info: dict[str, Any] | None) -> int:
    """활성 버닝 작업/락 메타데이터에서 시작 시각(ms)을 추출한다."""
    raw_iso = str((active_job or {}).get("started_at") or (lock_info or {}).get("acquired_at_iso") or "").strip()
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
        except ValueError:
            pass
    raw_ts = (lock_info or {}).get("acquired_at")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return int(raw_ts * 1000)
    return 0


def _build_active_burn_payload() -> dict[str, Any] | None:
    """실행 중인 토큰 버닝 백그라운드 작업(burn.lock/burn_state.json) 요약 페이로드를 반환한다."""
    try:
        from bot.scheduler import burn_runner

        if not burn_runner.is_burn_running():
            return None
        active_job = burn_runner.get_active_burn_job() or {}
        lock_info = burn_runner.get_burn_lock_status() or {}
        return {
            "id": str(active_job.get("id") or "burn-cli-loop"),
            "title": str(active_job.get("title") or "토큰 버닝 자율 개선"),
            "sessionId": str(active_job.get("session_id") or lock_info.get("session_id") or ""),
            "status": "running",
            "startedAt": _parse_burn_started_at_ms(active_job, lock_info),
            "branchName": str(active_job.get("branch_name") or ""),
            "pid": active_job.get("pid") or lock_info.get("pid"),
            "isLocked": bool(lock_info.get("locked")),
        }
    except Exception as exc:
        logger.debug("[system_handlers] activeBurnJob 조회 실패: %s", exc)
        return None


def build_status_payload() -> dict:
    """현재 에이전트·모델·세션·TTS 음성 목록 상태를 담은 단일 페이로드를 생성한다."""
    current_engine = _get_mod_attr("get_engine", get_engine)()
    current_model = _get_mod_attr("get_model", get_model)()
    current_codedir = _get_mod_attr("CODEDIR", CODEDIR)
    current_workdir = _get_mod_attr("WORKDIR", WORKDIR)
    cur_agent_configs = _get_mod_attr("agent_configs", agent_configs)
    cur_google_auth = _get_mod_attr("default_google_auth", default_google_auth)
    cur_speech = _get_mod_attr("web_speech", web_speech)

    return {
        "type": "status",
        "engine": current_engine,
        "engineLabel": ENGINE_LABELS.get(current_engine, current_engine),
        "model": current_model,
        "effort": _get_mod_attr("get_effort", get_effort)(),
        "sessionId": _get_mod_attr("get_session", get_session)(ns=""),
        "workdir": current_workdir,
        "vaultDir": current_workdir,
        "codeDir": current_codedir,
        "availableEngines": [
            {"id": engine_id, "label": ENGINE_LABELS.get(engine_id, engine_id)}
            for engine_id in ENGINES
        ],
        "availableModels": [
            {
                "id": model_id,
                "label": model_label,
                "supportedEfforts": list(_get_mod_attr("get_supported_efforts", get_supported_efforts)(current_engine, model_id)),
            }
            for model_id, model_label in _get_mod_attr("get_model_labels", get_model_labels)(current_engine).items()
        ],
        "supportedEfforts": list(_get_mod_attr("get_supported_efforts", get_supported_efforts)(current_engine, current_model)),
        "ttsVoices": list(AVAILABLE_TTS_VOICES),
        "defaultTtsVoice": DEFAULT_TTS_VOICE,
        "ttsVoice": cur_speech._current_tts_voice,
        "ttsMode": cur_speech._current_tts_mode,
        "supportedTtsModes": [
            {"id": "off", "label": "사용 안 함 (기본값 · 음소거)"},
            {"id": "voice_only", "label": "음성 질문 시에만 낭독"},
            {"id": "always", "label": "항상 낭독 (텍스트 및 음성 모두)"},
        ],
        "activeRuns": _get_mod_attr("build_active_runs_payload", build_active_runs_payload)(),
        "activeBurnJob": _build_active_burn_payload(),
        "usage": _get_mod_attr("get_cached_agy_usage", get_cached_agy_usage)(allow_refresh=True),
        "agents": cur_agent_configs.list_agent_configs(),
        "orchestratorRoomIds": list(cur_agent_configs.get_orchestrator_room_ids()),
        "googleAuth": {
            "hasCredentials": cur_google_auth.has_credentials,
            "hasToken": cur_google_auth.has_token,
            "isAuthenticated": cur_google_auth.is_authenticated(),
        },
    }


def _is_valid_ip_literal(ip_str: str) -> bool:
    """arp 등 외부 명령에 전달할 IP 문자열이 유효한 IPv4/IPv6 리터럴인지 검증한다."""
    try:
        ipaddress.ip_address(ip_str)
        return True
    except ValueError:
        return False


def get_mac_address_for_ip(ip_address: str) -> str:
    """주어진 IP에 대한 MAC 주소를 조회한다 (로컬호스트, LAN ARP 테이블, 또는 외부망 식별)."""
    ip_clean = str(ip_address or "").strip()
    if not ip_clean or ip_clean in ("127.0.0.1", "::1", "localhost"):
        try:
            output = subprocess.check_output(
                ["ifconfig", "en0"], stderr=subprocess.DEVNULL, text=True, timeout=2
            )
            match = re.search(r"ether\s+([0-9a-fA-F:]{11,17})", output)
            if match:
                parts = [p.zfill(2) for p in match.group(1).lower().split(":")]
                return ":".join(parts)
        except Exception:
            pass
        return "로컬 호스트"

    if not _is_valid_ip_literal(ip_clean):
        return "외부망 접속 (WAN 라우팅에 의해 은닉)"

    try:
        output = subprocess.check_output(
            ["arp", "-n", ip_clean], stderr=subprocess.DEVNULL, text=True, timeout=2
        )
        match = re.search(r"\s+at\s+([0-9a-fA-F:]{11,17})\s+", output)
        if match:
            mac_str = match.group(1).lower()
            if "(incomplete)" not in mac_str:
                parts = [p.zfill(2) for p in mac_str.split(":")]
                return ":".join(parts)
    except Exception:
        pass

    if ip_clean.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.", "172.2", "172.3")):
        return "조회 불가 (LAN ARP 미등록)"

    return "외부망 접속 (WAN 라우팅에 의해 은닉)"


async def handle_status(request: web.Request) -> web.Response:
    """GET /api/status — 현재 봇 설정, 세션 상태 및 클라이언트 접속 IP/MAC 조회."""
    payload = _get_mod_attr("build_status_payload", build_status_payload)()
    client_ip = _get_client_ip(request)
    if client_ip == "unknown":
        client_ip = "알 수 없음"

    mac_fn = _get_mod_attr("get_mac_address_for_ip", get_mac_address_for_ip)
    client_mac = await asyncio.to_thread(mac_fn, client_ip)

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
        await _get_mod_attr("refresh_agy_quota_cache", refresh_agy_quota_cache)()
    usage = _get_mod_attr("get_cached_agy_usage", get_cached_agy_usage)(allow_refresh=True)
    return web.json_response(
        {"status": "ok", "usage": usage},
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


async def handle_settings(request: web.Request) -> web.Response:
    """POST /api/settings — 엔진·모델·Effort 변경 및 세션 초기화."""
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "유효하지 않은 JSON 요청입니다."}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"error": "JSON 객체 형식의 요청이 필요합니다."}, status=400)

    get_eng_fn = _get_mod_attr("get_engine", get_engine)
    set_eng_fn = _get_mod_attr("set_engine", set_engine)
    set_model_fn = _get_mod_attr("set_model", set_model)
    set_effort_fn = _get_mod_attr("set_effort", set_effort)
    clear_sess_fn = _get_mod_attr("clear_session", clear_session)
    cur_speech = _get_mod_attr("web_speech", web_speech)

    requested_engine = payload.get("engine")
    engine_changed = False
    if isinstance(requested_engine, str) and requested_engine in ENGINES:
        if requested_engine != get_eng_fn():
            set_eng_fn(requested_engine)
            engine_changed = True

    requested_model = payload.get("model")
    if isinstance(requested_model, str) and requested_model.strip():
        clean_model = requested_model.strip()
        curr_eng = get_eng_fn()
        candidates = _get_mod_attr("get_model_candidates", get_model_candidates)(curr_eng)
        if not engine_changed or clean_model in candidates or any(clean_model.startswith(c) for c in candidates):
            set_model_fn(clean_model)

    if "effort" in payload:
        requested_effort = payload.get("effort")
        set_effort_fn(requested_effort if requested_effort else None)

    if payload.get("resetSession"):
        clear_sess_fn(ns="")
        vault_log("🆕 세션 리셋", "[웹/음성앱] vault 세션 수동 초기화")

    requested_tts_voice = payload.get("ttsVoice")
    if isinstance(requested_tts_voice, str) and requested_tts_voice in VALID_TTS_VOICE_IDS:
        cur_speech._current_tts_voice = requested_tts_voice

    requested_tts_mode = payload.get("ttsMode")
    if isinstance(requested_tts_mode, str) and requested_tts_mode in VALID_TTS_MODES:
        cur_speech._current_tts_mode = requested_tts_mode

    resp_payload = _get_mod_attr("build_status_payload", build_status_payload)()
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
    if not isinstance(payload, dict):
        payload = {"type": "RAW_PAYLOAD_ERROR", "message": str(payload)[:200]}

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
    """정적 웹 빌드가 없는 환경에서 기본 상태 대시보드를 서빙한다."""
    status_data = _get_mod_attr("build_status_payload", build_status_payload)()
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
      background: #FFFFFF; color: #18181B;
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      padding: 24px; margin: 0;
    }}
    .card {{
      max-width: 600px; margin: 40px auto; background: #F4F4F5;
      padding: 24px; border-radius: 16px; border: 1px solid #E6E6E9;
    }}
    h1 {{ font-size: 20px; color: #10B981; margin-top: 0; }}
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
    <p style="color: #52525B; font-size: 13px;">외부 보안 게이트웨이 인증을 통과하였습니다. 시스템이 정상 가동 중입니다.</p>
    <hr style="border: 0; border-top: 1px solid #E6E6E9; margin: 16px 0;">
    <div class="stat-row"><span style="color:#52525B;">기본 엔진</span><span><b>{status_data.get('engineLabel')}</b> ({status_data.get('model')})</span></div>
    <div class="stat-row"><span style="color:#52525B;">볼트 경로</span><span><code>{status_data.get('workdir')}</code></span></div>
    <div class="stat-row"><span style="color:#52525B;">WebSocket 주소</span><span><code>/ws</code></span></div>
    <div class="stat-row"><span style="color:#52525B;">볼트 탐색 API</span><span><code>/api/vault/tree</code></span></div>
    <hr style="border: 0; border-top: 1px solid #E6E6E9; margin: 16px 0;">
    <form method="POST" action="/logout">
      <button type="submit" class="btn">세션 로그아웃</button>
    </form>
  </div>
</body>
</html>""",
        content_type="text/html",
    )


async def _trigger_schedule_in_master(schedule_entry: dict, master_prompt: str) -> None:
    """정기 작업 시점 도래/수동 실행 시 항상 마스터 에이전트(__core__) 턴을 트리거한다."""
    if not master_prompt:
        return
    cur_agent_configs = _get_mod_attr("agent_configs", agent_configs)
    cur_chat_db = _get_mod_attr("chat_db", chat_db)
    cur_room_sids = _get_mod_attr("_room_session_ids", _room_session_ids)
    cur_get_session = _get_mod_attr("get_session", get_session)
    cur_get_wd = _get_mod_attr("get_session_workdir", get_session_workdir)
    cur_clear_session = _get_mod_attr("clear_session", clear_session)
    cur_enqueue = _get_mod_attr("enqueue_room_turn", enqueue_room_turn)
    cur_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    cur_workdir = _get_mod_attr("WORKDIR", WORKDIR)

    target_room_id = CORE_ROOM_ID
    agent_cfg = cur_agent_configs.get_agent_config(CORE_ROOM_ID)
    room_title = (agent_cfg.get("name") if agent_cfg else None) or "마스터"
    ns = (agent_cfg.get("sessionNamespace") if agent_cfg else None) or "core_"

    cur_chat_db.get_or_create_room(
        target_room_id,
        session_id=None,
        title=room_title,
        channel="orchestrator",
    )
    raw_sid = cur_room_sids.get(target_room_id) or cur_get_session(ns=ns)
    target_sid = raw_sid if cur_chat_db.is_valid_session_id(raw_sid, target_room_id) else None
    expected_wd = str((agent_cfg or {}).get("workdir") or "").strip() or cur_workdir
    recorded_wd = cur_get_wd(ns=ns)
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
            cur_room_sids.pop(target_room_id, None)
            cur_clear_session(ns=ns)
            cur_chat_db.update_room(target_room_id, clear_session_id=True, workdir=expected_wd)
            target_sid = None
    await cur_enqueue(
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
        cur_agent_configs.get_agent_config(delegated_target)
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
        await cur_broadcast({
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
    cur_chat_db = _get_mod_attr("chat_db", chat_db)
    cur_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    try:
        cur_chat_db.get_or_create_room(
            CORE_ROOM_ID,
            session_id=None,
            title="총괄 에이전트 (Core)",
            channel="orchestrator",
        )
        cur_chat_db.add_message(
            room_id=CORE_ROOM_ID,
            role="assistant",
            text=text,
            channel="scheduler",
            session_id=None,
        )
    except Exception as exc:
        logger.warning("[scheduler] 웹 DB 기록 실패: %s", exc)
    try:
        await cur_broadcast({"type": "scheduler_notice", "roomId": CORE_ROOM_ID, "text": text})
    except Exception:
        pass
