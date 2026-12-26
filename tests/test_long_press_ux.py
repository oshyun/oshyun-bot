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
