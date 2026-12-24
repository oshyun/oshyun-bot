"""플랫 카톡방 타임라인 및 질문-응답 1:1 인용바 단위 테스트."""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.web import rooms_queries, turn_context


class TestFlatTimelineBackend(unittest.TestCase):
    def test_resolve_turn_group_context_assigns_unique_locked_group_id(self) -> None:
        fake_db = MagicMock()
        fake_db.get_messages.return_value = [
            {"id": 1, "role": "user", "text": "첫 질문", "groupId": "grp-first", "createdAt": 100.0},
            {"id": 2, "role": "assistant", "text": "첫 답", "groupId": "grp-first", "createdAt": 101.0},
        ]
        with patch.dict(os.environ, {"WEB_TURN_CONTAINER_CLASSIFY": "0"}, clear=False):
            ctx1 = turn_context.resolve_turn_group_context(
                room_key="__core__",
                channel="web",
                is_new_session=False,
                user_msg_id=None,
                group_id=None,
                reply_to_group_id=None,
                current_chat_db=fake_db,
            )
            ctx2 = turn_context.resolve_turn_group_context(
                room_key="__core__",
                channel="web",
                is_new_session=False,
                user_msg_id=None,
                group_id=None,
                reply_to_group_id=None,
                current_chat_db=fake_db,
            )
        self.assertTrue(ctx1["active_group_id"].startswith("grp-"))
        self.assertTrue(ctx2["active_group_id"].startswith("grp-"))
        self.assertNotEqual(ctx1["active_group_id"], ctx2["active_group_id"])
        self.assertTrue(ctx1["turn_group_state"]["locked"])
        self.assertTrue(ctx2["turn_group_state"]["locked"])


class TestFlatTimelineHistoryRoute(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/chat/history", rooms_queries.handle_chat_history)
        return app

    @unittest_run_loop
    async def test_non_lazy_history_attaches_delegated_subagents(self) -> None:
        fake_db = MagicMock()
        fake_db.get_room.return_value = {"id": "__core__", "workdir": "/tmp"}
        sample_msgs = [{"id": 10, "role": "assistant", "text": "위임합니다"}]
        with (
            patch.object(rooms_queries, "_load_hidden_rooms", return_value=set()),
            patch.object(rooms_queries, "chat_db", fake_db),
            patch.object(rooms_queries, "_load_room_messages", return_value=sample_msgs),
            patch.object(rooms_queries, "_attach_delegated_subagents") as mock_attach,
            patch("bot.web.runtime_state.get_live_run_for_room", return_value=None),
        ):
            resp = await self.client.get("/api/chat/history?roomId=__core__")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            mock_attach.assert_called_once()


class TestFlatTimelineFrontendContract(unittest.TestCase):
    def test_flat_timeline_js_and_light_css(self) -> None:
        static_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "src", "bot", "web", "static",
        )
        with open(os.path.join(static_dir, "js", "messages-turns.js"), "r", encoding="utf-8") as fh:
            turns_js = fh.read()
        self.assertIn("const FLAT_CHAT_TIMELINE_MODE = true;", turns_js)
        self.assertIn("function resolveReplyTargetForFlatEntry(", turns_js)
        self.assertIn("function shouldShowReplyQuote(", turns_js)
        self.assertIn("function jumpToMessageByIndex(", turns_js)
        self.assertIn("function renderFlatChronologicalThread(", turns_js)
        self.assertIn("에 대한 응답", turns_js)

        with open(os.path.join(static_dir, "css", "chat-turns.css"), "r", encoding="utf-8") as fh:
            turns_css = fh.read()
        self.assertIn(".thread.is-flat-timeline", turns_css)
        self.assertIn(".msg-reply-quote", turns_css)
        self.assertIn("jumpHighlightPulse", turns_css)
        # 다크 테마 색상 하드코딩 금지 검증
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden, turns_css)


if __name__ == "__main__":
    unittest.main()
