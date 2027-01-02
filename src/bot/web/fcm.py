"""fcm — Firebase Cloud Messaging (HTTP v1) 토큰 관리 및 백그라운드 푸시 발송 모듈."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from typing import Any
from urllib.parse import quote

import requests
from aiohttp import web

from bot.core.bot_logger import logger
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import STATE_DIR

try:
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2 import service_account
    _GOOGLE_AUTH_AVAILABLE = True
except Exception:
    GoogleAuthRequest = None  # type: ignore[assignment]
    service_account = None  # type: ignore[assignment]
    _GOOGLE_AUTH_AVAILABLE = False

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_TOKENS_FILE = os.path.join(STATE_DIR, "fcm_tokens.json")
_DEFAULT_FCM_TOKENS_FILE = FCM_TOKENS_FILE
FCM_ENDPOINT_TEMPLATE = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"


def _is_fcm_live_suppressed() -> bool:
    from bot.web.push import is_live_push_suppressed
    return is_live_push_suppressed(FCM_TOKENS_FILE, _DEFAULT_FCM_TOKENS_FILE)

CHANNEL_CHAT = "oshyun_chat"
CHANNEL_MASTER = "oshyun_master"
CHANNEL_ERROR = "oshyun_error"
CHANNEL_DIGEST = "oshyun_digest"
CHANNEL_PROGRESS = "oshyun_progress"
VALID_CHANNELS = frozenset({
    CHANNEL_CHAT,
    CHANNEL_MASTER,
    CHANNEL_ERROR,
    CHANNEL_DIGEST,
    CHANNEL_PROGRESS,
})

# 방별 진행 중 FCM 알림 스로틀 상태 {room_key: {"lastSentAt": float, "lastFeed": str, "title": str}}
_active_progress_rooms: dict[str, dict[str, Any]] = {}
PROGRESS_UPDATE_MIN_INTERVAL_SECONDS = 8.0
PROGRESS_ROOM_TTL_SECONDS = 2 * 3600.0
_bg_fcm_tasks: set[asyncio.Task[Any]] = set()

# 자격증명 파일 경로/mtime 기반 캐시 (토큰 리프레시 재사용)
_creds_lock = threading.Lock()
_cached_creds_meta: tuple[str, float] | None = None
_cached_creds: Any = None
_cached_project_id: str = ""


def get_fcm_credentials_path() -> str:
    """FCM 서비스 계정 JSON 경로를 반환한다."""
    return (
        os.getenv("FCM__CREDENTIALS_FILE")
        or os.getenv("FCM_CREDENTIALS_FILE")
        or os.path.join(STATE_DIR, "firebase-service-account.json")
    ).strip()


def _read_service_account_info(path: str) -> dict[str, Any] | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        logger.warning("[fcm] 서비스 계정 파일 읽기 실패 (%s): %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    if not (data.get("project_id") and data.get("client_email") and data.get("private_key")):
        return None
    return data


def is_fcm_configured() -> bool:
    """FCM 서비스 계정 자격증명이 유효하게 설정되어 있는지 확인한다."""
    if not _GOOGLE_AUTH_AVAILABLE:
        return False
    return _read_service_account_info(get_fcm_credentials_path()) is not None


def _get_credentials_and_project() -> tuple[Any, str]:
    """캐시된 Google OAuth2 서비스 계정 자격증명과 project_id를 반환한다."""
    global _cached_creds_meta, _cached_creds, _cached_project_id
    if not _GOOGLE_AUTH_AVAILABLE or service_account is None:
        return None, ""
    path = get_fcm_credentials_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _cached_creds_meta = None
        _cached_creds = None
        _cached_project_id = ""
        return None, ""

    meta = (path, mtime)
    if _cached_creds_meta == meta and _cached_creds is not None and _cached_project_id:
        return _cached_creds, _cached_project_id

    info = _read_service_account_info(path)
    if not info:
        return None, ""

    try:
        creds = service_account.Credentials.from_service_account_info(info, scopes=[FCM_SCOPE])
    except Exception as exc:
        logger.warning("[fcm] 서비스 계정 자격증명 초기화 실패: %s", exc)
        return None, ""

    _cached_creds_meta = meta
    _cached_creds = creds
    _cached_project_id = str(info["project_id"]).strip()
    return creds, _cached_project_id


def _get_access_token_and_project() -> tuple[str, str]:
    """동기 스레드에서 호출: 유효한 OAuth2 액세스 토큰과 project_id를 반환한다."""
    with _creds_lock:
        creds, project_id = _get_credentials_and_project()
        if creds is None or not project_id or GoogleAuthRequest is None:
            return "", ""
        if not creds.valid:
            creds.refresh(GoogleAuthRequest())
        return str(creds.token or ""), project_id


def list_fcm_tokens() -> list[dict[str, Any]]:
    """저장된 모든 FCM 디바이스 토큰 레코드를 반환한다."""
    raw = read_json(FCM_TOKENS_FILE, [], expect_type=list)
    return [item for item in raw if isinstance(item, dict) and item.get("token")]


def upsert_fcm_token(
    token: str,
    *,
    device_name: str = "",
    platform: str = "android",
    user_agent: str = "",
) -> bool:
    """FCM 디바이스 토큰을 token 기준으로 추가/갱신한다."""
    clean_token = str(token or "").strip()
    if not clean_token:
        return False

    now = time.time()
    tokens = list_fcm_tokens()
    updated = False
    for entry in tokens:
        if entry.get("token") == clean_token:
            if device_name:
                entry["deviceName"] = device_name
            entry["platform"] = platform or entry.get("platform", "android")
            if user_agent:
                entry["userAgent"] = user_agent
            entry["updatedAt"] = now
            updated = True
            break
    if not updated:
        tokens.append({
            "token": clean_token,
            "deviceName": device_name,
            "platform": platform or "android",
            "userAgent": user_agent,
            "createdAt": now,
            "updatedAt": now,
        })
    write_json_atomic(FCM_TOKENS_FILE, tokens, indent=2)
    return True


def remove_fcm_token(token: str) -> bool:
    """만료되었거나 해제된 FCM 토큰을 삭제한다."""
    clean = str(token or "").strip()
    if not clean:
        return False
    tokens = list_fcm_tokens()
    filtered = [entry for entry in tokens if entry.get("token") != clean]
    if len(filtered) == len(tokens):
        return False
    write_json_atomic(FCM_TOKENS_FILE, filtered, indent=2)
    return True


def classify_notification_channel(payload: dict[str, Any]) -> str:
    """알림 페이로드 성격에 따라 Android 알림 채널 ID를 분류한다."""
    explicit = str(payload.get("channel") or "").strip()
    if explicit in VALID_CHANNELS:
        return explicit

    if (
        payload.get("type") == "error"
        or payload.get("isError") is True
        or payload.get("isSuccess") is False
    ):
        return CHANNEL_ERROR

    turn_type = str(payload.get("turnType") or "").strip()
    if turn_type == "digest" or payload.get("isDigest") is True:
        return CHANNEL_DIGEST

    room_id = str(payload.get("roomId") or "").strip()
    if (
        room_id == "__core__"
        or turn_type == "delegation_result"
        or bool(payload.get("bypassedFromRoomId"))
    ):
        return CHANNEL_MASTER

    return CHANNEL_CHAT


def build_fcm_message(token: str, notification: dict[str, Any]) -> dict[str, Any]:
    """FCM HTTP v1 data-only 메시지 페이로드를 생성한다."""
    room_id = str(notification.get("roomId") or "")
    channel = classify_notification_channel(notification)
    url = str(notification.get("url") or (f"/?room={quote(room_id)}" if room_id else "/"))
    data = {
        "eventType": str(notification.get("eventType") or "message"),
        "title": str(notification.get("title") or "[Second Bot] 알림"),
        "body": str(notification.get("body") or "답변이 도착했습니다."),
        "roomId": room_id,
        "msgId": str(notification.get("msgId") or ""),
        "tag": str(notification.get("tag") or (f"room-{room_id or 'general'}")),
        "url": url,
        "turnType": str(notification.get("turnType") or ""),
        "isError": "true" if notification.get("isError") else "false",
        "channel": channel,
    }
    for extra_key in ("startedAt", "versionCode", "versionName"):
        val = notification.get(extra_key)
        if val is not None and str(val) != "":
            data[extra_key] = str(val)
    return {
        "message": {
            "token": token,
            "data": data,
            "android": {
                "priority": "HIGH",
            },
        }
    }


def _resolve_progress_room_info(room_id: str) -> tuple[str, bool]:
    """진행 중 알림용 (방 제목, 하위 에이전트 방 여부)를 반환한다."""
    if not room_id:
        return "Second Bot", False
    try:
        from bot.web.push import _extract_clean_agent_name, _is_master_room, _resolve_room_info

        title, is_child = _resolve_room_info(room_id)
        if _is_master_room(room_id, title):
            return "마스터", is_child
        clean = _extract_clean_agent_name(title) or title
        return clean or "Second Bot", is_child
    except Exception:
        return room_id, False


def _short_text(raw: Any, max_len: int = 80) -> str:
    text = " ".join(str(raw or "").split()).strip()
    if not text:
        return ""
    return (text[: max_len - 1] + "…") if len(text) > max_len else text


def pop_progress_room(room_id: str | None) -> bool:
    """방의 활성 진행 FCM 추적 상태를 제거하고, 존재했는지 여부를 반환한다."""
    room_key = str(room_id or "").strip() or "__default__"
    return _active_progress_rooms.pop(room_key, None) is not None


def _normalize_started_at_ms(raw: Any, now_ts: float) -> int:
    """초(s) 또는 밀리초(ms) 타임스탬프를 밀리초(ms) 정수로 정규화한다."""
    fallback_ms = int(now_ts * 1000)
    if raw is None or raw == "":
        return fallback_ms
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return fallback_ms
    if val <= 0:
        return fallback_ms
    started_ms = int(val) if val >= 1_000_000_000_000 else int(val * 1000)
    return min(started_ms, fallback_ms)


def build_progress_fcm_notification(payload: dict[str, Any]) -> dict[str, Any] | None:
    """WS started/progress/agent_step/cancelled 이벤트로부터 진행 중 FCM 페이로드를 생성한다."""
    if not isinstance(payload, dict):
        return None
    msg_type = str(payload.get("type") or "").strip()
    room_id = str(payload.get("roomId") or "").strip()
    room_key = room_id or "__default__"
    now_ts = time.time()

    if msg_type == "started":
        title, is_child = _resolve_progress_room_info(room_id)
        if is_child:
            return None
        user_preview = _short_text(payload.get("userText"), max_len=50)
        body = f"응답 생성 중… ({user_preview})" if user_preview else "응답 생성 중…"
        started_ms = _normalize_started_at_ms(payload.get("startedAt"), now_ts)
        # 장기 미정리 방 상태(TTL 초과) 정리
        stale_keys = [
            k for k, st in _active_progress_rooms.items()
            if (now_ts - float(st.get("lastSentAt") or 0.0)) > PROGRESS_ROOM_TTL_SECONDS
        ]
        for k in stale_keys:
            _active_progress_rooms.pop(k, None)
        _active_progress_rooms[room_key] = {
            "lastSentAt": now_ts,
            "lastFeed": body,
            "title": title,
            "startedAtMs": started_ms,
        }
        return {
            "eventType": "progress_start",
            "title": title,
            "body": body,
            "roomId": room_id,
            "channel": CHANNEL_PROGRESS,
            "tag": f"progress-{room_key}",
            "startedAt": started_ms,
        }

    if msg_type in ("progress", "agent_step"):
        state = _active_progress_rooms.get(room_key)
        if not state:
            return None
        if now_ts - float(state.get("lastSentAt") or 0.0) < PROGRESS_UPDATE_MIN_INTERVAL_SECONDS:
            return None
        if msg_type == "agent_step":
            step = payload.get("step") if isinstance(payload.get("step"), dict) else {}
            feed = _short_text(step.get("summary") or step.get("label") or step.get("tool") or payload.get("feed"))
        else:
            feed = _short_text(payload.get("feed") or payload.get("text"))
        if not feed or feed == state.get("lastFeed"):
            return None
        state["lastSentAt"] = now_ts
        state["lastFeed"] = feed
        return {
            "eventType": "progress_update",
            "title": str(state.get("title") or "Second Bot"),
            "body": feed,
            "roomId": room_id,
            "channel": CHANNEL_PROGRESS,
            "tag": f"progress-{room_key}",
            "startedAt": state.get("startedAtMs") or int(now_ts * 1000),
        }

    if msg_type == "cancelled":
        had_active = _active_progress_rooms.pop(room_key, None) is not None
        if not had_active and not room_id:
            return None
        return {
            "eventType": "progress_cancel",
            "title": "Second Bot",
            "body": "",
            "roomId": room_id,
            "channel": CHANNEL_PROGRESS,
            "tag": f"progress-{room_key}",
        }

    return None


def _on_fcm_task_done(task: asyncio.Task) -> None:
    _bg_fcm_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("[fcm] 백그라운드 진행 FCM 태스크 예외: %s", exc)


def _dispatch_fcm_task(notification: dict[str, Any]) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(send_fcm_notification(notification))
    _bg_fcm_tasks.add(task)
    task.add_done_callback(_on_fcm_task_done)


def schedule_fcm_progress_for_ws_payload(payload: dict[str, Any]) -> None:
    """WS started/progress/agent_step/cancelled 이벤트에 대해 진행 중 FCM 알림을 비동기 예약한다."""
    notif = build_progress_fcm_notification(payload)
    if notif is None:
        return
    if _is_fcm_live_suppressed():
        return
    if not is_fcm_configured() or not list_fcm_tokens():
        return
    _dispatch_fcm_task(notif)


def schedule_fcm_progress_done(room_id: str | None) -> None:
    """Silent 턴 종료 시 남아있는 진행 중 FCM 알림을 닫기 위한 정리 메시지를 예약한다."""
    if _is_fcm_live_suppressed():
        return
    if not is_fcm_configured() or not list_fcm_tokens():
        return
    clean_room_id = str(room_id or "").strip()
    room_key = clean_room_id or "__default__"
    _dispatch_fcm_task({
        "eventType": "progress_done",
        "title": "Second Bot",
        "body": "",
        "roomId": clean_room_id,
        "channel": CHANNEL_PROGRESS,
        "tag": f"progress-{room_key}",
    })


def _should_remove_token_for_response(status_code: int, response_text: str) -> bool:
    """FCM HTTP 응답이 영구적 토큰 무효(UNREGISTERED / invalid token)인지 판별한다."""
    if status_code == 404:
        return True
    if status_code == 400:
        try:
            body = json.loads(response_text)
        except Exception:
            body = {}
        err = body.get("error") if isinstance(body, dict) else {}
        if isinstance(err, dict):
            details = err.get("details") or []
            for detail in details:
                if isinstance(detail, dict) and detail.get("errorCode") == "UNREGISTERED":
                    return True
            msg = str(err.get("message") or "").lower()
            if "not a valid fcm registration token" in msg or "unregistered" in msg:
                return True
    return False


def _send_fcm_sync(
    endpoint: str,
    access_token: str,
    token: str,
    notification: dict[str, Any],
) -> tuple[str, int, str]:
    payload = build_fcm_message(token, notification)
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=8)
    if 200 <= resp.status_code < 300:
        return "sent", resp.status_code, ""
    return "error", resp.status_code, resp.text or ""


async def send_fcm_notification(notification: dict[str, Any]) -> dict[str, int]:
    """등록된 모든 FCM 디바이스에 data-only 알림을 비동기 발송한다."""
    if not is_fcm_configured():
        return {"sent": 0, "failed": 0, "removed": 0}
    if _is_fcm_live_suppressed():
        return {"sent": 0, "failed": 0, "removed": 0}

    tokens = list_fcm_tokens()
    if not tokens:
        return {"sent": 0, "failed": 0, "removed": 0}

    try:
        access_token, project_id = await asyncio.to_thread(_get_access_token_and_project)
    except Exception as exc:
        logger.warning("[fcm] OAuth2 액세스 토큰 발급 실패: %s", exc)
        return {"sent": 0, "failed": len(tokens), "removed": 0}

    if not access_token or not project_id:
        return {"sent": 0, "failed": len(tokens), "removed": 0}

    endpoint = FCM_ENDPOINT_TEMPLATE.format(project_id=project_id)

    async def _send_one(entry: dict[str, Any]) -> str:
        tok = str(entry.get("token") or "")
        if not tok:
            return "failed"
        try:
            outcome, status_code, resp_text = await asyncio.to_thread(
                _send_fcm_sync,
                endpoint,
                access_token,
                tok,
                notification,
            )
            if outcome == "sent":
                return "sent"
            if _should_remove_token_for_response(status_code, resp_text):
                remove_fcm_token(tok)
                logger.info("[fcm] 만료/무효 토큰 제거 (status=%s): %s…", status_code, tok[:16])
                return "removed"
            logger.warning("[fcm] 푸시 발송 실패 (status=%s): %s", status_code, resp_text[:200])
            return "failed"
        except Exception as exc:
            logger.warning("[fcm] 푸시 발송 예외: %s", exc)
            return "failed"

    results = await asyncio.gather(*(_send_one(e) for e in tokens), return_exceptions=True)
    counts = {"sent": 0, "failed": 0, "removed": 0}
    for r in results:
        if isinstance(r, str) and r in counts:
            counts[r] += 1
        else:
            counts["failed"] += 1
    return counts


def register_fcm_routes(web_app: web.Application) -> None:
    """FCM 토큰 등록·해제·상태·테스트 및 안드로이드 인라인 답장 API를 등록한다."""

    async def handle_fcm_status(_request: web.Request) -> web.Response:
        return web.json_response({
            "ok": True,
            "configured": is_fcm_configured(),
            "tokenCount": len(list_fcm_tokens()),
        })

    async def handle_fcm_register(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "잘못된 JSON 요청입니다."}, status=400)
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)
        token = str(data.get("token") or "").strip()
        device_name = str(data.get("deviceName") or "").strip()
        platform = str(data.get("platform") or "android").strip()
        ua = request.headers.get("User-Agent", "")
        if not upsert_fcm_token(token, device_name=device_name, platform=platform, user_agent=ua):
            return web.json_response({"ok": False, "error": "유효하지 않은 FCM 토큰입니다."}, status=400)
        return web.json_response({"ok": True})

    async def handle_fcm_unregister(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "잘못된 JSON 요청입니다."}, status=400)
        token = str((data or {}).get("token") or "").strip() if isinstance(data, dict) else ""
        removed = remove_fcm_token(token)
        return web.json_response({"ok": True, "removed": removed})

    async def handle_fcm_test(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        room_id = str(data.get("roomId") or "").strip()
        channel = str(data.get("channel") or CHANNEL_CHAT).strip()
        if channel not in VALID_CHANNELS:
            channel = CHANNEL_CHAT
        title = str(data.get("title") or "[Second Bot] FCM 테스트 알림").strip()
        body = str(data.get("body") or "안드로이드 네이티브 FCM 알림이 정상적으로 수신되었습니다.").strip()
        notif = {
            "title": title,
            "body": body,
            "roomId": room_id,
            "tag": "oshyun-fcm-test",
            "url": f"/?room={quote(room_id)}" if room_id else "/",
            "channel": channel,
            "isError": channel == CHANNEL_ERROR,
        }
        res = await send_fcm_notification(notif)
        return web.json_response({"ok": True, "configured": is_fcm_configured(), **res})

    async def handle_quick_reply(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "잘못된 JSON 요청입니다."}, status=400)
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "JSON 객체가 필요합니다."}, status=400)

        text = str(data.get("text") or "").strip()
        if not text:
            return web.json_response({"ok": False, "error": "답장 내용이 비어 있습니다."}, status=400)
        room_id = str(data.get("roomId") or "").strip() or None

        from bot.web.room_queue import enqueue_room_turn

        try:
            await enqueue_room_turn(
                room_id=room_id,
                user_text=text,
                channel="android_reply",
            )
        except Exception as exc:
            logger.exception("[fcm] 인라인 빠른 답장 큐 적재 실패: %s", exc)
            return web.json_response({"ok": False, "error": f"답장 전송 실패: {exc}"}, status=500)

        return web.json_response({"ok": True, "roomId": room_id or "__default__"})

    web_app.router.add_get("/api/fcm/status", handle_fcm_status)
    web_app.router.add_post("/api/fcm/register", handle_fcm_register)
    web_app.router.add_post("/api/fcm/unregister", handle_fcm_unregister)
    web_app.router.add_post("/api/fcm/test", handle_fcm_test)
    web_app.router.add_post("/api/chat/quick-reply", handle_quick_reply)
