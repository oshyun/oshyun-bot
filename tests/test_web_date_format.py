"""웹 앱 날짜 포맷 통일(7일 이내 N일 전, 7일 이후 MM.DD 점 구분) 단위 테스트."""

from __future__ import annotations

import json
import os
import subprocess
import unittest


class TestWebDateFormat(unittest.TestCase):
    """core.js 및 rooms-sync.js의 날짜 포맷 함수 동작을 Node.js로 검증."""

    def setUp(self) -> None:
        self.static_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "src", "bot", "web", "static")
        )
        self.core_icons_js = os.path.join(self.static_dir, "js", "core-icons.js")
        self.core_js = os.path.join(self.static_dir, "js", "core.js")
        self.rooms_sync_js = os.path.join(self.static_dir, "js", "usage-quota.js")

    def _run_node(self, fixed_now_expr: str, files: list[str], body_js: str) -> dict:
        files_json = json.dumps(files)
        js_script = f"""
const fs = require('fs');
const vm = require('vm');

const fixedNow = {fixed_now_expr};
const sandbox = {{
  Date: class extends Date {{
    constructor(...args) {{
      if (args.length === 0) super(fixedNow);
      else super(...args);
    }}
    static now() {{ return fixedNow; }}
  }},
  window: {{ location: {{ search: '', pathname: '/', hash: '' }}, addEventListener: () => {{}} }},
  document: {{
    addEventListener: () => {{}},
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}} }},
  navigator: {{}},
  URLSearchParams,
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  JSON,
  Set,
  Map,
  RegExp,
  Error,
  parseInt,
  parseFloat,
  isNaN,
  isFinite,
  setTimeout: () => 0,
  clearTimeout: () => {{}},
  setInterval: () => 0,
  clearInterval: () => {{}},
}};
sandbox.globalThis = sandbox;
for (const filePath of {files_json}) {{
  vm.runInNewContext(fs.readFileSync(filePath, 'utf8'), sandbox);
}}
{body_js}
"""
        proc = subprocess.run(
            ["node", "-e", js_script],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(f"Node execution failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
        return json.loads(proc.stdout)

    def test_format_relative_time_within_and_beyond_7_days(self) -> None:
        """1주일(7일) 이내는 N일 전, 7일 이후는 0패딩 MM.DD(점 구분)로 표기한다."""
        res = self._run_node(
            "new Date(2026, 11, 15, 12, 0, 0).getTime()",
            [self.core_icons_js, self.core_js],
            """
const dayMs = 86400 * 1000;
const results = {
  justNow: sandbox.formatRelativeTime(fixedNow - 10 * 1000),
  minutesAgo: sandbox.formatRelativeTime(fixedNow - 5 * 60 * 1000),
  hoursAgo: sandbox.formatRelativeTime(fixedNow - 3 * 3600 * 1000),
  day1: sandbox.formatRelativeTime(fixedNow - 1 * dayMs),
  day2: sandbox.formatRelativeTime(fixedNow - 2 * dayMs),
  day6: sandbox.formatRelativeTime(fixedNow - 6 * dayMs),
  day7: sandbox.formatRelativeTime(fixedNow - 7 * dayMs),
  day8: sandbox.formatRelativeTime(fixedNow - 8 * dayMs),
  day30: sandbox.formatRelativeTime(fixedNow - 30 * dayMs),
  paddedJan: sandbox.formatRelativeTime(new Date(2026, 0, 5, 10, 0, 0).getTime()),
  empty: sandbox.formatRelativeTime(0),
};
process.stdout.write(JSON.stringify(results));
""",
        )
        self.assertEqual(res["justNow"], "방금")
        self.assertEqual(res["minutesAgo"], "5분 전")
        self.assertEqual(res["hoursAgo"], "3시간 전")
        self.assertEqual(res["day1"], "1일 전")
        self.assertEqual(res["day2"], "2일 전")
        self.assertEqual(res["day6"], "6일 전")
        self.assertEqual(res["day7"], "7일 전")
        self.assertEqual(res["day8"], "12.07")
        self.assertEqual(res["day30"], "11.15")
        self.assertEqual(res["paddedJan"], "01.05")
        self.assertEqual(res["empty"], "")

    def test_format_date_and_agy_reset_tooltip_use_dot_mm_dd(self) -> None:
        """formatDate 및 formatAgyResetTooltip도 MM.DD 점 구분(0패딩)을 사용한다."""
        res = self._run_node(
            "new Date(2026, 0, 2, 9, 0, 0).getTime()",
            [self.core_icons_js, self.core_js, self.rooms_sync_js],
            """
const sampleMs = new Date(2026, 0, 5, 8, 7, 0).getTime();
const futureIso = new Date(2026, 0, 5, 14, 30, 0).toISOString();
const results = {
  formatDateMs: sandbox.formatDate(sampleMs),
  formatDateSec: sandbox.formatDate(Math.floor(sampleMs / 1000)),
  turnActivitySameYear: sandbox.formatTurnActivityTime(sampleMs),
  agyReset: sandbox.formatAgyResetTooltip(futureIso),
};
process.stdout.write(JSON.stringify(results));
""",
        )
        self.assertEqual(res["formatDateMs"], "01.05 08:07")
        self.assertEqual(res["formatDateSec"], "01.05 08:07")
        self.assertEqual(res["turnActivitySameYear"], "01.05 08:07")
        self.assertTrue(res["agyReset"].startswith("01.05 14:30 ("), res["agyReset"])


if __name__ == "__main__":
    unittest.main()
