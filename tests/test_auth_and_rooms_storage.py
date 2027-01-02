"""auth.py 보안 게이트웨이 및 rooms_storage.py 방 저장소 SSOT 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from aiohttp import StreamReader, web
from aiohttp.base_protocol import BaseProtocol
from aiohttp.test_utils import make_mocked_request


def _make_payload(data: bytes) -> StreamReader:
    """make_mocked_request용 aiohttp StreamReader 페이로드를 생성한다."""
    loop = asyncio.get_running_loop()
    reader = StreamReader(BaseProtocol(loop), limit=2**16, loop=loop)
    reader.feed_data(data)
    reader.feed_eof()
    return reader

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import bot.web.auth as web_auth
import bot.web.rooms_storage as rooms_storage


class _FakePreparedStreamResponse(web.StreamResponse):
    """헤더가 이미 전송 완료(prepared=True)된 SSE/WS 응답을 모사한다."""

    def __init__(self) -> None:
        super().__init__()
        self._fake_prepared = True

    @property
    def prepared(self) -> bool:
        return self._fake_prepared

    def set_cookie(self, *args, **kwargs):
        raise RuntimeError("Cannot set cookie after response has been prepared")


class TestWebAuthSecurity(unittest.TestCase):
    """bot.web.auth 브루트포스 방어, 쿠키/토큰 검증, XSS 방어 및 미들웨어 테스트."""

    def setUp(self) -> None:
        self._orig_state = {
            "WEB_AUTH_REQUIRED": web_auth.WEB_AUTH_REQUIRED,
            "WEB_TOKEN": web_auth.WEB_TOKEN,
            "AUTH_SESSION_SECRET": web_auth.AUTH_SESSION_SECRET,
            "AUTH_SESSION_TTL_SECONDS": web_auth.AUTH_SESSION_TTL_SECONDS,
            "AUTH_MAX_FAILURES": web_auth.AUTH_MAX_FAILURES,
            "AUTH_LOCKOUT_WINDOW_SECONDS": web_auth.AUTH_LOCKOUT_WINDOW_SECONDS,
            "AUTH_LOCKOUT_DURATION_SECONDS": web_auth.AUTH_LOCKOUT_DURATION_SECONDS,
            "AUTH_DELAY_SECONDS": web_auth.AUTH_DELAY_SECONDS,
            "AUTH_MAX_TRACKED_IPS": web_auth.AUTH_MAX_TRACKED_IPS,
        }
        web_auth.WEB_AUTH_REQUIRED = True
        web_auth.WEB_TOKEN = "super-secret-test-token"
        web_auth.AUTH_SESSION_SECRET = "test-session-hmac-secret"
        web_auth.AUTH_SESSION_TTL_SECONDS = 3600
        web_auth.AUTH_MAX_FAILURES = 5
        web_auth.AUTH_LOCKOUT_WINDOW_SECONDS = 600
        web_auth.AUTH_LOCKOUT_DURATION_SECONDS = 900
        web_auth.AUTH_DELAY_SECONDS = 0.0
        web_auth.AUTH_MAX_TRACKED_IPS = 4096
        web_auth._failed_auth_attempts.clear()
        web_auth._locked_until.clear()

    def tearDown(self) -> None:
        for k, v in self._orig_state.items():
            setattr(web_auth, k, v)
        web_auth._failed_auth_attempts.clear()
        web_auth._locked_until.clear()

    # ── 1. 환경변수 파싱 안전성 ──────────────────────────────────────
    def test_parse_env_int_and_float_fallback_and_clamping(self) -> None:
        with mock.patch.dict(os.environ, {"TEST_INT_A": "", "TEST_INT_B": "42"}, clear=False):
            self.assertEqual(web_auth._parse_env_int(("TEST_INT_A", "TEST_INT_B"), 10), 42)
        with mock.patch.dict(os.environ, {"TEST_INT_A": "not-a-number"}, clear=False):
            self.assertEqual(web_auth._parse_env_int(("TEST_INT_A",), 15), 15)
        with mock.patch.dict(os.environ, {"TEST_INT_A": "-5"}, clear=False):
            self.assertEqual(web_auth._parse_env_int(("TEST_INT_A",), 15, min_value=1), 1)
        with mock.patch.dict(os.environ, {"TEST_FLT_A": "nan"}, clear=False):
            self.assertEqual(web_auth._parse_env_float(("TEST_FLT_A",), 0.5), 0.5)
        with mock.patch.dict(os.environ, {"TEST_FLT_A": "-2.5"}, clear=False):
            self.assertEqual(web_auth._parse_env_float(("TEST_FLT_A",), 0.5, min_value=0.0), 0.0)

    # ── 2. 클라이언트 IP / HTTPS / 루프백 판별 ───────────────────────
    def test_client_ip_and_proxy_sanitization(self) -> None:
        # 비신뢰 원격 IP는 XFF/X-Real-IP 스푸핑 무시
        req_ext = mock.MagicMock(remote="203.0.113.9", headers={"X-Forwarded-For": "10.0.0.1", "X-Real-IP": "10.0.0.2"})
        self.assertEqual(web_auth._get_client_ip(req_ext), "203.0.113.9")

        # IPv4-mapped IPv6 루프백 프록시 허용 및 X-Real-IP 폴백
        req_v6 = mock.MagicMock(remote="::ffff:127.0.0.1", headers={"x-real-ip": "198.51.100.22"})
        self.assertEqual(web_auth._get_client_ip(req_v6), "198.51.100.22")

        # 제어문자·개행 주입이 있는 XFF 항목은 건너뛰고 정상 항목 또는 원격 IP 사용
        req_bad = mock.MagicMock(remote="127.0.0.1", headers={"X-Forwarded-For": "1.2.3.4\r\nevil, 198.51.100.33"})
        self.assertEqual(web_auth._get_client_ip(req_bad), "198.51.100.33")

        # 지나치게 긴 IP 문자열 길이 제한
        long_ip = "a" * 300
        req_long = mock.MagicMock(remote="127.0.0.1", headers={"X-Forwarded-For": long_ip})
        self.assertEqual(len(web_auth._get_client_ip(req_long)), web_auth._MAX_CLIENT_IP_LEN)

    def test_is_secure_request_direct_and_trusted_proxy_only(self) -> None:
        req_tls = mock.MagicMock(secure=True, remote="203.0.113.1", headers={})
        self.assertTrue(web_auth._is_secure_request(req_tls))

        req_proxied = mock.MagicMock(secure=False, remote="127.0.0.1", headers={"X-Forwarded-Proto": "https, http"})
        self.assertTrue(web_auth._is_secure_request(req_proxied))

        # 비신뢰 원격 IP가 X-Forwarded-Proto: https 를 위조해도 False
        req_spoofed = mock.MagicMock(secure=False, remote="203.0.113.1", headers={"X-Forwarded-Proto": "https"})
        self.assertFalse(web_auth._is_secure_request(req_spoofed))

    def test_local_loopback_callback_blocks_forwarded_and_non_post(self) -> None:
        ok_req = make_mocked_request("POST", "/v1/callbacks/task-events")
        ok_req._transport_peername = ("127.0.0.1", 12345)
        with mock.patch.object(type(ok_req), "remote", new_callable=mock.PropertyMock, return_value="::ffff:127.0.0.1"):
            self.assertTrue(web_auth._is_local_loopback_callback(ok_req))

        # RFC 7239 Forwarded 헤더가 있으면 프록시 경유 요청이므로 차단
        fwd_req = make_mocked_request("POST", "/v1/callbacks/task-events", headers={"Forwarded": "for=198.51.100.1"})
        with mock.patch.object(type(fwd_req), "remote", new_callable=mock.PropertyMock, return_value="127.0.0.1"):
            self.assertFalse(web_auth._is_local_loopback_callback(fwd_req))

        # GET 요청 차단
        get_req = make_mocked_request("GET", "/v1/callbacks/task-events")
        with mock.patch.object(type(get_req), "remote", new_callable=mock.PropertyMock, return_value="127.0.0.1"):
            self.assertFalse(web_auth._is_local_loopback_callback(get_req))

    # ── 3. 브루트포스 차단 창/지속시간/메모리 상한 ───────────────────
    def test_lockout_persists_full_duration_even_after_counting_window_rolls_over(self) -> None:
        """5회 실패가 10분 윈도우 내에 분산되어도 15분 차단 지속시간(900초)이 끝까지 유지되어야 한다."""
        ip = "198.51.100.10"
        base = 1_700_000_000.0
        failure_times = [base + 0, base + 100, base + 200, base + 300, base + 400]

        for t in failure_times:
            with mock.patch.object(web_auth.time, "time", return_value=t):
                web_auth._record_failed_attempt(ip)

        # t = base + 601: 첫 실패(base + 0)가 600초 카운팅 윈도우에서 이탈했지만
        # 5번째 실패(base + 400) 기준 900초 차단(base + 1300)은 여전히 699초 남아 있어야 함
        with mock.patch.object(web_auth.time, "time", return_value=base + 601):
            self.assertTrue(web_auth._is_ip_locked(ip))
            self.assertEqual(web_auth._get_lockout_remaining_seconds(ip), 699)

        # t = base + 1299: 아직 1초 남음
        with mock.patch.object(web_auth.time, "time", return_value=base + 1299):
            self.assertTrue(web_auth._is_ip_locked(ip))
            self.assertEqual(web_auth._get_lockout_remaining_seconds(ip), 1)

        # t = base + 1300: 차단 해제 + 이력 초기화되어 다음 1회 실패로 즉시 재차단되지 않음
        with mock.patch.object(web_auth.time, "time", return_value=base + 1300):
            self.assertFalse(web_auth._is_ip_locked(ip))
            web_auth._record_failed_attempt(ip)
            self.assertFalse(web_auth._is_ip_locked(ip))

    def test_failures_spread_beyond_window_do_not_lock(self) -> None:
        ip = "198.51.100.11"
        base = 1_700_000_000.0
        for offset in (0, 1, 2, 3):
            with mock.patch.object(web_auth.time, "time", return_value=base + offset):
                web_auth._record_failed_attempt(ip)
        with mock.patch.object(web_auth.time, "time", return_value=base + 605):
            web_auth._record_failed_attempt(ip)
            self.assertFalse(web_auth._is_ip_locked(ip))

    def test_external_failed_attempts_clear_and_direct_injection_compat(self) -> None:
        ip = "198.51.100.12"
        now = 1_700_000_000.0
        with mock.patch.object(web_auth.time, "time", return_value=now):
            for _ in range(5):
                web_auth._record_failed_attempt(ip)
            self.assertTrue(web_auth._is_ip_locked(ip))

            # 외부에서 _failed_auth_attempts.clear() 만 호출해도 잠금 해제 동기화
            web_auth._failed_auth_attempts.clear()
            self.assertFalse(web_auth._is_ip_locked(ip))

            # 테스트에서 _failed_auth_attempts[ip] 를 직접 주입해도 잠금 인식
            web_auth._failed_auth_attempts[ip] = [now - 5, now - 4, now - 3, now - 2, now - 1]
            self.assertTrue(web_auth._is_ip_locked(ip))

    def test_failed_attempts_memory_cap_evicts_oldest_unlocked_first(self) -> None:
        web_auth.AUTH_MAX_TRACKED_IPS = 10
        base = 1_700_000_000.0
        locked_ip = "203.0.113.1"

        # locked_ip 를 먼저 차단 상태로 만듦
        with mock.patch.object(web_auth.time, "time", return_value=base):
            for _ in range(5):
                web_auth._record_failed_attempt(locked_ip)
            self.assertTrue(web_auth._is_ip_locked(locked_ip))

        # 이후 20개의 서로 다른 IP에서 단발 실패 유입
        for idx in range(20):
            with mock.patch.object(web_auth.time, "time", return_value=base + idx + 1):
                web_auth._record_failed_attempt(f"198.51.100.{idx + 1}")

        self.assertLessEqual(len(web_auth._failed_auth_attempts), 10)
        # 이미 차단 중인 IP는 오래된 미차단 IP보다 우선 보존되어야 함
        with mock.patch.object(web_auth.time, "time", return_value=base + 25):
            self.assertTrue(web_auth._is_ip_locked(locked_ip))

    # ── 4. 토큰 및 세션 쿠키 검증 ────────────────────────────────────
    def test_verify_token_and_session_cookie_edge_cases(self) -> None:
        self.assertTrue(web_auth._verify_token("super-secret-test-token"))
        self.assertTrue(web_auth._verify_token("  super-secret-test-token  "))
        self.assertFalse(web_auth._verify_token("wrong-token"))
        self.assertFalse(web_auth._verify_token("   "))
        self.assertFalse(web_auth._verify_token(None))
        self.assertFalse(web_auth._verify_token(12345))  # type: ignore[arg-type]

        now = 1_700_010_000.0
        with mock.patch.object(web_auth.time, "time", return_value=now):
            cookie = web_auth._create_session_cookie_value(now=now)
            self.assertTrue(web_auth._verify_session_cookie(cookie))

            # 서명 변조 차단
            ts_part, sig_part = cookie.split(".", 1)
            tampered = f"{ts_part}.{'0' * len(sig_part)}"
            self.assertFalse(web_auth._verify_session_cookie(tampered))

            # 비정규 타임스탬프 형식(+기호, 공백, 0) 차단
            self.assertFalse(web_auth._verify_session_cookie(f"+{cookie}"))
            self.assertFalse(web_auth._verify_session_cookie(f" {cookie}"))
            self.assertFalse(web_auth._verify_session_cookie("0.abcdef"))
            self.assertFalse(web_auth._verify_session_cookie("nodot"))
            self.assertFalse(web_auth._verify_session_cookie(12345))  # type: ignore[arg-type]

            # 미래 시각(+61초) 차단
            future_cookie = web_auth._create_session_cookie_value(now=now + 61)
            self.assertFalse(web_auth._verify_session_cookie(future_cookie))

            # 만료 시각 초과 차단
            expired_cookie = web_auth._create_session_cookie_value(now=now - web_auth.AUTH_SESSION_TTL_SECONDS - 1)
            self.assertFalse(web_auth._verify_session_cookie(expired_cookie))

    # ── 5. 로그인 페이지 XSS 방어 및 핸들러 ──────────────────────────
    def test_render_login_page_escapes_xss_and_reflects_policy(self) -> None:
        web_auth.AUTH_MAX_FAILURES = 7
        web_auth.AUTH_LOCKOUT_DURATION_SECONDS = 1200
        html_out = web_auth.render_login_page('<script>alert("xss")</script>')
        self.assertNotIn('<script>alert("xss")</script>', html_out)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_out)
        self.assertIn("7회 연속 인증 실패 시 IP가 20분간 차단됩니다.", html_out)

    def test_login_page_and_submit_json_form_malformed_and_lockout_headers(self) -> None:
        async def _run() -> None:
            # 0. GET /login: 미인증은 로그인 HTML + no-store, 인증 완료는 / 리다이렉트
            req_login_unauth = make_mocked_request("GET", "/login")
            resp_login_unauth = await web_auth.handle_login_page(req_login_unauth)
            self.assertEqual(resp_login_unauth.status, 200)
            self.assertEqual(resp_login_unauth.headers.get("Cache-Control"), "no-store")
            self.assertIn("oshyun-bot Gateway", resp_login_unauth.text)

            valid_cookie = web_auth._create_session_cookie_value()
            req_login_auth = make_mocked_request("GET", "/login", headers={"Cookie": f"{web_auth.AUTH_COOKIE_NAME}={valid_cookie}"})
            resp_login_auth = await web_auth.handle_login_page(req_login_auth)
            self.assertEqual(resp_login_auth.status, 302)
            self.assertEqual(resp_login_auth.headers.get("Location"), "/")

            # 1. 비정상 JSON 타입(배열, 숫자 토큰, 깨진 JSON)도 500 없이 401 반환
            for raw_body in (b'["not-a-dict"]', b'{"token": 12345}', b"{invalid-json"):
                req = make_mocked_request(
                    "POST",
                    "/login",
                    headers={"Content-Type": "Application/JSON; charset=utf-8"},
                    payload=_make_payload(raw_body),
                )
                with mock.patch.object(type(req), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.50"):
                    resp = await web_auth.handle_login_submit(req)
                self.assertEqual(resp.status, 401)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")

            # 2회 더 실패해 총 5회 도달
            for _ in range(2):
                req = make_mocked_request(
                    "POST",
                    "/login",
                    headers={"Content-Type": "application/json"},
                    payload=_make_payload(b'{"token": "wrong"}'),
                )
                with mock.patch.object(type(req), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.50"):
                    resp = await web_auth.handle_login_submit(req)
                self.assertEqual(resp.status, 401)

            # 6번째 시도는 429 + Retry-After + retryAfter JSON 반환
            req_locked = make_mocked_request(
                "POST",
                "/login",
                headers={"Content-Type": "application/json"},
                payload=_make_payload(b'{"token": "super-secret-test-token"}'),
            )
            with mock.patch.object(type(req_locked), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.50"):
                resp_locked = await web_auth.handle_login_submit(req_locked)
            self.assertEqual(resp_locked.status, 429)
            self.assertGreater(int(resp_locked.headers["Retry-After"]), 0)
            self.assertEqual(resp_locked.headers.get("Cache-Control"), "no-store")
            body = json.loads(resp_locked.text)
            self.assertFalse(body["ok"])
            self.assertGreater(body["retryAfter"], 0)

            # 폼 POST 로그인 성공 -> 302 리다이렉트 + 쿠키 발급
            req_form = make_mocked_request(
                "POST",
                "/login",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                payload=_make_payload(b"token=super-secret-test-token"),
            )
            with mock.patch.object(type(req_form), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.51"):
                resp_form = await web_auth.handle_login_submit(req_form)
            self.assertEqual(resp_form.status, 302)
            self.assertEqual(resp_form.headers.get("Location"), "/")
            self.assertTrue(web_auth._verify_session_cookie(resp_form.cookies[web_auth.AUTH_COOKIE_NAME].value))

            # 다른 IP에서 프록시 HTTPS로 정상 JSON 로그인 -> Secure + HttpOnly 쿠키 발급
            req_ok = make_mocked_request(
                "POST",
                "/login",
                headers={"Content-Type": "application/json", "X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.99"},
                payload=_make_payload(json.dumps({"token": "super-secret-test-token"}).encode("utf-8")),
            )
            with mock.patch.object(type(req_ok), "remote", new_callable=mock.PropertyMock, return_value="127.0.0.1"):
                resp_ok = await web_auth.handle_login_submit(req_ok)
            self.assertEqual(resp_ok.status, 200)
            cookie = resp_ok.cookies[web_auth.AUTH_COOKIE_NAME]
            self.assertTrue(cookie["httponly"])
            self.assertTrue(cookie["secure"])
            self.assertEqual(cookie["samesite"], "Lax")
            self.assertTrue(web_auth._verify_session_cookie(cookie.value))

            # 로그아웃 시 동일 보안 속성으로 쿠키 제거 + no-store
            req_out = make_mocked_request(
                "POST",
                "/logout",
                headers={"Content-Type": "application/json", "X-Forwarded-Proto": "https"},
            )
            with mock.patch.object(type(req_out), "remote", new_callable=mock.PropertyMock, return_value="127.0.0.1"):
                resp_out = await web_auth.handle_logout(req_out)
            self.assertEqual(resp_out.status, 200)
            self.assertEqual(resp_out.headers.get("Cache-Control"), "no-store")
            del_cookie = resp_out.cookies[web_auth.AUTH_COOKIE_NAME]
            self.assertEqual(del_cookie.value, "")
            self.assertTrue(del_cookie["secure"])

        asyncio.run(_run())

    # ── 6. auth_middleware 브루트포스 방어 및 쿠키 업그레이드 ────────
    def test_auth_middleware_bearer_brute_force_and_expired_cookie_grace(self) -> None:
        async def ok_handler(_req: web.Request) -> web.Response:
            return web.json_response({"ok": True})

        async def _run() -> None:
            # 1. 만료된 쿠키로 10회 요청해도 브루트포스 차단이 발생하지 않음
            expired_cookie = web_auth._create_session_cookie_value(now=time.time() - 99999)
            for _ in range(10):
                req = make_mocked_request("GET", "/api/rooms", headers={"Cookie": f"{web_auth.AUTH_COOKIE_NAME}={expired_cookie}"})
                with mock.patch.object(type(req), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.70"):
                    resp = await web_auth.auth_middleware(req, ok_handler)
                self.assertEqual(resp.status, 401)
            self.assertNotIn("198.51.100.70", web_auth._failed_auth_attempts)

            # 2. 잘못된 Bearer 토큰 5회 시도 후 6회차는 429 차단
            for _ in range(5):
                req = make_mocked_request("GET", "/api/rooms", headers={"Authorization": "Bearer wrong-guess"})
                with mock.patch.object(type(req), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.71"):
                    resp = await web_auth.auth_middleware(req, ok_handler)
                self.assertEqual(resp.status, 401)

            req_blocked = make_mocked_request(
                "GET",
                "/api/rooms",
                headers={"Authorization": "Bearer super-secret-test-token"},
            )
            with mock.patch.object(type(req_blocked), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.71"):
                resp_blocked = await web_auth.auth_middleware(req_blocked, ok_handler)
            self.assertEqual(resp_blocked.status, 429)
            self.assertIn("Retry-After", resp_blocked.headers)

            # 3. ?token= 인증 성공 시 프록시 HTTPS이면 Secure 쿠키 자동 발급
            req_q = make_mocked_request(
                "GET",
                "/api/rooms?token=super-secret-test-token",
                headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.72"},
            )
            with mock.patch.object(type(req_q), "remote", new_callable=mock.PropertyMock, return_value="127.0.0.1"):
                resp_q = await web_auth.auth_middleware(req_q, ok_handler)
            self.assertEqual(resp_q.status, 200)
            self.assertTrue(resp_q.cookies[web_auth.AUTH_COOKIE_NAME]["secure"])

            # 4. 이미 prepared=True 인 StreamResponse 에서도 ?token= 쿠키 설정 시 예외 미발생
            async def prepared_handler(_req: web.Request) -> web.StreamResponse:
                return _FakePreparedStreamResponse()

            req_stream = make_mocked_request("GET", "/ws?token=super-secret-test-token")
            with mock.patch.object(type(req_stream), "remote", new_callable=mock.PropertyMock, return_value="198.51.100.73"):
                resp_stream = await web_auth.auth_middleware(req_stream, prepared_handler)
            self.assertTrue(resp_stream.prepared)

            # 5. /icons/ 경로 순회 시도는 공개 예외에서 제외되어 차단
            req_trav = make_mocked_request("GET", "/icons/../api/rooms")
            resp_trav = await web_auth.auth_middleware(req_trav, ok_handler)
            self.assertEqual(resp_trav.status, 302)
            self.assertEqual(resp_trav.headers.get("Location"), "/login")

        asyncio.run(_run())

    # ── 7. cors_middleware 메서드·예외·prepared 응답 방어 ───────────
    def test_cors_middleware_methods_http_exception_and_prepared_stream(self) -> None:
        async def _run() -> None:
            # OPTIONS 프리플라이트에 PUT/PATCH/DELETE 포함
            req_opt = make_mocked_request("OPTIONS", "/api/schedules/1")
            resp_opt = await web_auth.cors_middleware(req_opt, mock.AsyncMock())
            self.assertEqual(resp_opt.status, 204)
            methods = resp_opt.headers["Access-Control-Allow-Methods"]
            for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                self.assertIn(m, methods)

            # HTTPException(404) 발생 시에도 CORS 헤더를 부여한 뒤 재전파
            async def raising_handler(_req: web.Request):
                raise web.HTTPNotFound(text="missing")

            req_404 = make_mocked_request("GET", "/api/nonexistent")
            with self.assertRaises(web.HTTPNotFound) as ctx:
                await web_auth.cors_middleware(req_404, raising_handler)
            self.assertEqual(ctx.exception.headers.get("Access-Control-Allow-Origin"), "*")

            # 정적 JS 파일에 기본 Cache-Control 부여
            async def js_handler(_req: web.Request):
                return web.Response(text="console.log(1);")

            req_js = make_mocked_request("GET", "/js/app.js")
            resp_js = await web_auth.cors_middleware(req_js, js_handler)
            self.assertEqual(resp_js.headers.get("Cache-Control"), "no-cache, must-revalidate")

            # 이미 prepared 된 StreamResponse 는 헤더 수정 없이 안전 반환
            async def stream_handler(_req: web.Request):
                return _FakePreparedStreamResponse()

            req_sse = make_mocked_request("GET", "/api/stream")
            resp_sse = await web_auth.cors_middleware(req_sse, stream_handler)
            self.assertTrue(resp_sse.prepared)

        asyncio.run(_run())


class TestRoomsStorageHardening(unittest.TestCase):
    """bot.web.rooms_storage 원자적 저장, 타임스탬프 정규화, 클러스터링 및 병합 테스트."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_rooms_storage_")
        self.hidden_file = os.path.join(self.tmp_dir, "hidden_chat_rooms.json")
        self.orig_hidden_file = rooms_storage.HIDDEN_ROOMS_FILE
        rooms_storage.HIDDEN_ROOMS_FILE = self.hidden_file

    def tearDown(self) -> None:
        rooms_storage.HIDDEN_ROOMS_FILE = self.orig_hidden_file
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ── 1. 숨김 방 원자적 저장·동시성·손상 복구 ──────────────────────
    def test_save_hidden_rooms_concurrent_threads_no_lost_updates_or_tmp_leaks(self) -> None:
        """다중 스레드 동시 저장 시 유실 없이 모든 방 ID가 보존되고 임시 파일이 남지 않아야 한다."""
        errors: list[Exception] = []
        thread_count = 12

        def _worker(idx: int) -> None:
            try:
                rooms_storage._save_hidden_rooms([f"room-concurrent-{idx:02d}"])
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(rooms_storage, "_get_hidden_file", return_value=self.hidden_file):
            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(thread_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            loaded = rooms_storage._load_hidden_rooms()

        expected = {f"room-concurrent-{i:02d}" for i in range(thread_count)}
        self.assertEqual(loaded, expected)
        leftover_tmps = [f for f in os.listdir(self.tmp_dir) if f.endswith(".tmp")]
        self.assertEqual(leftover_tmps, [])

    def test_save_hidden_rooms_supports_relative_path_and_handles_corrupted_json(self) -> None:
        """상대 경로(디렉토리 컴포넌트 없음) 저장과 손상된 JSON 복구가 크래시 없이 동작해야 한다."""
        orig_cwd = os.getcwd()
        try:
            os.chdir(self.tmp_dir)
            with mock.patch.object(rooms_storage, "_get_hidden_file", return_value="relative_hidden.json"):
                rooms_storage._save_hidden_rooms(["room-rel-1"])
                self.assertEqual(rooms_storage._load_hidden_rooms(), {"room-rel-1"})

            # 손상된 JSON 파일 및 비리스트 JSON 방어
            with open(self.hidden_file, "w", encoding="utf-8") as f:
                f.write("{corrupted json")
            with mock.patch.object(rooms_storage, "_get_hidden_file", return_value=self.hidden_file):
                self.assertEqual(rooms_storage._load_hidden_rooms(), set())

            with open(self.hidden_file, "w", encoding="utf-8") as f:
                json.dump({"not": "a list"}, f)
            with mock.patch.object(rooms_storage, "_get_hidden_file", return_value=self.hidden_file):
                self.assertEqual(rooms_storage._load_hidden_rooms(), set())
        finally:
            os.chdir(orig_cwd)

    # ── 2. 타임스탬프 정규화 ─────────────────────────────────────────
    def test_normalize_room_ts_all_formats_and_invalid_values(self) -> None:
        self.assertAlmostEqual(rooms_storage._normalize_room_ts(1700000000), 1700000000.0)
        self.assertAlmostEqual(rooms_storage._normalize_room_ts(1700000000000), 1700000000.0)  # ms
        self.assertAlmostEqual(rooms_storage._normalize_room_ts(1700000000000000), 1700000000.0)  # us
        self.assertAlmostEqual(rooms_storage._normalize_room_ts("1700000000.5"), 1700000000.5)

        dt = datetime(2027, 1, 2, 6, 0, 0, tzinfo=timezone.utc)
        self.assertAlmostEqual(rooms_storage._normalize_room_ts(dt), dt.timestamp())
        self.assertAlmostEqual(rooms_storage._normalize_room_ts("2027-01-02T06:00:00Z"), dt.timestamp())

        # 비정상 값(bool, NaN, Inf, 음수, 빈 문자열)은 모두 0.0
        for bad in (None, True, False, float("nan"), float("inf"), float("-inf"), -10.0, "", "invalid-ts", {}):
            self.assertEqual(rooms_storage._normalize_room_ts(bad), 0.0, f"failed for {bad!r}")

    # ── 3. 공백 room_id 및 비정상 입력 방어 ──────────────────────────
    def test_whitespace_room_id_and_invalid_record_guards(self) -> None:
        fake_db = mock.MagicMock()
        with mock.patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda k, d=None: fake_db if k == "chat_db" else d):
            self.assertIsNone(rooms_storage._append_room_message("   ", {"text": "hi"}))
            self.assertIsNone(rooms_storage._append_room_message("room-1", None))  # type: ignore[arg-type]
            self.assertEqual(rooms_storage._load_room_messages("   "), [])
            rooms_storage._update_room_metadata("   ", title="제목")
        fake_db.add_message.assert_not_called()
        fake_db.get_messages.assert_not_called()
        fake_db.get_or_create_room.assert_not_called()

        # DB가 bool(True)을 반환해도 유효 메시지 ID로 오인하지 않음
        fake_db.add_message.return_value = True
        fake_db.get_messages.return_value = None
        with mock.patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda k, d=None: fake_db if k == "chat_db" else d), \
             mock.patch.object(rooms_storage, "_load_hidden_rooms", return_value=set()):
            self.assertIsNone(rooms_storage._append_room_message("room-1", {"text": "hi"}))
            self.assertEqual(rooms_storage._load_room_messages("room-1"), [])

    # ── 4. 숨김 별칭(sessionId) 좀비 방 차단 및 결정론적 클러스터 병합 ─
    def test_cluster_suppresses_hidden_room_aliases_while_protecting_orchestrators(self) -> None:
        """room-del 이 숨김 목록에 있으면 연결된 sessionId 별칭 레코드도 함께 제외되어야 한다."""
        raw_rooms = [
            {"id": "room-del", "sessionId": "sid-del-uuid", "title": "삭제된 방", "messageCount": 3, "updatedAt": 1000.0},
            {"id": "sid-del-uuid", "sessionId": "sid-del-uuid", "title": "좀비 별칭", "messageCount": 1, "updatedAt": 900.0},
            {"id": "__core__", "sessionId": "core-sid-1", "title": "마스터", "messageCount": 5, "updatedAt": 2000.0},
            {"id": "room-live", "sessionId": "sid-live", "title": "활성 방", "messageCount": 2, "updatedAt": 1500.0},
        ]
        all_orch = ("__core__",)
        groups = rooms_storage._cluster_raw_rooms(raw_rooms, hidden={"room-del", "__core__"}, all_orch_ids=all_orch)

        merged_ids = {
            rooms_storage._merge_room_cluster(root, recs, all_orch, set(all_orch))["id"]
            for root, recs in groups.items()
        }
        self.assertEqual(merged_ids, {"__core__", "room-live"})

    def test_merge_room_cluster_prefers_newest_fields_status_priority_and_mixed_run_ts(self) -> None:
        """오래된 레코드가 앞에 있더라도 최신 레코드의 스칼라 값·세션ID·우선순위 상태·혼합형 runUpdatedAt 이 안전하게 병합되어야 한다."""
        older_rec = {
            "id": "room-alpha",
            "sessionId": "sid-old-uuid",
            "title": "오래된 제목",
            "preview": "아주 긴 옛날 프리뷰 텍스트입니다. 새 짧은 프리뷰를 덮어쓰면 안 됩니다.",
            "model": "old-model",
            "effort": "low",
            "workdir": "/old/path",
            "status": "done",
            "runUpdatedAt": "1700000100",
            "messageCount": True,  # bool은 무시되어야 함
            "updatedAt": 1700000100.0,
        }
        newer_rec = {
            "id": "room-alpha",
            "sessionId": "sid-new-uuid",
            "title": "최신 제목",
            "preview": "완료",
            "model": "new-model",
            "effort": "high",
            "workdir": "/new/path",
            "status": "queued",
            "runUpdatedAt": 1700000500000,  # ms int
            "messageCount": 4,
            "updatedAt": 1700000500.0,
        }
        running_rec = {
            "id": "room-alpha",
            "sessionId": "sid-new-uuid",
            "status": "running",
            "runUpdatedAt": "2027-01-02T00:00:00Z",
            "updatedAt": 1700000200.0,
        }
        recs = [
            (older_rec, "room-alpha", "sid-old-uuid"),
            (newer_rec, "room-alpha", "sid-new-uuid"),
            (running_rec, "room-alpha", "sid-new-uuid"),
        ]
        merged = rooms_storage._merge_room_cluster("room-alpha", recs, ("__core__",), {"__core__"})

        self.assertEqual(merged["id"], "room-alpha")
        self.assertEqual(merged["sessionId"], "sid-new-uuid")
        self.assertEqual(merged["title"], "최신 제목")
        self.assertEqual(merged["preview"], "완료")
        self.assertEqual(merged["model"], "new-model")
        self.assertEqual(merged["effort"], "high")
        self.assertEqual(merged["workdir"], "/new/path")
        self.assertEqual(merged["status"], "running")
        self.assertEqual(merged["messageCount"], 4)
        self.assertGreater(merged["runUpdatedAt"], 1700000500.0)

    def test_load_chat_rooms_index_handles_non_list_or_db_error_gracefully(self) -> None:
        fake_db = mock.MagicMock()
        fake_db.get_rooms.return_value = None
        with mock.patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda k, d=None: fake_db if k == "chat_db" else d), \
             mock.patch.object(rooms_storage, "_load_hidden_rooms", return_value=set()):
            self.assertEqual(rooms_storage._load_chat_rooms_index(), [])

        fake_db.get_rooms.side_effect = RuntimeError("db locked")
        with mock.patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda k, d=None: fake_db if k == "chat_db" else d), \
             mock.patch.object(rooms_storage, "_load_hidden_rooms", return_value=set()):
            self.assertEqual(rooms_storage._load_chat_rooms_index(), [])


if __name__ == "__main__":
    unittest.main()
