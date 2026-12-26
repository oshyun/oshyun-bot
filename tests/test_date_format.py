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
    """프론트엔드 JS 날짜 헬퍼(formatDate, formatRelativeTime, formatAgyResetTooltip) 검증."""

    @unittest.skipUnless(shutil.which("node"), "node 실행 파일이 없어 JS 검증을 건너뜁니다.")
    def test_js_date_helpers_use_dot_format(self):
        core_js_path = os.path.join(_SRC_DIR, "bot", "web", "static", "js", "core.js")
        rooms_sync_path = os.path.join(_SRC_DIR, "bot", "web", "static", "js", "rooms-sync.js")

        with open(core_js_path, "r", encoding="utf-8") as f:
            core_src = f.read()
        with open(rooms_sync_path, "r", encoding="utf-8") as f:
            rooms_sync_src = f.read()
        usage_quota_path = os.path.join(os.path.dirname(rooms_sync_path), "usage-quota.js")
        if os.path.isfile(usage_quota_path):
            with open(usage_quota_path, "r", encoding="utf-8") as f:
                rooms_sync_src += "\n" + f.read()

        # 필요한 헬퍼 함수 블록만 추출해 Node VM에서 실행
        script = f"""
const fs = require('fs');
const vm = require('vm');
const coreSrc = {json.dumps(core_src)};
const roomsSyncSrc = {json.dumps(rooms_sync_src)};

function extractFn(src, name) {{
  const idx = src.indexOf('function ' + name + '(');
  if (idx < 0) throw new Error('missing ' + name);
  let depth = 0, started = false, end = idx;
  for (let i = idx; i < src.length; i++) {{
    if (src[i] === '{{') {{ depth++; started = true; }}
    else if (src[i] === '}}') {{ depth--; if (started && depth === 0) {{ end = i + 1; break; }} }}
  }}
  return src.slice(idx, end);
}}

const ctx = vm.createContext({{ Date, String, Number, Math }});
vm.runInContext(extractFn(coreSrc, 'parseTimestampMs'), ctx);
vm.runInContext(extractFn(coreSrc, 'formatMonthDay'), ctx);
vm.runInContext(extractFn(coreSrc, 'formatDate'), ctx);
vm.runInContext(extractFn(coreSrc, 'formatRelativeTime'), ctx);
vm.runInContext(extractFn(roomsSyncSrc, 'formatAgyResetTooltip'), ctx);

const sampleIso = '2026-03-05T09:05:00';
const sampleMs = new Date(sampleIso).getTime();
const out = {{
  formatDate: ctx.formatDate(sampleMs),
  formatRelativeTime: ctx.formatRelativeTime(sampleMs),
  formatAgyResetTooltip: ctx.formatAgyResetTooltip(sampleIso),
}};
console.log(JSON.stringify(out));
"""
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout.strip())
        self.assertEqual(res["formatDate"], "03.05 09:05")
        self.assertEqual(res["formatRelativeTime"], "03.05")
        self.assertTrue(res["formatAgyResetTooltip"].startswith("03.05 09:05 ("))
        for key, val in res.items():
            self.assertNotRegex(val, re.compile(r"\d/\d"), f"{key}에 슬래시 날짜가 남아 있습니다: {val}")


if __name__ == "__main__":
    unittest.main()
