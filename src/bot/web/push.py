"""web_push — VAPID 기반 Web Push 구독 관리 및 백그라운드 푸시 발송 모듈."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
from typing import Any
from urllib.parse import quote

from aiohttp import web

from bot.core.a2ui_parser import parse_a2ui_components
from bot.core.bot_logger import logger
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import STATE_DIR

try:
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
    _WEBPUSH_AVAILABLE = True
except Exception:
    Vapid = None  # type: ignore[assignment]
    WebPushException = Exception  # type: ignore[assignment]
    webpush = None  # type: ignore[assignment]
    _WEBPUSH_AVAILABLE = False


VAPID_KEYS_FILE = os.path.join(STATE_DIR, "vapid_keys.json")
PUSH_SUBSCRIPTIONS_FILE = os.path.join(STATE_DIR, "push_subscriptions.json")
_DEFAULT_PUSH_SUBSCRIPTIONS_FILE = PUSH_SUBSCRIPTIONS_FILE
DEFAULT_VAPID_SUBJECT = "mailto:admin@oshyun.duckdns.org"

_RECENT_PUSH_WINDOW_SECONDS = 10.0
_recent_push_sent: dict[tuple[str, str, str], float] = {}

_INTERNAL_RECOVERY_NOISE_PATTERNS = (
    "서버 재시작으로 작업 중단됨",
    "서버 재시작으로 답변이 중단되었습니다",
    "비정상 종료 감지 및 자동 회수되었습니다",
)


def is_live_push_suppressed(store_file: str, default_store_file: str) -> bool:
    """테스트 실행 중 실 운영 토큰/구독 파일로 실제 푸시가 발송되는 사고를 차단한다."""
    if os.getenv("OSHYUN_ALLOW_TEST_PUSH") == "1":
        return False
    if os.getenv("OSHYUN_DISABLE_REAL_PUSH") == "1":
        return True
    argv0 = os.path.basename(sys.argv[0]).lower() if sys.argv else ""
    in_test_runner = (
        bool(os.getenv("PYTEST_CURRENT_TEST"))
        or any(tok in argv0 for tok in ("unittest", "pytest", "py.test"))
        or any(arg in ("unittest", "pytest") for arg in sys.argv[:3])
    )
    if not in_test_runner:
        return False
    try:
        return os.path.abspath(store_file) == os.path.abspath(default_store_file)
    except Exception:
        return True


def _is_internal_recovery_noise(payload: dict[str, Any]) -> bool:
    """서버 재시작·좀비 회수 등 내부 상태 복구 알림(중복/소음)인지 판별한다."""
    turn_type = str(payload.get("turnType") or "").strip()
    if turn_type == "system_recovery":
        return True
    raw_msg = " ".join(
        str(payload.get(k) or "")
        for k in ("message", "error", "text", "result")
    )
    return any(pat in raw_msg for pat in _INTERNAL_RECOVERY_NOISE_PATTERNS)


def _is_duplicate_push(notification: dict[str, Any]) -> bool:
    """동일 (roomId, title, body) 알림이 짧은 시간 내 중복 발송되는 것을 억제한다."""
    now = time.monotonic()
    stale = [k for k, ts in _recent_push_sent.items() if now - ts > _RECENT_PUSH_WINDOW_SECONDS]
    for k in stale:
        _recent_push_sent.pop(k, None)
    key = (
        str(notification.get("roomId") or ""),
        str(notification.get("title") or ""),
        str(notification.get("body") or ""),
    )
    last_ts = _recent_push_sent.get(key)
    if last_ts is not None and (now - last_ts) < _RECENT_PUSH_WINDOW_SECONDS:
        return True
    _recent_push_sent[key] = now
    return False


def _get_vapid_subject() -> str:
    return (os.getenv("WEB__VAPID_SUBJECT") or os.getenv("VAPID_SUBJECT") or DEFAULT_VAPID_SUBJECT).strip()


def ensure_vapid_keys() -> dict[str, str]:
    """VAPID 공개키/개인키 쌍을 로드하거나 없으면 자동 생성하여 STATE_DIR에 저장한다."""
    env_pub = (os.getenv("WEB__VAPID_PUBLIC_KEY") or os.getenv("VAPID_PUBLIC_KEY") or "").strip()
    env_priv = (os.getenv("WEB__VAPID_PRIVATE_KEY") or os.getenv("VAPID_PRIVATE_KEY") or "").strip()
    if env_pub and env_priv:
        return {"publicKey": env_pub, "privatePem": env_priv.replace("\\n", "\n")}

    stored = read_json(VAPID_KEYS_FILE, {}, expect_type=dict)
    pub = str(stored.get("publicKey") or "").strip()
    priv_pem = str(stored.get("privatePem") or "").strip()
    if pub and priv_pem:
        return {"publicKey": pub, "privatePem": priv_pem}

    if not _WEBPUSH_AVAILABLE or Vapid is None:
        return {"publicKey": "", "privatePem": ""}

    vapid = Vapid()
    vapid.generate_keys()
    raw_pub = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    pub = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode("ascii")
    priv_pem = vapid.private_pem().decode("utf-8")
    write_json_atomic(VAPID_KEYS_FILE, {"publicKey": pub, "privatePem": priv_pem, "createdAt": time.time()}, indent=2)
    try:
        os.chmod(VAPID_KEYS_FILE, 0o600)
    except OSError:
        pass
    logger.info("[web_push] 새 VAPID 키 쌍 생성 완료: %s", VAPID_KEYS_FILE)
    return {"publicKey": pub, "privatePem": priv_pem}


def get_vapid_public_key() -> str:
    """클라이언트 PushManager.subscribe()용 VAPID 공개키(URL-safe base64)를 반환한다."""
    return ensure_vapid_keys().get("publicKey", "")


def list_subscriptions() -> list[dict[str, Any]]:
    """저장된 모든 Web Push 구독 레코드 목록을 반환한다."""
    raw = read_json(PUSH_SUBSCRIPTIONS_FILE, [], expect_type=list)
    return [item for item in raw if isinstance(item, dict) and item.get("endpoint")]


def upsert_subscription(subscription: dict[str, Any], *, user_agent: str = "") -> bool:
    """Web Push 구독 정보를 endpoint 기준으로 추가/갱신한다."""
    if not isinstance(subscription, dict):
        return False
    endpoint = str(subscription.get("endpoint") or "").strip()
    keys = subscription.get("keys")
    if not endpoint or not isinstance(keys, dict):
        return False
    p256dh = str(keys.get("p256dh") or "").strip()
    auth = str(keys.get("auth") or "").strip()
    if not p256dh or not auth:
        return False

    now = time.time()
    subs = list_subscriptions()
    updated = False
    for entry in subs:
        if entry.get("endpoint") == endpoint:
            entry["keys"] = {"p256dh": p256dh, "auth": auth}
            entry["userAgent"] = user_agent or entry.get("userAgent", "")
            entry["updatedAt"] = now
            updated = True
            break
    if not updated:
        subs.append({
            "endpoint": endpoint,
            "keys": {"p256dh": p256dh, "auth": auth},
            "userAgent": user_agent,
            "createdAt": now,
            "updatedAt": now,
        })
    write_json_atomic(PUSH_SUBSCRIPTIONS_FILE, subs, indent=2)
    return True


def remove_subscription(endpoint: str) -> bool:
    """만료되었거나 해제된 Web Push 구독을 endpoint로 삭제한다."""
    clean = str(endpoint or "").strip()
    if not clean:
        return False
    subs = list_subscriptions()
    filtered = [s for s in subs if s.get("endpoint") != clean]
    if len(filtered) == len(subs):
        return False
    write_json_atomic(PUSH_SUBSCRIPTIONS_FILE, filtered, indent=2)
    return True


_A2UI_BLOCK_RE = re.compile(r"```a2ui\s*([\s\S]*?)```", re.IGNORECASE)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_HR_RE = re.compile(r"^\s*[-*_]{3,}\s*$")
_ERR_HEADER_RE = re.compile(
    r"^⚠️\s*(?:\*\*)?\[[^\]]+\](?:\*\*)?\s*하위 작업이 중단되었거나 오류가 발생했습니다\.?$"
)
_ERR_FOOTER_RE = re.compile(r"^👉\s*상단 칩을 클릭하여.*$")
_INTERIM_LINE_RE = re.compile(
    r"(?:"
    r"백그라운드에서\s*실행\s*중"
    r"|실행\s*중입니다\..*(?:완료되면|끝나면|이어서)"
    r"|(?:완료되면|끝나면).*이어서\s*진행하겠습니다"
    r"|^(?:전체|단위)?\s*테스트.*실행\s*중입니다\.?$"
    r"|^잠시만\s*기다려"
    r"|^확인\s*중입니다\.?$"
    r"|^작업.*진행\s*중입니다\.?$"
    r")"
)


def _format_a2ui_item(block: dict[str, Any]) -> list[str]:
    """단일 a2ui 컴포넌트를 알림용 읽기 쉬운 텍스트 줄 목록으로 변환한다."""
    comp = str(block.get("c") or "").strip().lower()
    data = block.get("d")
    if not isinstance(data, dict) or comp == "actions":
        return []

    lines: list[str] = []
    title = str(data.get("title") or "").strip()
    if title:
        lines.append(title)

    if comp == "callout":
        msg = str(data.get("m") or "").strip()
        if msg:
            lines.append(msg)
    elif comp == "accordion":
        content = str(data.get("content") or "").strip()
        if content:
            lines.append(content)
    elif comp in ("kv", "metrics", "steps"):
        items = data.get("items")
        if isinstance(items, list):
            for item in items[:5]:
                if not isinstance(item, dict):
                    continue
                k = str(item.get("k") or "").strip()
                v = str(item.get("v") or "").strip()
                badge = str(item.get("badge") or "").strip()
                if k and v:
                    head = f"{k} ({badge})" if badge else k
                    lines.append(f"• {head}: {v}")
                elif k:
                    lines.append(f"• {k}" + (f" ({badge})" if badge else ""))
                elif v:
                    lines.append(f"• {v}")
    return lines


def _extract_final_a2ui_lines(text: str) -> list[str]:
    """응답 내 a2ui 블록에서 최종 핵심 요약(callout 우선) 줄 목록을 추출한다."""
    all_blocks: list[dict[str, Any]] = []
    for match in _A2UI_BLOCK_RE.finditer(text):
        all_blocks.extend(parse_a2ui_components(match.group(1)))

    if not all_blocks:
        return []

    last_callout: list[str] = []
    last_detail: list[str] = []
    for block in all_blocks:
        comp = str(block.get("c") or "").strip().lower()
        lines = _format_a2ui_item(block)
        if not lines:
            continue
        if comp == "callout":
            last_callout = lines
        else:
            last_detail = lines

    if last_callout:
        return last_callout + last_detail
    return last_detail


def _clean_markdown_table_line(line: str) -> str | None:
    """마크다운 표 행을 정리하고 구분선 행은 제거한다."""
    if _TABLE_SEP_RE.match(line):
        return None
    stripped = line.strip()
    if "|" in stripped and (stripped.startswith("|") or stripped.endswith("|")):
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        cells = [c for c in cells if c]
        if not cells:
            return None
        if len(cells) == 2:
            return f"• {cells[0]}: {cells[1]}"
        return "• " + " · ".join(cells)
    return line


def _finalize_push_lines(lines: list[str], max_len: int) -> str:
    result = "\n".join(lines[:5]).strip()
    if not result:
        return "답변이 완료되었습니다."
    if len(result) > max_len:
        return result[: max_len - 1].rstrip() + "…"
    return result


def clean_push_body(raw: str | None, max_len: int = 180) -> str:
    """중간 진행 문구를 제외하고 최종 응답 핵심(a2ui 우선)만 알림 본문으로 정제한다."""
    if not raw:
        return "답변이 완료되었습니다."
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")

    # 최종 응답에 a2ui 블록이 있으면 앞선 중간 안내/착수 문구를 배제하고 핵심 요약만 사용
    final_a2ui_lines = _extract_final_a2ui_lines(text)
    if final_a2ui_lines:
        return _finalize_push_lines(final_a2ui_lines, max_len)

    text = _A2UI_BLOCK_RE.sub("", text)
    text = _CODE_BLOCK_RE.sub(" [코드] ", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[(?:link:)?([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)

    cleaned_lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line or _HR_RE.match(line) or _ERR_HEADER_RE.match(line) or _ERR_FOOTER_RE.match(line):
            continue
        table_cleaned = _clean_markdown_table_line(line)
        if table_cleaned is None:
            continue
        line = table_cleaned
        line = re.sub(r"^(?:#{1,6}|>)\s+", "", line)
        line = re.sub(r"^[-*+]\s+", "• ", line)
        line = re.sub(r"[*_~]{1,3}([^*_~]+)[*_~]{1,3}", r"\1", line)
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            cleaned_lines.append(line)

    non_interim_lines = [line for line in cleaned_lines if not _INTERIM_LINE_RE.search(line)]
    if non_interim_lines:
        cleaned_lines = non_interim_lines

    return _finalize_push_lines(cleaned_lines, max_len)


def _resolve_room_info(room_id: str) -> tuple[str, bool]:
    """(방 제목, 하위 에이전트 방 여부)를 반환한다."""
    if not room_id:
        return "대화방", False
    try:
        import bot.core.chat_db as chat_db
        room = chat_db.get_room(room_id)
        if isinstance(room, dict):
            title = str(room.get("title") or "").strip() or room_id
            is_child = bool(room.get("parentAgentId") or room.get("isOrchestratorChild"))
            return title, is_child
    except Exception:
        pass
    return room_id, False


def should_push_for_payload(payload: dict[str, Any]) -> bool:
    """WebSocket 브로드캐스트 페이로드가 Web Push 발송 대상인지 판별한다."""
    if not isinstance(payload, dict):
        return False
    if payload.get("type") not in ("result", "error"):
        return False
    notify_level = str(payload.get("notifyLevel") or ("silent" if payload.get("silentNotification") else "alert")).lower()
    if notify_level == "silent" or bool(payload.get("silentNotification")):
        return False

    turn_type = str(payload.get("turnType") or "").strip()
    if turn_type in ("delegation_ack", "internal_report", "system_recovery"):
        return False

    if _is_internal_recovery_noise(payload):
        return False

    room_id = str(payload.get("roomId") or "").strip()
    is_bypass = bool(payload.get("bypassedFromRoomId") or turn_type == "delegation_result")

    # 이중 방어: 바이패스 완료 보고가 아닌 턴에 활성 위임(delegatedRooms)이 연결되어 있으면
    # 마스터의 위임 안내 턴으로 간주하여 푸시 알림을 발송하지 않는다.
    if not is_bypass:
        delegated_rooms = payload.get("delegatedRooms")
        if isinstance(delegated_rooms, list) and any(
            isinstance(d, dict) and d.get("status") != "error" and not d.get("failed")
            for d in delegated_rooms
        ):
            return False

    if not is_bypass and room_id:
        _, is_child = _resolve_room_info(room_id)
        if is_child:
            return False
    return True


_MASTER_ROOM_TITLES = {"마스터", "마스터 에이전트", "마스터 오케스트레이터"}


def _is_master_room(room_id: str, room_title: str) -> bool:
    return room_id == "__core__" or room_title.strip() in _MASTER_ROOM_TITLES


def _extract_clean_agent_name(raw_name: Any) -> str:
    """'세컨브레인 (긴 채팅명)' 형태에서 순수 에이전트명만 추출한다."""
    name = str(raw_name or "").strip()
    if not name:
        return ""
    paren_idx = name.find(" (")
    if paren_idx > 0 and name.endswith(")"):
        name = name[:paren_idx].strip()
    return name


def _format_notification_title(
    base_title: str,
    *,
    is_bypass: bool,
    is_error: bool,
    agent_name: Any,
) -> str:
    """알림 제목을 '발신처 · 세부 맥락' 형식으로 간결하게 조합한다."""
    if is_bypass:
        agent_label = _extract_clean_agent_name(agent_name)
        if agent_label and agent_label != "하위 에이전트":
            if agent_label == base_title:
                return f"{base_title} · 오류" if is_error else base_title
            return f"{base_title} · {agent_label} 오류" if is_error else f"{base_title} · {agent_label}"
        return f"{base_title} · 오류" if is_error else f"{base_title} · 작업 완료"
    if is_error:
        return f"{base_title} · 오류"
    return base_title


def build_push_notification(payload: dict[str, Any]) -> dict[str, Any]:
    """WS result/error 페이로드로부터 Service Worker용 Web Push JSON을 생성한다."""
    room_id = str(payload.get("roomId") or "").strip()
    msg_id = payload.get("msgId") or payload.get("slotMsgId") or ""
    turn_type = str(payload.get("turnType") or "").strip()
    is_error = (payload.get("type") == "error") or (payload.get("isSuccess") is False)
    room_title, _ = _resolve_room_info(room_id)
    if room_title == room_id and payload.get("agentName"):
        room_title = _extract_clean_agent_name(payload.get("agentName")) or str(payload.get("agentName"))

    is_bypass = bool(payload.get("bypassedFromRoomId") or turn_type == "delegation_result")
    base_title = "마스터" if _is_master_room(room_id, room_title) else (_extract_clean_agent_name(room_title) or room_title or "알림")
    title = _format_notification_title(
        base_title,
        is_bypass=is_bypass,
        is_error=is_error,
        agent_name=payload.get("agentName"),
    )

    raw_text = payload.get("message") or payload.get("error") or payload.get("text") or payload.get("result") or ""
    body = clean_push_body(str(raw_text))

    tag = f"msg-{msg_id}" if msg_id else f"room-{room_id or 'general'}"
    url = f"/?room={quote(room_id)}" if room_id else "/"

    from bot.web.fcm import classify_notification_channel

    channel = classify_notification_channel({
        **payload,
        "roomId": room_id,
        "turnType": turn_type,
        "isError": is_error,
    })

    return {
        "title": title,
        "body": body,
        "roomId": room_id,
        "msgId": msg_id,
        "tag": tag,
        "url": url,
        "turnType": turn_type,
        "isError": is_error,
        "channel": channel,
    }


def _load_vapid_key(raw_key: str | bytes) -> Any:
    """PEM 문자열, 파일 경로, 또는 raw base64url 문자열을 pywebpush용 Vapid 객체로 변환한다."""
    if Vapid is None:
        return raw_key
    if isinstance(raw_key, str) and len(raw_key) < 260 and "\n" not in raw_key and os.path.isfile(raw_key):
        return Vapid.from_file(raw_key)
    text = raw_key if isinstance(raw_key, str) else raw_key.decode("utf-8", errors="ignore")
    if "-----BEGIN" in text:
        pem_bytes = text.replace("\\n", "\n").strip().encode("utf-8")
        return Vapid.from_pem(pem_bytes)
    return Vapid.from_string(text.strip())


async def send_push_notification(notification: dict[str, Any]) -> dict[str, int]:
    """등록된 모든 Web Push 구독자에게 알림을 비동기 발송하고 만료 구독을 정리한다."""
    if not _WEBPUSH_AVAILABLE or webpush is None:
        return {"sent": 0, "failed": 0, "removed": 0}
    if is_live_push_suppressed(PUSH_SUBSCRIPTIONS_FILE, _DEFAULT_PUSH_SUBSCRIPTIONS_FILE):
        return {"sent": 0, "failed": 0, "removed": 0}

    subs = list_subscriptions()
    if not subs:
        return {"sent": 0, "failed": 0, "removed": 0}

    keys = ensure_vapid_keys()
    priv_pem = keys.get("privatePem") or ""
    if not priv_pem:
        return {"sent": 0, "failed": 0, "removed": 0}

    try:
        vapid_key = _load_vapid_key(priv_pem)
    except Exception as exc:
        logger.warning("[web_push] VAPID 개인키 파싱 실패: %s", exc)
        return {"sent": 0, "failed": len(subs), "removed": 0}

    payload_json = json.dumps(notification, ensure_ascii=False)
    vapid_claims = {"sub": _get_vapid_subject()}

    async def _send_one(sub: dict[str, Any]) -> str:
        endpoint = str(sub.get("endpoint") or "")
        sub_info = {"endpoint": endpoint, "keys": sub.get("keys") or {}}
        try:
            await asyncio.to_thread(
                webpush,
                subscription_info=sub_info,
                data=payload_json,
                vapid_private_key=vapid_key,
                vapid_claims=dict(vapid_claims),
                timeout=5,
            )
            return "sent"
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                remove_subscription(endpoint)
                logger.info("[web_push] 만료된 구독 제거 (status=%s): %s", status, endpoint[:64])
                return "removed"
            logger.warning("[web_push] 푸시 발송 실패 (status=%s): %s", status, exc)
            return "failed"
        except Exception as exc:
            logger.warning("[web_push] 푸시 발송 예외: %s", exc)
            return "failed"

    results = await asyncio.gather(*(_send_one(s) for s in subs), return_exceptions=True)
    counts = {"sent": 0, "failed": 0, "removed": 0}
    for r in results:
        if isinstance(r, str) and r in counts:
            counts[r] += 1
        else:
            counts["failed"] += 1
    return counts


def _on_push_task_done(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("[web_push] 백그라운드 푸시 태스크 예외: %s", exc)


def schedule_push_for_ws_payload(payload: dict[str, Any]) -> None:
    """WS 브로드캐스트 페이로드가 알림/진행 대상이면 Web Push 및 FCM 비동기 태스크를 예약한다."""
    if not isinstance(payload, dict):
        return

    from bot.web.fcm import (
        is_fcm_configured,
        list_fcm_tokens,
        pop_progress_room,
        schedule_fcm_progress_done,
        schedule_fcm_progress_for_ws_payload,
        send_fcm_notification,
    )

    msg_type = str(payload.get("type") or "").strip()
    if msg_type in ("started", "progress", "agent_step", "cancelled"):
        schedule_fcm_progress_for_ws_payload(payload)
        return

    room_id = str(payload.get("roomId") or "").strip()
    if not should_push_for_payload(payload):
        if msg_type in ("result", "error") and pop_progress_room(room_id):
            schedule_fcm_progress_done(room_id)
        return

    if msg_type in ("result", "error"):
        pop_progress_room(room_id)

    has_web_subs = bool(list_subscriptions())
    has_fcm = is_fcm_configured() and bool(list_fcm_tokens())
    if not has_web_subs and not has_fcm:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    notification = build_push_notification(payload)
    if _is_duplicate_push(notification):
        logger.debug("[web_push] 중복 알림 억제: room=%s title=%s", room_id, notification.get("title"))
        return
    if has_web_subs:
        _track_push_task(loop.create_task(send_push_notification(notification)))
    if has_fcm:
        _track_push_task(loop.create_task(send_fcm_notification(notification)))


_bg_push_tasks: set[asyncio.Task[Any]] = set()


def _track_push_task(task: asyncio.Task[Any]) -> None:
    _bg_push_tasks.add(task)
    task.add_done_callback(_bg_push_tasks.discard)
    task.add_done_callback(_on_push_task_done)


def register_push_routes(web_app: web.Application) -> None:
    """Web Push 구독·공개키 조회·테스트 REST 엔드포인트를 등록한다."""

    async def handle_vapid_public_key(_request: web.Request) -> web.Response:
        pub = get_vapid_public_key()
        if not pub:
            return web.json_response({"ok": False, "error": "Web Push가 지원되지 않습니다."}, status=503)
        return web.json_response({"ok": True, "publicKey": pub})

    async def handle_subscribe(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "잘못된 JSON 요청입니다."}, status=400)
        sub = data.get("subscription") if isinstance(data, dict) and "subscription" in data else data
        ua = request.headers.get("User-Agent", "")
        if not upsert_subscription(sub, user_agent=ua):
            return web.json_response({"ok": False, "error": "유효하지 않은 푸시 구독 정보입니다."}, status=400)
        return web.json_response({"ok": True})

    async def handle_unsubscribe(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "잘못된 JSON 요청입니다."}, status=400)
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "JSON 객체 형식의 요청이 필요합니다."}, status=400)
        endpoint = str(data.get("endpoint") or "").strip()
        removed = remove_subscription(endpoint)
        return web.json_response({"ok": True, "removed": removed})

    async def handle_push_test(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        room_id = str(data.get("roomId") or "").strip()
        notif = {
            "title": "[oshyun-bot] 테스트 푸시 알림",
            "body": "백그라운드 Web Push 알림이 정상적으로 동작합니다.",
            "roomId": room_id,
            "tag": "oshyun-push-test",
            "url": f"/?room={quote(room_id)}" if room_id else "/",
        }
        res = await send_push_notification(notif)
        return web.json_response({"ok": True, **res})

    web_app.router.add_get("/api/push/vapid-public-key", handle_vapid_public_key)
    web_app.router.add_post("/api/push/subscribe", handle_subscribe)
    web_app.router.add_post("/api/push/unsubscribe", handle_unsubscribe)
    web_app.router.add_post("/api/push/test", handle_push_test)
