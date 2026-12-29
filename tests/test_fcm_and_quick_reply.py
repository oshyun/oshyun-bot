"""FCM HTTP v1 모듈 및 Android 인라인 빠른 답장 API 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.web import fcm, push


class TestFcmModule(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._tokens_file = os.path.join(self._tmpdir.name, "fcm_tokens.json")
        self._creds_file = os.path.join(self._tmpdir.name, "firebase-service-account.json")
        self._p_tokens = patch.object(fcm, "FCM_TOKENS_FILE", self._tokens_file)
        self._p_tokens.start()
        fcm._cached_creds_meta = None
        fcm._cached_creds = None
        fcm._cached_project_id = ""

    def tearDown(self) -> None:
        self._p_tokens.stop()
        self._tmpdir.cleanup()
        fcm._cached_creds_meta = None
        fcm._cached_creds = None
        fcm._cached_project_id = ""

    def test_token_upsert_dedup_and_remove(self) -> None:
        self.assertEqual(fcm.list_fcm_tokens(), [])
        self.assertFalse(fcm.upsert_fcm_token("   "))
        self.assertTrue(fcm.upsert_fcm_token("tok-1", device_name="Pixel 9", user_agent="UA1"))
        self.assertTrue(fcm.upsert_fcm_token("tok-1", device_name="Pixel 9 Pro"))
        self.assertTrue(fcm.upsert_fcm_token("tok-2", device_name="Galaxy S25"))

        tokens = fcm.list_fcm_tokens()
        self.assertEqual(len(tokens), 2)
        tok1 = next(t for t in tokens if t["token"] == "tok-1")
        self.assertEqual(tok1["deviceName"], "Pixel 9 Pro")
        self.assertEqual(tok1["userAgent"], "UA1")

        self.assertTrue(fcm.remove_fcm_token("tok-1"))
        self.assertFalse(fcm.remove_fcm_token("tok-missing"))
        self.assertEqual([t["token"] for t in fcm.list_fcm_tokens()], ["tok-2"])

    def test_classify_notification_channel(self) -> None:
        self.assertEqual(fcm.classify_notification_channel({"channel": "oshyun_digest"}), "oshyun_digest")
        self.assertEqual(fcm.classify_notification_channel({"type": "error", "roomId": "r1"}), "oshyun_error")
        self.assertEqual(fcm.classify_notification_channel({"isSuccess": False, "roomId": "r1"}), "oshyun_error")
        self.assertEqual(fcm.classify_notification_channel({"turnType": "digest"}), "oshyun_digest")
        self.assertEqual(fcm.classify_notification_channel({"isDigest": True}), "oshyun_digest")
        self.assertEqual(fcm.classify_notification_channel({"roomId": "__core__"}), "oshyun_master")
        self.assertEqual(fcm.classify_notification_channel({"turnType": "delegation_result", "roomId": "r1"}), "oshyun_master")
        self.assertEqual(fcm.classify_notification_channel({"bypassedFromRoomId": "child-1", "roomId": "r1"}), "oshyun_master")
        self.assertEqual(fcm.classify_notification_channel({"type": "result", "roomId": "room-abc"}), "oshyun_chat")

    def test_build_fcm_message_is_data_only_with_string_values(self) -> None:
        msg = fcm.build_fcm_message("tok-xyz", {
            "title": "마스터",
            "body": "완료되었습니다.",
            "roomId": "__core__",
            "msgId": 42,
            "turnType": "delegation_result",
            "isError": False,
        })
        self.assertNotIn("notification", msg["message"])
        self.assertEqual(msg["message"]["token"], "tok-xyz")
        self.assertEqual(msg["message"]["android"]["priority"], "HIGH")
        data = msg["message"]["data"]
        self.assertEqual(data["channel"], "oshyun_master")
        self.assertEqual(data["msgId"], "42")
        self.assertEqual(data["isError"], "false")
        self.assertTrue(all(isinstance(v, str) for v in data.values()))

    def test_is_fcm_configured(self) -> None:
        with patch.dict(os.environ, {"FCM__CREDENTIALS_FILE": self._creds_file}, clear=False):
            self.assertFalse(fcm.is_fcm_configured())
            with open(self._creds_file, "w", encoding="utf-8") as fh:
                json.dump({"project_id": "demo"}, fh)
            self.assertFalse(fcm.is_fcm_configured())
            with open(self._creds_file, "w", encoding="utf-8") as fh:
                json.dump({
                    "project_id": "demo-proj",
                    "client_email": "fcm@demo-proj.iam.gserviceaccount.com",
                    "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
                }, fh)
            self.assertTrue(fcm.is_fcm_configured())

    def test_send_fcm_notification_removes_unregistered_token(self) -> None:
        fcm.upsert_fcm_token("tok-good")
        fcm.upsert_fcm_token("tok-dead")

        def fake_send_sync(_endpoint: str, _access_token: str, tok: str, _notif: dict) -> tuple[str, int, str]:
            if tok == "tok-good":
                return "sent", 200, ""
            return "error", 404, json.dumps({
                "error": {"details": [{"errorCode": "UNREGISTERED"}]}
            })

        with (
            patch.object(fcm, "is_fcm_configured", return_value=True),
            patch.object(fcm, "_get_access_token_and_project", return_value=("access-123", "proj-1")),
            patch.object(fcm, "_send_fcm_sync", side_effect=fake_send_sync),
        ):
            res = asyncio.run(fcm.send_fcm_notification({"title": "테스트", "body": "안녕"}))

        self.assertEqual(res, {"sent": 1, "failed": 0, "removed": 1})
        self.assertEqual([t["token"] for t in fcm.list_fcm_tokens()], ["tok-good"])

    def test_build_push_notification_includes_channel(self) -> None:
        with patch.object(push, "_resolve_room_info", return_value=("마스터", False)):
            notif = push.build_push_notification({
                "type": "result",
                "roomId": "__core__",
                "message": "작업 완료",
            })
        self.assertEqual(notif["channel"], "oshyun_master")


class TestFcmAndQuickReplyRoutes(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._tokens_file = os.path.join(self._tmpdir.name, "fcm_tokens.json")
        self._p_tokens = patch.object(fcm, "FCM_TOKENS_FILE", self._tokens_file)
        self._p_tokens.start()
        app = web.Application()
        fcm.register_fcm_routes(app)
        return app

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._p_tokens.stop()
        self._tmpdir.cleanup()

    @unittest_run_loop
    async def test_fcm_status_register_unregister(self) -> None:
        with patch.object(fcm, "is_fcm_configured", return_value=False):
            resp = await self.client.get("/api/fcm/status")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertFalse(body["configured"])
            self.assertEqual(body["tokenCount"], 0)

        reg = await self.client.post("/api/fcm/register", json={"token": "tok-abc", "deviceName": "S25"})
        self.assertEqual(reg.status, 200)
        self.assertEqual(len(fcm.list_fcm_tokens()), 1)

        bad_reg = await self.client.post("/api/fcm/register", json={"token": ""})
        self.assertEqual(bad_reg.status, 400)

        unreg = await self.client.post("/api/fcm/unregister", json={"token": "tok-abc"})
        self.assertEqual(unreg.status, 200)
        unreg_body = await unreg.json()
        self.assertTrue(unreg_body["removed"])
        self.assertEqual(fcm.list_fcm_tokens(), [])

    @unittest_run_loop
    async def test_quick_reply_enqueues_turn_and_rejects_empty(self) -> None:
        bad = await self.client.post("/api/chat/quick-reply", json={"roomId": "r1", "text": "   "})
        self.assertEqual(bad.status, 400)

        mock_enqueue = AsyncMock(return_value={"status": "queued"})
        with patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue):
            resp = await self.client.post("/api/chat/quick-reply", json={"roomId": "r1", "text": "네, 알겠어요"})
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["roomId"], "r1")
            mock_enqueue.assert_awaited_once_with(
                room_id="r1",
                user_text="네, 알겠어요",
                channel="android_reply",
            )


if __name__ == "__main__":
    unittest.main()
