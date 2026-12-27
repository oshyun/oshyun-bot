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
        self.assertEqual(payload["question"], "다음 질문")
        self.assertIn("완료되었습니다.", payload["body"])
        self.assertIn("완료되었습니다.", payload["summary"])
        self.assertTrue(payload["blocks"])
        self.assertEqual(payload["blocks"][0]["type"], "callout")
        self.assertTrue(payload["createdAtLabel"])
        self.assertEqual(payload["count"], 2)
        self.assertEqual([item["messageId"] for item in payload["items"]], [4, 2])
        self.assertEqual(payload["items"][0]["question"], "다음 질문")
        self.assertEqual(payload["items"][1]["question"], "질문")
        self.assertEqual(payload["items"][0]["blocks"][0]["type"], "callout")
        self.assertEqual(payload["items"][1]["body"], "이전 응답")

    def test_get_master_latest_payload_normalizes_and_truncates_question(self):
        long_q = "  " + ("가" * 130) + "\n\t질문  "
        fake_page = {
            "messages": [
                {"id": 1, "role": "user", "text": long_q, "createdAt": 1700000000.0},
                {"id": 2, "role": "assistant", "text": "답변", "createdAt": 1700000010.0},
            ]
        }
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ):
            payload = get_master_latest_payload()

        self.assertEqual(len(payload["question"]), 120)
        self.assertTrue(payload["question"].endswith("…"))
        self.assertNotIn("\n", payload["question"])
        self.assertEqual(payload["items"][0]["question"], payload["question"])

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

    def test_get_master_latest_payload_includes_live_child_stream(self):
        fake_page = {
            "messages": [
                {"id": 100, "role": "user", "text": "벤치마크 해줘", "createdAt": 1700000000.0},
                {
                    "id": 101,
                    "role": "assistant",
                    "text": "봇개발 에이전트 하위 워커가 진행 중입니다.\n- 테스트셋 준비",
                    "groupId": "grp-bench",
                    "steps": [],
                    "createdAt": 1700000010.0,
                },
                {
                    "id": 102,
                    "role": "assistant",
                    "text": "",
                    "channel": "thread_bypass",
                    "groupId": "grp-bench",
                    "steps": [
                        {
                            "kind": "subagent_bypass",
                            "isSlotPlaceholder": True,
                            "roomId": "room-1798353537783-5c2f",
                            "title": "마스터 위임 모델·프롬프트 벤치마크 및 확정",
                            "agentName": "봇개발",
                            "status": "running",
                            "reason": "백그라운드 실행 중…",
                        }
                    ],
                    "createdAt": 1700000009.0,
                },
            ]
        }
        fake_live = {
            "roomId": "room-1798353537783-5c2f",
            "isRunning": True,
            "feed": "도구 실행 중…",
            "streamText": "Stage 1B 완료. 현재 전체 50건 대상 본 검증을 백그라운드에서 실행 중입니다.",
        }
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=fake_live):
            payload = get_master_latest_payload()

        self.assertTrue(payload["ok"])
        self.assertTrue(payload["isLive"])
        self.assertTrue(payload["hasLiveChild"])
        self.assertEqual(payload["count"], 1)
        # 2차 실시간 응답이 시작됐으므로 1차 마스터 착수 안내(101)는 제외하고 2차 슬롯(102)만 노출
        self.assertEqual(payload["messageId"], 102)
        self.assertEqual(payload["question"], "벤치마크 해줘")
        self.assertNotIn("봇개발 에이전트 하위 워커가 진행 중입니다.", payload["body"])
        live_blocks = [b for b in payload["blocks"] if b.get("isLive")]
        self.assertEqual(len(live_blocks), 1)
        self.assertEqual(live_blocks[0]["type"], "callout")
        self.assertEqual(live_blocks[0]["tone"], "info")
        self.assertEqual(live_blocks[0]["title"], "봇개발 · 실시간 응답 중")
        # 진행 중 스트림에서는 '백그라운드에서 실행 중' 문구를 숨기지 않고 그대로 노출
        self.assertIn("백그라운드에서 실행 중입니다.", live_blocks[0]["body"])
        self.assertEqual(live_blocks[0]["tags"], ["마스터 위임 모델·프롬프트 벤치마크 및 확정"])
        self.assertIn("[봇개발 · 실시간 응답 중]", payload["body"])

    def test_get_master_latest_payload_live_child_without_stream_shows_feed(self):
        fake_page = {
            "messages": [
                {
                    "id": 201,
                    "role": "assistant",
                    "text": "봇개발 워커에서 확인 중입니다.",
                    "groupId": "grp-work",
                    "steps": [],
                    "createdAt": 1700000010.0,
                },
                {
                    "id": 202,
                    "role": "assistant",
                    "text": "",
                    "groupId": "grp-work",
                    "steps": [
                        {
                            "kind": "subagent_bypass",
                            "isSlotPlaceholder": True,
                            "roomId": "room-work-1",
                            "title": "버그 수정",
                            "agentName": "봇개발",
                            "status": "running",
                            "reason": "백그라운드 실행 중…",
                        }
                    ],
                    "createdAt": 1700000011.0,
                },
            ]
        }
        fake_live = {"roomId": "room-work-1", "isRunning": True, "feed": "파일 탐색 중…", "streamText": ""}
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=fake_live):
            payload = get_master_latest_payload()

        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["messageId"], 202)
        self.assertNotIn("봇개발 워커에서 확인 중입니다.", payload["body"])
        live_blocks = [b for b in payload["blocks"] if b.get("isLive")]
        self.assertEqual(len(live_blocks), 1)
        self.assertEqual(live_blocks[0]["title"], "봇개발 · 작업 중")
        self.assertEqual(live_blocks[0]["body"], "파일 탐색 중…")
        self.assertEqual(live_blocks[0]["liveState"], "running")

    def test_get_master_latest_payload_orphan_live_slot_included(self):
        fake_page = {
            "messages": [
                {
                    "id": 401,
                    "role": "assistant",
                    "text": "",
                    "groupId": "grp-orphan",
                    "steps": [
                        {
                            "kind": "subagent_bypass",
                            "isSlotPlaceholder": True,
                            "roomId": "room-orphan-1",
                            "title": "단독 작업",
                            "agentName": "봇개발",
                            "status": "running",
                            "reason": "백그라운드 실행 중…",
                        }
                    ],
                    "createdAt": 1700000099.0,
                },
            ]
        }
        fake_live = {"roomId": "room-orphan-1", "isRunning": True, "feed": "실행 중…", "streamText": "중간 결과 출력 중"}
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=fake_live):
            payload = get_master_latest_payload()

        self.assertTrue(payload["available"])
        self.assertTrue(payload["isLive"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["blocks"][0]["title"], "봇개발 · 실시간 응답 중")
        self.assertEqual(payload["blocks"][0]["body"], "중간 결과 출력 중")

    def test_get_master_latest_payload_completed_child_replaces_live_and_hides_interim(self):
        fake_page = {
            "messages": [
                {
                    "id": 301,
                    "role": "assistant",
                    "text": "봇개발 워커가 진행 중입니다.",
                    "groupId": "grp-done",
                    "steps": [],
                    "createdAt": 1700000010.0,
                },
                {
                    "id": 302,
                    "role": "assistant",
                    "text": "확인 중입니다.\n최종 수정 및 배포 완료했습니다.",
                    "groupId": "grp-done",
                    "steps": [
                        {
                            "kind": "subagent_bypass",
                            "isSlotPlaceholder": False,
                            "roomId": "room-done-1",
                            "title": "버그 수정",
                            "agentName": "봇개발",
                            "status": "done",
                        }
                    ],
                    "createdAt": 1700000050.0,
                },
            ]
        }
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=None):
            payload = get_master_latest_payload()

        self.assertFalse(payload["isLive"])
        self.assertFalse(payload["hasLiveChild"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["messageId"], 302)
        self.assertIn("최종 수정 및 배포 완료했습니다.", payload["body"])
        self.assertNotIn("봇개발 워커가 진행 중입니다.", payload["body"])
        self.assertNotIn("확인 중입니다.", payload["body"])

    def test_get_master_latest_payload_keeps_master_ack_when_secondary_not_started(self):
        fake_page = {
            "messages": [
                {"id": 500, "role": "user", "text": "작업 부탁해", "groupId": "grp-wait", "createdAt": 1700000000.0},
                {
                    "id": 501,
                    "role": "assistant",
                    "channel": "web",
                    "text": "봇개발 에이전트에서 처리 중입니다.",
                    "groupId": "grp-wait",
                    "steps": [],
                    "createdAt": 1700000002.0,
                },
            ]
        }
        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value=fake_page
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=None):
            payload = get_master_latest_payload()

        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["messageId"], 501)
        self.assertEqual(payload["question"], "작업 부탁해")
        self.assertIn("처리 중입니다.", payload["body"])

    def test_get_master_latest_payload_dedups_recent_5_paired_turns(self):
        messages = []
        for i in range(1, 7):
            gid = f"grp-{i}"
            messages.append({"id": i * 10 + 1, "role": "user", "text": f"질문 {i}", "groupId": gid, "createdAt": 1700000000.0 + i * 10})
            messages.append(
                {
                    "id": i * 10 + 2,
                    "role": "assistant",
                    "channel": "web",
                    "text": f"마스터 착수 {i}",
                    "groupId": gid,
                    "steps": [],
                    "createdAt": 1700000001.0 + i * 10,
                }
            )
            messages.append(
                {
                    "id": i * 10 + 3,
                    "role": "assistant",
                    "channel": "thread_bypass",
                    "text": f"최종 완료 {i}",
                    "groupId": gid,
                    "steps": [{"kind": "subagent_bypass", "status": "done", "roomId": f"room-{i}"}],
                    "createdAt": 1700000005.0 + i * 10,
                }
            )

        with patch("bot.web.widget.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}), patch(
            "bot.web.widget.chat_db.get_messages_page", return_value={"messages": messages}
        ), patch("bot.web.widget.runtime_state.get_live_run_for_room", return_value=None):
            payload = get_master_latest_payload()

        self.assertEqual(payload["count"], 5)
        self.assertEqual([item["messageId"] for item in payload["items"]], [63, 53, 43, 33, 23])
        self.assertEqual([item["question"] for item in payload["items"]], ["질문 6", "질문 5", "질문 4", "질문 3", "질문 2"])
        for item in payload["items"]:
            self.assertNotIn("마스터 착수", item["body"])
            self.assertIn("최종 완료", item["body"])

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
