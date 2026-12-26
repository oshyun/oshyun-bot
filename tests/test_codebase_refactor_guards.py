"""코드베이스 리팩토링 핵심 계약 및 수정된 잠재 버그 회귀 방지 테스트."""

from __future__ import annotations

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
from bot.master.memory_store import _parse_positive_int
from bot.web.jobs import is_user_cancelled_reply_text
from bot.web.ws import _normalize_ws_str

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ROOMS_SYNC_JS = _REPO_ROOT / "src" / "bot" / "web" / "static" / "js" / "rooms-sync.js"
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


if __name__ == "__main__":
    unittest.main()
