"""공통 롱프레스(OshyunLongPress) 유틸리티 및 호출처 통합 검증 테스트."""

from pathlib import Path
import subprocess
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
JS_DIR = REPO_ROOT / "src" / "bot" / "web" / "static" / "js"
INDEX_HTML = REPO_ROOT / "src" / "bot" / "web" / "static" / "index.html"


class TestLongPressUx(unittest.TestCase):
    def test_index_loads_long_press_before_consumers(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        lp_idx = html.index('/js/long-press.js')
        for consumer in ('/js/master-memory-dnd.js', '/js/rooms-ui.js', '/js/messages-context-menu.js'):
            self.assertLess(lp_idx, html.index(consumer), f"long-press.js must load before {consumer}")

    def test_consumers_use_unified_long_press_controller(self):
        for fname in ('messages-context-menu.js', 'rooms-ui.js', 'master-memory-dnd.js'):
            src = (JS_DIR / fname).read_text(encoding="utf-8")
            self.assertIn("OshyunLongPress", src, f"{fname} should use OshyunLongPress")

    def test_js_syntax_valid(self):
        for fname in ('long-press.js', 'messages-actions.js', 'messages-context-menu.js', 'rooms-ui.js', 'master-memory.js', 'master-memory-dnd.js'):
            proc = subprocess.run(
                ["node", "--check", str(JS_DIR / fname)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{fname}: {proc.stderr or proc.stdout}")

    def test_long_press_controller_behavior(self):
        node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const src = fs.readFileSync(process.argv[1], 'utf8');

function createTarget() {
  const listeners = new Map();
  return {
    addEventListener(type, fn, opts) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push({ fn, opts });
    },
    dispatch(type, evt = {}) {
      for (const entry of (listeners.get(type) || [])) {
        entry.fn({ preventDefault() {}, ...evt });
      }
    },
    hasListener(type, capture) {
      return (listeners.get(type) || []).some(e => Boolean(e.opts && e.opts.capture) === Boolean(capture));
    },
  };
}

let now = 1000;
let nextId = 1;
const timers = new Map();
const vibrated = [];

const windowTarget = createTarget();
const documentTarget = createTarget();
documentTarget.hidden = false;
documentTarget.body = { classList: { contains: () => false } };
windowTarget.getSelection = () => ({ removeAllRanges() {} });

const sandbox = {
  window: windowTarget,
  document: documentTarget,
  navigator: {
    userAgent: 'iPhone',
    vibrate: ms => vibrated.push(ms),
  },
  Date: { now: () => now },
  Math,
  setTimeout: (fn, ms) => {
    const id = nextId++;
    timers.set(id, { fn, at: now + ms });
    return id;
  },
  clearTimeout: id => timers.delete(id),
};
sandbox.globalThis = sandbox;

vm.runInNewContext(src, sandbox);
const lp = windowTarget.OshyunLongPress;
assert(lp, 'OshyunLongPress should attach to window');
assert(documentTarget.hasListener('scroll', true), 'scroll listener must use capture:true');

function advance(ms) {
  now += ms;
  while (true) {
    const due = [...timers.entries()].filter(([, t]) => t.at <= now).sort((a, b) => a[1].at - b[1].at);
    if (!due.length) break;
    const [id, task] = due[0];
    timers.delete(id);
    task.fn();
  }
}

const events = [];
const ctrl = lp.createController({
  onVisualStart: () => events.push('visual_start'),
  onVisualEnd: () => events.push('visual_end'),
  onLongPress: ctx => events.push(`fire:${ctx.startX},${ctx.startY}`),
  onCancel: (_ctx, reason) => events.push(`cancel:${reason}`),
});

// 1. 정상 홀드 시 visual -> fire + haptic + suppress
ctrl.start({ clientX: 100, clientY: 200, fromMouse: false, target: {} });
advance(180);
assert.deepStrictEqual(events, ['visual_start']);
advance(270);
assert.deepStrictEqual(events, ['visual_start', 'visual_end', 'fire:100,200']);
assert.strictEqual(vibrated.length, 1);
assert.strictEqual(ctrl.shouldSuppressContextMenu(), true);
assert.strictEqual(ctrl.shouldSuppressClick(), true);
ctrl.finish();
assert.strictEqual(ctrl.shouldSuppressClick(), true);
assert.strictEqual(ctrl.consumeClickSuppression(), true);
assert.strictEqual(ctrl.shouldSuppressClick(), false);

// 2. 이동 거리 임계값 초과 시 즉시 취소
events.length = 0;
ctrl.start({ clientX: 10, clientY: 10, fromMouse: false, target: {} });
const cancelledByMove = ctrl.move(10, 20); // 10px > 9px
assert.strictEqual(cancelledByMove, true);
advance(600);
assert.deepStrictEqual(events, ['cancel:move']);

// 3. 전역 scroll(capture:true) 발생 시 진행 중 타이머 즉시 취소
events.length = 0;
ctrl.start({ clientX: 10, clientY: 10, fromMouse: false, target: {} });
documentTarget.dispatch('scroll');
advance(600);
assert.deepStrictEqual(events, ['cancel:scroll']);

// 4. blur / visibilitychange / pointercancel / touchcancel 취소
for (const [ev, run] of [
  ['blur', () => windowTarget.dispatch('blur')],
  ['visibility', () => { documentTarget.hidden = true; documentTarget.dispatch('visibilitychange'); documentTarget.hidden = false; }],
  ['pointercancel', () => windowTarget.dispatch('pointercancel')],
  ['touchcancel', () => windowTarget.dispatch('touchcancel')],
]) {
  events.length = 0;
  ctrl.start({ clientX: 10, clientY: 10, fromMouse: false, target: {} });
  run();
  advance(600);
  assert.deepStrictEqual(events, [`cancel:${ev}`], `${ev} should cancel pending long press`);
}

// 5. Android UA에서는 중복 JS 진동 생략
vibrated.length = 0;
sandbox.navigator.userAgent = 'Mozilla/5.0 (Linux; Android 14)';
ctrl.start({ clientX: 5, clientY: 5, fromMouse: false, target: {} });
advance(500);
assert.strictEqual(vibrated.length, 0, 'Android should skip duplicate JS vibration');
ctrl.finish();

// 6. 터치 직후 합성 mouse 이벤트 차단
ctrl.markTouch();
assert.strictEqual(ctrl.isRecentTouch(), true);
advance(800);
assert.strictEqual(ctrl.isRecentTouch(), false);

console.log('OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(JS_DIR / "long-press.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_bubble_long_press_opens_text_select_sheet(self):
        node_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const lpSrc = fs.readFileSync(process.argv[1], 'utf8');
const ctxSrc = fs.readFileSync(process.argv[2], 'utf8');

class FakeClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromString(str) {
    this.set = new Set(String(str || '').split(/\s+/).filter(Boolean));
  }
  add(...names) { names.forEach(n => n && this.set.add(n)); }
  remove(...names) { names.forEach(n => this.set.delete(n)); }
  contains(n) { return this.set.has(n); }
  toString() { return Array.from(this.set).join(' '); }
}

class FakeElement {
  constructor(tagName) {
    this.nodeType = 1;
    this.tagName = String(tagName || 'DIV').toUpperCase();
    this.children = [];
    this.childNodes = [];
    this.parentElement = null;
    this.attrs = {};
    this.style = {};
    this.listeners = new Map();
    this.classList = new FakeClassList(this);
    this.disabled = false;
    this._text = '';
  }
  get title() { return this.attrs.title || ''; }
  set title(v) { this.attrs.title = String(v ?? ''); }
  get className() { return this.classList.toString(); }
  set className(v) { this.classList._syncFromString(v); }
  get textContent() {
    if (this.childNodes.length) {
      return this.childNodes.map(n => n.nodeType === 3 ? n.nodeValue : n.textContent).join('');
    }
    return this._text;
  }
  set textContent(v) {
    this._text = String(v ?? '');
    this.childNodes = this._text ? [{ nodeType: 3, nodeValue: this._text, parentElement: this }] : [];
    this.children = [];
  }
  set innerHTML(v) { this._innerHTML = String(v ?? ''); }
  get innerHTML() { return this._innerHTML || ''; }
  insertAdjacentHTML(_pos, html) { this._innerHTML = (this._innerHTML || '') + html; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  appendChild(child) {
    child.parentElement = this;
    this.childNodes.push(child);
    if (child.nodeType === 1) this.children.push(child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    this.parentElement.children = this.parentElement.children.filter(c => c !== this);
    this.parentElement.childNodes = this.parentElement.childNodes.filter(c => c !== this);
    this.parentElement = null;
  }
  contains(node) {
    if (!node) return false;
    if (node === this) return true;
    for (const c of this.childNodes) {
      if (c === node) return true;
      if (c.nodeType === 1 && c.contains(node)) return true;
    }
    return false;
  }
  matches(selector) {
    return selector.split(',').map(s => s.trim()).some(part => {
      if (!part) return false;
      if (part.startsWith('.')) {
        return part.slice(1).split('.').every(cls => this.classList.contains(cls));
      }
      return this.tagName === part.toUpperCase();
    });
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.nodeType === 1 && cur.matches(selector)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (el) => {
      for (const c of el.children) {
        if (c.matches(selector)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, evt = {}) {
    const eventObj = {
      target: this,
      defaultPrevented: false,
      propagationStopped: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.propagationStopped = true; },
      ...evt,
    };
    for (const fn of (this.listeners.get(type) || [])) fn(eventObj);
    return eventObj;
  }
  click() { return this.dispatch('click'); }
  getBoundingClientRect() { return { width: 200, height: 120, left: 0, top: 0 }; }
  cloneNode() { return new FakeElement(this.tagName); }
}

let now = 1000;
let nextId = 1;
const timers = new Map();
const docListeners = new Map();
const winListeners = new Map();
const copiedTexts = [];
const overlayEvents = [];
let currentSelection = { rangeCount: 0, isCollapsed: true, anchorNode: null, focusNode: null, text: '' };

const bodyEl = new FakeElement('BODY');
const documentTarget = {
  hidden: false,
  body: bodyEl,
  createElement: tag => new FakeElement(tag),
  createRange: () => ({
    node: null,
    selectNodeContents(el) { this.node = el; },
  }),
  querySelectorAll: sel => bodyEl.querySelectorAll(sel),
  querySelector: sel => bodyEl.querySelector(sel),
  addEventListener(type, fn, opts) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push({ fn, opts });
  },
  removeEventListener(type, fn) {
    if (!docListeners.has(type)) return;
    docListeners.set(type, docListeners.get(type).filter(e => e.fn !== fn));
  },
  dispatch(type, evt = {}) {
    const eventObj = {
      defaultPrevented: false,
      propagationStopped: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.propagationStopped = true; },
      ...evt,
    };
    for (const entry of (docListeners.get(type) || [])) entry.fn(eventObj);
    return eventObj;
  },
};

const windowTarget = {
  innerWidth: 390,
  innerHeight: 844,
  addEventListener(type, fn, opts) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push({ fn, opts });
  },
  getSelection() {
    return {
      get rangeCount() { return currentSelection.rangeCount; },
      get isCollapsed() { return currentSelection.isCollapsed; },
      get anchorNode() { return currentSelection.anchorNode; },
      get focusNode() { return currentSelection.focusNode; },
      toString() { return currentSelection.text; },
      removeAllRanges() {
        currentSelection = { rangeCount: 0, isCollapsed: true, anchorNode: null, focusNode: null, text: '' };
      },
      addRange(range) {
        currentSelection = {
          rangeCount: 1,
          isCollapsed: false,
          anchorNode: range.node,
          focusNode: range.node,
          text: range.node ? range.node.textContent : '',
        };
      },
    };
  },
};

function advance(ms) {
  now += ms;
  while (true) {
    const due = [...timers.entries()].filter(([, t]) => t.at <= now).sort((a, b) => a[1].at - b[1].at);
    if (!due.length) break;
    const [id, task] = due[0];
    timers.delete(id);
    task.fn();
  }
}

const sandbox = {
  window: windowTarget,
  document: documentTarget,
  navigator: { userAgent: 'iPhone', vibrate() {} },
  Date: { now: () => now },
  Math,
  Array,
  Set,
  Number,
  String,
  Boolean,
  requestAnimationFrame: fn => fn(),
  setTimeout: (fn, ms) => {
    const id = nextId++;
    timers.set(id, { fn, at: now + ms });
    return id;
  },
  clearTimeout: id => timers.delete(id),
  copyMessageText: txt => copiedTexts.push(txt),
  getCurrentRoom: () => ({
    messages: [
      { role: 'user', text: '첫 줄 질문입니다.\n둘째 줄 핵심 키워드' },
      { role: 'assistant', text: '어시스턴트 응답 원문' },
    ],
  }),
  OverlayHistoryManager: {
    open(id, cfg) { overlayEvents.push(`open:${id}`); this._last = cfg; },
    close(id) { overlayEvents.push(`close:${id}`); },
  },
};
sandbox.globalThis = sandbox;

vm.runInNewContext(lpSrc, sandbox);
vm.runInNewContext(ctxSrc, sandbox);
sandbox.bindMessageLongPressEvents();

// 테스트용 사용자 말풍선 구성
const userMsg = new FakeElement('DIV');
userMsg.className = 'msg user';
userMsg.setAttribute('data-msg-idx', '0');
const bubble = new FakeElement('DIV');
bubble.className = 'bubble';
bubble.textContent = '접힌 미리보기';
userMsg.appendChild(bubble);

const actions = new FakeElement('DIV');
actions.className = 'msg-actions';
const copyBtn = new FakeElement('BUTTON');
copyBtn.title = '복사';
const replyBtn = new FakeElement('BUTTON');
replyBtn.title = '답장';
let replyClicked = 0;
replyBtn.addEventListener('click', () => { replyClicked++; });
actions.appendChild(copyBtn);
actions.appendChild(replyBtn);
userMsg.appendChild(actions);
bodyEl.appendChild(userMsg);

// 1. 말풍선 롱프레스 시 텍스트 선택 시트가 즉시 열리고 원문 전체가 표시됨
documentTarget.dispatch('touchstart', {
  touches: [{ clientX: 120, clientY: 240 }],
  target: bubble,
});
advance(500);
documentTarget.dispatch('touchend', {});
const overlay = bodyEl.querySelector('.msg-select-overlay');
assert(overlay, 'long-press should open .msg-select-overlay');
const selectBody = overlay.querySelector('.msg-select-body');
assert.strictEqual(selectBody.textContent, '첫 줄 질문입니다.\n둘째 줄 핵심 키워드');
assert(overlayEvents.includes('open:msg-select-sheet'));

// 2. 시트 내부에서는 selectstart / contextmenu / click이 차단되지 않음
const selEvt = documentTarget.dispatch('selectstart', { target: selectBody });
assert.strictEqual(selEvt.defaultPrevented, false, 'selectstart inside sheet must not be prevented');
const ctxEvt = documentTarget.dispatch('contextmenu', { target: selectBody });
assert.strictEqual(ctxEvt.defaultPrevented, false, 'contextmenu inside sheet must not be prevented');

// 3. 부분 텍스트 선택 시 선택 복사 버튼 활성화 및 부분 텍스트만 복사
currentSelection = {
  rangeCount: 1,
  isCollapsed: false,
  anchorNode: selectBody,
  focusNode: selectBody,
  text: '핵심 키워드',
};
documentTarget.dispatch('selectionchange');
const copySelBtn = overlay.querySelector('.msg-select-copy-sel-btn');
assert.strictEqual(copySelBtn.disabled, false);
assert.strictEqual(copySelBtn.textContent, '선택 복사 (6자)');
copySelBtn.click();
assert.deepStrictEqual(copiedTexts, ['핵심 키워드']);
assert.strictEqual(bodyEl.querySelector('.msg-select-overlay'), null, 'sheet should close after copying selection');

// 4. 다시 열어 전체 선택 + 보조 액션(답장) 동작 확인 (중복 복사 버튼은 스트립에서 제외)
sandbox.openMessageSelectSheet(userMsg);
const overlay2 = bodyEl.querySelector('.msg-select-overlay');
const chips = overlay2.querySelectorAll('.msg-select-action-chip');
assert.strictEqual(chips.length, 1, 'copy button should be deduplicated from secondary strip');
const selectAllBtn = overlay2.querySelector('.msg-select-all-btn');
selectAllBtn.click();
assert.strictEqual(overlay2.querySelector('.msg-select-copy-sel-btn').disabled, false);
chips[0].click();
assert.strictEqual(replyClicked, 1);
assert.strictEqual(bodyEl.querySelector('.msg-select-overlay'), null);

// 5. 데스크톱 우클릭 메뉴에 '텍스트 선택' 항목 포함 및 클릭 시 시트 오픈
advance(2000);
documentTarget.dispatch('contextmenu', { target: bubble, clientX: 100, clientY: 100 });
const menu = bodyEl.querySelector('.msg-context-menu');
assert(menu, 'right-click should open context menu');
const selectMenuItem = menu.querySelector('.msg-context-item.is-select-text');
assert(selectMenuItem, 'context menu should include 텍스트 선택 item');
selectMenuItem.click();
assert(bodyEl.querySelector('.msg-select-overlay'), 'clicking 텍스트 선택 should open select sheet');

// 6. Escape 키로 선택 시트 닫기 및 selectionchange 리스너 정리
documentTarget.dispatch('keydown', { key: 'Escape' });
assert.strictEqual(bodyEl.querySelector('.msg-select-overlay'), null);
assert.strictEqual((docListeners.get('selectionchange') || []).length, 0);

// 7. Text 노드(nodeType=3) 타겟 터치 롱프레스도 텍스트 선택 시트를 정상 오픈
const bubbleTextNode = bubble.childNodes[0];
assert(bubbleTextNode && bubbleTextNode.nodeType === 3);
documentTarget.dispatch('touchstart', {
  touches: [{ clientX: 120, clientY: 240 }],
  target: bubbleTextNode,
});
advance(500);
documentTarget.dispatch('touchend', {});
assert(bodyEl.querySelector('.msg-select-overlay'), 'Text node touchstart long-press should open select sheet');
documentTarget.dispatch('keydown', { key: 'Escape' });
assert.strictEqual(bodyEl.querySelector('.msg-select-overlay'), null);

// 8. Android 시스템 contextmenu가 450ms 이전(380ms)에 먼저 발화해도 텍스트 선택 시트를 오픈 (구 컨텍스트 메뉴 미노출)
advance(2000);
documentTarget.dispatch('touchstart', {
  touches: [{ clientX: 130, clientY: 250 }],
  target: bubbleTextNode,
});
advance(380);
const earlyCtxEvt = documentTarget.dispatch('contextmenu', {
  target: bubbleTextNode,
  clientX: 130,
  clientY: 250,
});
assert.strictEqual(earlyCtxEvt.defaultPrevented, true, 'early touch contextmenu must be prevented');
assert(bodyEl.querySelector('.msg-select-overlay'), 'early Android touch contextmenu must open select sheet');
assert.strictEqual(bodyEl.querySelector('.msg-context-menu'), null, 'old context menu must not open on touch long-press');
advance(200);
documentTarget.dispatch('touchend', {});
documentTarget.dispatch('keydown', { key: 'Escape' });

console.log('OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(JS_DIR / "long-press.js"), str(JS_DIR / "messages-context-menu.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_android_native_css_and_back_press_support_long_press_sheet(self):
        mobile_css = (REPO_ROOT / "src" / "bot" / "web" / "static" / "css" / "mobile-native.css").read_text(encoding="utf-8")
        notif_js = (JS_DIR / "settings-notifications.js").read_text(encoding="utf-8")
        self.assertIn("body.android-native .msg .bubble", mobile_css)
        self.assertIn("body.android-native .msg-select-body", mobile_css)
        self.assertIn("-webkit-touch-callout: none;", mobile_css)
        self.assertIn("closeMessageSelectSheet", notif_js)
