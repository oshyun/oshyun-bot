"""실시간 슬롯 미리보기(_buildSlotLivePreviewHtml)의 중복 명령 표시 방지 테스트."""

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
    def test_deduplicates_identical_steps_and_excludes_active_feed(self):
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
    feed: 'run_command: cd /Users/user/repos/oshyun-bot-wt-fix-test',
    streamText: '전체 단위 테스트 완료를 대기 중입니다.',
    steps: [
      {{ title: 'run_command: cd /Users/user/repos/oshyun-bot-wt-fix-test', status: 'running' }},
      {{ title: 'run_command: cd /Users/user/repos/oshyun-bot-wt-fix-test', status: 'running' }},
    ],
  }},
  'child-2': {{
    isRunning: true,
    feed: 'edit_file: foo.py',
    streamText: '',
    steps: [
      {{ title: 'read_file: a.py', status: 'done' }},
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

        # case1: 헤더(liveFeed)와 동일한 run_command 2건은 미리보기에서 모두 제거되고 streamText만 남아야 함
        self.assertNotIn("slot-live-steps-list", out["case1"])
        self.assertNotIn("run_command: cd /Users/user/repos/oshyun-bot-wt-fix-test", out["case1"])
        self.assertIn("전체 단위 테스트 완료를 대기 중입니다.", out["case1"])

        # case2: 헤더(edit_file: foo.py)와 중복 항목(read_file: a.py)이 정리되어 고유한 이전 단계만 1회씩 표시
        self.assertEqual(out["case2"].count("read_file: a.py"), 1)
        self.assertEqual(out["case2"].count("read_file: b.py"), 1)
        self.assertNotIn("edit_file: foo.py", out["case2"])


if __name__ == "__main__":
    unittest.main()
