"""실행 중 태스크 UX 개편 (상단 플로팅 필 · 인라인 태스크 카드 · 상세 바텀 시트) 단위 테스트."""

import json
import os
import shutil
import subprocess
import unittest


class TestRunningTasksUX(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.static_dir = os.path.join(self.repo_root, "src", "bot", "web", "static")
        self.index_html = os.path.join(self.static_dir, "index.html")
        self.css_path = os.path.join(self.static_dir, "css", "running-tasks.css")
        self.js_path = os.path.join(self.static_dir, "js", "running-tasks-ui.js")
        self.thread_js_path = os.path.join(self.static_dir, "js", "thread-panel.js")
        self.node_bin = shutil.which("node")

    def test_index_html_contains_running_tasks_ux_markers(self):
        with open(self.index_html, "r", encoding="utf-8") as f:
            html = f.read()
        for marker in (
            '/css/running-tasks.css',
            '/js/running-tasks-ui.js',
            'id="topbar-running-bar"',
            'id="btn-thread-back"',
            'id="thread-panel-elapsed"',
            'id="btn-thread-more"',
            'id="thread-more-popover"',
            'id="thread-task-switcher"',
            'class="rt-sheet-handle"',
        ):
            self.assertIn(marker, html)

    def test_running_tasks_css_light_theme_ssot(self):
        with open(self.css_path, "r", encoding="utf-8") as f:
            css = f.read()
        for token in (
            ".topbar-running-pill",
            ".rt-inline-card",
            ".rt-inline-hint",
            ".rt-now-card",
            ".rt-process-header",
            ".rt-timeline",
            ".rt-prompt-trigger-card",
            "var(--bg-card)",
            "var(--bg-subtle)",
            "var(--border)",
            "var(--accent)",
            "var(--accent-text)",
        ):
            self.assertIn(token, css)
        for dark_hex in ("#18181b", "#09090b", "#121215", "#161B26", "#161b26"):
            self.assertNotIn(dark_hex, css)

    def test_thread_panel_contains_three_card_architecture(self):
        with open(self.thread_js_path, "r", encoding="utf-8") as f:
            code = f.read()
        for marker in (
            "rt-now-card",
            "지금 하는 일",
            "과정 보기",
            "rt-timeline",
            "맡긴 내용 보기",
            "handleThreadBackClick",
            "toggleThreadMoreMenu",
            "syncThreadTaskSwitcher",
        ):
            self.assertIn(marker, code)

    def test_running_tasks_js_helpers_in_node(self):
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const now = Date.now();
const sandbox = {
  console,
  Date,
  Map,
  Array,
  Number,
  String,
  Boolean,
  Object,
  CORE_ROOM_ID: '__core__',
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'),
  getRoomById: (id) => ({
    'room-a': { id: 'room-a', title: '5년간 옷 구매 이력 메일 전수 조사' },
    'room-b': { id: 'room-b', title: 'UI 개편' },
  })[id] || null,
  roomLiveStates: {
    '__core__': { isRunning: true, feed: '마스터', startedAt: now - 5000 },
    'room-a': { isRunning: true, taskId: 'mt-1', feed: 'Resume listing metadata', startedAt: now - 415000, steps: [{ title: 's1' }] },
  },
  serverStatus: {
    activeRuns: [
      { roomId: 'room-a', taskId: 'mt-1', isRunning: true, startedAt: now - 415000 },
      { roomId: 'room-b', taskId: 'mt-2', isRunning: true, feed: '파일 수정 중', startedAt: now - 30000 },
    ],
  },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const out = {
  elapsedSec: sandbox.formatTaskElapsed(now - 45000),
  elapsedMin: sandbox.formatTaskElapsed(now - 415000),
  elapsedHr: sandbox.formatTaskElapsed(now - 3725000),
  phaseStart: sandbox.deriveFriendlyPhaseHeadline({ feed: '생각하는 중…', steps: [] }, true, false, false),
  phaseStream: sandbox.deriveFriendlyPhaseHeadline({ streamText: 'hello' }, true, false, false),
  phaseEdit: sandbox.deriveFriendlyPhaseHeadline({ feed: '파일 수정 중', steps: [{}] }, true, false, false),
  phaseDone: sandbox.deriveFriendlyPhaseHeadline({}, false, false, false),
  phaseError: sandbox.deriveFriendlyPhaseHeadline({}, false, false, true),
  entries: sandbox.getRunningTaskEntries().map(e => ({ roomId: e.roomId, title: e.title })),
  cardHtml: sandbox.buildRunningTaskInlineCardHtml({
    title: '옷 구매 이력 조사',
    agentName: '세컨브레인',
    feed: 'Resume listing metadata',
    roomId: 'room-a',
    startedAt: now - 415000,
    showHint: true,
  }),
  cardNoHintHtml: sandbox.buildRunningTaskInlineCardHtml({
    title: '옷 구매 이력 조사',
    feed: '스트리밍 중',
    roomId: 'room-a',
    showHint: false,
  }),
};
process.stdout.write(JSON.stringify(out));
"""
        res = subprocess.run(
            [self.node_bin, "-e", script, self.js_path],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["elapsedSec"], "0:45")
        self.assertEqual(data["elapsedMin"], "6:55")
        self.assertEqual(data["elapsedHr"], "1:02:05")
        self.assertEqual(data["phaseStart"], "일을 시작하고 있어요.")
        self.assertEqual(data["phaseStream"], "응답을 작성하고 있어요.")
        self.assertEqual(data["phaseEdit"], "내용을 수정하고 있어요.")
        self.assertEqual(data["phaseDone"], "작업을 마쳤어요.")
        self.assertEqual(data["phaseError"], "작업이 중단되었어요.")
        self.assertEqual([e["roomId"] for e in data["entries"]], ["room-b", "room-a"])
        self.assertIn("그동안 다른 얘기 하셔도 돼요", data["cardHtml"])
        self.assertIn("rt-inline-card", data["cardHtml"])
        self.assertNotIn("그동안 다른 얘기 하셔도 돼요", data["cardNoHintHtml"])


if __name__ == "__main__":
    unittest.main()
