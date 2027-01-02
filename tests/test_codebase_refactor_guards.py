"""코드베이스 리팩토링 핵심 계약 및 수정된 잠재 버그 회귀 방지 테스트."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from bot.core.paths import AGY_BRAIN_DIR, get_agy_transcript_path
from bot.engine.engine_drivers import (
    _ANTIGRAVITY_ENV_KEYS,
    build_clean_agy_env,
    normalize_agy_model_alias,
)
from bot.master.master_supervisor import MasterSupervisor, compact_graph_for_ws
from bot.master.memory_store import _parse_positive_int
from bot.web.jobs import is_user_cancelled_reply_text
from bot.web.runtime_state import (
    broadcast_ws_json,
    register_sse_subscriber,
    unregister_sse_subscriber,
)
from bot.web.ws import _normalize_ws_str

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ROOMS_SYNC_JS = _REPO_ROOT / "src" / "bot" / "web" / "static" / "js" / "rooms-history.js"
_AUTOMATION_JS = _REPO_ROOT / "src" / "bot" / "web" / "static" / "js" / "automation.js"


class TestRefactorGuards(unittest.TestCase):
    def test_get_agy_transcript_path_ssot(self):
        self.assertIsNone(get_agy_transcript_path(None))
        self.assertIsNone(get_agy_transcript_path("   "))
        expected = os.path.join(
            AGY_BRAIN_DIR, "sess-123", ".system_generated", "logs", "transcript.jsonl"
        )
        self.assertEqual(get_agy_transcript_path(" sess-123 "), expected)

    def test_normalize_agy_model_alias(self):
        self.assertEqual(normalize_agy_model_alias("gemini-3.1-pro-high"), "gemini-3.1-pro")
        self.assertEqual(normalize_agy_model_alias("claude-opus-4-6-thinking"), "claude-opus-5-5")
        self.assertEqual(normalize_agy_model_alias("gemini-helium"), "gemini-helium")
        self.assertEqual(normalize_agy_model_alias(""), "gemini-helium")
        self.assertEqual(normalize_agy_model_alias("", default=""), "")

    def test_build_clean_agy_env_strips_antigravity_keys(self):
        injected = {k: "leak" for k in _ANTIGRAVITY_ENV_KEYS}
        injected["KEEP_REFACTOR_TEST"] = "1"
        with mock.patch.dict(os.environ, injected, clear=False):
            cleaned = build_clean_agy_env(extra_env={"EXTRA": "2"})
        self.assertEqual(cleaned["KEEP_REFACTOR_TEST"], "1")
        self.assertEqual(cleaned["EXTRA"], "2")
        for k in _ANTIGRAVITY_ENV_KEYS:
            self.assertNotIn(k, cleaned)

    def test_is_user_cancelled_reply_text_excludes_restart(self):
        self.assertFalse(is_user_cancelled_reply_text(None))
        self.assertFalse(is_user_cancelled_reply_text(""))
        self.assertTrue(is_user_cancelled_reply_text("🛑 사용자에 의해 실행이 중단되었습니다."))
        self.assertTrue(is_user_cancelled_reply_text("작업이 취소되었습니다."))
        self.assertTrue(is_user_cancelled_reply_text("사용자에 의해 취소되었습니다."))
        self.assertFalse(is_user_cancelled_reply_text("🛑 데몬 재시작으로 중단됨"))
        self.assertFalse(is_user_cancelled_reply_text("⚠️ 서버 재시작으로 답변이 중단되었습니다."))

    def test_parse_positive_int_hardening(self):
        self.assertEqual(_parse_positive_int("5"), 5)
        self.assertIsNone(_parse_positive_int("not-a-number"))
        self.assertIsNone(_parse_positive_int(None))
        self.assertIsNone(_parse_positive_int(-3))
        with self.assertRaises(ValueError):
            _parse_positive_int("bad", field_label="maxItems")
        with self.assertRaises(ValueError):
            _parse_positive_int(0, field_label="maxItems")

    def test_normalize_ws_str(self):
        self.assertIsNone(_normalize_ws_str(None))
        self.assertIsNone(_normalize_ws_str("   "))
        self.assertEqual(_normalize_ws_str(" room-1 "), "room-1")

    def test_rooms_sync_prev_msgs_reference_error_fixed_runtime(self):
        """rooms-sync.js의 loadChatHistoryFromServer에서 prevMsgs 미정의 ReferenceError가 발생하지 않음."""
        src = _ROOMS_SYNC_JS.read_text(encoding="utf-8")
        self.assertIn("const prevMsgs = Array.isArray(room.messages) ? room.messages : [];", src)
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 바이너리가 없습니다.")
        script = r"""
const fs = require("fs");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const m = src.match(/function sortMessagesByServerId\([\s\S]*?\n\}/);
assert.ok(m, "sortMessagesByServerId must exist");
const fn = new Function(m[0] + "; return sortMessagesByServerId;")();
const arr = [{ id: 10 }, { id: 2 }, { id: "temp" }, { id: 5 }];
fn(arr);
assert.deepStrictEqual(arr.map(x => x.id), [2, 5, 10, "temp"]);
"""
        proc = subprocess.run([node_bin, "-e", script, str(_ROOMS_SYNC_JS)], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_automation_esc_escapes_single_quotes(self):
        src = _AUTOMATION_JS.read_text(encoding="utf-8")
        self.assertIn("&#39;", src)

    def test_compact_graph_for_ws_strips_heavy_fields(self):
        full = {
            "master": {"id": "__core__", "status": "idle"},
            "nodes": [{"id": "room-1", "summary": "huge" * 1000, "queries": ["q1"]}],
            "edges": [{"from": "__core__", "to": "room-1"}],
            "patrol": {"enabled": True},
            "summary": {"children": 1, "running": 0, "activeTasks": 0, "attention": 0, "archived": 0},
            "memory": {"tiers": {"hot": {"items": [{"id": "m1", "text": "x"}]}}},
        }
        without_mem = compact_graph_for_ws(full, include_memory=False)
        self.assertEqual(set(without_mem.keys()), {"master", "summary"})
        self.assertNotIn("nodes", without_mem)
        self.assertNotIn("edges", without_mem)
        self.assertNotIn("patrol", without_mem)
        self.assertNotIn("memory", without_mem)

        with_mem = compact_graph_for_ws(full, include_memory=True)
        self.assertEqual(set(with_mem.keys()), {"master", "summary", "memory"})

    def test_supervisor_broadcast_graph_omits_unchanged_memory_and_nodes(self):
        sent: list[dict] = []

        class _Host:
            async def broadcast(self, payload: dict) -> None:
                sent.append(payload)

        g1 = {
            "master": {"id": "__core__", "status": "running"},
            "nodes": [{"id": "r1", "summary": "big"}],
            "edges": [{"from": "__core__", "to": "r1"}],
            "summary": {"children": 1, "running": 1, "activeTasks": 1, "attention": 0, "archived": 0},
            "memory": {"tiers": {"hot": {"items": [{"id": "m1"}]}}},
        }
        g2 = {
            **g1,
            "nodes": [{"id": "r1", "summary": "changed-unused-node-only"}],
        }
        g3 = {
            **g2,
            "summary": {"children": 1, "running": 0, "activeTasks": 0, "attention": 0, "archived": 0},
        }

        async def _run():
            sup = MasterSupervisor(_Host())
            with mock.patch.object(sup, "current_graph", side_effect=[g1, g2, g3]):
                await sup.broadcast_graph_if_changed()
                await sup.broadcast_graph_if_changed()
                await sup.broadcast_graph_if_changed()

        asyncio.run(_run())

        # g1: 최초 전송(memory 포함), g2: nodes만 변경되어 전송 생략, g3: summary만 변경(memory 미포함)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("nodes", sent[0]["graph"])
        self.assertIn("memory", sent[0]["graph"])
        self.assertNotIn("nodes", sent[1]["graph"])
        self.assertNotIn("memory", sent[1]["graph"])
        self.assertEqual(sent[1]["graph"]["summary"]["running"], 0)

    def test_sse_subscriber_filters_out_master_graph_and_keeps_stream_delta(self):
        async def _run():
            entry = register_sse_subscriber(None)
            q, _ = entry
            try:
                await broadcast_ws_json({"type": "master_graph", "graph": {"summary": {"running": 1}}})
                await broadcast_ws_json({"type": "stream_delta", "roomId": "room-1", "delta": "안녕"})
                received = []
                while not q.empty():
                    received.append(q.get_nowait())
                return received
            finally:
                unregister_sse_subscriber(entry)

        received = asyncio.run(_run())
        self.assertEqual([ev["type"] for ev in received], ["stream_delta"])
        self.assertEqual(received[0]["delta"], "안녕")

    def test_sse_room_filter_blocks_roomless_events(self):
        async def _run():
            entry = register_sse_subscriber({"room-1"})
            q, _ = entry
            try:
                await broadcast_ws_json({"type": "stream_delta", "delta": "roomless"})
                await broadcast_ws_json({"type": "stream_delta", "roomId": "room-1", "delta": "ok"})
                out = []
                while not q.empty():
                    out.append(q.get_nowait())
                return out
            finally:
                unregister_sse_subscriber(entry)

        received = asyncio.run(_run())
        self.assertEqual([ev["delta"] for ev in received], ["ok"])

    def test_auth_client_ip_ignores_spoofed_xff_from_non_loopback(self):
        from bot.web.auth import _get_client_ip

        req = mock.MagicMock()
        req.remote = "203.0.113.5"
        req.headers = {"X-Forwarded-For": "1.2.3.4"}
        self.assertEqual(_get_client_ip(req), "203.0.113.5")

        req_local = mock.MagicMock()
        req_local.remote = "127.0.0.1"
        req_local.headers = {"X-Forwarded-For": "198.51.100.7, 127.0.0.1"}
        self.assertEqual(_get_client_ip(req_local), "198.51.100.7")

    def test_system_handlers_rejects_arp_flag_injection(self):
        from bot.web.system_handlers import get_mac_address_for_ip

        with mock.patch("bot.web.system_handlers.subprocess.check_output") as mock_co:
            res = get_mac_address_for_ip("-a")
        mock_co.assert_not_called()
        self.assertIn("외부망", res)

    def test_gcal_parse_slash_dot_and_all_day_exclusive_end(self):
        from datetime import datetime
        from bot.google.gcal_manager import GoogleCalendarManager, parse_datetime_input

        dt1, is_all1 = parse_datetime_input("2027/01/02 14:30")
        self.assertFalse(is_all1)
        self.assertEqual((dt1.year, dt1.month, dt1.day, dt1.hour, dt1.minute), (2027, 1, 2, 14, 30))

        dt2, is_all2 = parse_datetime_input("2027.01.02 09:15")
        self.assertFalse(is_all2)
        self.assertEqual((dt2.year, dt2.month, dt2.day, dt2.hour, dt2.minute), (2027, 1, 2, 9, 15))

        captured: list[dict] = []
        fake_service = mock.MagicMock()
        def _insert(calendarId, body):
            captured.append(body)
            m = mock.MagicMock()
            m.execute.return_value = {"id": "ev-1", "summary": body["summary"], "start": body["start"], "end": body["end"]}
            return m
        fake_service.events.return_value.insert.side_effect = _insert

        mgr = GoogleCalendarManager()
        with mock.patch.object(mgr, "get_service", return_value=fake_service):
            mgr.create_event("종일 테스트", "2027-01-02 10:00", all_day=True, sync_vault=False)
            mgr.create_event("심야 테스트", "2027-01-02 23:30", end_time="2027-01-02", sync_vault=False)

        self.assertEqual(captured[0]["start"], {"date": "2027-01-02"})
        self.assertEqual(captured[0]["end"], {"date": "2027-01-03"})
        self.assertIn("T00:30:00", captured[1]["end"]["dateTime"])

    def test_google_oauth_callback_escapes_reflected_error(self):
        from bot.web.google import handle_google_auth_callback

        req = mock.MagicMock()
        req.query = {"error": "<script>alert(1)</script>"}
        resp = asyncio.run(handle_google_auth_callback(req))
        self.assertEqual(resp.status, 400)
        self.assertNotIn("<script>alert(1)</script>", resp.text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", resp.text)

    def test_vault_write_target_blocks_root_and_git_and_non_note_ext(self):
        import tempfile
        from aiohttp import web
        from bot.web import vault as web_vault

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(web_vault, "_get_workdir", return_value=td):
                with self.assertRaises(web.HTTPBadRequest):
                    web_vault._validate_vault_write_target(os.path.realpath(td))
                with self.assertRaises(web.HTTPForbidden):
                    web_vault._validate_vault_write_target(os.path.join(os.path.realpath(td), ".git", "hooks", "post.md"))
                with self.assertRaises(web.HTTPBadRequest):
                    web_vault._validate_vault_write_target(os.path.join(os.path.realpath(td), "evil.sh"))
                # 허용된 마크다운 파일은 통과
                web_vault._validate_vault_write_target(os.path.join(os.path.realpath(td), "note.md"))


if __name__ == "__main__":
    unittest.main()
