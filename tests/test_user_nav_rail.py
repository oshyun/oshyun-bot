"""모바일 우측 내 질문 이동 네비게이션 바(user-nav-rail) 정적/로직 단위 테스트."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class TestUserNavRailStaticAndTokens(unittest.TestCase):
    def test_index_html_mounts_user_nav_rail_and_assets(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/css/user-nav-rail.css?v=2"', html)
        self.assertIn('src="/js/user-nav-rail.js?v=6"', html)
        self.assertIn('id="user-nav-rail"', html)
        self.assertIn('id="user-nav-tooltip"', html)
        self.assertIn('id="user-nav-track"', html)

    def test_css_uses_light_emerald_tokens_and_precision_mode(self):
        css = (STATIC_DIR / "css" / "user-nav-rail.css").read_text(encoding="utf-8")
        for token in (
            "var(--bg-subtle)",
            "var(--bg-elevated)",
            "var(--border)",
            "var(--accent)",
            "var(--accent-strong)",
            "var(--accent-soft)",
            "var(--accent-text)",
            "var(--text-2)",
        ):
            self.assertIn(token, css)
        self.assertIn("body.kb-open .user-nav-rail", css)
        self.assertIn(".user-nav-rail.is-input-focused", css)
        self.assertIn(".composer:focus-within", css)
        self.assertIn("touch-action: none", css)
        self.assertIn('[data-dist="0"]', css)
        self.assertIn(".user-nav-rail.is-visible.is-awake", css)
        self.assertIn(".user-nav-rail.is-precision .user-nav-track", css)
        self.assertIn(".user-nav-tooltip-mode", css)
        self.assertIn("min-width: 48px", css)

    def test_hooks_wired_in_messages_modules(self):
        turns_js = (STATIC_DIR / "js" / "messages-turns.js").read_text(encoding="utf-8")
        actions_js = (STATIC_DIR / "js" / "messages-actions.js").read_text(encoding="utf-8")
        self.assertIn("refreshUserNavRail()", turns_js)
        self.assertIn("syncUserNavActiveFromScroll()", actions_js)


class TestUserNavRailJsBehavior(unittest.TestCase):
    def test_rail_visibility_idle_hide_precision_and_auto_expand(self):
        js_path = STATIC_DIR / "js" / "user-nav-rail.js"
        node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync(process.argv[1], 'utf8');

function makeClassList(initial = []) {
  const s = new Set(initial);
  return {
    add: (...args) => args.forEach(a => s.add(a)),
    remove: (...args) => args.forEach(a => s.delete(a)),
    toggle: (a, force) => {
      if (force === undefined) {
        if (s.has(a)) { s.delete(a); return false; }
        s.add(a); return true;
      }
      if (force) s.add(a); else s.delete(a);
      return Boolean(force);
    },
    contains: (a) => s.has(a),
  };
}

function makeTick() {
  const attrs = {};
  return {
    className: '',
    style: {},
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => attrs[k] ?? null,
    getBoundingClientRect: () => ({ top: 100, height: 4 }),
  };
}

const ticks = [];
const track = {
  children: ticks,
  appendChild: (frag) => {
    (frag.children || [frag]).forEach(c => ticks.push(c));
  },
  querySelectorAll: () => ticks,
  getBoundingClientRect: () => ({ top: 100, height: 100 }),
};
Object.defineProperty(track, 'innerHTML', {
  get: () => '',
  set: () => { ticks.length = 0; },
});

const tooltip = {
  innerHTML: '',
  style: {},
  classList: makeClassList(),
};

const listeners = {};
const rail = {
  hidden: true,
  classList: makeClassList(),
  addEventListener: (ev, fn) => { listeners[ev] = fn; },
  getBoundingClientRect: () => ({ top: 100, height: 100 }),
};

let userNodes = [];
let scrollCalls = [];
const container = {
  scrollTop: 0,
  scrollHeight: 1000,
  clientHeight: 400,
  querySelectorAll: (sel) => (sel === '.msg.user' ? userNodes : []),
  getBoundingClientRect: () => ({ top: 0, height: 400 }),
  scrollTo: (opts) => { scrollCalls.push(opts); },
};

const collapsedTurn = {
  classList: makeClassList(['chat-turn-container', 'is-collapsed']),
  getAttribute: (k) => (k === 'data-turn-id' ? 'turn-1' : null),
  querySelector: () => null,
};

let timers = [];
let expandedTurnId = null;
const sandbox = {
  console,
  setTimeout: (fn) => { timers.push(fn); return timers.length; },
  clearTimeout: () => {},
  escapeHtml: (s) => String(s),
  isAutoScrollPinned: true,
  isProgrammaticScroll: false,
  getCurrentRoom: () => ({ id: 'room-1' }),
  setTurnCollapsed: (_rid, tid, val) => { if (!val) expandedTurnId = tid; },
  updateScrollBottomButton: () => {},
  document: {
    readyState: 'complete',
    activeElement: null,
    addEventListener: () => {},
    createDocumentFragment: () => ({
      children: [],
      appendChild(c) { this.children.push(c); },
    }),
    createElement: () => makeTick(),
    getElementById: (id) => {
      if (id === 'user-nav-rail') return rail;
      if (id === 'user-nav-track') return track;
      if (id === 'user-nav-tooltip') return tooltip;
      if (id === 'messages-container') return container;
      return null;
    },
  },
};

vm.runInNewContext(code, sandbox);

// 1) 질문 1개일 때 숨김
userNodes = [{
  classList: makeClassList(['msg', 'user']),
  querySelector: () => ({ textContent: '첫 번째 질문' }),
  getBoundingClientRect: () => ({ top: 10, height: 40, width: 200 }),
}];
sandbox.refreshUserNavRail();
assert.strictEqual(rail.hidden, true);
assert.strictEqual(rail.classList.contains('is-visible'), false);

// 2) 질문 3개(스켈레톤 1개 제외)일 때 노출 및 축약 검증
userNodes = [
  {
    classList: makeClassList(['msg', 'user', 'skeleton-msg']),
    querySelector: () => ({ textContent: '스켈레톤' }),
    getBoundingClientRect: () => ({ top: 0, height: 40, width: 200 }),
  },
  {
    classList: makeClassList(['msg', 'user']),
    querySelector: () => ({ textContent: '아주 긴 질문 텍스트가 여기에 들어가서 최대 길이를 초과하는지 확인합니다' }),
    getBoundingClientRect: () => ({ top: 120, height: 40, width: 200 }),
    closest: () => collapsedTurn,
  },
  {
    classList: makeClassList(['msg', 'user']),
    querySelector: () => ({ textContent: '두 번째 질문' }),
    getBoundingClientRect: () => ({ top: 320, height: 40, width: 200 }),
  },
  {
    classList: makeClassList(['msg', 'user']),
    querySelector: () => ({ textContent: '세 번째 질문' }),
    getBoundingClientRect: () => ({ top: 580, height: 40, width: 200 }),
  },
];
sandbox.refreshUserNavRail();
assert.strictEqual(rail.hidden, false);
assert.strictEqual(rail.classList.contains('is-visible'), true);
assert.strictEqual(ticks.length, 3);
assert.strictEqual(ticks[0].getAttribute('data-dist'), '0');
assert.strictEqual(ticks[1].getAttribute('data-dist'), '1');
assert.strictEqual(ticks[2].getAttribute('data-dist'), '2');
assert.ok(ticks[0].getAttribute('title').endsWith('…'));

// 3) 스크롤 시 is-awake 활성화, 유휴 타이머 실행 시 자동 숨김
sandbox.syncUserNavActiveFromScroll();
assert.strictEqual(rail.classList.contains('is-awake'), true);
const lastTimer = timers.pop();
if (lastTimer) lastTimer();
assert.strictEqual(rail.classList.contains('is-awake'), false);

// 4) 드래그/탭 Y좌표 → 스냅 인덱스 변환 및 정밀 모드 감도 검증
assert.strictEqual(sandbox.calcUserNavIndexFromY(80, { top: 100, height: 100 }, 3), 0);
assert.strictEqual(sandbox.calcUserNavIndexFromY(150, { top: 100, height: 100 }, 3), 1);
assert.strictEqual(sandbox.calcUserNavIndexFromY(240, { top: 100, height: 100 }, 3), 2);
assert.strictEqual(sandbox.calcUserNavPrecisionIndex(1, 10, 100, 5, 0.25), 1);
assert.strictEqual(sandbox.calcUserNavPrecisionIndex(1, 100, 100, 5, 0.25), 2);
assert.strictEqual(sandbox.calcUserNavPrecisionIndex(1, -100, 100, 5, 0.25), 0);
assert.strictEqual(sandbox.calcUserNavPrecisionIndex(4, 200, 100, 5, 0.25), 4);

// 5) 왼쪽으로 당기면 정밀 모드 진입 + 툴팁 '정밀' 배지 표시 + 해제
const noopEv = { preventDefault() {}, stopPropagation() {} };
listeners.pointerdown({ ...noopEv, pointerId: 1, button: 0, clientX: 300, clientY: 150 });
assert.strictEqual(rail.classList.contains('is-scrubbing'), true);
assert.strictEqual(rail.classList.contains('is-precision'), false);

listeners.pointermove({ ...noopEv, pointerId: 1, clientX: 250, clientY: 150 });
assert.strictEqual(rail.classList.contains('is-precision'), true);
assert.ok(tooltip.innerHTML.includes('정밀'));

listeners.pointerup({ ...noopEv, pointerId: 1, clientX: 250, clientY: 150 });
assert.strictEqual(rail.classList.contains('is-precision'), false);
assert.strictEqual(rail.classList.contains('is-scrubbing'), false);

// 6) 접힌 턴 안의 질문으로 이동 시 자동 펼침 + 툴팁 + 스크롤
const ok = sandbox.scrollToUserNavIndex(0, { smooth: true });
assert.strictEqual(ok, true);
assert.strictEqual(expandedTurnId, 'turn-1');
assert.strictEqual(collapsedTurn.classList.contains('is-collapsed'), false);
assert.strictEqual(tooltip.classList.contains('show'), true);
assert.ok(tooltip.innerHTML.includes('1/3'));
assert.strictEqual(scrollCalls.length, 1);
assert.strictEqual(scrollCalls[0].behavior, 'smooth');
assert.strictEqual(sandbox.isAutoScrollPinned, false);

// 7) 스크롤 바닥 도달 시 마지막 질문 활성
container.scrollTop = 600;
assert.strictEqual(sandbox.getActiveUserNavIndex(container), 2);
"""
        res = subprocess.run(
            ["node", "-e", node_script, str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"node test failed:\n{res.stdout}\n{res.stderr}")

    def test_programmatic_jump_prevents_scroll_rollback(self):
        actions_path = STATIC_DIR / "js" / "messages-actions.js"
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const container = {
  scrollHeight: 1000,
  clientHeight: 400,
  scrollTop: 600,
  _listeners: {},
  addEventListener(type, fn) { this._listeners[type] = fn; },
  scrollTo(opts) { if (opts && typeof opts.top === 'number') this.scrollTop = opts.top; },
};
const btn = { classList: { toggle() {} } };
let nowMs = 1000;
const timers = new Map();
let timerId = 1;

const sandbox = {
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Date: { now: () => nowMs },
  setTimeout: (fn) => { const id = timerId++; timers.set(id, fn); return id; },
  clearTimeout: (id) => { timers.delete(id); },
  document: {
    getElementById(id) {
      if (id === 'messages-container') return container;
      if (id === 'btn-scroll-bottom') return btn;
      return null;
    },
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

// 1) 바닥 고정 상태에서 지연 보정 타이머 예약 후 점프 시작 -> 재고정 방지 및 타이머 취소
sandbox.scrollToBottom(false, true);
assert.strictEqual(timers.size, 1);
sandbox.beginProgrammaticScrollJump(1800);
assert.strictEqual(timers.size, 1); // 이전 retry 타이머 취소되고 점프 가드 타이머 1개만 유지
assert.strictEqual(vm.runInContext('isAutoScrollPinned', sandbox), false);
assert.strictEqual(vm.runInContext('isProgrammaticScroll', sandbox), true);

// 2) smooth scroll 초반 바닥 35px 이내에서 1~2px씩 연속 스크롤되어도 isAutoScrollPinned가 true로 돌아가지 않음
container.scrollTop = 599;
sandbox.onMessagesScroll();
container.scrollTop = 598;
sandbox.onMessagesScroll();
container.scrollTop = 590;
sandbox.onMessagesScroll();
assert.strictEqual(vm.runInContext('isAutoScrollPinned', sandbox), false);

// 3) ResizeObserver/스트리밍 등에서 scrollToBottomIfNear() 호출해도 바닥으로 롤백되지 않음
sandbox.scrollToBottomIfNear(false, false);
assert.strictEqual(container.scrollTop, 590);

// 4) 가드 만료(1800ms+) 후에도 비하향(정지/미세상향) 스크롤 이벤트로는 재고정되지 않음
nowMs += 1900;
for (const fn of Array.from(timers.values())) fn();
timers.clear();
container.scrollTop = 590;
sandbox.onMessagesScroll();
assert.strictEqual(vm.runInContext('isAutoScrollPinned', sandbox), false);
container.scrollTop = 589;
sandbox.onMessagesScroll();
assert.strictEqual(vm.runInContext('isAutoScrollPinned', sandbox), false);

// 5) 명시적으로 아래로 스크롤해 바닥 35px 이내 도달 시에만 정상 재고정
container.scrollTop = 598;
sandbox.onMessagesScroll();
assert.strictEqual(vm.runInContext('isAutoScrollPinned', sandbox), true);
"""
        res = subprocess.run(
            ["node", "-e", node_script, str(actions_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"node test failed:\n{res.stdout}\n{res.stderr}")

    def test_popstate_same_room_does_not_reselect_or_rollback(self):
        init_js = (STATIC_DIR / "js" / "init.js").read_text(encoding="utf-8")
        self.assertIn("targetRoomId !== currentRoomId", init_js)
        self.assertIn("scrollRestoration = 'manual'", init_js)


if __name__ == "__main__":
    unittest.main()
