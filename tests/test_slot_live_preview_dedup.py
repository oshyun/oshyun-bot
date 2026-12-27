"""실시간 슬롯 미리보기(_buildSlotLivePreviewHtml)가 도구 목록 없이 현재 실행 1줄 헤더와 충돌하지 않는지 검증."""

import json
import os
import subprocess
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLAT_RENDER_JS = os.path.join(ROOT_DIR, "src", "bot", "web", "static", "js", "messages-flat-render.js")


def _extract_fn(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    brace_start = source.index("{", start)
    depth = 0
    for i in range(brace_start, len(source)):
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
    raise AssertionError(f"함수 끝을 찾지 못함: {name}")


class TestSlotLivePreviewDedup(unittest.TestCase):
    def test_preview_omits_extra_tool_lines_leaving_single_header_line(self):
        with open(FLAT_RENDER_JS, encoding="utf-8") as f:
            src = f.read()
        fn_code = _extract_fn(src, "_buildSlotLivePreviewHtml")

        js = f"""
const escapeHtml = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const formatMarkdown = (s) => '<p>' + escapeHtml(s) + '</p>';
const isLiveStateOwnedBySlot = () => true;
const getRoomById = () => null;
const roomLiveStates = {{
  'child-1': {{
    isRunning: true,
    feed: 'read_file: check_ota_sync.sh',
    streamText: '빌드·OTA 배포 완료를 대기 중입니다.',
    steps: [
      {{ title: 'run_command: cd /Users/user/repos/oshyun-bot-wt-android-swipe-refresh &&', status: 'done' }},
      {{ title: 'run_command: git -C /Users/user/repos/oshyun-bot-wt-android-swipe-refresh', status: 'done' }},
      {{ title: 'read_file: check_ota_sync.sh', status: 'running' }},
    ],
  }},
  'child-2': {{
    isRunning: true,
    feed: 'edit_file: foo.py',
    streamText: '',
    steps: [
      {{ title: 'read_file: a.py', status: 'done' }},
      {{ title: 'read_file: b.py', status: 'done' }},
      {{ title: 'edit_file: foo.py', status: 'running' }},
    ],
  }},
}};
{fn_code}
console.log(JSON.stringify({{
  case1: _buildSlotLivePreviewHtml('child-1'),
  case2: _buildSlotLivePreviewHtml('child-2'),
}}));
"""
        proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)

        # case1: 도구 줄 목록(.slot-live-steps-list)은 렌더링되지 않고 스트리밍 응답만 남아야 함
        self.assertNotIn("slot-live-steps-list", out["case1"])
        self.assertNotIn("run_command:", out["case1"])
        self.assertNotIn("read_file:", out["case1"])
        self.assertIn("빌드·OTA 배포 완료를 대기 중입니다.", out["case1"])

        # case2: 스트리밍 응답이 없으면 미리보기 영역은 비어야 함 (상단 liveFeed 1줄만 표시)
        self.assertEqual(out["case2"], "")


if __name__ == "__main__":
    unittest.main()
