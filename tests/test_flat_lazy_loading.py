"""플랫 타임라인 커서 기반 레이지 로딩 단위·API·프론트엔드 계약 테스트."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.core import chat_db
from bot.web import rooms_queries

_WT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_JS_DIR = os.path.join(_WT_ROOT, "src", "bot", "web", "static", "js")


class TestChatDbMessagesPage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("room-page-1", title="페이징 테스트", db_path=self.db_path)
        now = time.time()
        # 5턴(user + assistant = 10건) 생성
        self.msg_ids: list[int] = []
        for i in range(5):
            uid = chat_db.add_message(
                "room-page-1", "user", f"질문 {i}",
                group_id=f"grp-{i}", created_at=now - (100 - i * 10), db_path=self.db_path,
            )
            aid = chat_db.add_message(
                "room-page-1", "assistant", f"답변 {i}",
                group_id=f"grp-{i}", created_at=now - (99 - i * 10), db_path=self.db_path,
            )
            self.msg_ids.extend([uid, aid])

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_empty_and_nonexistent_room(self) -> None:
        res = chat_db.get_messages_page("room-missing", limit=50, db_path=self.db_path)
        self.assertEqual(res["messages"], [])
        self.assertFalse(res["hasMore"])
        self.assertIsNone(res["nextBeforeId"])
        self.assertEqual(res["totalCount"], 0)

    def test_cursor_pagination_and_boundary_alignment(self) -> None:
        # limit=3이면 최신 3건(질문3? 아니 답변3, 질문4, 답변4) -> 경계 보정으로 질문3까지 포함(4건)
        page1 = chat_db.get_messages_page("room-page-1", limit=3, db_path=self.db_path)
        self.assertEqual(page1["totalCount"], 10)
        self.assertTrue(page1["hasMore"])
        self.assertEqual(page1["messages"][0]["role"], "user")
        self.assertEqual(
            [m["text"] for m in page1["messages"]],
            ["질문 3", "답변 3", "질문 4", "답변 4"],
        )
        self.assertEqual(page1["nextBeforeId"], page1["messages"][0]["id"])

        # 다음 페이지: before_id=nextBeforeId, limit=4 -> 질문 1, 답변 1, 질문 2, 답변 2
        page2 = chat_db.get_messages_page(
            "room-page-1", limit=4, before_id=page1["nextBeforeId"], db_path=self.db_path,
        )
        self.assertTrue(page2["hasMore"])
        self.assertEqual(
            [m["text"] for m in page2["messages"]],
            ["질문 1", "답변 1", "질문 2", "답변 2"],
        )

        # 마지막 페이지: 질문 0, 답변 0
        page3 = chat_db.get_messages_page(
            "room-page-1", limit=4, before_id=page2["nextBeforeId"], db_path=self.db_path,
        )
        self.assertFalse(page3["hasMore"])
        self.assertIsNone(page3["nextBeforeId"])
        self.assertEqual(
            [m["text"] for m in page3["messages"]],
            ["질문 0", "답변 0"],
        )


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
            chat_db.add_message(
                "__core__", "user", f"마스터 질문 {i}",
                group_id=f"grp-{i}", created_at=now - (40 - i * 5), db_path=self.db_path,
            )
            chat_db.add_message(
                "__core__", "assistant", f"마스터 답변 {i}",
                group_id=f"grp-{i}", created_at=now - (39 - i * 5), db_path=self.db_path,
            )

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
                    rid,
                    limit=kw.get("limit", 50),
                    before_id=kw.get("before_id"),
                    db_path=self.db_path,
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
            self.assertIsNotNone(data1["nextBeforeId"])
            self.assertIsNotNone(data1["liveRun"])
            # 전체 8건이 아닌 반환된 4건에 대해서만 1회 호출됨
            mock_attach.assert_called_once()
            self.assertEqual(len(mock_attach.call_args[0][1]), 4)

            resp2 = await self.client.get(
                f"/api/chat/history?roomId=__core__&flat=1&limit=4&beforeId={data1['nextBeforeId']}"
            )
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertFalse(data2["hasMore"])
            self.assertIsNone(data2["nextBeforeId"])
            self.assertIsNone(data2["liveRun"])
            self.assertEqual(len(data2["messages"]), 4)

    @unittest_run_loop
    async def test_invalid_before_id_returns_400(self) -> None:
        resp = await self.client.get("/api/chat/history?roomId=__core__&flat=1&beforeId=abc")
        self.assertEqual(resp.status, 400)


class TestFlatLazyFrontendContract(unittest.TestCase):
    def test_frontend_lazy_loading_and_scroll_preservation(self) -> None:
        with open(os.path.join(_JS_DIR, "rooms-history.js"), "r", encoding="utf-8") as fh:
            sync_js = fh.read()
        self.assertIn("const FLAT_HISTORY_PAGE_SIZE = 50;", sync_js)
        self.assertIn("async function loadOlderFlatMessagesFromServer(", sync_js)
        self.assertIn("&flat=1&limit=${FLAT_HISTORY_PAGE_SIZE}", sync_js)
        self.assertIn("preserveScrollForPrepend: true", sync_js)

        turns_js = ""
        for fname in ("messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
            with open(os.path.join(_JS_DIR, fname), "r", encoding="utf-8") as fh:
                turns_js += fh.read() + "\n"
        self.assertIn("options && options.preserveScrollForPrepend", turns_js)
        self.assertIn("container.scrollHeight - prevScrollHeight", turns_js)
        self.assertIn("loadOlderFlatMessagesFromServer", turns_js)

        with open(os.path.join(_JS_DIR, "messages-actions.js"), "r", encoding="utf-8") as fh:
            actions_js = fh.read()
        self.assertIn("loadOlderFlatMessagesFromServer(curRoom.id)", actions_js)


if __name__ == "__main__":
    unittest.main()
