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
    extract_widget_blocks,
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

    def test_extract_widget_blocks_all_supported_components(self):
        raw = (
            "변경 파일: widget.py\n"
            "```a2ui\n"
            + json.dumps(
                [
                    {"c": "callout", "d": {"t": "warning", "title": "주의", "m": "점검 필요", "tags": ["a", "b"]}},
                    {"c": "kv", "d": {"title": "요약", "items": [{"k": "서버", "v": "정상", "badge": "OK"}]}},
                    {"c": "metrics", "d": {"title": "지표", "items": [{"k": "성공률", "v": "100%", "p": 150, "sub": "4/4"}]}},
                    {
                        "c": "steps",
                        "d": {
                            "title": "할 일",
                            "checkable": True,
                            "items": [{"id": "t1", "k": "배포", "badge": "우선", "sub": "OTA", "v": "APK 발행"}],
                        },
                    },
                    {"c": "accordion", "d": {"id": "acc1", "title": "상세", "content": "추가 로그"}},
                    {
                        "c": "actions",
                        "d": {
                            "btns": [
                                {"lbl": "상태 확인", "payload": "상태 알려줘", "style": "accent"},
                                {"lbl": "선택 삭제", "payload": "삭제:\n{{selected}}", "style": "danger"},
                                {"lbl": "초기화", "payload": "리셋", "style": "danger"},
                            ]
                        },
                    },
                ],
                ensure_ascii=False,
            )
            + "\n```"
        )
        blocks = extract_widget_blocks(raw)
        types = [b["type"] for b in blocks]
        self.assertEqual(
            types,
            ["text", "callout", "header", "kv", "header", "metric", "header", "step", "accordion", "actions"],
        )
        self.assertEqual(blocks[1]["tone"], "warn")
        self.assertEqual(blocks[1]["tags"], ["a", "b"])
        self.assertEqual(blocks[5]["p"], 100)  # clamped
        self.assertTrue(blocks[7]["checkable"])
        self.assertEqual(blocks[7]["id"], "t1")
        # {{selected}} 템플릿 버튼은 위젯 액션에서 자동 제외
        self.assertEqual(len(blocks[9]["btns"]), 2)
        self.assertEqual(blocks[9]["btns"][0]["lbl"], "상태 확인")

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
        self.assertTrue(payload["blocks"])
        self.assertEqual(payload["blocks"][0]["type"], "callout")
        self.assertTrue(payload["createdAtLabel"])
        self.assertEqual(payload["count"], 2)
        self.assertEqual([item["messageId"] for item in payload["items"]], [4, 2])
        self.assertEqual(payload["items"][0]["blocks"][0]["type"], "callout")
        self.assertEqual(payload["items"][1]["body"], "이전 응답")

    def test_get_master_latest_payload_limits_to_recent_5_assistant_messages(self):
        messages = []
        for i in range(1, 8):
            messages.append({"id": i * 10 - 1, "role": "user", "text": f"질문 {i}", "createdAt": 1700000000.0 + i * 2})
            messages.append(
                {
                    "id": i * 10,
                    "role": "assistant",
                    "text": f"```a2ui\n{{\"c\":\"callout\",\"d\":{{\"title\":\"응답 {i}\",\"m\":\"본문 {i}\"}}}}\n```",
                    "createdAt": 1700000001.0 + i * 2,
                }
            )
        # 빈 assistant 응답은 건너뛴다
        messages.append({"id": 999, "role": "assistant", "text": "   ", "createdAt": 1700000100.0})

        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value={"messages": messages}
        ):
            payload = get_master_latest_payload()

        self.assertEqual(payload["count"], 5)
        self.assertEqual([item["messageId"] for item in payload["items"]], [70, 60, 50, 40, 30])
        self.assertEqual(payload["messageId"], 70)
        self.assertEqual(payload["items"][4]["blocks"][0]["title"], "응답 3")

    def test_get_master_latest_payload_clamps_limit_param(self):
        messages = [
            {"id": i, "role": "assistant", "text": f"응답 {i}", "createdAt": 1700000000.0 + i}
            for i in range(1, 15)
        ]
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value={"messages": messages}
        ):
            p_low = get_master_latest_payload(limit=0)
            p_high = get_master_latest_payload(limit=99)
            p_three = get_master_latest_payload(limit=3)

        self.assertEqual(p_low["count"], 1)
        self.assertEqual(p_high["count"], 10)
        self.assertEqual(p_three["count"], 3)
        self.assertEqual([i["messageId"] for i in p_three["items"]], [14, 13, 12])

    def test_get_master_latest_payload_empty_when_no_assistant_messages(self):
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value={"messages": []}
        ):
            payload = get_master_latest_payload()

        self.assertTrue(payload["ok"])
        self.assertFalse(payload["available"])
        self.assertIsNone(payload["messageId"])
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["count"], 0)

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
            with patch("bot.web.widget.get_master_latest_payload", return_value=fake_payload) as mock_get:
                async with TestClient(TestServer(app)) as client:
                    resp = await client.get("/api/widget/master-latest")
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                    data = await resp.json()
                    self.assertEqual(data["messageId"], 99)
                    self.assertEqual(data["body"], "테스트 본문")
                    mock_get.assert_called_with(room_id="__core__", limit=5)

                    resp2 = await client.get("/api/widget/master-latest?limit=3&roomId=__core__")
                    self.assertEqual(resp2.status, 200)
                    mock_get.assert_called_with(room_id="__core__", limit=3)

                    resp3 = await client.get("/api/widget/master-latest?limit=invalid")
                    self.assertEqual(resp3.status, 200)
                    mock_get.assert_called_with(room_id="__core__", limit=5)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
