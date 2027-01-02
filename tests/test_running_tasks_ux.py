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
        self.assertNotIn(".rt-inline-hint", css)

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
        self.assertIn("rt-inline-card", data["cardHtml"])
        self.assertNotIn("그동안 다른 얘기 하셔도 돼요", data["cardHtml"])
        self.assertNotIn("rt-inline-hint", data["cardHtml"])
        self.assertNotIn("그동안 다른 얘기 하셔도 돼요", data["cardNoHintHtml"])

    def test_thread_sheet_drag_css_and_gesture_conflict_guards(self):
        with open(self.css_path, "r", encoding="utf-8") as f:
            css = f.read()
        for token in (
            "#thread-slide-panel.is-fullscreen",
            "#thread-slide-panel.is-dragging",
            "touch-action: none;",
            "env(safe-area-inset-top",
            "min-height: 0;",
        ):
            self.assertIn(token, css)
        self.assertNotIn("min-height: var(--app-height, 100dvh);", css)

        gestures_path = os.path.join(self.static_dir, "js", "gestures.js")
        with open(gestures_path, "r", encoding="utf-8") as f:
            gestures_code = f.read()
        self.assertIn(".rt-sheet-handle-wrap", gestures_code)
        self.assertIn("threadPanel.classList.contains('is-dragging')", gestures_code)

    def test_thread_sheet_drag_gesture_runtime_in_node(self):
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');

function createClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    toArray: () => Array.from(set),
  };
}

function createEl(id, classes = [], opts = {}) {
  const listeners = {};
  const el = {
    id,
    nodeType: 1,
    dataset: {},
    style: {},
    classList: createClassList(classes),
    parentElement: opts.parent || null,
    scrollTop: opts.scrollTop || 0,
    scrollHeight: opts.scrollHeight || 400,
    clientHeight: opts.clientHeight || 400,
    _rectHeight: opts.rectHeight || 680,
    getBoundingClientRect: () => ({ height: el._rectHeight }),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    dispatch: (type, ev) => { (listeners[type] || []).forEach(fn => fn(ev)); },
    closest: (sel) => {
      const parts = sel.split(',').map(s => s.trim());
      let cur = el;
      while (cur) {
        for (const p of parts) {
          if (p.startsWith('#') && cur.id === p.slice(1)) return cur;
          if (p.startsWith('.') && cur.classList.contains(p.slice(1))) return cur;
        }
        cur = cur.parentElement;
      }
      return null;
    },
    querySelector: (sel) => opts.children && opts.children[sel] || null,
  };
  return el;
}

const panel = createEl('thread-slide-panel', ['thread-sidebar', 'open'], { rectHeight: 680 });
const handle = createEl('handle', ['rt-sheet-handle-wrap'], { parent: panel });
const body = createEl('thread-panel-body', ['thread-sidebar-body'], { parent: panel, scrollTop: 0, scrollHeight: 1200, clientHeight: 500 });
const bodyChild = createEl('body-child', ['rt-now-card'], { parent: body, scrollHeight: 100, clientHeight: 100 });
panel.querySelector = (sel) => sel === '.rt-sheet-handle-wrap' ? handle : null;

const windowListeners = {};
const fakeWindow = {
  innerWidth: 390,
  innerHeight: 844,
  addEventListener: (type, fn) => { (windowListeners[type] = windowListeners[type] || []).push(fn); },
};
const fakeDocument = {
  documentElement: { clientHeight: 844 },
  addEventListener: () => {},
  getElementById: (id) => ({
    'thread-slide-panel': panel,
    'thread-panel-body': body,
    'thread-drawer-backdrop': { classList: createClassList(['open']) },
  })[id] || null,
};

const sandbox = {
  console,
  Date,
  Map,
  Array,
  Number,
  String,
  Boolean,
  Object,
  Math,
  window: fakeWindow,
  document: fakeDocument,
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

// 1) 순수 함수 경계 검증
const outcomes = {
  normalDragDownClose: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: false, dy: 150, velocityY: 0.1, startHeight: 680, viewportHeight: 844 }),
  normalDragDownSnap: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: false, dy: 30, velocityY: 0.05, startHeight: 680, viewportHeight: 844 }),
  normalFlickDownClose: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: false, dy: 45, velocityY: 0.6, startHeight: 680, viewportHeight: 844 }),
  normalDragUpExpand: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: false, dy: -80, velocityY: -0.1, startHeight: 680, viewportHeight: 844 }),
  normalDragUpSnap: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: false, dy: -15, velocityY: -0.05, startHeight: 680, viewportHeight: 844 }),
  fullDragDownCollapse: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: true, dy: 80, velocityY: 0.1, startHeight: 844, viewportHeight: 844 }),
  fullDragDownDirectClose: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: true, dy: 280, velocityY: 0.1, startHeight: 844, viewportHeight: 844 }),
  fullDragDownSnap: sandbox.evaluateThreadSheetDragOutcome({ wasFullscreen: true, dy: 15, velocityY: 0.05, startHeight: 844, viewportHeight: 844 }),
};
const fullImmediateFrame = sandbox.computeThreadSheetDragFrame({ wasFullscreen: true, dy: 12, startHeight: 844, viewportHeight: 844 });

// 2) DOM 터치 시뮬레이션
sandbox.initThreadSheetDragGesture();

function swipe(target, startX, startY, endX, endY) {
  let prevented = false;
  panel.dispatch('touchstart', { touches: [{ clientX: startX, clientY: startY }], target });
  panel.dispatch('touchmove', {
    touches: [{ clientX: (startX + endX) / 2, clientY: (startY + endY) / 2 }],
    cancelable: true,
    preventDefault: () => { prevented = true; },
  });
  panel.dispatch('touchmove', {
    touches: [{ clientX: endX, clientY: endY }],
    cancelable: true,
    preventDefault: () => { prevented = true; },
  });
  const wasDragging = panel.classList.contains('is-dragging');
  panel.dispatch('touchend', {});
  return { prevented, wasDragging };
}

// 2a) 핸들 위로 드래그 -> 전체화면 확장
const upRes = swipe(handle, 195, 200, 195, 90);
const afterUpFullscreen = panel.classList.contains('is-fullscreen');
const afterUpOpen = panel.classList.contains('open');

// 2a-2) 전체화면 상태에서 핸들 6px만 아래로 당겨도 즉시 1:1 translate3d 추종
panel.dispatch('touchstart', { touches: [{ clientX: 195, clientY: 30 }], target: handle });
panel.dispatch('touchmove', {
  touches: [{ clientX: 195, clientY: 36 }],
  cancelable: true,
  preventDefault: () => {},
});
const fullSmallMoveDragging = panel.classList.contains('is-dragging');
const fullSmallMoveTransform = panel.style.transform;
panel.dispatch('touchcancel', {});

// 2b) 전체화면에서 핸들 아래로 드래그(중간) -> 일반 시트 복귀 (닫히지 않음)
const collapseRes = swipe(handle, 195, 40, 195, 130);
const afterCollapseFullscreen = panel.classList.contains('is-fullscreen');
const afterCollapseOpen = panel.classList.contains('open');

// 2c) 본문 스크롤 중(scrollTop > 0) 아래로 드래그 -> 스크롤 우선, 드래그 차단
body.scrollTop = 120;
const scrolledBodyRes = swipe(bodyChild, 195, 300, 195, 480);
const afterScrolledBodyOpen = panel.classList.contains('open');

// 2d) 본문 최상단(scrollTop === 0)에서 위로 드래그(스크롤 가능 본문) -> 스크롤 우선, 드래그 차단
body.scrollTop = 0;
const bodyUpRes = swipe(bodyChild, 195, 400, 195, 260);
const afterBodyUpFullscreen = panel.classList.contains('is-fullscreen');

// 2e) 가로 스와이프 -> 수직 시트 드래그 미발동
const horizRes = swipe(bodyChild, 100, 300, 260, 305);

// 2f) 본문 최상단(scrollTop === 0)에서 아래로 드래그 -> 시트 닫힘
const bodyDownRes = swipe(bodyChild, 195, 250, 195, 440);
const afterBodyDownOpen = panel.classList.contains('open');

process.stdout.write(JSON.stringify({
  outcomes,
  fullImmediateFrame,
  upRes,
  afterUpFullscreen,
  afterUpOpen,
  fullSmallMoveDragging,
  fullSmallMoveTransform,
  collapseRes,
  afterCollapseFullscreen,
  afterCollapseOpen,
  scrolledBodyRes,
  afterScrolledBodyOpen,
  bodyUpRes,
  afterBodyUpFullscreen,
  horizRes,
  bodyDownRes,
  afterBodyDownOpen,
}));
"""
        res = subprocess.run(
            [self.node_bin, "-e", script, self.thread_js_path],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["outcomes"]["normalDragDownClose"], "close")
        self.assertEqual(data["outcomes"]["normalDragDownSnap"], "normal")
        self.assertEqual(data["outcomes"]["normalFlickDownClose"], "close")
        self.assertEqual(data["outcomes"]["normalDragUpExpand"], "fullscreen")
        self.assertEqual(data["outcomes"]["normalDragUpSnap"], "normal")
        self.assertEqual(data["outcomes"]["fullDragDownCollapse"], "normal")
        self.assertEqual(data["outcomes"]["fullDragDownDirectClose"], "close")
        self.assertEqual(data["outcomes"]["fullDragDownSnap"], "fullscreen")
        self.assertEqual(data["fullImmediateFrame"]["transform"], "translate3d(0, 12px, 0)")

        self.assertTrue(data["upRes"]["wasDragging"])
        self.assertTrue(data["upRes"]["prevented"])
        self.assertTrue(data["afterUpFullscreen"])
        self.assertTrue(data["afterUpOpen"])
        self.assertTrue(data["fullSmallMoveDragging"])
        self.assertEqual(data["fullSmallMoveTransform"], "translate3d(0, 6px, 0)")

        self.assertTrue(data["collapseRes"]["wasDragging"])
        self.assertFalse(data["afterCollapseFullscreen"])
        self.assertTrue(data["afterCollapseOpen"])

        self.assertFalse(data["scrolledBodyRes"]["wasDragging"])
        self.assertFalse(data["scrolledBodyRes"]["prevented"])
        self.assertTrue(data["afterScrolledBodyOpen"])

        self.assertFalse(data["bodyUpRes"]["wasDragging"])
        self.assertFalse(data["afterBodyUpFullscreen"])

        self.assertFalse(data["horizRes"]["wasDragging"])

        self.assertTrue(data["bodyDownRes"]["wasDragging"])
        self.assertFalse(data["afterBodyDownOpen"])

    def test_thread_earlier_details_preserves_open_state_across_rerender(self):
        """이전 대화 N건 접이식 상태가 폴링/스트리밍 리렌더 후에도 유지되는지 검증."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node 실행 파일 없음")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');

const body = { innerHTML: '', scrollHeight: 400, scrollTop: 0, clientHeight: 400, querySelectorAll: () => [] };
const rooms = {
  'room-1': {
    id: 'room-1',
    title: '하위 작업 1',
    isRunning: true,
    messages: [
      { role: 'user', text: '이전 질문' },
      { role: 'assistant', text: '이전 답변' },
      { role: 'user', text: '현재 질문' },
    ],
  },
  'room-2': {
    id: 'room-2',
    title: '하위 작업 2',
    isRunning: true,
    messages: [
      { role: 'user', text: '다른 이전 질문' },
      { role: 'assistant', text: '다른 이전 답변' },
      { role: 'user', text: '다른 현재 질문' },
    ],
  },
};

const sandbox = {
  console, Date, Map, Array, Number, String, Boolean, Object, Math, Set,
  window: {},
  document: {
    getElementById: (id) => id === 'thread-panel-body' ? body : null,
    addEventListener: () => {},
  },
  escapeHtml: (s) => String(s || ''),
  getRoomById: (id) => rooms[id] || null,
  roomLiveStates: {
    'room-1': { isRunning: true, steps: [] },
    'room-2': { isRunning: true, steps: [] },
  },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const hasOpen = () => /<details class="thread-earlier-details"\s+open>/.test(body.innerHTML);
const hasDetails = () => /<details class="thread-earlier-details"[^>]*>/.test(body.innerHTML);

// 1) 초기 닫힘
vm.runInContext("currentThreadRoomId = 'room-1';", sandbox);
sandbox.renderThreadPanelBody();
const r1InitialHasDetails = hasDetails();
const r1InitialOpen = hasOpen();

// 2) 토글 클릭 -> preventDefault 호출 및 펼침
let prevented = false;
sandbox.toggleThreadEarlierSection({ preventDefault: () => { prevented = true; } });
const r1AfterToggleOpen = hasOpen();

// 3) 폴링/스트리밍 리렌더 반복 -> 여전히 펼침 유지
sandbox.renderThreadPanelBody();
const r1AfterRerenderOpen = hasOpen();

// 4) 다른 방으로 이동 -> room-2는 닫힘, room-1 복귀 시 다시 펼침 유지
vm.runInContext("currentThreadRoomId = 'room-2';", sandbox);
sandbox.renderThreadPanelBody();
const r2InitialOpen = hasOpen();

vm.runInContext("currentThreadRoomId = 'room-1';", sandbox);
sandbox.renderThreadPanelBody();
const r1ReturnedOpen = hasOpen();

// 5) 다시 토글 -> 닫힘 및 리렌더 후 닫힘 유지
sandbox.toggleThreadEarlierSection({ preventDefault: () => {} });
sandbox.renderThreadPanelBody();
const r1AfterCloseOpen = hasOpen();

console.log(JSON.stringify({
  r1InitialHasDetails,
  r1InitialOpen,
  prevented,
  r1AfterToggleOpen,
  r1AfterRerenderOpen,
  r2InitialOpen,
  r1ReturnedOpen,
  r1AfterCloseOpen,
}));
"""
        res = subprocess.run([node, "-e", script, self.thread_js_path], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)
        data = json.loads(res.stdout)
        self.assertTrue(data["r1InitialHasDetails"])
        self.assertFalse(data["r1InitialOpen"])
        self.assertTrue(data["prevented"])
        self.assertTrue(data["r1AfterToggleOpen"])
        self.assertTrue(data["r1AfterRerenderOpen"])
        self.assertFalse(data["r2InitialOpen"])
        self.assertTrue(data["r1ReturnedOpen"])
        self.assertFalse(data["r1AfterCloseOpen"])


if __name__ == "__main__":
    unittest.main()
