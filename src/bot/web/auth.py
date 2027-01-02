"""web_auth — 웹 게이트웨이 비밀 토큰 인증, 세션 쿠키 서명 및 무차별 대입 방어 모듈."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import math
import os
import secrets
import time

from aiohttp import web

from bot.core.bot_logger import logger


def _parse_env_int(names: tuple[str, ...], default: int, *, min_value: int = 1) -> int:
    """환경변수 목록에서 정수를 안전하게 파싱한다(빈 값·오타·음수 방어)."""
    for name in names:
        raw = os.getenv(name)
        if raw is None:
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            return max(min_value, int(stripped))
        except ValueError:
            logger.warning(
                "[보안 게이트웨이] 환경변수 %s 값이 유효한 정수가 아닙니다 (%r) — 기본값 %d 사용",
                name,
                raw,
                default,
            )
            return default
    return default


def _parse_env_float(names: tuple[str, ...], default: float, *, min_value: float = 0.0) -> float:
    """환경변수 목록에서 실수를 안전하게 파싱한다(빈 값·오타·NaN/음수 방어)."""
    for name in names:
        raw = os.getenv(name)
        if raw is None:
            continue
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            val = float(stripped)
            if not math.isfinite(val):
                raise ValueError("non-finite float")
            return max(min_value, val)
        except ValueError:
            logger.warning(
                "[보안 게이트웨이] 환경변수 %s 값이 유효한 실수가 아닙니다 (%r) — 기본값 %s 사용",
                name,
                raw,
                default,
            )
            return default
    return default


# 보안 토큰 게이트웨이 설정
WEB_AUTH_REQUIRED = os.getenv("WEB_AUTH_REQUIRED", os.getenv("VOICE_WEB_AUTH_REQUIRED", "1")).strip() != "0"
WEB_TOKEN = os.getenv("WEB_TOKEN", os.getenv("VOICE_WEB_TOKEN", "")).strip()
if not WEB_TOKEN:
    WEB_TOKEN = secrets.token_urlsafe(24)
    if WEB_AUTH_REQUIRED:
        logger.warning("[보안 게이트웨이] 임시 토큰을 발급했습니다. 로그인하려면 .env에 WEB__TOKEN을 설정하고 웹 서버를 재시작하세요.")

AUTH_SESSION_SECRET = (
    os.getenv("WEB_SESSION_SECRET", os.getenv("VOICE_WEB_SESSION_SECRET", "")).strip()
    or hmac.new(WEB_TOKEN.encode("utf-8"), b"oshyun-session-secret-salt", hashlib.sha256).hexdigest()
)
AUTH_COOKIE_NAME = "oshyun_auth_session"
AUTH_SESSION_TTL_SECONDS = _parse_env_int(("WEB_SESSION_TTL", "VOICE_WEB_SESSION_TTL"), 30 * 86400, min_value=1)
AUTH_MAX_FAILURES = _parse_env_int(("WEB_MAX_FAILURES", "VOICE_WEB_MAX_FAILURES"), 5, min_value=1)
AUTH_LOCKOUT_WINDOW_SECONDS = _parse_env_int(("WEB_LOCKOUT_WINDOW", "VOICE_WEB_LOCKOUT_WINDOW"), 600, min_value=1)  # 10분
AUTH_LOCKOUT_DURATION_SECONDS = _parse_env_int(("WEB_LOCKOUT_DURATION", "VOICE_WEB_LOCKOUT_DURATION"), 900, min_value=1)  # 15분
AUTH_DELAY_SECONDS = _parse_env_float(("WEB_AUTH_DELAY", "VOICE_WEB_AUTH_DELAY"), 0.5, min_value=0.0)
AUTH_MAX_TRACKED_IPS = 4096

# IP별 실패 이력 {ip: [실패타임스탬프, ...]} 및 명시적 차단 만료 시각 {ip: locked_until}
_failed_auth_attempts: dict[str, list[float]] = {}
_locked_until: dict[str, float] = {}


_TRUSTED_PROXY_REMOTES = frozenset({"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"})
_MAX_CLIENT_IP_LEN = 128
_PUBLIC_EXACT_PATHS = frozenset({
    "/login",
    "/logout",
    "/favicon.ico",
    "/favicon.svg",
    "/manifest.json",
    "/api/manifest",
    "/sw.js",
    "/api/client-errors",
})


def _get_header(request: web.Request, name: str) -> str:
    """aiohttp CIMultiDict 및 테스트용 일반 dict 헤더 모두에서 대소문자 무관하게 값을 추출한다."""
    headers = getattr(request, "headers", None)
    if not headers:
        return ""
    val = headers.get(name)
    if val is None and isinstance(headers, dict):
        lower_name = name.lower()
        for k, v in headers.items():
            if isinstance(k, str) and k.lower() == lower_name:
                val = v
                break
    return str(val).strip() if val is not None else ""


def _sanitize_client_ip(raw_ip: str) -> str:
    """프록시 헤더 등에서 추출한 IP 문자열의 제어문자·공백·과도한 길이를 방어한다."""
    cleaned = raw_ip.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return ""
    return cleaned[:_MAX_CLIENT_IP_LEN]


def _get_client_ip(request: web.Request) -> str:
    """클라이언트의 실제 IP 주소를 추출한다 (신뢰할 수 있는 로컬 프록시에서만 X-Forwarded-For/X-Real-IP 신뢰)."""
    remote = _sanitize_client_ip(str(getattr(request, "remote", "") or ""))
    if remote in _TRUSTED_PROXY_REMOTES:
        forwarded = _get_header(request, "X-Forwarded-For")
        if forwarded:
            for part in forwarded.split(","):
                client_ip = _sanitize_client_ip(part)
                if client_ip:
                    return client_ip
        real_ip = _sanitize_client_ip(_get_header(request, "X-Real-IP"))
        if real_ip:
            return real_ip
    return remote or "unknown"


def _is_secure_request(request: web.Request) -> bool:
    """직접 TLS 또는 신뢰할 수 있는 로컬 프록시의 HTTPS 종단 여부를 판별한다."""
    if bool(getattr(request, "secure", False)):
        return True
    remote = _sanitize_client_ip(str(getattr(request, "remote", "") or ""))
    if remote in _TRUSTED_PROXY_REMOTES:
        proto = _get_header(request, "X-Forwarded-Proto").split(",", 1)[0].strip().lower()
        if proto == "https":
            return True
    return False


def _is_json_request(request: web.Request) -> bool:
    """Content-Type 미디어 타입이 application/json 인지 대소문자 무관하게 판별한다."""
    content_type = _get_header(request, "Content-Type")
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


def _prune_expired_auth_attempts(now: float) -> None:
    """만료된 브루트포스·차단 기록을 정리하고 최대 추적 IP 수를 상한 내로 유지한다."""
    # 1. 만료된 차단 기록 정리 (차단 만료 시 이력도 함께 초기화해 재차단 루프 방지)
    expired_locks = [
        ip for ip, until in list(_locked_until.items())
        if now >= until or ip not in _failed_auth_attempts
    ]
    for ip in expired_locks:
        _locked_until.pop(ip, None)
        _failed_auth_attempts.pop(ip, None)

    # 2. 차단 중이 아닌 만료 실패 이력 정리
    expired_ips = [
        k for k, ts_list in list(_failed_auth_attempts.items())
        if k not in _locked_until and (not ts_list or (now - max(ts_list)) >= AUTH_LOCKOUT_WINDOW_SECONDS)
    ]
    for k in expired_ips:
        _failed_auth_attempts.pop(k, None)

    # 3. 분산 무차별 대입 메모리 DoS 방어: 상한 초과 시 가장 오래된 미차단 항목부터 축출
    if len(_failed_auth_attempts) > AUTH_MAX_TRACKED_IPS:
        overflow = len(_failed_auth_attempts) - AUTH_MAX_TRACKED_IPS
        ranked = sorted(
            _failed_auth_attempts.items(),
            key=lambda item: (item[0] in _locked_until, max(item[1]) if item[1] else 0.0),
        )
        for k, _ in ranked[:overflow]:
            _failed_auth_attempts.pop(k, None)
            _locked_until.pop(k, None)


def _get_lockout_remaining_seconds(ip: str, *, now: float | None = None) -> int:
    """해당 IP의 남은 차단 시간(초)을 반환한다(비차단 상태이면 0)."""
    curr_now = time.time() if now is None else now
    if ip not in _failed_auth_attempts:
        _locked_until.pop(ip, None)
        return 0

    locked_until = _locked_until.get(ip)
    if locked_until is not None:
        if curr_now < locked_until:
            return max(1, math.ceil(locked_until - curr_now))
        # 전체 차단 기간이 완료되었으므로 이력을 초기화해 새 시도 기회를 부여
        _locked_until.pop(ip, None)
        _failed_auth_attempts.pop(ip, None)
        return 0

    history = _failed_auth_attempts.get(ip, [])
    valid_history = [t for t in history if curr_now - t < AUTH_LOCKOUT_WINDOW_SECONDS]
    if valid_history:
        _failed_auth_attempts[ip] = valid_history
    else:
        _failed_auth_attempts.pop(ip, None)
        return 0

    if len(valid_history) >= AUTH_MAX_FAILURES:
        last_failed = max(valid_history)
        until = last_failed + AUTH_LOCKOUT_DURATION_SECONDS
        if curr_now < until:
            _locked_until[ip] = until
            return max(1, math.ceil(until - curr_now))
        _failed_auth_attempts.pop(ip, None)
    return 0


def _is_ip_locked(ip: str) -> bool:
    """해당 IP가 브루트포스 방어 정책으로 차단 상태인지 검사한다."""
    return _get_lockout_remaining_seconds(ip) > 0


def _record_failed_attempt(ip: str) -> None:
    """인증 실패 기록을 추가하고 임계치 도달 시 명시적 차단 만료 시각을 기록한다."""
    now = time.time()
    if len(_failed_auth_attempts) >= 256:
        _prune_expired_auth_attempts(now)
    history = [t for t in _failed_auth_attempts.get(ip, []) if now - t < AUTH_LOCKOUT_WINDOW_SECONDS]
    history.append(now)
    _failed_auth_attempts[ip] = history
    if len(history) >= AUTH_MAX_FAILURES:
        _locked_until[ip] = now + AUTH_LOCKOUT_DURATION_SECONDS
    if len(_failed_auth_attempts) > AUTH_MAX_TRACKED_IPS:
        _prune_expired_auth_attempts(now)


def _reset_failed_attempts(ip: str) -> None:
    """인증 성공 시 해당 IP의 실패 기록과 차단 상태를 초기화한다."""
    _failed_auth_attempts.pop(ip, None)
    _locked_until.pop(ip, None)


def _verify_token(token: str | None) -> bool:
    """상수 시간(constant-time) 비교로 비밀 토큰을 검증한다."""
    curr_token = WEB_TOKEN
    if not isinstance(token, str) or not isinstance(curr_token, str):
        return False
    stripped = token.strip()
    if not stripped or not curr_token:
        return False
    return hmac.compare_digest(stripped.encode("utf-8"), curr_token.encode("utf-8"))


def _create_session_cookie_value(now: float | None = None) -> str:
    """암호학적으로 서명된 세션 쿠키 문자열을 생성한다."""
    curr_secret = AUTH_SESSION_SECRET
    ts = str(int(time.time() if now is None else now))
    sig = hmac.new(
        curr_secret.encode("utf-8"),
        ts.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{ts}.{sig}"


def _verify_session_cookie(cookie_val: str | None) -> bool:
    """세션 쿠키의 서명 및 만료 시각을 검증한다."""
    if not isinstance(cookie_val, str) or "." not in cookie_val:
        return False
    ts_str, sig = cookie_val.split(".", 1)
    if not ts_str or not ts_str.isascii() or not ts_str.isdigit() or not sig:
        return False
    ts = int(ts_str)
    if ts <= 0:
        return False
    now = time.time()
    # 만료 시각 초과 또는 미래 시각 방어
    if AUTH_SESSION_TTL_SECONDS <= 0 or (now - ts) > AUTH_SESSION_TTL_SECONDS or ts > now + 60:
        return False
    curr_secret = AUTH_SESSION_SECRET
    if not isinstance(curr_secret, str) or not curr_secret:
        return False
    expected_sig = hmac.new(
        curr_secret.encode("utf-8"),
        ts_str.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def _extract_explicit_token(request: web.Request) -> tuple[str | None, str | None]:
    """요청의 Authorization Bearer 헤더 또는 쿼리 파라미터(?token=)에서 명시적 토큰과 출처를 추출한다."""
    auth_header = _get_header(request, "Authorization")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token, "bearer"

    query = getattr(request, "query", None)
    if query:
        raw_q = query.get("token", "")
        query_token = str(raw_q).strip() if raw_q is not None else ""
        if query_token:
            return query_token, "query"

    return None, None


def _is_authenticated(request: web.Request) -> bool:
    """쿠키, Bearer 헤더, 쿼리 파라미터를 통해 요청이 인증되었는지 판별한다."""
    if not WEB_AUTH_REQUIRED:
        return True

    # 1. 세션 쿠키 확인
    cookie_val = request.cookies.get(AUTH_COOKIE_NAME)
    if _verify_session_cookie(cookie_val):
        return True

    # 2. 명시적 토큰(Authorization Bearer / ?token=) 확인
    explicit_token, _ = _extract_explicit_token(request)
    if explicit_token is not None and _verify_token(explicit_token):
        return True

    return False


def _set_session_cookie(response: web.StreamResponse, request: web.Request, cookie_val: str) -> None:
    """응답 헤더가 아직 확정되지 않은 경우에만 보안 속성이 적용된 세션 쿠키를 설정한다."""
    if getattr(response, "prepared", False):
        return
    response.set_cookie(
        AUTH_COOKIE_NAME,
        cookie_val,
        max_age=AUTH_SESSION_TTL_SECONDS,
        httponly=True,
        secure=_is_secure_request(request),
        samesite="Lax",
        path="/",
    )


def _lockout_error_message() -> str:
    """현재 브루트포스 차단 정책에 맞는 안내 문구를 반환한다."""
    lockout_minutes = max(1, round(AUTH_LOCKOUT_DURATION_SECONDS / 60))
    return f"인증 실패 횟수 초과({AUTH_MAX_FAILURES}회)로 접속이 차단되었습니다. {lockout_minutes}분 후 다시 시도해 주세요."


def render_login_page(error_message: str | None = None) -> str:
    """독립적이고 안전한 모던 클린 라이트 테마 비밀 토큰 로그인 페이지 HTML을 렌더링한다."""
    escaped_error = html.escape(error_message, quote=True) if error_message else ""
    error_html = (
        f'<div class="error-banner">{escaped_error}</div>' if escaped_error else ""
    )
    lockout_minutes = max(1, round(AUTH_LOCKOUT_DURATION_SECONDS / 60))
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <link rel="alternate icon" href="/favicon.ico">
  <link rel="apple-touch-icon" href="/icons/icon-192.png">
  <title>oshyun-bot Gateway</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: linear-gradient(135deg, #F0FDF4 0%, #F8FAFC 100%);
      color: #0F172A;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Apple SD Gothic Neo", "Pretendard", sans-serif;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
    }}
    .auth-card {{
      width: 100%;
      max-width: 400px;
      background: #FFFFFF;
      border: 1px solid #E2E8F0;
      border-radius: 20px;
      padding: 36px 28px;
      box-shadow: 0 20px 40px rgba(16, 185, 129, 0.08), 0 2px 10px rgba(0, 0, 0, 0.04);
      text-align: center;
    }}
    .shield-icon {{
      width: 56px;
      height: 56px;
      margin: 0 auto 16px;
      background: #ECFDF5;
      border: 1px solid rgba(16, 185, 129, 0.28);
      border-radius: 16px;
      display: flex;
      align-items: center;
      justify-content: center;
      box-shadow: 0 8px 20px rgba(16, 185, 129, 0.14);
    }}
    .shield-icon svg {{
      width: 30px;
      height: 30px;
      fill: none;
      stroke: #059669;
      stroke-width: 1.5;
      stroke-linecap: round;
      stroke-linejoin: round;
    }}
    h1 {{
      font-size: 20px;
      font-weight: 700;
      letter-spacing: -0.5px;
      margin-bottom: 8px;
      color: #0F172A;
    }}
    p.desc {{
      font-size: 13px;
      color: #64748B;
      line-height: 1.5;
      margin-bottom: 24px;
    }}
    .error-banner {{
      background: rgba(239, 68, 68, 0.1);
      border: 1px solid rgba(239, 68, 68, 0.25);
      color: #DC2626;
      font-size: 13px;
      padding: 10px 14px;
      border-radius: 10px;
      margin-bottom: 18px;
      text-align: left;
    }}
    .input-group {{
      margin-bottom: 20px;
      text-align: left;
    }}
    label {{
      display: block;
      font-size: 12px;
      font-weight: 600;
      color: #475569;
      margin-bottom: 6px;
      margin-left: 2px;
    }}
    input[type="password"] {{
      width: 100%;
      background: #F8FAFC;
      border: 1px solid #CBD5E1;
      border-radius: 12px;
      color: #0F172A;
      font-size: 15px;
      padding: 14px 16px;
      outline: none;
      transition: all 0.2s ease;
      letter-spacing: 2px;
    }}
    input[type="password"]:focus {{
      border-color: #10B981;
      background: #FFFFFF;
      box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.2);
    }}
    button.submit-btn {{
      width: 100%;
      background: linear-gradient(135deg, #10B981 0%, #059669 100%);
      color: #FFFFFF;
      border: none;
      border-radius: 12px;
      padding: 14px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
      box-shadow: 0 6px 16px rgba(16, 185, 129, 0.3);
      transition: transform 0.1s ease, filter 0.2s ease;
    }}
    button.submit-btn:hover {{
      filter: brightness(1.08);
      transform: translateY(-1px);
    }}
    button.submit-btn:active {{
      transform: scale(0.98);
    }}
    .footer-note {{
      margin-top: 24px;
      font-size: 11px;
      color: #94A3B8;
      line-height: 1.4;
    }}
  </style>
</head>
<body>
  <div class="auth-card">
    <div class="shield-icon">
      <svg viewBox="0 0 16 16">
        <circle cx="8" cy="2" r="0.8"/>
        <line x1="8" y1="2.9" x2="8" y2="5"/>
        <rect x="2.5" y="5" width="11" height="8.5" rx="1.5"/>
        <circle cx="6" cy="9" r="0.8"/>
        <circle cx="10" cy="9" r="0.8"/>
        <line x1="5.5" y1="13.5" x2="5.5" y2="15"/>
        <line x1="10.5" y1="13.5" x2="10.5" y2="15"/>
      </svg>
    </div>
    <h1>oshyun-bot Gateway</h1>
    <p class="desc">외부 네트워크 보호 게이트웨이입니다.<br>접속을 허용하려면 보안 비밀 토큰을 입력하세요.</p>
    {error_html}
    <form id="auth-form" method="POST" action="/login">
      <div class="input-group">
        <label for="token">SECRET TOKEN</label>
        <input type="password" id="token" name="token" required autofocus placeholder="••••••••••••••••" autocomplete="current-password" />
      </div>
      <button type="submit" id="submit-btn" class="submit-btn">인증 및 접속</button>
    </form>
    <div class="footer-note">
      🔒 {AUTH_MAX_FAILURES}회 연속 인증 실패 시 IP가 {lockout_minutes}분간 차단됩니다.<br>보안 서명 세션이 유지되는 동안 재인증이 필요하지 않습니다.
    </div>
  </div>
  <script>
    const form = document.getElementById('auth-form');
    const submitBtn = document.getElementById('submit-btn');
    form.addEventListener('submit', async (e) => {{
      const token = document.getElementById('token').value.trim();
      if (!token) return;
      if (window.fetch) {{
        e.preventDefault();
        submitBtn.disabled = true;
        submitBtn.innerText = '인증 확인 중...';
        try {{
          const res = await fetch('/login', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ token }})
          }});
          const data = await res.json();
          if (res.ok && data.ok) {{
            window.location.href = data.redirect || '/';
          }} else {{
            alert(data.error || '인증에 실패했습니다.');
            submitBtn.disabled = false;
            submitBtn.innerText = '인증 및 접속';
          }}
        }} catch (err) {{
          form.submit();
        }}
      }}
    }});
  </script>
</body>
</html>"""


def _redirect_response(location: str) -> web.Response:
    """표준 302 리다이렉트 응답 객체를 생성한다."""
    return web.Response(status=302, headers={"Location": location, "Cache-Control": "no-store"})


def _is_api_request(request: web.Request) -> bool:
    """API 경로 또는 JSON 응답 선호 요청인지 판별한다."""
    return (
        request.path.startswith("/api/")
        or request.path.startswith("/v1/")
        or "application/json" in _get_header(request, "Accept").lower()
    )


def _build_unauthorized_response(request: web.Request) -> web.Response:
    """요청 유형(WS/API/브라우저)에 맞는 미인증 응답을 생성한다."""
    no_store = {"Cache-Control": "no-store"}
    if request.path == "/ws":
        return web.Response(status=401, text="Unauthorized: Token or session required", headers=no_store)
    if _is_api_request(request):
        return web.json_response(
            {"error": "Unauthorized", "message": "비밀 토큰 인증이 필요합니다."},
            status=401,
            headers=no_store,
        )
    return _redirect_response("/login")


def _build_locked_response(request: web.Request, client_ip: str, *, force_json: bool = False) -> web.Response:
    """브루트포스 차단(429 Too Many Requests + Retry-After) 응답을 생성한다."""
    remaining = max(1, _get_lockout_remaining_seconds(client_ip))
    msg = _lockout_error_message()
    headers = {"Retry-After": str(remaining), "Cache-Control": "no-store"}
    if request.path == "/ws":
        return web.Response(status=429, text=msg, headers=headers)
    if force_json or _is_json_request(request) or _is_api_request(request):
        return web.json_response(
            {"ok": False, "error": msg, "retryAfter": remaining},
            status=429,
            headers=headers,
        )
    return web.Response(
        text=render_login_page(error_message=msg),
        content_type="text/html",
        status=429,
        headers=headers,
    )


async def handle_login_page(request: web.Request) -> web.Response:
    """GET /login — 이미 인증된 경우 메인으로 이동하고, 미인증 시 로그인 화면을 렌더링한다."""
    if _is_authenticated(request):
        return _redirect_response("/")
    return web.Response(
        text=render_login_page(),
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


async def handle_login_submit(request: web.Request) -> web.Response:
    """POST /login — 비밀 토큰을 검증하고 암호 서명 세션 쿠키를 발급한다."""
    client_ip = _get_client_ip(request)
    is_json = _is_json_request(request)

    if _is_ip_locked(client_ip):
        return _build_locked_response(request, client_ip, force_json=is_json)

    delay = AUTH_DELAY_SECONDS
    if delay > 0:
        await asyncio.sleep(delay)

    token: str | None = None
    if is_json:
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                raw_token = payload.get("token")
                if isinstance(raw_token, str):
                    token = raw_token.strip() or None
        except (json.JSONDecodeError, ValueError, TypeError, UnicodeDecodeError):
            token = None
    else:
        try:
            post_data = await request.post()
            raw_token = post_data.get("token", "")
            if isinstance(raw_token, str):
                token = raw_token.strip() or None
        except (ValueError, TypeError, UnicodeDecodeError):
            token = None

    if _verify_token(token):
        _reset_failed_attempts(client_ip)
        cookie_val = _create_session_cookie_value()
        if is_json:
            response = web.json_response({"ok": True, "redirect": "/"}, headers={"Cache-Control": "no-store"})
        else:
            response = _redirect_response("/")
        _set_session_cookie(response, request, cookie_val)
        logger.info("보안 게이트웨이 인증 성공 (IP: %s)", client_ip)
        return response

    _record_failed_attempt(client_ip)
    logger.warning("보안 게이트웨이 인증 실패 (IP: %s)", client_ip)
    err_text = "비밀 토큰이 올바르지 않습니다."
    if is_json:
        return web.json_response(
            {"ok": False, "error": err_text},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    return web.Response(
        text=render_login_page(error_message=err_text),
        content_type="text/html",
        status=401,
        headers={"Cache-Control": "no-store"},
    )


async def handle_logout(request: web.Request) -> web.Response:
    """POST /logout — 세션 쿠키를 무효화하고 로그인 페이지로 리다이렉트한다."""
    is_json = _is_json_request(request)
    if is_json:
        response = web.json_response({"ok": True, "redirect": "/login"}, headers={"Cache-Control": "no-store"})
    else:
        response = _redirect_response("/login")
    response.del_cookie(
        AUTH_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=_is_secure_request(request),
        samesite="Lax",
    )
    return response


def _is_local_loopback_callback(request: web.Request) -> bool:
    """프록시 전달 헤더가 없는 순수 로컬 루프백의 태스크 이벤트 콜백 요청인지 판별한다."""
    if request.method != "POST" or request.path != "/v1/callbacks/task-events":
        return False
    if _get_header(request, "X-Forwarded-For") or _get_header(request, "X-Real-IP") or _get_header(request, "Forwarded"):
        return False
    remote = _sanitize_client_ip(str(getattr(request, "remote", "") or ""))
    return remote in _TRUSTED_PROXY_REMOTES


def _is_public_path(request: web.Request) -> bool:
    """인증 예외로 허용되는 정적·공개 경로 여부를 판별한다."""
    path = request.path
    if path in _PUBLIC_EXACT_PATHS:
        return True
    if path.startswith("/icons/") and ".." not in path:
        return True
    return _is_local_loopback_callback(request)


@web.middleware
async def auth_middleware(request: web.Request, handler):
    """보안 게이트웨이 미들웨어: 비인증 요청 차단 및 명시적 토큰 브루트포스 방어를 수행한다."""
    # 1. OPTIONS 프리플라이트는 통과
    if request.method == "OPTIONS":
        return await handler(request)

    # 2. 공개 허용 엔드포인트 (로그인, 정적 PWA 메타데이터, 클라이언트 에러 텔레메트리, 로컬 루프백 래퍼 콜백)
    if _is_public_path(request):
        return await handler(request)

    # 3. 인증 비활성화 모드면 즉시 통과
    if not WEB_AUTH_REQUIRED:
        return await handler(request)

    # 4. 유효한 서명 세션 쿠키가 있으면 즉시 통과
    cookie_val = request.cookies.get(AUTH_COOKIE_NAME)
    if _verify_session_cookie(cookie_val):
        return await handler(request)

    # 5. 명시적 토큰(Authorization Bearer / ?token=) 제출 시 브루트포스 차단 + 검증
    explicit_token, token_source = _extract_explicit_token(request)
    if explicit_token is not None:
        client_ip = _get_client_ip(request)
        if _is_ip_locked(client_ip):
            return _build_locked_response(request, client_ip)
        if _verify_token(explicit_token):
            _reset_failed_attempts(client_ip)
            response = await handler(request)
            if token_source == "query":
                _set_session_cookie(response, request, _create_session_cookie_value())
            return response
        _record_failed_attempt(client_ip)
        logger.warning(
            "보안 게이트웨이 토큰 인증 실패 (IP: %s, source: %s, path: %s)",
            client_ip,
            token_source,
            request.path,
        )
        return _build_unauthorized_response(request)

    # 6. 미인증 차단 (만료 쿠키·미제출 요청은 브루트포스 실패로 누적하지 않음)
    return _build_unauthorized_response(request)


def _apply_cors_and_cache_headers(request: web.Request, response: web.StreamResponse) -> None:
    """헤더가 확정되기 전 응답에 CORS 및 정적 JS/CSS 캐시 제어 헤더를 부여한다."""
    if getattr(response, "prepared", False):
        return
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    if (
        request.path.startswith("/js/")
        or request.path.startswith("/css/")
        or request.path.endswith(".js")
        or request.path.endswith(".css")
    ) and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache, must-revalidate"


@web.middleware
async def cors_middleware(request: web.Request, handler):
    """Flutter Web 개발 서버 및 브라우저 클라이언트에서 CORS 제약 없이 호출할 수 있게 허용한다."""
    if request.method == "OPTIONS":
        response = web.Response(status=204)
        _apply_cors_and_cache_headers(request, response)
        return response
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        _apply_cors_and_cache_headers(request, exc)
        raise
    _apply_cors_and_cache_headers(request, response)
    return response
