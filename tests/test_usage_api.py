"""tests/test_usage_api.py — AGY 쿼터 캐시 서빙, GET /api/usage 엔드포인트 및 프론트엔드 연동 테스트."""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC_DIR = os.path.join(_REPO_ROOT, "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import bot.engine.usage_pricing as usage_pricing
import bot.web.server as web_server
import bot.web.auth as web_auth


class TestUsagePricingHelpers(unittest.TestCase):
    """usage_pricing 모듈의 쿼터 캐시 파싱 및 헬퍼 함수 동작 검증."""

    def test_parse_quota_data_both_buckets(self):
        sample_data = {
            "Gemini Models": {
                "Weekly Limit Remaining": {
                    "pct": 47.0,
                    "window": "weekly",
                    "reset_time": "2026-11-25T00:00:06Z",
                },
                "Five Hour Limit Remaining": {
                    "pct": 75.1,
                    "window": "5h",
                    "reset_time": "2026-11-18T15:00:06Z",
                },
            }
        }
        res = usage_pricing.parse_quota_data_to_usage(
            sample_data,
            timestamp=1000.0,
            cached_at="2026-11-18 21:30:00",
            source="agy CLI (/usage 캐시)",
        )
        self.assertIsNotNone(res)
        self.assertEqual(res["badge_text"], "5h 75% · W 47%")
        self.assertEqual(res["five_hour"]["pct"], 75.1)
        self.assertEqual(res["five_hour"]["reset_time"], "2026-11-18T15:00:06Z")
        self.assertEqual(res["weekly"]["pct"], 47.0)
        self.assertEqual(res["weekly"]["reset_time"], "2026-11-25T00:00:06Z")
        self.assertEqual(res["timestamp"], 1000.0)
        self.assertEqual(res["cached_at"], "2026-11-18 21:30:00")
        self.assertEqual(res["source"], "agy CLI (/usage 캐시)")

    def test_parse_quota_data_single_bucket(self):
        sample_data = {
            "Gemini Models": {
                "Five Hour Limit Remaining": {
                    "pct": 82.4,
                    "window": "5h",
                    "reset_time": "2026-11-18T15:00:06Z",
                }
            }
        }
        res = usage_pricing.parse_quota_data_to_usage(sample_data)
        self.assertIsNotNone(res)
        self.assertEqual(res["badge_text"], "5h 82%")
        self.assertIsNone(res["weekly"])
        self.assertEqual(res["five_hour"]["pct"], 82.4)

    def test_parse_quota_data_all_model_groups(self):
        sample_data = {
            "Gemini Models": {
                "Weekly Limit Remaining": {"pct": 4.3, "window": "weekly", "reset_time": "2026-11-25T00:00:06Z"},
                "Five Hour Limit Remaining": {"pct": 99.2, "window": "5h", "reset_time": "2026-11-20T08:00:06Z"},
            },
            "Claude and GPT models": {
                "Weekly Limit Remaining": {"pct": 82.2, "window": "weekly", "reset_time": "2026-11-25T14:33:45Z"},
                "Five Hour Limit Remaining": {"pct": 100, "window": "5h", "reset_time": "2026-11-20T09:56:20Z"},
            },
            "Gemini 4 Argon": {
                "Gemini 4 Argon Weekly Limit": {"pct": 99.8, "window": "weekly", "reset_time": "2026-11-25T02:41:21Z"},
            },
        }
        res = usage_pricing.parse_quota_data_to_usage(sample_data)
        self.assertIsNotNone(res)
        self.assertEqual(res["badge_text"], "5h 99% · W 4%")
        groups = res.get("groups")
        self.assertIsInstance(groups, list)
        self.assertEqual(len(groups), 3)
        by_name = {g["name"]: g for g in groups}
        self.assertEqual(by_name["Gemini Models"]["weekly"]["pct"], 4.3)
        self.assertEqual(by_name["Gemini Models"]["five_hour"]["pct"], 99.2)
        self.assertEqual(by_name["Claude and GPT models"]["weekly"]["pct"], 82.2)
        self.assertEqual(by_name["Claude and GPT models"]["five_hour"]["pct"], 100.0)
        self.assertEqual(by_name["Gemini 4 Argon"]["weekly"]["pct"], 99.8)
        self.assertIsNone(by_name["Gemini 4 Argon"]["five_hour"])

    def test_parse_quota_data_invalid(self):
        self.assertIsNone(usage_pricing.parse_quota_data_to_usage(None))
        self.assertIsNone(usage_pricing.parse_quota_data_to_usage({}))
        self.assertIsNone(usage_pricing.parse_quota_data_to_usage({"other": "invalid"}))

    def test_cache_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_cache.json")
            data = {
                "Gemini Models": {
                    "Weekly Limit Remaining": {"pct": 50.0, "window": "weekly"},
                    "Five Hour Limit Remaining": {"pct": 80.0, "window": "5h"},
                }
            }
            usage_pricing._save_cached_quota(data, cache_file=cache_file)
            loaded = usage_pricing._load_cached_quota_file(cache_file=cache_file)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.get("ttl"), 300)
            self.assertEqual(loaded.get("data"), data)

            usage = usage_pricing.get_cached_agy_usage(allow_refresh=False, cache_file=cache_file)
            self.assertIsNotNone(usage)
            self.assertEqual(usage["badge_text"], "5h 80% · W 50%")


class TestUsageEndpoints(AioHTTPTestCase):
    """GET /api/usage 및 build_status_payload 검증."""

    async def get_application(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", os.path.join(self._tmp_dir.name, "chat.db")),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", os.path.join(self._tmp_dir.name, "bot.master.master_tasks.json")),
            patch.object(web_server, "WEB_JOBS_FILE", os.path.join(self._tmp_dir.name, "web_jobs.json")),
        ]
        for p in self._patchers:
            p.start()
        self.orig_auth = getattr(web_server, "WEB_AUTH_REQUIRED", True)
        web_auth.WEB_AUTH_REQUIRED = False
        return web_server.create_web_app()

    async def tearDownAsync(self):
        web_auth.WEB_AUTH_REQUIRED = getattr(self, "orig_auth", True)
        if hasattr(self, "client") and self.client:
            await self.client.close()
        for p in reversed(getattr(self, "_patchers", [])):
            p.stop()
        if hasattr(self, "_tmp_dir"):
            self._tmp_dir.cleanup()

    async def test_api_usage_endpoint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_cache.json")
            data = {
                "Gemini Models": {
                    "Weekly Limit Remaining": {"pct": 47.0, "window": "weekly", "reset_time": "2026-11-25T00:00:06Z"},
                    "Five Hour Limit Remaining": {"pct": 75.1, "window": "5h", "reset_time": "2026-11-18T15:00:06Z"},
                }
            }
            usage_pricing._save_cached_quota(data, cache_file=cache_file)

            with patch("bot.engine.usage_pricing.DEFAULT_AGY_QUOTA_CACHE_FILE", cache_file):
                resp = await self.client.request("GET", "/api/usage")
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                self.assertEqual(body.get("status"), "ok")
                usage = body.get("usage")
                self.assertIsNotNone(usage)
                self.assertEqual(usage.get("badge_text"), "5h 75% · W 47%")
                self.assertEqual(usage.get("five_hour", {}).get("pct"), 75.1)
                self.assertEqual(usage.get("weekly", {}).get("pct"), 47.0)

    async def test_build_status_payload_includes_usage(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_cache.json")
            data = {
                "Gemini Models": {
                    "Five Hour Limit Remaining": {"pct": 90.0, "window": "5h"},
                }
            }
            usage_pricing._save_cached_quota(data, cache_file=cache_file)

            with patch("bot.engine.usage_pricing.DEFAULT_AGY_QUOTA_CACHE_FILE", cache_file):
                payload = web_server.build_status_payload()
                self.assertIn("usage", payload)
                self.assertIsNotNone(payload["usage"])
                self.assertEqual(payload["usage"]["badge_text"], "5h 90%")


class TestUsageHtmlUi(unittest.TestCase):
    """index.html 내 배지 엘리먼트 및 클라이언트 스크립트 존재 검증."""

    def test_html_ui_markers(self):
        static_dir = os.path.join(_SRC_DIR, "bot", "web", "static")
        html_path = os.path.join(static_dir, "index.html")
        self.assertTrue(os.path.isfile(html_path))
        parts = []
        with open(html_path, "r", encoding="utf-8") as f:
            parts.append(f.read())
        for sub in ("css", "js"):
            sub_dir = os.path.join(static_dir, sub)
            if os.path.isdir(sub_dir):
                for fname in sorted(os.listdir(sub_dir)):
                    if fname.endswith((".css", ".js")):
                        with open(os.path.join(sub_dir, fname), "r", encoding="utf-8") as f:
                            parts.append(f.read())
        content = "\n".join(parts)

        for marker in (
            'id="avatar-usage-badge"',
            "avatar-usage-badge",
            ".avatar-usage-badge.safe",
            ".avatar-usage-badge.warning",
            ".avatar-usage-badge.danger",
            "function updateAvatarUsageBadge(",
            "function buildAgyUsageTooltip(",
            "function formatAgyRelativeTime(",
            "function fetchAgyUsage(",
            "function initUsagePolling(",
            "initUsagePolling();",
            "/api/usage",
            "mouseenter",
            'id="settings-group-usage"',
            'id="settings-usage-list"',
            'id="modal-all-usage"',
            'id="modal-usage-list"',
            "function openAllUsageModal(",
            "function renderAllModelsUsageHtml(",
            "function renderAllModelsUsageTargets(",
            "function refreshAllModelsUsage(",
            'id="topbar-usage-badge"',
            "document.querySelectorAll('.avatar-usage-badge')",
        ):
            self.assertIn(marker, content, f"HTML에 필수 마커 '{marker}'가 누락되었습니다.")

    def test_mobile_topbar_badge_visible_outside_drawer(self):
        """회귀: 모바일에선 사이드바(드로어) 안 배지가 안 보이므로 상단바에도 배지가 있어야 한다."""
        with open(os.path.join(_SRC_DIR, "bot", "web", "static", "index.html"), encoding="utf-8") as f:
            html = f.read()
        sidebar_end = html.index("</aside>") if "</aside>" in html else html.index('<header class="topbar"')
        topbar_pos = html.index('id="topbar-usage-badge"')
        self.assertGreater(topbar_pos, sidebar_end, "topbar 배지는 사이드바 밖에 있어야 함")
        with open(os.path.join(_SRC_DIR, "bot", "web", "static", "css", "responsive.css"), encoding="utf-8") as f:
            self.assertIn("topbar-usage-badge", f.read())

    def test_pwa_standalone_cache_busting_and_lifecycle(self):
        """안드로이드 PWA(standalone) 환경에서 구버전 캐시 고착을 막고 즉시 갱신되도록 보장하는지 검증."""
        static_dir = os.path.join(_SRC_DIR, "bot", "web", "static")
        with open(os.path.join(static_dir, "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(static_dir, "sw.js"), encoding="utf-8") as f:
            sw_js = f.read()
        with open(os.path.join(static_dir, "js", "usage-quota.js"), encoding="utf-8") as f:
            rooms_sync_js = f.read()
        with open(os.path.join(static_dir, "js", "settings.js"), encoding="utf-8") as f:
            settings_js = f.read()
        with open(os.path.join(static_dir, "js", "settings-notifications.js"), encoding="utf-8") as f:
            settings_js += "\n" + f.read()
        with open(os.path.join(static_dir, "css", "responsive.css"), encoding="utf-8") as f:
            responsive_css = f.read()

        # 1. Service Worker 캐시 이름이 업그레이드되었는지 (구버전 캐시 자동 퍼지)
        self.assertRegex(sw_js, r"oshyun-hub-v(?:[8-9]|\d{2,})", "Service Worker 캐시 버전이 v8 이상으로 업그레이드되어야 함")
        self.assertNotIn("oshyun-hub-v7", sw_js, "구버전 캐시 v7이 남아있지 않아야 함")

        # 2. index.html의 캐시 버스팅 파라미터가 갱신되었는지
        self.assertRegex(html, r"rooms-sync\.js\?v=(?:[3-9]|\d{2,})", "rooms-sync.js의 캐시 버스팅 파라미터가 갱신되어야 함")
        self.assertRegex(html, r"responsive\.css\?v=(?:[2-9]|\d{2,})", "responsive.css의 캐시 버스팅 파라미터가 갱신되어야 함")

        with open(os.path.join(static_dir, "js", "init.js"), encoding="utf-8") as f:
            init_js = f.read()
        # 3. PWA 라이프사이클 (pageshow, focus, visibilitychange) 복귀 시 갱신 리스너 검증
        self.assertIn("addEventListener('pageshow'", init_js + "\n" + rooms_sync_js)
        self.assertIn("addEventListener('focus'", init_js + "\n" + rooms_sync_js)
        self.assertIn("fetchAgyUsage(true)", rooms_sync_js, "최초 실행 시 강제 갱신으로 document.hidden 여부와 무관하게 즉시 조회해야 함")

        # 4. SW 등록 시 백그라운드 갱신 검사(update) 및 제어권 교체(controllerchange)
        self.assertIn("reg.update()", settings_js)
        self.assertIn("controllerchange", settings_js)

        # 5. PWA standalone 미디어 쿼리 지원
        self.assertIn("display-mode: standalone", responsive_css)
        self.assertIn("topbar-usage-badge", responsive_css)

    def test_topbar_usage_badge_custom_hide_rules(self):
        """커스텀 설정(data-topbar-hidden)으로 사용량 배지를 숨겼을 때 CSS 및 JS에서 안전하게 숨겨지는지 검증."""
        static_dir = os.path.join(_SRC_DIR, "bot", "web", "static")
        with open(os.path.join(static_dir, "css", "layout.css"), encoding="utf-8") as f:
            layout_css = f.read()
        with open(os.path.join(static_dir, "css", "layout-topbar.css"), encoding="utf-8") as f:
            layout_css += "\n" + f.read()
        with open(os.path.join(static_dir, "css", "responsive.css"), encoding="utf-8") as f:
            responsive_css = f.read()
        with open(os.path.join(static_dir, "js", "usage-quota.js"), encoding="utf-8") as f:
            rooms_sync_js = f.read()
        with open(os.path.join(static_dir, "js", "topbar-customizer.js"), encoding="utf-8") as f:
            rooms_ui_js = f.read()

        # layout.css에 data-topbar-hidden 숨김 처리
        self.assertIn('.topbar-usage-badge[data-topbar-hidden="true"]', layout_css)

        # responsive.css의 standalone 미디어 쿼리가 data-topbar-hidden을 덮어쓰지 않도록 예외 처리
        self.assertIn('.topbar-usage-badge:not([data-topbar-hidden="true"])', responsive_css)

        # rooms-sync.js의 updateAvatarUsageBadge가 data-topbar-hidden 상태일 때 style.display = 'none' 유지
        self.assertIn("badge.getAttribute('data-topbar-hidden') === 'true'", rooms_sync_js)

        # rooms-ui.js의 applyTopbarVisibility가 사용량 배지 visible 토글 시 display 상태 동기화
        self.assertIn("if (item.id === 'usage')", rooms_ui_js)


class TestQuotaBackgroundSync(unittest.IsolatedAsyncioTestCase):
    """백그라운드 주기적 쿼터 동기화, 디바운스 갱신, WS 리스너 알림 검증."""

    async def test_refresh_agy_quota_cache_notifies_listeners(self):
        sample_stdout = (
            '{"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": ['
            '{"name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.88, "reset_time": "2026-12-14T18:00:00Z"},'
            '{"name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.92, "reset_time": "2026-12-19T23:00:00Z"}'
            ']}]}}}'
        ).encode("utf-8")

        fake_proc = AsyncMock()
        fake_proc.returncode = 0
        fake_proc.communicate = AsyncMock(return_value=(sample_stdout, b""))

        received: list[dict] = []

        async def _listener(usage_payload: dict) -> None:
            received.append(usage_payload)

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_quota_cache.json")
            fake_bin = os.path.join(tmpdir, "agy")
            with open(fake_bin, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            usage_pricing.register_quota_update_listener(_listener)
            try:
                with patch("bot.engine.usage_pricing._resolve_agy_bin", return_value=fake_bin), \
                     patch("asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=fake_proc):
                    result = await usage_pricing.refresh_agy_quota_cache(cache_file=cache_file)
                self.assertIsNotNone(result)
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0]["badge_text"], "5h 88% · W 92%")
                self.assertEqual(received[0]["five_hour"]["pct"], 88.0)
                self.assertEqual(received[0]["weekly"]["pct"], 92.0)
            finally:
                usage_pricing.unregister_quota_update_listener(_listener)

    async def test_schedule_agy_quota_refresh_debounced_coalesces_calls(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_quota_cache.json")
            with patch.dict(os.environ, {"ALLOW_AGY_TEST_REFRESH": "1"}), \
                 patch.object(usage_pricing, "_last_refresh_success_ts", 0.0), \
                 patch("bot.engine.usage_pricing.refresh_agy_quota_cache", new_callable=AsyncMock) as mock_refresh:
                usage_pricing.schedule_agy_quota_refresh_debounced(
                    delay_seconds=0.1, min_interval_seconds=0.0, cache_file=cache_file
                )
                usage_pricing.schedule_agy_quota_refresh_debounced(
                    delay_seconds=0.1, min_interval_seconds=0.0, cache_file=cache_file
                )
                await asyncio.sleep(0.25)
                mock_refresh.assert_awaited_once_with(cache_file=cache_file)

    async def test_run_agy_quota_refresh_loop_cancels_cleanly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "agy_quota_cache.json")
            with patch("bot.engine.usage_pricing.refresh_agy_quota_cache", new_callable=AsyncMock) as mock_refresh:
                task = asyncio.create_task(
                    usage_pricing.run_agy_quota_refresh_loop(interval_seconds=30.0, cache_file=cache_file)
                )
                await asyncio.sleep(0.05)
                task.cancel()
                await task
                mock_refresh.assert_awaited()

    def test_ws_js_and_server_wired_for_realtime_usage_updates(self):
        ws_js_path = os.path.join(_SRC_DIR, "bot", "web", "static", "js", "ws.js")
        with open(ws_js_path, encoding="utf-8") as f:
            ws_js = f.read()
        self.assertIn("data.type === 'usage_updated'", ws_js)
        self.assertIn("updateAvatarUsageBadge(data.usage)", ws_js)
        self.assertIn("fetchAgyUsage(false)", ws_js)

        server_py_path = os.path.join(_SRC_DIR, "bot", "web", "server.py")
        with open(server_py_path, encoding="utf-8") as f:
            server_py = f.read()
        self.assertIn("run_agy_quota_refresh_loop", server_py)
        self.assertIn("register_quota_update_listener", server_py)
        self.assertIn('"type": "usage_updated"', server_py)


if __name__ == "__main__":
    unittest.main()
