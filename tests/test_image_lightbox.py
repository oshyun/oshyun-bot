"""이미지 라이트박스 모달 히스토리/제스처 격리 및 멀티 이미지 스와이프 검증 테스트."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class TestImageLightboxStatic(unittest.TestCase):
    def test_html_markup_and_cache_bust(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="image-lightbox-modal"', html)
        self.assertIn('id="image-lightbox-viewport"', html)
        self.assertIn('id="image-lightbox-track"', html)
        self.assertIn('id="image-lightbox-counter"', html)
        self.assertIn('id="image-lightbox-prev"', html)
        self.assertIn('id="image-lightbox-next"', html)
        self.assertIn('data-no-swipe="true"', html)

    def test_css_isolation_and_carousel_styles(self):
        css = (
            (STATIC_DIR / "css" / "chat.css").read_text(encoding="utf-8")
            + "\n"
            + (STATIC_DIR / "css" / "chat-composer.css").read_text(encoding="utf-8")
        )
        self.assertIn("body.image-lightbox-open", css)
        self.assertIn("overscroll-behavior: contain;", css)
        self.assertIn("touch-action: none;", css)
        self.assertIn(".image-lightbox-track", css)
        self.assertIn(".image-lightbox-slide", css)

    def test_gestures_isolation(self):
        gestures = (STATIC_DIR / "js" / "gestures.js").read_text(encoding="utf-8")
        self.assertNotIn(".image-lightbox.open", gestures)
        self.assertIn(".image-lightbox.active", gestures)
        self.assertIn("isImageLightboxOpen()", gestures)
        self.assertIn(".image-lightbox", gestures)

    def test_init_popstate_and_keyboard(self):
        init_js = (STATIC_DIR / "js" / "init.js").read_text(encoding="utf-8")
        self.assertIn("handleImageLightboxPopState(event)", init_js)
        self.assertIn("navigateImageLightbox(-1)", init_js)
        self.assertIn("navigateImageLightbox(1)", init_js)

    def test_messages_passes_trigger_element(self):
        messages_js = (STATIC_DIR / "js" / "messages.js").read_text(encoding="utf-8")
        self.assertIn("openImageLightbox('${escapeHtml(fileUrl)}', this)", messages_js)


class TestImageLightboxBehavior(unittest.TestCase):
    def test_history_and_carousel_behavior_via_node(self):
        composer_js = (STATIC_DIR / "js" / "composer.js").read_text(encoding="utf-8")
        # Lightbox 블록만 추출하여 Node VM에서 모의 DOM으로 동작 검증
        start_marker = "const _lightboxState = {"
        end_marker = "async function uploadPendingAttachments()"
        self.assertIn(start_marker, composer_js)
        self.assertIn(end_marker, composer_js)
        lightbox_code = composer_js.split(start_marker, 1)[1].split(end_marker, 1)[0]
        lightbox_code = start_marker + lightbox_code

        harness = r"""
const assert = require('assert');
function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...c) => c.forEach(x => set.add(x)),
    remove: (...c) => c.forEach(x => set.delete(x)),
    contains: (c) => set.has(c),
  };
}
function makeEl(id, tagName = 'DIV') {
  const listeners = {};
  return {
    id,
    tagName,
    style: {},
    classList: makeClassList(),
    innerHTML: '',
    textContent: '',
    disabled: false,
    clientWidth: 400,
    offsetWidth: 400,
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    dispatch: (ev, payload) => {
      for (const fn of (listeners[ev] || [])) fn(payload);
    },
  };
}
const modal = makeEl('image-lightbox-modal');
const viewport = makeEl('image-lightbox-viewport');
const track = makeEl('image-lightbox-track');
const counter = makeEl('image-lightbox-counter');
const prevBtn = makeEl('image-lightbox-prev', 'BUTTON');
const nextBtn = makeEl('image-lightbox-next', 'BUTTON');
const els = {
  'image-lightbox-modal': modal,
  'image-lightbox-viewport': viewport,
  'image-lightbox-track': track,
  'image-lightbox-counter': counter,
  'image-lightbox-prev': prevBtn,
  'image-lightbox-next': nextBtn,
};
let backCount = 0;
let pushCount = 0;
let replaceCount = 0;
const historyStack = [{ roomId: 'r1' }];
global.window = {
  innerWidth: 400,
  location: { href: 'https://example.com/?room=r1' },
  history: {
    get state() { return historyStack[historyStack.length - 1]; },
    pushState(st) { pushCount++; historyStack.push(st); },
    replaceState(st) { replaceCount++; historyStack[historyStack.length - 1] = st; },
    back() {
      backCount++;
      if (historyStack.length > 1) historyStack.pop();
    },
  },
};
global.document = {
  body: { classList: makeClassList() },
  activeElement: { blur() {} },
  getElementById: (id) => els[id] || null,
};
global.escapeHtml = (s) => String(s || '');
""" + lightbox_code + r"""

// 1. 단일 이미지 오픈 -> 히스토리 푸시 & 카운터 숨김
openImageLightbox('/api/attachments/a.png');
assert.strictEqual(isImageLightboxOpen(), true);
assert.strictEqual(pushCount, 1);
assert.strictEqual(window.history.state.imageLightbox, true);
assert.strictEqual(document.body.classList.contains('image-lightbox-open'), true);
assert.strictEqual(counter.style.display, 'none');

// 2. UI 닫기 -> 즉시 DOM 닫히고 history.back() 1회 호출, 이후 popstate 소비
closeImageLightbox();
assert.strictEqual(isImageLightboxOpen(), false);
assert.strictEqual(backCount, 1);
assert.strictEqual(handleImageLightboxPopState(), true);
assert.strictEqual(handleImageLightboxPopState(), false);

// 3. 브라우저 뒤로가기로 닫기 -> history.back() 추가 호출 없이 닫힘
openImageLightbox('/api/attachments/b.png');
assert.strictEqual(isImageLightboxOpen(), true);
const prevBack = backCount;
assert.strictEqual(handleImageLightboxPopState(), true);
assert.strictEqual(isImageLightboxOpen(), false);
assert.strictEqual(backCount, prevBack);

// 4. 멀티 이미지(3장) 그룹 오픈 & 내비게이션 & 스와이프
const img1 = { tagName: 'IMG', getAttribute: (k) => k === 'src' ? '/1.png' : 'img1', dataset: {} };
const img2 = { tagName: 'IMG', getAttribute: (k) => k === 'src' ? '/2.png' : 'img2', dataset: {} };
const img3 = { tagName: 'IMG', getAttribute: (k) => k === 'src' ? '/3.png' : 'img3', dataset: {} };
const groupEl = { querySelectorAll: () => [img1, img2, img3] };
const triggerEl = {
  nodeType: 1,
  tagName: 'DIV',
  closest: () => groupEl,
  querySelector: () => img2,
};
openImageLightbox('/2.png', triggerEl);
assert.strictEqual(counter.style.display, 'block');
assert.strictEqual(counter.textContent, '2 / 3');
assert.strictEqual(track.style.transform, 'translate3d(-100%, 0, 0)');

navigateImageLightbox(1);
assert.strictEqual(counter.textContent, '3 / 3');
assert.strictEqual(nextBtn.disabled, true);
assert.strictEqual(prevBtn.disabled, false);

// 왼쪽으로 오른쪽(이전 이미지) 스와이프 시뮬레이션
viewport.dispatch('touchstart', { touches: [{ clientX: 100, clientY: 200 }] });
viewport.dispatch('touchmove', { touches: [{ clientX: 240, clientY: 204 }], cancelable: true, preventDefault() {} });
viewport.dispatch('touchend', {});
assert.strictEqual(counter.textContent, '2 / 3');

// 모달 터치 이벤트 전파 차단 확인 (touchstart + touchmove)
let stopped = false;
modal.dispatch('touchstart', { stopPropagation() { stopped = true; } });
assert.strictEqual(stopped, true);
let moveStopped = false;
modal.dispatch('touchmove', { stopPropagation() { moveStopped = true; } });
assert.strictEqual(moveStopped, true);

// 스와이프 직후 합성 click 백드롭 오작동 닫힘 방지 확인 + 카운터 클릭 시 유지
onImageLightboxBackdropClick({ target: { tagName: 'DIV', closest: () => null } });
assert.strictEqual(isImageLightboxOpen(), true);

onImageLightboxBackdropClick({ target: { tagName: 'DIV', closest: (sel) => sel.includes('.image-lightbox-counter') ? counter : null } });
assert.strictEqual(isImageLightboxOpen(), true);

// 외부 방 전환 시 비동기 history.back() 없이 깔끔히 DOM 정리
const backBeforeNav = backCount;
const hadPushed = dismissImageLightboxForNavigation();
assert.strictEqual(hadPushed, true);
assert.strictEqual(isImageLightboxOpen(), false);
assert.strictEqual(backCount, backBeforeNav);

// 닫힌 상태에서 Dead imageLightbox 히스토리 엔트리가 popstate로 오면 imageLightbox 플래그만 정리하고 false 반환
const prevReplace = replaceCount;
assert.strictEqual(handleImageLightboxPopState({ state: { roomId: 'r1', imageLightbox: true } }), false);
assert.strictEqual(replaceCount, prevReplace + 1);
assert.strictEqual(window.history.state.imageLightbox, false);

closeImageLightbox();
console.log(JSON.stringify({ ok: true }));
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        data = json.loads(proc.stdout.strip())
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
