"""바이패스 응답 백그라운드 핵심 요약 및 프론트엔드 계약 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from bot.web import agent_reporting, bypass_summary


class TestShouldSummarizeBypassText(unittest.TestCase):
    def test_disabled_by_default_without_opt_in(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BYPASS_SUMMARY_ENABLED", None)
            os.environ.pop("WEB__BYPASS_SUMMARY_ENABLED", None)
            self.assertFalse(bypass_summary.is_bypass_summary_enabled())
            self.assertFalse(bypass_summary.should_summarize_bypass_text("a" * 600, is_success=True))
            self.assertFalse(
                bypass_summary.should_summarize_bypass_text(
                    "\n".join(str(i) for i in range(1, 15)), is_success=True
                )
            )

    def test_skips_short_and_error_responses_when_opted_in(self):
        with patch.dict(os.environ, {"BYPASS_SUMMARY_ENABLED": "1"}):
            self.assertFalse(bypass_summary.should_summarize_bypass_text("짧은 완료 응답", is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text("\n".join(f"줄{i}" for i in range(1, 9)), is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text("a" * 450, is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text("", is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text("a" * 500, is_success=False))

    def test_accepts_plain_long_or_multiline_success_responses_when_opted_in(self):
        with patch.dict(os.environ, {"BYPASS_SUMMARY_ENABLED": "1"}):
            self.assertTrue(bypass_summary.should_summarize_bypass_text("a" * 451, is_success=True))
            self.assertTrue(bypass_summary.should_summarize_bypass_text("\n".join(str(i) for i in range(1, 10)), is_success=True))

    def test_skips_structured_tables_codeblocks_and_a2ui_even_when_opted_in(self):
        table_report = "\n".join([
            "## 점검 결과",
            "| 항목 | 상태 | 비고 |",
            "| :--- | :--- | :--- |",
            "| API | 정상 | 200 OK |",
            "| DB | 정상 | WAL |",
            "| WS | 정상 | 연결됨 |",
            "| 캐시 | 정상 | hit |",
            "| 로그 | 정상 | 없음 |",
            "| 배포 | 완료 | v1 |",
        ])
        code_report = "구현 결과:\n```python\n" + ("print('ok')\n" * 10) + "```"
        a2ui_report = '요약 카드:\n```a2ui\n{"c":"callout","d":{"t":"tip","m":"' + ("가" * 500) + '"}}\n```'

        with patch.dict(os.environ, {"BYPASS_SUMMARY_ENABLED": "1"}):
            self.assertTrue(bypass_summary.has_structured_formatting(table_report))
            self.assertTrue(bypass_summary.has_structured_formatting(code_report))
            self.assertTrue(bypass_summary.has_structured_formatting(a2ui_report))
            self.assertFalse(bypass_summary.should_summarize_bypass_text(table_report, is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text(code_report, is_success=True))
            self.assertFalse(bypass_summary.should_summarize_bypass_text(a2ui_report, is_success=True))


class TestSummarizeBypassResultSync(unittest.TestCase):
    def test_returns_none_without_api_key(self):
        with patch.object(bypass_summary, "resolve_gemini_api_key", return_value=None):
            self.assertIsNone(bypass_summary.summarize_bypass_result_sync("a" * 300))

    def test_extracts_summary_from_gemini_response(self):
        fake_body = {
            "candidates": [{
                "content": {
                    "parts": [
                        {"text": "생각 중...", "thought": True},
                        {"text": "핵심 결과: `/npay` 선파싱 구현 및 테스트 통과."},
                    ]
                }
            }]
        }
        fake_resp = MagicMock()
        fake_resp.read.return_value = json.dumps(fake_body).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with patch.object(bypass_summary, "resolve_gemini_api_key", return_value="AIzaFakeKey1234567890"), \
             patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
            res = bypass_summary.summarize_bypass_result_sync(
                "요청을 받았습니다.\n" + ("세부 내용\n" * 10),
                room_title="네이버페이 파싱",
                agent_name="봇개발",
            )

        self.assertEqual(res, "핵심 결과: `/npay` 선파싱 구현 및 테스트 통과.")
        req = mock_open.call_args.args[0]
        self.assertIn("X-goog-api-key", req.headers)
        sent_payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_payload["generationConfig"]["maxOutputTokens"], bypass_summary._MAX_OUTPUT_TOKENS)
        self.assertIn("[담당 에이전트: 봇개발]", sent_payload["contents"][0]["parts"][0]["text"])
        self.assertIn("원문을 다시 열어보지 않아도", sent_payload["systemInstruction"]["parts"][0]["text"])

    def test_returns_none_on_network_error(self):
        with patch.object(bypass_summary, "resolve_gemini_api_key", return_value="AIzaFakeKey1234567890"), \
             patch("urllib.request.urlopen", side_effect=OSError("timeout")):
            self.assertIsNone(bypass_summary.summarize_bypass_result_sync("a" * 300))


class TestScheduleBypassSummaryUpdate(unittest.IsolatedAsyncioTestCase):
    async def test_updates_db_before_broadcasting_summary(self):
        call_order: list[str] = []
        mock_db = MagicMock()
        mock_db.get_message.return_value = {
            "id": 77,
            "steps": [{"kind": "subagent_bypass", "tool": "bypass", "roomId": "sub-1", "taskId": "mt-1"}],
        }

        def _update_msg(msg_id, **kwargs):
            call_order.append("db")
            self.assertEqual(msg_id, 77)
            self.assertFalse(kwargs.get("update_preview"))
            self.assertEqual(kwargs["steps"][0]["summaryText"], "요약: 구현 완료 및 10건 통과")
            return True

        mock_db.update_message.side_effect = _update_msg

        async def _broadcast(payload):
            call_order.append("ws")
            self.assertEqual(payload["type"], "subagent_bypass_summary")
            self.assertEqual(payload["roomId"], "__core__")
            self.assertEqual(payload["msgId"], 77)
            self.assertEqual(payload["taskId"], "mt-1")
            self.assertEqual(payload["summaryText"], "요약: 구현 완료 및 10건 통과")

        with patch.dict(os.environ, {"BYPASS_SUMMARY_ENABLED": "1"}), \
             patch.object(
                 bypass_summary,
                 "summarize_bypass_result_sync",
                 return_value="요약: 구현 완료 및 10건 통과",
             ):
            bypass_summary.schedule_bypass_summary_update(
                room_id="__core__",
                msg_id=77,
                task_id="mt-1",
                child_room_id="sub-1",
                room_title="테스트 작업",
                result_text="\n".join(f"줄{i}" for i in range(1, 11)),
                steps=[{"kind": "subagent_bypass", "tool": "bypass", "roomId": "sub-1"}],
                is_success=True,
                chat_db_mod=mock_db,
                broadcast_fn=_broadcast,
            )
            await asyncio.sleep(0.05)

        self.assertEqual(call_order, ["db", "ws"])

    async def test_skips_when_summary_not_opted_in(self):
        mock_db = MagicMock()
        broadcast = AsyncMock()
        with patch.dict(os.environ, {}, clear=False), \
             patch.object(bypass_summary, "summarize_bypass_result_sync") as mock_sum:
            os.environ.pop("BYPASS_SUMMARY_ENABLED", None)
            os.environ.pop("WEB__BYPASS_SUMMARY_ENABLED", None)
            bypass_summary.schedule_bypass_summary_update(
                room_id="__core__",
                msg_id=77,
                task_id="mt-1",
                child_room_id="sub-1",
                room_title="테스트 작업",
                result_text="\n".join(f"줄{i}" for i in range(1, 15)),
                steps=[{"kind": "subagent_bypass", "tool": "bypass", "roomId": "sub-1"}],
                is_success=True,
                chat_db_mod=mock_db,
                broadcast_fn=broadcast,
            )
            await asyncio.sleep(0.02)
        mock_sum.assert_not_called()
        mock_db.update_message.assert_not_called()
        broadcast.assert_not_awaited()

    async def test_skips_non_int_msg_id(self):
        mock_db = MagicMock()
        broadcast = AsyncMock()
        with patch.object(bypass_summary, "summarize_bypass_result_sync") as mock_sum:
            bypass_summary.schedule_bypass_summary_update(
                room_id="__core__",
                msg_id=MagicMock(),  # type: ignore[arg-type]
                task_id="mt-1",
                child_room_id="sub-1",
                room_title="테스트",
                result_text="a" * 300,
                steps=[],
                is_success=True,
                chat_db_mod=mock_db,
                broadcast_fn=broadcast,
            )
            await asyncio.sleep(0.02)
        mock_sum.assert_not_called()
        mock_db.update_message.assert_not_called()
        broadcast.assert_not_awaited()


class TestNotifyMasterAgentSchedulesSummary(unittest.IsolatedAsyncioTestCase):
    async def test_notify_schedules_background_summary_after_immediate_bypass(self):
        mock_db = MagicMock()
        mock_db.get_room.return_value = {"id": "sub-99", "title": "작업방", "parentAgentId": "__expert_coding__"}
        mock_db.find_unhydrated_slot_msg.return_value = None
        mock_db.add_message.return_value = 501
        mock_broadcast = AsyncMock()

        with patch.object(agent_reporting, "chat_db", mock_db), \
             patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast), \
             patch.object(agent_reporting.master_tasks, "claim_report", return_value=True), \
             patch.object(agent_reporting.master_tasks, "get_task", return_value={}), \
             patch.object(agent_reporting.master_memory, "add_memory"), \
             patch.object(agent_reporting, "poke_master_supervisor"), \
             patch("bot.web.bypass_summary.schedule_bypass_summary_update") as mock_sched:
            await agent_reporting._notify_master_agent(
                room_id="sub-99",
                task_id="mt-99",
                result_text="진행 중입니다.\n" + ("세부 내용\n" * 6),
                is_success=True,
            )

        mock_db.add_message.assert_called_once()
        mock_broadcast.assert_awaited_once()
        mock_sched.assert_called_once()
        kwargs = mock_sched.call_args.kwargs
        self.assertEqual(kwargs["room_id"], "__expert_coding__")
        self.assertEqual(kwargs["msg_id"], 501)
        self.assertEqual(kwargs["task_id"], "mt-99")
        self.assertEqual(kwargs["agent_name"], "봇개발")
        self.assertTrue(kwargs["is_success"])


class TestFrontendBypassSummaryContract(unittest.TestCase):
    def test_frontend_files_contain_summary_rendering_and_ws_handler(self):
        static_dir = Path(__file__).resolve().parents[1] / "src" / "bot" / "web" / "static"
        messages_js = "\n".join(
            (static_dir / "js" / fname).read_text(encoding="utf-8")
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
        )
        ws_js = (static_dir / "js" / "ws.js").read_text(encoding="utf-8") + "\n" + (static_dir / "js" / "ws-turn-events.js").read_text(encoding="utf-8")
        chat_css = "\n".join(
            (static_dir / "css" / fname).read_text(encoding="utf-8")
            for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
        )

        self.assertIn("getSubAgentBypassSummaryText", messages_js)
        self.assertIn("sub-agent-original", messages_js)
        self.assertIn("sub-agent-summary", messages_js)
        self.assertIn("sub-agent-summary-details", messages_js)
        self.assertIn("핵심 요약 보기 ▾", messages_js)
        self.assertIn("subagent_bypass_summary", ws_js)
        self.assertIn(".sub-agent-summary", chat_css)
        self.assertIn(".sub-agent-summary code", chat_css)


if __name__ == "__main__":
    unittest.main()
