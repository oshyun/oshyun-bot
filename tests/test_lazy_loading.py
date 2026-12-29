"""채팅 히스토리 레이지 로딩(커서 페이징 · 컨테이너 단위 지연 로드) 단위·API 테스트."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.core import chat_db
from bot.web import rooms as web_rooms
from bot.web import rooms_queries


class TestChatDbMessagesPage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("room-page-1", title="페이징 테스트", db_path=self.db_path)
        now = time.time()
        for i in range(5):
            chat_db.add_message(
                "room-page-1", "user", f"질문 {i}",
                group_id=f"grp-{i}", created_at=now - (100 - i * 10), db_path=self.db_path,
            )
            chat_db.add_message(
                "room-page-1", "assistant", f"답변 {i}",
                group_id=f"grp-{i}", created_at=now - (99 - i * 10), db_path=self.db_path,
            )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_empty_and_nonexistent_room(self) -> None:
        res = chat_db.get_messages_page("room-missing", limit=50, db_path=self.db_path)
        self.assertEqual(res["messages"], [])
        self.assertFalse(res["hasMore"])
        self.assertIsNone(res["nextBeforeId"])
        self.assertEqual(res["totalCount"], 0)

    def test_cursor_pagination_and_boundary_alignment(self) -> None:
        page1 = chat_db.get_messages_page("room-page-1", limit=3, db_path=self.db_path)
        self.assertEqual(page1["totalCount"], 10)
        self.assertTrue(page1["hasMore"])
        self.assertEqual(page1["messages"][0]["role"], "user")
        self.assertEqual([m["text"] for m in page1["messages"]], ["질문 3", "답변 3", "질문 4", "답변 4"])

        page2 = chat_db.get_messages_page("room-page-1", limit=4, before_id=page1["nextBeforeId"], db_path=self.db_path)
        self.assertTrue(page2["hasMore"])
        self.assertEqual([m["text"] for m in page2["messages"]], ["질문 1", "답변 1", "질문 2", "답변 2"])

        page3 = chat_db.get_messages_page("room-page-1", limit=4, before_id=page2["nextBeforeId"], db_path=self.db_path)
        self.assertFalse(page3["hasMore"])
        self.assertIsNone(page3["nextBeforeId"])
        self.assertEqual([m["text"] for m in page3["messages"]], ["질문 0", "답변 0"])


class TestChatDbLazyHistory(unittest.TestCase):
    """chat_db.get_room_lazy_history 및 get_container_messages 단위 테스트."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_lazy_history_expands_only_recent_1h_and_last_container(self) -> None:
        now = time.time()
        chat_db.add_message("__core__", "user", "오래된 질문 1", group_id="grp-old-1", container_id="grp-old-1", created_at=now - 10800, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "## 오래된 답변 1\n상세 내용", group_id="grp-old-1", container_id="grp-old-1", created_at=now - 10790, db_path=self.db_path)
        chat_db.set_turn_title("grp-old-1", "__core__", "오래된 주제", db_path=self.db_path)

        chat_db.add_message("__core__", "user", "오래된 질문 2", group_id="grp-old-2", container_id="grp-old-2", created_at=now - 7200, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "오래된 답변 2", group_id="grp-old-2", container_id="grp-old-2", created_at=now - 7190, db_path=self.db_path)

        chat_db.add_message("__core__", "user", "최근 질문 1", group_id="grp-recent", container_id="grp-recent", created_at=now - 1800, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "최근 답변 1", group_id="grp-recent", container_id="grp-recent", created_at=now - 1790, db_path=self.db_path)

        chat_db.add_message("__core__", "user", "마지막 질문", group_id="grp-last", container_id="grp-last", created_at=now - 600, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "마지막 답변", group_id="grp-last", container_id="grp-last", created_at=now - 590, db_path=self.db_path)

        res = chat_db.get_room_lazy_history("__core__", recent_seconds=3600, db_path=self.db_path)
        containers = res["containers"]
        self.assertEqual([c["containerId"] for c in containers], ["grp-old-1", "grp-old-2", "grp-recent", "grp-last"])
        self.assertAlmostEqual(containers[0]["lastActivityAt"], now - 10790, places=3)
        self.assertFalse(containers[0]["isExpandedDefault"])
        self.assertFalse(containers[0]["loaded"])
        self.assertEqual(containers[0]["turnTitle"], "오래된 주제")
        self.assertEqual(containers[0]["responseSummary"], "오래된 답변 1 상세 내용")
        self.assertFalse(containers[1]["isExpandedDefault"])
        self.assertTrue(containers[2]["isExpandedDefault"])
        self.assertTrue(containers[3]["isExpandedDefault"])
        self.assertEqual({m["containerId"] for m in res["messages"]}, {"grp-recent", "grp-last"})

        old_msgs = chat_db.get_container_messages("__core__", "grp-old-1", db_path=self.db_path)
        self.assertEqual(len(old_msgs), 2)
        self.assertEqual(old_msgs[0]["text"], "오래된 질문 1")

    def test_last_container_expanded_even_when_older_than_1h(self) -> None:
        now = time.time()
        chat_db.add_message("__core__", "user", "이틀 전 질문", group_id="grp-1", container_id="grp-1", created_at=now - 172800, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "이틀 전 답변", group_id="grp-1", container_id="grp-1", created_at=now - 172790, db_path=self.db_path)
        chat_db.add_message("__core__", "user", "하루 전 마지막 질문", group_id="grp-2", container_id="grp-2", created_at=now - 86400, db_path=self.db_path)
        chat_db.add_message("__core__", "assistant", "하루 전 마지막 답변", group_id="grp-2", container_id="grp-2", created_at=now - 86390, db_path=self.db_path)

        res = chat_db.get_room_lazy_history("__core__", recent_seconds=3600, db_path=self.db_path)
        self.assertFalse(res["containers"][0]["isExpandedDefault"])
        self.assertTrue(res["containers"][1]["isExpandedDefault"])
        self.assertEqual([m["containerId"] for m in res["messages"]], ["grp-2", "grp-2"])


class TestFlatPagedHistoryApi(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/chat/history", rooms_queries.handle_chat_history)
        return app

    async def setUpAsync(self) -> None:
        await super().setUpAsync()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        now = time.time()
        for i in range(4):
            chat_db.add_message("__core__", "user", f"마스터 질문 {i}", group_id=f"grp-{i}", created_at=now - (40 - i * 5), db_path=self.db_path)
            chat_db.add_message("__core__", "assistant", f"마스터 답변 {i}", group_id=f"grp-{i}", created_at=now - (39 - i * 5), db_path=self.db_path)

    async def tearDownAsync(self) -> None:
        self.tmp_dir.cleanup()
        await super().tearDownAsync()

    @unittest_run_loop
    async def test_flat_paged_history_route_and_subagent_scope(self) -> None:
        orig_get_room = chat_db.get_room
        orig_get_page = chat_db.get_messages_page
        with (
            mock.patch.object(rooms_queries, "_load_hidden_rooms", return_value=set()),
            mock.patch("bot.web.job_recovery._load_web_jobs", return_value={}),
            mock.patch("bot.web.runtime_state.get_live_run_for_room", return_value={"isRunning": False}),
            mock.patch.object(rooms_queries, "_attach_delegated_subagents") as mock_attach,
            mock.patch.multiple(
                chat_db,
                get_room=lambda rid, **kw: orig_get_room(rid, db_path=self.db_path),
                get_messages_page=lambda rid, **kw: orig_get_page(
                    rid, limit=kw.get("limit", 50), before_id=kw.get("before_id"), db_path=self.db_path,
                ),
            ),
        ):
            resp1 = await self.client.get("/api/chat/history?roomId=__core__&flat=1&limit=4")
            self.assertEqual(resp1.status, 200)
            data1 = await resp1.json()
            self.assertTrue(data1["ok"])
            self.assertTrue(data1["hasMore"])
            self.assertEqual(data1["totalCount"], 8)
            self.assertEqual(len(data1["messages"]), 4)
            mock_attach.assert_called_once()
            self.assertEqual(len(mock_attach.call_args[0][1]), 4)

            resp2 = await self.client.get(f"/api/chat/history?roomId=__core__&flat=1&limit=4&beforeId={data1['nextBeforeId']}")
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertFalse(data2["hasMore"])
            self.assertIsNone(data2["nextBeforeId"])
            self.assertIsNone(data2["liveRun"])

    @unittest_run_loop
    async def test_invalid_before_id_returns_400(self) -> None:
        resp = await self.client.get("/api/chat/history?roomId=__core__&flat=1&beforeId=abc")
        self.assertEqual(resp.status, 400)


class TestLazyHistoryAllRoomsApi(AioHTTPTestCase):
    """일반/전문가/마스터 방 /api/chat/history?lazy=1 및 /api/chat/container-messages 검증."""

    async def get_application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/chat/history", web_rooms.handle_chat_history)
        app.router.add_get("/api/chat/container-messages", web_rooms.handle_chat_container_messages)
        return app

    async def setUpAsync(self) -> None:
        await super().setUpAsync()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        now = time.time()

        chat_db.get_or_create_room("room-user-1", title="일반 방", db_path=self.db_path)
        chat_db.add_message("room-user-1", "user", "오래된 일반 질문", group_id="grp-u-old", container_id="grp-u-old", created_at=now - 10800, db_path=self.db_path)
        chat_db.add_message("room-user-1", "assistant", "오래된 일반 답변", group_id="grp-u-old", container_id="grp-u-old", created_at=now - 10790, db_path=self.db_path)
        chat_db.add_message("room-user-1", "user", "최근 일반 질문", group_id="grp-u-new", container_id="grp-u-new", created_at=now - 60, db_path=self.db_path)
        chat_db.add_message("room-user-1", "assistant", "최근 일반 답변", group_id="grp-u-new", container_id="grp-u-new", created_at=now - 50, db_path=self.db_path)

        chat_db.get_or_create_room("__expert_vault__", title="세컨브레인", db_path=self.db_path)
        chat_db.add_message("__expert_vault__", "user", "오래된 볼트 질문", group_id="grp-v-old", container_id="grp-v-old", created_at=now - 10800, db_path=self.db_path)
        chat_db.add_message("__expert_vault__", "assistant", "오래된 볼트 답변", steps=json.dumps([{"tool": "spawn_subagent", "roomId": "room-sub-old"}]), group_id="grp-v-old", container_id="grp-v-old", created_at=now - 10790, db_path=self.db_path)
        chat_db.add_message("__expert_vault__", "user", "최근 볼트 질문", group_id="grp-v-new", container_id="grp-v-new", created_at=now - 60, db_path=self.db_path)
        chat_db.add_message("__expert_vault__", "assistant", "최근 볼트 답변", steps=json.dumps([{"tool": "spawn_subagent", "roomId": "room-sub-new"}]), group_id="grp-v-new", container_id="grp-v-new", created_at=now - 50, db_path=self.db_path)

    async def tearDownAsync(self) -> None:
        self.tmp_dir.cleanup()
        await super().tearDownAsync()

    def _patch_env(self):
        orig_get_room = chat_db.get_room
        orig_get_lazy = chat_db.get_room_lazy_history
        orig_get_container = chat_db.get_container_messages
        return (
            mock.patch.object(web_rooms, "_load_hidden_rooms", return_value=set()),
            mock.patch("bot.web.job_recovery._load_web_jobs", return_value={}),
            mock.patch("bot.web.runtime_state.get_live_run_for_room", return_value=None),
            mock.patch.multiple(
                chat_db,
                get_room=lambda rid, **kw: orig_get_room(rid, db_path=self.db_path),
                get_room_lazy_history=lambda rid, **kw: orig_get_lazy(rid, db_path=self.db_path, **{k: v for k, v in kw.items() if k != "db_path"}),
                get_container_messages=lambda rid, cid, **kw: orig_get_container(rid, cid, db_path=self.db_path),
            ),
        )

    async def test_normal_room_lazy_history_and_missing_param(self) -> None:
        p1, p2, p3, p4 = self._patch_env()
        with p1, p2, p3, p4:
            resp = await self.client.request("GET", "/api/chat/history?roomId=room-user-1&lazy=1")
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["ok"] and data["lazy"])
            self.assertEqual([c["containerId"] for c in data["containers"]], ["grp-u-old", "grp-u-new"])
            self.assertEqual([m["text"] for m in data["messages"]], ["최근 일반 질문", "최근 일반 답변"])

            resp_bad = await self.client.get("/api/chat/container-messages?roomId=room-user-1")
            self.assertEqual(resp_bad.status, 400)

    async def test_expert_room_lazy_and_container_attach_delegated_rooms(self) -> None:
        p1, p2, p3, p4 = self._patch_env()
        fake_chips = [{"roomId": "room-sub-mock", "title": "하위 작업"}]
        with p1, p2, p3, p4, mock.patch("bot.web.orchestrator.extract_delegated_subagents", return_value=fake_chips) as mock_extract:
            resp = await self.client.request("GET", "/api/chat/history?roomId=__expert_vault__&lazy=1")
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["lazy"])
            self.assertEqual(data["messages"][1]["delegatedRooms"], fake_chips)
            self.assertEqual(mock_extract.call_count, 1)

            mock_extract.reset_mock()
            resp2 = await self.client.request("GET", "/api/chat/container-messages?roomId=__expert_vault__&containerId=grp-v-old")
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertEqual(len(data2["messages"]), 2)
            self.assertEqual(data2["messages"][1]["delegatedRooms"], fake_chips)
            self.assertEqual(mock_extract.call_count, 1)


if __name__ == "__main__":
    unittest.main()
