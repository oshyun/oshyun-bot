"""메모리 카드 드래그/롱프레스 오버레이 정리 동작 단위 테스트."""

from pathlib import Path
import subprocess
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
MASTER_MEMORY_JS = REPO_ROOT / "src" / "bot" / "web" / "static" / "js" / "master-memory.js"


class TestMemoryDragCleanup(unittest.TestCase):
    def test_drag_overlay_cleanup_on_cancel_close_and_unmount(self):
        node_script = r"""
const assert = require('assert');
const fs = require('fs');

const src = fs.readFileSync(process.argv[1], 'utf8');
const startIdx = src.indexOf('let msbMemoryDndInitialized = false;');
assert(startIdx !== -1, 'msbMemoryDndInitialized block missing');
const endMarker = '\n// 마스터 우측 인스펙터 내용 렌더링';
const endIdx = src.indexOf(endMarker, startIdx);
assert(endIdx !== -1, 'end marker missing');
const dndCode = src.slice(startIdx, endIdx);

// 최소 DOM/이벤트 하네스
function createClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    contains: c => set.has(c),
    toggle: (c, force) => {
      const next = force === undefined ? !set.has(c) : Boolean(force);
      if (next) set.add(c); else set.delete(c);
      return next;
    },
  };
}

function createTarget() {
  const listeners = new Map();
  return {
    listeners,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, evt = {}) {
      const list = listeners.get(type) || [];
      for (const fn of list) fn({ preventDefault() {}, ...evt });
    },
  };
}

function createElement(tag, opts = {}) {
  const target = createTarget();
  const el = {
    tagName: tag.toUpperCase(),
    className: opts.className || '',
    classList: createClassList(opts.classes || []),
    dataset: { ...(opts.dataset || {}) },
    style: {},
    textContent: opts.textContent || '',
    parentNode: null,
    isConnected: true,
    children: [],
    ...target,
    appendChild(child) {
      child.parentNode = el;
      child.isConnected = el.isConnected;
      el.children.push(child);
      if (child.className === 'msb-mem-drag-ghost') ghosts.push(child);
      return child;
    },
    removeChild(child) {
      el.children = el.children.filter(c => c !== child);
      child.parentNode = null;
      child.isConnected = false;
      const gi = ghosts.indexOf(child);
      if (gi !== -1) ghosts.splice(gi, 1);
    },
    remove() {
      if (el.parentNode) el.parentNode.removeChild(el);
    },
    querySelector(sel) {
      if (sel === '.msb-mem-card-head') return { textContent: '⋮⋮ HOT 기억' };
      return null;
    },
    querySelectorAll(sel) {
      if (sel === '.msb-mem-node') return nodes;
      if (sel === '.msb-mem-card.is-dragging') {
        return card.classList.contains('is-dragging') ? [card] : [];
      }
      return [];
    },
    closest(sel) {
      if (sel === '#msb-mem-pipeline .msb-mem-node') return opts.isNode ? el : null;
      return null;
    },
    contains(other) {
      return other === el;
    },
  };
  return el;
}

const ghosts = [];
const observers = [];
const rafQueue = [];
const timers = new Map();
let nextTimerId = 1;

const sidebarParent = createElement('div');
const sidebarEl = createElement('aside', { classes: ['master-sidebar', 'open'] });
sidebarParent.appendChild(sidebarEl);

const nodeHot = createElement('button', { dataset: { tier: 'hot' }, isNode: true });
const nodeWarm = createElement('button', { dataset: { tier: 'warm' }, isNode: true });
const nodes = [nodeHot, nodeWarm];

const pipelineEl = createElement('div', { classes: ['msb-mem-pipeline'] });
const listEl = createElement('div', { classes: ['msb-mem-list'] });
const card = createElement('div', { classes: ['msb-mem-card'], dataset: { itemId: 'm1', tier: 'hot' } });
const handle = createElement('span', { classes: ['msb-mem-drag-handle'] });
card.appendChild(handle);
listEl.appendChild(card);

const windowTarget = createTarget();
const documentTarget = createTarget();
documentTarget.hidden = false;
documentTarget.body = createElement('body');
documentTarget.createElement = tag => createElement(tag);
documentTarget.elementFromPoint = () => nodeWarm;
documentTarget.getElementById = id => {
  if (id === 'msb-memory-list') return listEl;
  if (id === 'msb-mem-pipeline') return pipelineEl;
  if (id === 'master-sidebar') return sidebarEl;
  return null;
};
documentTarget.querySelectorAll = sel => {
  if (sel === '.msb-mem-drag-ghost') return [...ghosts];
  if (sel === '.msb-mem-card.is-dragging') return card.classList.contains('is-dragging') ? [card] : [];
  return [];
};

class MockMutationObserver {
  constructor(cb) {
    this.cb = cb;
    this.disconnected = false;
    this.target = null;
    observers.push(this);
  }
  observe(target, opts) {
    this.target = target;
    this.opts = opts;
  }
  disconnect() {
    this.disconnected = true;
  }
  trigger() {
    if (!this.disconnected) this.cb([]);
  }
}

const moved = [];
const sandbox = new Function(
  'window', 'document', 'navigator', 'MutationObserver',
  'requestAnimationFrame', 'setTimeout', 'clearTimeout', 'moveMasterMemoryItem',
  `${dndCode}\nreturn { initMsbMemoryDragAndDrop, cleanupMsbMemoryDrag, cleanupMsbMemoryTouchDrag };`
)(
  windowTarget,
  documentTarget,
  { vibrate() {} },
  MockMutationObserver,
  cb => { rafQueue.push(cb); return rafQueue.length; },
  (cb) => { const id = nextTimerId++; timers.set(id, cb); return id; },
  id => { timers.delete(id); },
  (itemId, toTier) => moved.push({ itemId, toTier })
);

function flushRaf() {
  while (rafQueue.length) rafQueue.shift()();
}
function flushTimers() {
  for (const [id, cb] of [...timers.entries()]) {
    timers.delete(id);
    cb();
  }
}
function startHandleTouchDrag() {
  listEl.dispatch('touchstart', {
    touches: [{ clientX: 20, clientY: 30 }],
    target: {
      closest: sel => {
        if (sel === 'button') return null;
        if (sel === '.msb-mem-card[data-item-id]') return card;
        if (sel === '.msb-mem-drag-handle') return handle;
        return null;
      },
    },
  });
  listEl.dispatch('touchmove', { touches: [{ clientX: 50, clientY: 10 }] });
}
function assertClean(label) {
  assert.strictEqual(ghosts.length, 0, `${label}: ghost should be removed`);
  assert.strictEqual(card.classList.contains('is-dragging'), false, `${label}: card is-dragging should be cleared`);
  assert.strictEqual(pipelineEl.classList.contains('is-drag-active'), false, `${label}: pipeline is-drag-active should be cleared`);
  assert.strictEqual(nodeWarm.classList.contains('drag-over'), false, `${label}: node drag-over should be cleared`);
  assert.strictEqual(nodeHot.classList.contains('is-source-tier'), false, `${label}: node is-source-tier should be cleared`);
}

sandbox.initMsbMemoryDragAndDrop();

// 1. pointercancel
startHandleTouchDrag();
assert.strictEqual(ghosts.length, 1);
assert.strictEqual(nodeWarm.classList.contains('drag-over'), true);
windowTarget.dispatch('pointercancel');
assertClean('pointercancel');

// 2. touchcancel
startHandleTouchDrag();
windowTarget.dispatch('touchcancel');
assertClean('touchcancel');

// 3. blur
startHandleTouchDrag();
windowTarget.dispatch('blur');
assertClean('blur');

// 4. visibilitychange (hidden)
startHandleTouchDrag();
documentTarget.hidden = true;
documentTarget.dispatch('visibilitychange');
assertClean('visibilitychange');
documentTarget.hidden = false;

// 5. pagehide & Escape
startHandleTouchDrag();
windowTarget.dispatch('pagehide');
assertClean('pagehide');

startHandleTouchDrag();
documentTarget.dispatch('keydown', { key: 'Escape' });
assertClean('Escape');

// 6. 멀티터치(2손가락) 전환
startHandleTouchDrag();
listEl.dispatch('touchmove', { touches: [{ clientX: 1, clientY: 2 }, { clientX: 3, clientY: 4 }] });
assertClean('multitouch');

// 7. 사이드바 닫힘(MutationObserver) 시 즉시 정리
startHandleTouchDrag();
sidebarEl.classList.remove('open');
observers.find(o => o.target === sidebarEl).trigger();
assertClean('sidebar close observer');

// 8. 롱프레스 타이머 대기 중 사이드바가 닫힌 뒤 타이머가 발화해도 ghost 미생성
sidebarEl.classList.add('open');
listEl.dispatch('touchstart', {
  touches: [{ clientX: 10, clientY: 10 }],
  target: {
    closest: sel => (sel === '.msb-mem-card[data-item-id]' ? card : null),
  },
});
sidebarEl.classList.remove('open');
flushTimers();
assertClean('late long-press timer after close');

// 9. HTML5 dragstart 직후 rAF 전에 blur가 나면 rAF 실행 시 상태가 복원되지 않음
sidebarEl.classList.add('open');
listEl.dispatch('dragstart', {
  target: { closest: sel => (sel === '.msb-mem-card[draggable="true"]' ? card : null) },
  dataTransfer: {
    effectAllowed: '',
    setData() {},
    setDragImage() {},
  },
});
windowTarget.dispatch('blur');
flushRaf();
assertClean('desktop dragstart canceled before rAF');

// 10. 사이드바 DOM 언마운트 시 정리 및 observer 해제
startHandleTouchDrag();
sidebarEl.isConnected = false;
observers.find(o => o.target === sidebarParent).trigger();
assertClean('sidebar unmount');
assert.strictEqual(observers.every(o => o.disconnected), true, 'observers should disconnect on unmount');

console.log('OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(MASTER_MEMORY_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
