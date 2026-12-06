"""마스터 에이전트 채팅방 컨테이너 단위 지연 로딩(Lazy Load) 단위·API 테스트."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from bot.core import chat_db
from bot.web import rooms as web_rooms


class TestChatDbLazyHistory(unittest.TestCase):
    """chat_db.get_room_lazy_history 및 get_container_messages 단위 테스트."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_lazy_history_expands_only_recent_1h_and_last_container(self):
        now = time.time()
        # 1) 3시간 전 컨테이너 (디폴트 접힘 + 메시지 미로드)
        chat_db.add_message(
            "__core__", "user", "오래된 질문 1",
            group_id="grp-old-1", container_id="grp-old-1",
            created_at=now - 10800, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "## 오래된 답변 1\n상세 내용",
            group_id="grp-old-1", container_id="grp-old-1",
            created_at=now - 10790, db_path=self.db_path,
        )
        chat_db.set_turn_title("grp-old-1", "__core__", "오래된 주제", db_path=self.db_path)

        # 2) 2시간 전 컨테이너 (디폴트 접힘 + 메시지 미로드)
        chat_db.add_message(
            "__core__", "user", "오래된 질문 2",
            group_id="grp-old-2", container_id="grp-old-2",
            created_at=now - 7200, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "오래된 답변 2",
            group_id="grp-old-2", container_id="grp-old-2",
            created_at=now - 7190, db_path=self.db_path,
        )

        # 3) 30분 전 컨테이너 (1시간 이내 -> 디폴트 펼침 + 메시지 로드)
        chat_db.add_message(
            "__core__", "user", "최근 질문 1",
            group_id="grp-recent", container_id="grp-recent",
            created_at=now - 1800, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "최근 답변 1",
            group_id="grp-recent", container_id="grp-recent",
            created_at=now - 1790, db_path=self.db_path,
        )

        # 4) 10분 전 마지막 컨테이너 (디폴트 펼침 + 메시지 로드)
        chat_db.add_message(
            "__core__", "user", "마지막 질문",
            group_id="grp-last", container_id="grp-last",
            created_at=now - 600, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "마지막 답변",
            group_id="grp-last", container_id="grp-last",
            created_at=now - 590, db_path=self.db_path,
        )

        res = chat_db.get_room_lazy_history("__core__", recent_seconds=3600, db_path=self.db_path)
        containers = res["containers"]
        messages = res["messages"]

        self.assertEqual([c["containerId"] for c in containers], ["grp-old-1", "grp-old-2", "grp-recent", "grp-last"])
        self.assertEqual(containers[0]["lastActivityAt"], containers[0]["lastCreatedAt"])
        self.assertAlmostEqual(containers[0]["lastActivityAt"], now - 10790, places=3)
        self.assertFalse(containers[0]["isExpandedDefault"])
        self.assertFalse(containers[0]["loaded"])
        self.assertEqual(containers[0]["turnTitle"], "오래된 주제")
        self.assertEqual(containers[0]["responseSummary"], "오래된 답변 1 상세 내용")

        self.assertFalse(containers[1]["isExpandedDefault"])
        self.assertFalse(containers[1]["loaded"])

        self.assertTrue(containers[2]["isExpandedDefault"])
        self.assertTrue(containers[2]["loaded"])
        self.assertTrue(containers[3]["isExpandedDefault"])
        self.assertTrue(containers[3]["loaded"])

        loaded_cids = {m["containerId"] for m in messages}
        self.assertEqual(loaded_cids, {"grp-recent", "grp-last"})
        self.assertEqual(len(messages), 4)

        # 지연 로드 단건 조회 검증
        old_msgs = chat_db.get_container_messages("__core__", "grp-old-1", db_path=self.db_path)
        self.assertEqual(len(old_msgs), 2)
        self.assertEqual(old_msgs[0]["text"], "오래된 질문 1")
        self.assertEqual(old_msgs[1]["text"], "## 오래된 답변 1\n상세 내용")

    def test_last_container_expanded_even_when_older_than_1h(self):
        now = time.time()
        chat_db.add_message(
            "__core__", "user", "이틀 전 질문",
            group_id="grp-1", container_id="grp-1",
            created_at=now - 172800, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "이틀 전 답변",
            group_id="grp-1", container_id="grp-1",
            created_at=now - 172790, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "user", "하루 전 마지막 질문",
            group_id="grp-2", container_id="grp-2",
            created_at=now - 86400, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "하루 전 마지막 답변",
            group_id="grp-2", container_id="grp-2",
            created_at=now - 86390, db_path=self.db_path,
        )

        res = chat_db.get_room_lazy_history("__core__", recent_seconds=3600, db_path=self.db_path)
        containers = res["containers"]
        self.assertFalse(containers[0]["isExpandedDefault"])
        self.assertTrue(containers[1]["isExpandedDefault"])
        self.assertEqual([m["containerId"] for m in res["messages"]], ["grp-2", "grp-2"])


class TestLazyHistoryApi(AioHTTPTestCase):
    """GET /api/chat/history?lazy=1 및 /api/chat/container-messages HTTP 핸들러 테스트."""

    async def get_application(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)

        now = time.time()
        chat_db.add_message(
            "__core__", "user", "과거 질문",
            group_id="grp-past", container_id="grp-past",
            created_at=now - 7200, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "과거 답변",
            group_id="grp-past", container_id="grp-past",
            created_at=now - 7190, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "user", "현재 질문",
            group_id="grp-now", container_id="grp-now",
            created_at=now - 60, db_path=self.db_path,
        )
        chat_db.add_message(
            "__core__", "assistant", "현재 답변",
            group_id="grp-now", container_id="grp-now",
            created_at=now - 50, db_path=self.db_path,
        )

        app = web.Application()
        app.router.add_get("/api/chat/history", web_rooms.handle_chat_history)
        app.router.add_get("/api/chat/container-messages", web_rooms.handle_chat_container_messages)
        return app

    async def tearDownAsync(self):
        self.tmp_dir.cleanup()
        await super().tearDownAsync()

    async def test_lazy_history_and_container_messages_endpoints(self):
        orig_get_room = chat_db.get_room
        orig_get_lazy = chat_db.get_room_lazy_history
        orig_get_ctr = chat_db.get_container_messages

        with (
            mock.patch.object(chat_db, "get_room", side_effect=lambda r, **kw: orig_get_room(r, db_path=self.db_path)),
            mock.patch.object(chat_db, "get_room_lazy_history", side_effect=lambda r, **kw: orig_get_lazy(r, db_path=self.db_path, **kw)),
            mock.patch.object(chat_db, "get_container_messages", side_effect=lambda r, c, **kw: orig_get_ctr(r, c, db_path=self.db_path)),
            mock.patch.object(web_rooms, "_load_hidden_rooms", return_value=set()),
            mock.patch("bot.web.job_recovery._load_web_jobs", return_value={}),
        ):
            resp = await self.client.get("/api/chat/history?roomId=__core__&lazy=1")
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["lazy"])
            self.assertEqual(len(data["containers"]), 2)
            self.assertIsNotNone(data["containers"][0].get("lastActivityAt"))
            self.assertEqual(data["containers"][0]["lastActivityAt"], data["containers"][0]["lastCreatedAt"])
            self.assertEqual(len(data["messages"]), 2)
            self.assertEqual(data["messages"][0]["containerId"], "grp-now")

            resp2 = await self.client.get("/api/chat/container-messages?roomId=__core__&containerId=grp-past")
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertTrue(data2["ok"])
            self.assertEqual(data2["containerId"], "grp-past")
            self.assertIsNotNone(data2.get("lastActivityAt"))
            self.assertEqual(data2["lastActivityAt"], data2["messages"][-1]["createdAt"])
            self.assertEqual(len(data2["messages"]), 2)
            self.assertEqual(data2["messages"][0]["text"], "과거 질문")

            resp_bad = await self.client.get("/api/chat/container-messages?roomId=__core__")
            self.assertEqual(resp_bad.status, 400)


if __name__ == "__main__":
    unittest.main()
