"""하위 채팅방 → 마스터 에이전트(__core__) 자동 라우팅 UX 및 백엔드 검증 테스트."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import unittest

from aiohttp import WSMsgType

from bot.web import ws as web_ws

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class _FakeWsMsg:
    def __init__(self, payload: dict):
        self.type = WSMsgType.TEXT
        self.data = json.dumps(payload, ensure_ascii=False)


class _FakeWebSocket:
    def __init__(self, messages: list[dict]):
        self._messages = [_FakeWsMsg(m) for m in messages]
        self.closed = False
        self.close_code = 1000
        self.sent: list[dict] = []

    async def prepare(self, request):
        return None

    async def send_str(self, data: str):
        self.sent.append(json.loads(data))

    def __aiter__(self):
        self._iter = iter(self._messages)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class TestSubChatRouteToMasterUI(unittest.TestCase):
    def test_html_contains_master_route_banner(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="master-route-banner"', html)
        self.assertIn('id="master-route-text"', html)
        self.assertIn("이 대화에 대해 마스터 에이전트에게 작업을 요청합니다", html)
        self.assertIn("onChatInputFocusChange(true)", html)

    def test_composer_css_uses_light_theme_tokens(self) -> None:
        css = (STATIC_DIR / "css" / "chat-composer.css").read_text(encoding="utf-8")
        self.assertIn(".master-route-banner", css)
        self.assertIn("var(--accent-soft", css)
        self.assertIn("var(--accent", css)
        self.assertNotIn("#18181b", css.lower())
        self.assertNotIn("#09090b", css.lower())

    def test_composer_js_routes_subroom_to_master(self) -> None:
        js = (STATIC_DIR / "js" / "composer.js").read_text(encoding="utf-8")
        self.assertIn("function isSubRoomRoutedToMaster", js)
        self.assertIn("function updateMasterRouteBanner", js)
        self.assertIn("shouldRouteToMaster", js)
        self.assertIn("routedFromRoomId", js)
        self.assertIn("replyToChildRoomId", js)

    def test_ws_js_handles_chat_routed_event(self) -> None:
        js = (STATIC_DIR / "js" / "ws.js").read_text(encoding="utf-8")
        self.assertIn("data.type === 'chat_routed'", js)


class TestSubChatRouteToMasterBackend(unittest.TestCase):
    def _run_ws(self, payload: dict) -> tuple[AsyncMock, list[dict]]:
        fake_ws = _FakeWebSocket([payload])
        mock_enqueue = AsyncMock()
        mock_req = MagicMock()
        with (
            patch("aiohttp.web.WebSocketResponse", return_value=fake_ws),
            patch("bot.web.auth._get_client_ip", return_value="127.0.0.1"),
            patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue),
            patch("bot.web.runtime_state._get_mod_attr", side_effect=lambda name, default=None: mock_enqueue if name == "enqueue_room_turn" else default),
            patch("bot.core.chat_db.get_room", return_value={"id": "room-sub-1", "title": "스킨케어 루틴"}),
        ):
            asyncio.run(web_ws.handle_websocket(mock_req))
        return mock_enqueue, fake_ws.sent

    def test_subroom_chat_is_routed_to_core_with_context(self) -> None:
        mock_enqueue, sent = self._run_ws({
            "type": "chat",
            "text": "이 루틴 좀 수정해줘",
            "roomId": "room-sub-1",
            "sessionId": "sub-sess-99",
            "newSession": True,
            "clientMsgId": "c-1",
        })
        self.assertEqual(mock_enqueue.await_count, 1)
        kwargs = mock_enqueue.await_args.kwargs
        self.assertEqual(kwargs["room_id"], "__core__")
        self.assertIsNone(kwargs["client_session_id"])
        self.assertFalse(kwargs["is_new_session"])
        self.assertEqual(kwargs["reply_to_child_room_id"], "room-sub-1")
        self.assertEqual(kwargs["reply_to_thread_title"], "스킨케어 루틴")
        routed_events = [m for m in sent if m.get("type") == "chat_routed"]
        self.assertEqual(len(routed_events), 1)
        self.assertEqual(routed_events[0]["fromRoomId"], "room-sub-1")
        self.assertEqual(routed_events[0]["toRoomId"], "__core__")

    def test_raw_prompt_bypasses_master_routing(self) -> None:
        mock_enqueue, sent = self._run_ws({
            "type": "chat",
            "text": "직접 실행",
            "roomId": "room-sub-1",
            "rawPrompt": True,
        })
        self.assertEqual(mock_enqueue.await_count, 1)
        kwargs = mock_enqueue.await_args.kwargs
        self.assertEqual(kwargs["room_id"], "room-sub-1")
        self.assertEqual([m for m in sent if m.get("type") == "chat_routed"], [])

    def test_core_room_chat_is_not_rerouted(self) -> None:
        mock_enqueue, sent = self._run_ws({
            "type": "chat",
            "text": "오늘 일정 알려줘",
            "roomId": "__core__",
            "sessionId": "core-sess-1",
        })
        self.assertEqual(mock_enqueue.await_count, 1)
        kwargs = mock_enqueue.await_args.kwargs
        self.assertEqual(kwargs["room_id"], "__core__")
        self.assertEqual(kwargs["client_session_id"], "core-sess-1")
        self.assertEqual([m for m in sent if m.get("type") == "chat_routed"], [])


if __name__ == "__main__":
    unittest.main()
