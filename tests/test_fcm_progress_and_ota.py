"""진행 중 FCM 알림(started/progress/cancelled/done) 및 OTA 자동 업데이트 API 단위 테스트."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.web import app_update, fcm, push


class TestFcmProgressNotifications(unittest.TestCase):
    def setUp(self) -> None:
        fcm._active_progress_rooms.clear()

    def tearDown(self) -> None:
        fcm._active_progress_rooms.clear()

    def test_started_emits_progress_start_and_skips_child_room(self) -> None:
        with patch.object(push, "_resolve_room_info", return_value=("하위 방", True)):
            self.assertIsNone(fcm.build_progress_fcm_notification({
                "type": "started",
                "roomId": "child-1",
                "userText": "내부 작업",
            }))

        with patch.object(push, "_resolve_room_info", return_value=("마스터", False)):
            notif = fcm.build_progress_fcm_notification({
                "type": "started",
                "roomId": "__core__",
                "userText": "오늘 일정 요약해줘",
                "startedAt": 1700000000.5,
            })
        self.assertIsNotNone(notif)
        assert notif is not None
        self.assertEqual(notif["eventType"], "progress_start")
        self.assertEqual(notif["channel"], fcm.CHANNEL_PROGRESS)
        self.assertEqual(notif["title"], "마스터")
        self.assertIn("오늘 일정 요약해줘", notif["body"])
        self.assertEqual(notif["startedAt"], 1700000000500)

        msg = fcm.build_fcm_message("tok-1", notif)
        self.assertEqual(msg["message"]["data"]["eventType"], "progress_start")
        self.assertEqual(msg["message"]["data"]["channel"], "oshyun_progress")
        self.assertEqual(msg["message"]["data"]["startedAt"], "1700000000500")

    def test_started_keeps_millisecond_timestamp_without_double_scaling(self) -> None:
        ms_ts = int((time.time() - 5.0) * 1000)
        with patch.object(push, "_resolve_room_info", return_value=("마스터", False)):
            notif = fcm.build_progress_fcm_notification({
                "type": "started",
                "roomId": "__core__",
                "userText": "밀리초 테스트",
                "startedAt": ms_ts,
            })
        self.assertIsNotNone(notif)
        assert notif is not None
        self.assertEqual(notif["startedAt"], ms_ts)

        # 미래 타임스탬프가 들어오면 현재 시각으로 클램프해 음수 경과시간을 방지한다.
        future_ms = int((time.time() + 86400.0) * 1000)
        with patch.object(push, "_resolve_room_info", return_value=("마스터", False)):
            clamped = fcm.build_progress_fcm_notification({
                "type": "started",
                "roomId": "__core__",
                "userText": "미래 타임스탬프",
                "startedAt": future_ms,
            })
        self.assertIsNotNone(clamped)
        assert clamped is not None
        self.assertLessEqual(clamped["startedAt"], int(time.time() * 1000))

    def test_progress_throttles_and_deduplicates_feed(self) -> None:
        with patch.object(push, "_resolve_room_info", return_value=("대화방", False)):
            fcm.build_progress_fcm_notification({"type": "started", "roomId": "r1"})

        # 직후(8초 이내)는 스로틀되어 None
        self.assertIsNone(fcm.build_progress_fcm_notification({
            "type": "progress",
            "roomId": "r1",
            "feed": "파일 읽는 중…",
        }))

        # 8초 경과 후 새 피드 -> 전송
        fcm._active_progress_rooms["r1"]["lastSentAt"] = time.time() - 10.0
        upd = fcm.build_progress_fcm_notification({
            "type": "progress",
            "roomId": "r1",
            "feed": "파일 읽는 중…",
        })
        self.assertIsNotNone(upd)
        assert upd is not None
        self.assertEqual(upd["eventType"], "progress_update")
        self.assertEqual(upd["body"], "파일 읽는 중…")

        # 8초 더 경과해도 동일 피드면 중복 억제
        fcm._active_progress_rooms["r1"]["lastSentAt"] = time.time() - 10.0
        self.assertIsNone(fcm.build_progress_fcm_notification({
            "type": "progress",
            "roomId": "r1",
            "feed": "파일 읽는 중…",
        }))

    def test_cancelled_and_pop_progress_room(self) -> None:
        with patch.object(push, "_resolve_room_info", return_value=("대화방", False)):
            fcm.build_progress_fcm_notification({"type": "started", "roomId": "r2"})

        cancel_notif = fcm.build_progress_fcm_notification({"type": "cancelled", "roomId": "r2"})
        self.assertIsNotNone(cancel_notif)
        assert cancel_notif is not None
        self.assertEqual(cancel_notif["eventType"], "progress_cancel")
        self.assertFalse(fcm.pop_progress_room("r2"))

        with patch.object(push, "_resolve_room_info", return_value=("대화방", False)):
            fcm.build_progress_fcm_notification({"type": "started", "roomId": "r3"})
        self.assertTrue(fcm.pop_progress_room("r3"))
        self.assertFalse(fcm.pop_progress_room("r3"))


class TestAppUpdateRoutes(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._releases_dir = os.path.join(self._tmpdir.name, "releases")
        self._latest_file = os.path.join(self._releases_dir, "latest.json")
        self._notified_file = os.path.join(self._tmpdir.name, "app_update_notified.json")
        self._p_dir = patch.object(app_update, "RELEASES_DIR", self._releases_dir)
        self._p_latest = patch.object(app_update, "LATEST_RELEASE_FILE", self._latest_file)
        self._p_notified = patch.object(app_update, "LAST_NOTIFIED_FILE", self._notified_file)
        self._p_dir.start()
        self._p_latest.start()
        self._p_notified.start()
        app = web.Application()
        app_update.register_app_update_routes(app)
        return app

    async def tearDownAsync(self) -> None:
        self._p_notified.stop()
        self._p_latest.stop()
        self._p_dir.stop()
        self._tmpdir.cleanup()

    def _seed_release(self, content: bytes = b"FAKE-APK-BYTES") -> str:
        os.makedirs(self._releases_dir, exist_ok=True)
        fname = "second-bot-v1.1.0-c2.apk"
        with open(os.path.join(self._releases_dir, fname), "wb") as fh:
            fh.write(content)
        digest = hashlib.sha256(content).hexdigest()
        app_update.write_release_metadata({
            "versionCode": 2,
            "versionName": "1.1.0",
            "filename": fname,
            "sha256": digest,
            "fileSize": len(content),
            "changelog": "진행 알림 및 OTA 추가",
            "publishedAt": 1700000000.0,
            "mandatory": False,
        })
        return digest

    @unittest_run_loop
    async def test_version_unavailable_then_available(self) -> None:
        resp0 = await self.client.get("/api/app/version")
        self.assertEqual(resp0.status, 200)
        body0 = await resp0.json()
        self.assertTrue(body0["ok"])
        self.assertFalse(body0["available"])

        digest = self._seed_release()
        resp1 = await self.client.get("/api/app/version")
        self.assertEqual(resp1.status, 200)
        body1 = await resp1.json()
        self.assertTrue(body1["available"])
        self.assertEqual(body1["versionCode"], 2)
        self.assertEqual(body1["versionName"], "1.1.0")
        self.assertEqual(body1["sha256"], digest)
        self.assertEqual(body1["downloadUrl"], "/api/app/download")

    @unittest_run_loop
    async def test_download_and_path_traversal_block(self) -> None:
        payload = b"REAL-TEST-APK-CONTENT"
        self._seed_release(payload)

        dl = await self.client.get("/api/app/download")
        self.assertEqual(dl.status, 200)
        self.assertEqual(dl.headers.get("Content-Type"), "application/vnd.android.package-archive")
        self.assertEqual(await dl.read(), payload)

        # 경로 탐색 차단 확인
        self.assertIsNone(app_update.resolve_release_apk_path("../secret.apk"))
        self.assertIsNone(app_update.resolve_release_apk_path("a/b.apk"))
        self.assertIsNone(app_update.resolve_release_apk_path("notes.txt"))

        bad = await self.client.get("/api/app/download/..%2Fsecret.apk")
        self.assertEqual(bad.status, 404)

    @unittest_run_loop
    async def test_download_apple_release_artifacts(self) -> None:
        os.makedirs(self._releases_dir, exist_ok=True)
        for fname, mime, payload in (
            ("second-bot-macos-v1.0.0.dmg", "application/x-apple-diskimage", b"FAKE-DMG"),
            ("second-bot-macos-v1.0.0.app.zip", "application/zip", b"FAKE-ZIP"),
            ("second-bot-ipados-v1.0.0.ipa", "application/octet-stream", b"FAKE-IPA"),
        ):
            with open(os.path.join(self._releases_dir, fname), "wb") as fh:
                fh.write(payload)
            resp = await self.client.get(f"/api/app/download/{fname}")
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), mime)
            self.assertEqual(await resp.read(), payload)

        # APK 외 확장자는 resolve_release_apk_path(기본 OTA)에서 제외
        self.assertIsNone(app_update.resolve_release_apk_path("second-bot-macos-v1.0.0.dmg"))
        bad_ext = await self.client.get("/api/app/download/notes.txt")
        self.assertEqual(bad_ext.status, 404)

    @unittest_run_loop
    async def test_notify_update_sends_fcm(self) -> None:
        missing = await self.client.post("/api/app/notify-update")
        self.assertEqual(missing.status, 404)

        self._seed_release()
        mock_send = AsyncMock(return_value={"sent": 1, "failed": 0, "removed": 0})
        with (
            patch.object(fcm, "is_fcm_configured", return_value=True),
            patch.object(fcm, "list_fcm_tokens", return_value=[{"token": "tok-1"}]),
            patch.object(fcm, "send_fcm_notification", mock_send),
        ):
            resp = await self.client.post("/api/app/notify-update")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["notified"])
            self.assertEqual(body["sent"], 1)
            sent_notif = mock_send.await_args.args[0]
            self.assertEqual(sent_notif["eventType"], "app_update")
            self.assertEqual(sent_notif["versionCode"], 2)
            self.assertEqual(sent_notif["versionName"], "1.1.0")

    def test_auto_notify_deduplicates_and_retries_after_failure(self) -> None:
        # 1. 발송 실패(sent=0) 시에는 기록하지 않아 다음 주기에 재시도됨
        self._seed_release()
        fail_send = AsyncMock(return_value={"sent": 0, "failed": 1, "removed": 0})
        with (
            patch.object(fcm, "is_fcm_configured", return_value=True),
            patch.object(fcm, "list_fcm_tokens", return_value=[{"token": "tok-1"}]),
            patch.object(fcm, "send_fcm_notification", fail_send),
        ):
            res0 = asyncio.run(app_update.check_and_notify_new_release())
        self.assertFalse(res0["notified"])
        self.assertEqual(app_update.get_last_notified_release(), {})

        # 2. 발송 성공 시 기록되어 동일 릴리즈는 중복 발송되지 않음
        ok_send = AsyncMock(return_value={"sent": 1, "failed": 0, "removed": 0})
        with (
            patch.object(fcm, "is_fcm_configured", return_value=True),
            patch.object(fcm, "list_fcm_tokens", return_value=[{"token": "tok-1"}]),
            patch.object(fcm, "send_fcm_notification", ok_send),
        ):
            res1 = asyncio.run(app_update.check_and_notify_new_release())
            res2 = asyncio.run(app_update.check_and_notify_new_release())
        self.assertTrue(res1["notified"])
        self.assertFalse(res2["notified"])
        self.assertEqual(res2["reason"], "already_notified")
        self.assertEqual(ok_send.await_count, 1)

        # 3. 같은 versionCode라도 sha256이 바뀌었거나 versionCode가 올라가면 자동 재발송
        self._seed_release(b"REBUILT-APK-BYTES")
        with (
            patch.object(fcm, "is_fcm_configured", return_value=True),
            patch.object(fcm, "list_fcm_tokens", return_value=[{"token": "tok-1"}]),
            patch.object(fcm, "send_fcm_notification", ok_send),
        ):
            res3 = asyncio.run(app_update.check_and_notify_new_release())
        self.assertTrue(res3["notified"])
        self.assertEqual(ok_send.await_count, 2)


class TestAndroidNativeFrontendContract(unittest.TestCase):
    def test_mobile_native_css_and_bridge_contracts(self) -> None:
        static_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "src", "bot", "web", "static",
        )
        with open(os.path.join(static_dir, "css", "mobile-native.css"), "r", encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn("body.android-native", css)
        self.assertIn("sheetSlideUp", css)
        self.assertIn(".ptr-indicator:not(.from-bottom)", css)
        # 다크 테마 색상 하드코딩 금지 확인
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden, css)

        with open(os.path.join(static_dir, "js", "settings-notifications.js"), "r", encoding="utf-8") as fh:
            notif_js = fh.read()
        for symbol in (
            "handleBackPress",
            "receiveSharedText",
            "receiveSharedFiles",
            "onNativeSpeechResult",
            "startVoiceShortcut",
            "onImeChanged",
        ):
            self.assertIn(symbol, notif_js)

        with open(os.path.join(static_dir, "js", "messages-actions.js"), "r", encoding="utf-8") as fh:
            actions_js = fh.read()
        self.assertIn("function shareMessageByIndex(", actions_js)

        with open(os.path.join(static_dir, "index.html"), "r", encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("/css/mobile-native.css", html)

        with open(os.path.join(static_dir, "js", "init.js"), "r", encoding="utf-8") as fh:
            init_js = fh.read()
        self.assertIn("pasteClipboardImage", init_js)
        self.assertIn("setChatInputText", notif_js)

        android_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "android", "app", "src", "main", "java", "app", "oshyun", "secondbrain",
        )
        with open(os.path.join(android_dir, "RichContentWebView.kt"), "r", encoding="utf-8") as fh:
            rich_kt = fh.read()
        self.assertIn("EditorInfoCompat.setContentMimeTypes", rich_kt)
        self.assertIn("InputConnectionCompat.createWrapper", rich_kt)
        self.assertIn("ViewCompat.setOnReceiveContentListener", rich_kt)

        with open(os.path.join(android_dir, "MainActivity.kt"), "r", encoding="utf-8") as fh:
            main_kt = fh.read()
        self.assertIn("WindowInsetsCompat.CONSUMED", main_kt)
        self.assertIn("wasNetworkLost", main_kt)
        self.assertIn("SwipeRefreshLayout", main_kt)
        self.assertIn("setOnChildScrollUpCallback", main_kt)
        self.assertIn("onNativeRefresh", main_kt)

        with open(os.path.join(android_dir, "AndroidJsBridge.kt"), "r", encoding="utf-8") as fh:
            bridge_kt = fh.read()
        self.assertIn("fun setPullToRefreshEnabled(", bridge_kt)

        gradle_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "android", "app", "build.gradle.kts",
        )
        with open(gradle_path, "r", encoding="utf-8") as fh:
            gradle_kts = fh.read()
        self.assertIn("androidx.swiperefreshlayout:swiperefreshlayout", gradle_kts)

        self.assertIn("native-ptr-enabled", css)
        self.assertIn("onNativeRefresh", notif_js)

        with open(os.path.join(static_dir, "js", "gestures.js"), "r", encoding="utf-8") as fh:
            gestures_js = fh.read()
        self.assertIn("setPullToRefreshEnabled", gestures_js)
        self.assertIn("native-ptr-enabled", gestures_js)
        self.assertIn("syncNativePullToRefresh", gestures_js)

        with open(os.path.join(static_dir, "css", "layout-topbar.css"), "r", encoding="utf-8") as fh:
            topbar_css = fh.read()
        self.assertIn("position: absolute;", topbar_css)
        self.assertIn("opacity: 0;", topbar_css)

        with open(os.path.join(static_dir, "js", "ws.js"), "r", encoding="utf-8") as fh:
            ws_js = fh.read()
        self.assertIn("_connBannerTimer", ws_js)
        self.assertIn("_wsReconnectTimer", ws_js)


if __name__ == "__main__":
    unittest.main()
