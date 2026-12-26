"""안드로이드 홈 화면 위젯 API(`/api/widget/master-latest`) 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.web.widget import (
    clean_widget_body,
    get_master_latest_payload,
    register_widget_routes,
)


class TestWidgetApi(unittest.TestCase):
    def test_clean_widget_body_extracts_a2ui_and_prose(self):
        raw = (
            "확인 중입니다.\n"
            "요약 완료했습니다.\n"
            "```a2ui\n"
            + json.dumps(
                [
                    {"c": "callout", "d": {"t": "info", "title": "핵심 결론", "m": "정상 동작 중입니다."}},
                    {
                        "c": "kv",
                        "d": {
                            "title": "상태",
                            "items": [
                                {"k": "웹 서버", "v": "OK", "badge": "정상"},
                                {"k": "위젯", "v": "활성"},
                            ],
                        },
                    },
                    {"c": "actions", "d": {"btns": [{"lbl": "무시", "payload": "x"}]}},
                ],
                ensure_ascii=False,
            )
            + "\n```"
        )
        body = clean_widget_body(raw)
        self.assertIn("요약 완료했습니다.", body)
        self.assertNotIn("확인 중입니다.", body)
        self.assertIn("[핵심 결론]", body)
        self.assertIn("정상 동작 중입니다.", body)
        self.assertIn("• 웹 서버 (정상): OK", body)
        self.assertIn("• 위젯: 활성", body)
        self.assertNotIn("무시", body)

    def test_get_master_latest_payload_returns_latest_assistant_message(self):
        fake_page = {
            "messages": [
                {"id": 1, "role": "user", "text": "질문", "createdAt": 1700000000.0},
                {"id": 2, "role": "assistant", "text": "이전 응답", "createdAt": 1700000010.0},
                {"id": 3, "role": "user", "text": "다음 질문", "createdAt": 1700000020.0},
                {
                    "id": 4,
                    "role": "assistant",
                    "text": '```a2ui\n{"c":"callout","d":{"title":"최신","m":"완료되었습니다."}}\n```',
                    "createdAt": 1700000030.0,
                },
            ]
        }
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ):
            payload = get_master_latest_payload()

        self.assertTrue(payload["ok"])
        self.assertTrue(payload["available"])
        self.assertEqual(payload["roomId"], "__core__")
        self.assertEqual(payload["roomTitle"], "마스터")
        self.assertEqual(payload["messageId"], 4)
        self.assertIn("완료되었습니다.", payload["body"])
        self.assertIn("완료되었습니다.", payload["summary"])
        self.assertTrue(payload["createdAtLabel"])

    def test_get_master_latest_payload_empty_when_no_assistant_messages(self):
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value={"messages": []}
        ):
            payload = get_master_latest_payload()

        self.assertTrue(payload["ok"])
        self.assertFalse(payload["available"])
        self.assertIsNone(payload["messageId"])

    def test_route_serves_master_latest_json(self):
        async def _run():
            app = web.Application()
            register_widget_routes(app)
            fake_payload = {
                "ok": True,
                "available": True,
                "roomId": "__core__",
                "roomTitle": "마스터",
                "messageId": 99,
                "role": "assistant",
                "summary": "테스트 요약",
                "body": "테스트 본문",
                "createdAt": 1700000100.0,
                "createdAtLabel": "12:00",
                "updatedAt": 1700000105.0,
            }
            with patch("bot.web.widget.get_master_latest_payload", return_value=fake_payload):
                async with TestClient(TestServer(app)) as client:
                    resp = await client.get("/api/widget/master-latest")
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                    data = await resp.json()
                    self.assertEqual(data["messageId"], 99)
                    self.assertEqual(data["body"], "테스트 본문")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
