"""test_date_format — 프론트엔드/백엔드 UI 날짜 포맷(MM.DD) 통일 검증."""

import json
import os
import re
import shutil
import subprocess
import unittest

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC_DIR = os.path.join(_ROOT_DIR, "src")

import sys

if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from bot.engine.usage_pricing import _format_agy_usage_json
from bot.google.gcal_manager import format_event_range


class TestBackendDateFormat(unittest.TestCase):
    """백엔드 UI 표시용 날짜 포맷이 MM.DD 형태인지 검증."""

    def test_usage_pricing_reset_time_uses_dot_format(self):
        raw_payload = json.dumps(
            {
                "command": {
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {
                                        "name": "Five Hour Limit",
                                        "window": "5h",
                                        "remaining_fraction": 0.75,
                                        "reset_time": "2026-03-05T06:00:00Z",  # 2026-03-05 15:00 KST
                                    }
                                ],
                            }
                        ]
                    }
                }
            }
        )
        text = _format_agy_usage_json(raw_payload)
        self.assertIn("03.05 15:00 KST", text)
        self.assertNotIn("03/05", text)

    def test_gcal_event_range_uses_dot_format(self):
        all_day = format_event_range(
            {"date": "2026-03-05"}, {"date": "2026-03-05"}
        )
        self.assertIn("03.05", all_day)
        self.assertNotIn("3/5", all_day)
        self.assertNotIn("03/05", all_day)

        timed = format_event_range(
            {"dateTime": "2026-03-05T09:30:00+09:00"},
            {"dateTime": "2026-03-05T10:30:00+09:00"},
        )
        self.assertIn("03.05", timed)
        self.assertNotIn("3/5", timed)
        self.assertNotIn("03/05", timed)


class TestFrontendDateFormat(unittest.TestCase):
    """프론트엔드 JS 날짜 헬퍼(7일 이내 N일 전, 7일 이후 MM.DD 점 구분) 검증."""

    def _run_node(self, fixed_now_expr: str, files: list, body_js: str) -> dict:
        files_json = json.dumps(files)
        js_script = f"""
const fs = require('fs');
const vm = require('vm');
const fixedNow = {fixed_now_expr};
const sandbox = {{
  Date: class extends Date {{
    constructor(...args) {{ if (args.length === 0) super(fixedNow); else super(...args); }}
    static now() {{ return fixedNow; }}
  }},
  window: {{ location: {{ search: '', pathname: '/', hash: '' }}, addEventListener: () => {{}} }},
  document: {{ addEventListener: () => {{}}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] }},
  localStorage: {{ getItem: () => null, setItem: () => {{}} }},
  navigator: {{}}, URLSearchParams, console, Math, Number, String, Boolean, Array, Object, JSON, Set, Map, RegExp, Error,
  parseInt, parseFloat, isNaN, isFinite,
  setTimeout: () => 0, clearTimeout: () => {{}}, setInterval: () => 0, clearInterval: () => {{}},
}};
sandbox.globalThis = sandbox;
for (const filePath of {files_json}) vm.runInNewContext(fs.readFileSync(filePath, 'utf8'), sandbox);
{body_js}
"""
        proc = subprocess.run(["node", "-e", js_script], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            self.fail(f"Node execution failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
        return json.loads(proc.stdout)

    @unittest.skipUnless(shutil.which("node"), "node 실행 파일이 없어 JS 검증을 건너뜁니다.")
    def test_js_date_helpers_within_and_beyond_7_days_and_dot_format(self):
        static_js = os.path.join(_SRC_DIR, "bot", "web", "static", "js")
        files = [
            os.path.join(static_js, "core-icons.js"),
            os.path.join(static_js, "core.js"),
            os.path.join(static_js, "usage-quota.js"),
        ]
        res = self._run_node(
            "new Date(2026, 11, 15, 12, 0, 0).getTime()",
            files,
            """
const dayMs = 86400 * 1000;
const sampleMs = new Date(2026, 0, 5, 8, 7, 0).getTime();
const futureIso = new Date(2026, 0, 5, 14, 30, 0).toISOString();
process.stdout.write(JSON.stringify({
  justNow: sandbox.formatRelativeTime(fixedNow - 10 * 1000),
  day7: sandbox.formatRelativeTime(fixedNow - 7 * dayMs),
  day8: sandbox.formatRelativeTime(fixedNow - 8 * dayMs),
  paddedJan: sandbox.formatRelativeTime(sampleMs),
  empty: sandbox.formatRelativeTime(0),
  formatDateMs: sandbox.formatDate(sampleMs),
  formatDateSec: sandbox.formatDate(Math.floor(sampleMs / 1000)),
  turnActivitySameYear: sandbox.formatTurnActivityTime(sampleMs),
  agyReset: sandbox.formatAgyResetTooltip(futureIso),
}));
""",
        )
        self.assertEqual(res["justNow"], "방금")
        self.assertEqual(res["day7"], "7일 전")
        self.assertEqual(res["day8"], "12.07")
        self.assertEqual(res["paddedJan"], "01.05")
        self.assertEqual(res["empty"], "")
        self.assertEqual(res["formatDateMs"], "01.05 08:07")
        self.assertEqual(res["formatDateSec"], "01.05 08:07")
        self.assertEqual(res["turnActivitySameYear"], "01.05 08:07")
        self.assertTrue(res["agyReset"].startswith("01.05 14:30 ("), res["agyReset"])
        for key, val in res.items():
            self.assertNotRegex(val, re.compile(r"\d/\d"), f"{key}에 슬래시 날짜 잔존: {val}")


if __name__ == "__main__":
    unittest.main()
