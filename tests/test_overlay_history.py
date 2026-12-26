"""통합 오버레이 & 브라우저 히스토리(popstate) 스택 매니저 검증 테스트."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class TestOverlayHistoryStaticWiring(unittest.TestCase):
    def test_all_overlays_wired_to_manager(self):
        expected_registrations = {
            "rooms-ui.js": [
                "OverlayHistoryManager.dismissAllForNavigation()",
            ],
            "room-config-bar.js": [
                "OverlayHistoryManager.open('popover-room-config'",
            ],
            "topbar-customizer.js": [
                "OverlayHistoryManager.open('popover-topbar-overflow'",
                "OverlayHistoryManager.open('popover-topbar-customizer'",
            ],
            "thread-panel.js": [
                "OverlayHistoryManager.open('thread-panel'",
                "OverlayHistoryManager.close('thread-panel'",
            ],
            "pwa-shortcut-modal.js": [
                "OverlayHistoryManager.open('modal-room-shortcut'",
                "OverlayHistoryManager.close('modal-room-shortcut'",
            ],
            "rooms-history.js": [
                "OverlayHistoryManager.open('modal-confirm'",
                "OverlayHistoryManager.close('modal-confirm'",
            ],
            "rooms-selection.js": [
                "OverlayHistoryManager.open('modal-rename-room'",
                "OverlayHistoryManager.close('modal-rename-room'",
                "OverlayHistoryManager.open(resolvedId",
                "OverlayHistoryManager.close(resolvedId",
            ],
            "vault.js": [
                "OverlayHistoryManager.open('note-viewer'",
                "OverlayHistoryManager.close('note-viewer'",
            ],
            "gestures.js": [
                "OverlayHistoryManager.open('room-drawer'",
                "OverlayHistoryManager.close('room-drawer'",
            ],
            "master-memory.js": [
                "OverlayHistoryManager.open('master-sidebar'",
                "OverlayHistoryManager.close('master-sidebar'",
                "OverlayHistoryManager.open('view:' + viewName",
                "OverlayHistoryManager.close('view:' + prevView",
            ],
            "agent-config-modal.js": [
                "OverlayHistoryManager.open('modal-agent-config'",
                "OverlayHistoryManager.close('modal-agent-config'",
            ],
            "prompts-center.js": [
                "OverlayHistoryManager.open('modal-prompts-center'",
                "OverlayHistoryManager.close('modal-prompts-center'",
            ],
            "automation.js": [
                "OverlayHistoryManager.open('auto-edit-modal'",
                "OverlayHistoryManager.close('auto-edit-modal'",
            ],
            "image-lightbox.js": [
                "OverlayHistoryManager.open('image-lightbox'",
                "OverlayHistoryManager.close('image-lightbox'",
            ],
            "init.js": [
                "OverlayHistoryManager.handlePopState(event)",
                "OverlayHistoryManager.closeTop()",
            ],
        }
        for filename, snippets in expected_registrations.items():
            content = (STATIC_DIR / "js" / filename).read_text(encoding="utf-8")
            for snippet in snippets:
                self.assertIn(snippet, content, f"{filename}에 {snippet!r} 누락")


class TestOverlayHistoryBehavior(unittest.TestCase):
    def test_overlay_history_manager_via_node(self):
        core_js = (STATIC_DIR / "js" / "core.js").read_text(encoding="utf-8")
        start_marker = "const OverlayHistoryManager = (() => {"
        end_marker = "function updatePwaManifestForRoom("
        self.assertIn(start_marker, core_js)
        self.assertIn(end_marker, core_js)
        manager_and_sync_code = core_js.split(start_marker, 1)[1].split(end_marker, 1)[0]
        manager_and_sync_code = start_marker + manager_and_sync_code

        harness = r"""
const assert = require('assert');

let backCalls = 0;
let goCalls = [];
let pushCalls = 0;
let replaceCalls = 0;
const historyStack = [{ roomId: 'r1' }];
let historyCursor = 0;
let autoDispatchPopState = false;

function currentEntry() {
  return historyStack[historyCursor];
}

global.window = {
  location: {
    href: 'https://example.com/?room=r1',
    pathname: '/',
    search: '?room=r1',
  },
  history: {
    get state() { return currentEntry(); },
    pushState(st, _t, url) {
      pushCalls++;
      historyStack.splice(historyCursor + 1);
      historyStack.push(st);
      historyCursor = historyStack.length - 1;
      if (url) {
        global.window.location.href = url.startsWith('http') ? url : 'https://example.com/' + url.replace(/^\//, '');
        const qIdx = global.window.location.href.indexOf('?');
        global.window.location.search = qIdx >= 0 ? global.window.location.href.slice(qIdx) : '';
      }
    },
    replaceState(st, _t, url) {
      replaceCalls++;
      historyStack[historyCursor] = st;
      if (url) {
        global.window.location.href = url.startsWith('http') ? url : 'https://example.com/' + url.replace(/^\//, '');
        const qIdx = global.window.location.href.indexOf('?');
        global.window.location.search = qIdx >= 0 ? global.window.location.href.slice(qIdx) : '';
      }
    },
    back() {
      backCalls++;
      if (historyCursor > 0) {
        historyCursor--;
      }
      if (autoDispatchPopState) {
        const st = currentEntry();
        OverlayHistoryManager.handlePopState({ state: st });
      }
    },
    go(delta) {
      goCalls.push(delta);
      historyCursor = Math.max(0, Math.min(historyStack.length - 1, historyCursor + delta));
    },
  },
};

function buildRoomHistoryUrl(roomId) {
  return 'https://example.com/?room=' + encodeURIComponent(roomId);
}

""" + manager_and_sync_code + r"""

// 1. 스레드 패널 열기 -> 뒤로가기(popstate) 시 스레드만 닫힘
let threadOpen = false;
OverlayHistoryManager.open('thread-panel', {
  close: () => { threadOpen = false; },
});
threadOpen = true;
assert.strictEqual(pushCalls, 1);
assert.strictEqual(historyStack.length, 2);
assert.strictEqual(OverlayHistoryManager.hasOpen('thread-panel'), true);

// 브라우저 뒤로가기 시뮬레이션
historyCursor--;
const consumed1 = OverlayHistoryManager.handlePopState({ state: currentEntry() });
assert.strictEqual(consumed1, true);
assert.strictEqual(threadOpen, false);
assert.strictEqual(OverlayHistoryManager.hasOpen(), false);
assert.strictEqual(backCalls, 0);

// 2. X/바깥 클릭으로 닫기 -> DOM 즉시 닫고 history.back() 1회 호출 후 popstate 소비
autoDispatchPopState = true;
threadOpen = true;
OverlayHistoryManager.open('thread-panel', {
  close: () => { threadOpen = false; },
});
assert.strictEqual(OverlayHistoryManager.hasOpen('thread-panel'), true);
const prevBack = backCalls;
threadOpen = false;
OverlayHistoryManager.close('thread-panel', { fromHistory: false });
assert.strictEqual(backCalls, prevBack + 1);
assert.strictEqual(OverlayHistoryManager.hasOpen(), false);
assert.strictEqual(OverlayHistoryManager.getPendingBackCount(), 0);

// 3. 중첩 오버레이: 스레드 패널 -> 이미지 뷰어 -> 1차 뒤로가기는 이미지 뷰어만, 2차 뒤로가기는 스레드 패널 닫기
autoDispatchPopState = false;
threadOpen = true;
let lightboxOpen = false;
OverlayHistoryManager.open('thread-panel', {
  close: () => { threadOpen = false; },
});
lightboxOpen = true;
OverlayHistoryManager.open('image-lightbox', {
  close: () => { lightboxOpen = false; },
});
assert.deepStrictEqual(OverlayHistoryManager.getStack(), ['thread-panel', 'image-lightbox']);

// 1차 뒤로가기
historyCursor--;
assert.strictEqual(OverlayHistoryManager.handlePopState({ state: currentEntry() }), true);
assert.strictEqual(lightboxOpen, false);
assert.strictEqual(threadOpen, true);
assert.deepStrictEqual(OverlayHistoryManager.getStack(), ['thread-panel']);

// 2차 뒤로가기
historyCursor--;
assert.strictEqual(OverlayHistoryManager.handlePopState({ state: currentEntry() }), true);
assert.strictEqual(threadOpen, false);
assert.deepStrictEqual(OverlayHistoryManager.getStack(), []);

// 4. 상호 배타 교체: 사이드바 드로어 닫고(skipHistoryBack) 스레드 패널 열기 -> replaceState 재사용
let drawerOpen = true;
OverlayHistoryManager.open('room-drawer', {
  close: () => { drawerOpen = false; },
});
const lenBeforeReplace = historyStack.length;
const replaceBefore = replaceCalls;
drawerOpen = false;
OverlayHistoryManager.close('room-drawer', { skipHistoryBack: true });
threadOpen = true;
OverlayHistoryManager.open('thread-panel', {
  close: () => { threadOpen = false; },
});
assert.strictEqual(historyStack.length, lenBeforeReplace);
assert.strictEqual(replaceCalls, replaceBefore + 1);
assert.deepStrictEqual(OverlayHistoryManager.getStack(), ['thread-panel']);

// 정리
historyCursor--;
OverlayHistoryManager.handlePopState({ state: currentEntry() });
assert.strictEqual(threadOpen, false);

// 5. 비동기 history.back() 진행 중 방 이동(syncRoomHistory) 레이스 방지 검증
let modalOpen = true;
OverlayHistoryManager.open('modal-confirm', {
  close: () => { modalOpen = false; },
});
const stackLenBeforeAsyncBack = historyStack.length;
modalOpen = false;
OverlayHistoryManager.close('modal-confirm', { fromHistory: false });
// 아직 popstate가 도착하지 않은 상태에서 즉시 syncRoomHistory('r2', 'push') 호출
assert.strictEqual(OverlayHistoryManager.getPendingBackCount(), 1);
syncRoomHistory('r2', 'push');
// 아직 pushState가 실행되지 않고 대기 중이어야 함
assert.strictEqual(currentEntry().roomId, 'r1');

// 이제 브라우저가 비동기 popstate 전달
OverlayHistoryManager.handlePopState({ state: currentEntry() });
assert.strictEqual(OverlayHistoryManager.getPendingBackCount(), 0);
assert.strictEqual(currentEntry().roomId, 'r2');
assert.strictEqual(historyStack.length, stackLenBeforeAsyncBack);

// 6. 다중 오버레이 상태에서 dismissAllForNavigation + syncRoomHistory('r3', 'replace')
let viewSettingsOpen = true;
let agentModalOpen = true;
OverlayHistoryManager.open('view:settings', {
  close: () => { viewSettingsOpen = false; },
});
OverlayHistoryManager.open('modal-agent-config', {
  close: () => { agentModalOpen = false; },
});
const dismissedCount = OverlayHistoryManager.dismissAllForNavigation();
assert.strictEqual(viewSettingsOpen, false);
assert.strictEqual(agentModalOpen, false);
assert.strictEqual(dismissedCount, 1);
assert.strictEqual(goCalls.length, 0);
assert.strictEqual(OverlayHistoryManager.getPendingBackCount(), 1);
syncRoomHistory('r3', 'replace');
// 1개의 back이 끝난 뒤 replaceState가 실행되어야 함
OverlayHistoryManager.handlePopState({ state: currentEntry() });
assert.strictEqual(currentEntry().roomId, 'r3');
assert.strictEqual(currentEntry().overlayId, undefined);

// 7. 다중 단계 점프 뒤로가기 시 열려 있던 모든 레이어 정리
viewSettingsOpen = true;
agentModalOpen = true;
OverlayHistoryManager.open('view:settings', {
  close: () => { viewSettingsOpen = false; },
});
OverlayHistoryManager.open('modal-agent-config', {
  close: () => { agentModalOpen = false; },
});
// 한 번에 2단계 뒤로 점프
historyCursor -= 2;
assert.strictEqual(OverlayHistoryManager.handlePopState({ state: currentEntry() }), true);
assert.strictEqual(viewSettingsOpen, false);
assert.strictEqual(agentModalOpen, false);
assert.deepStrictEqual(OverlayHistoryManager.getStack(), []);

// 8. 닫힌 상태에서 stale overlayId가 앞으로가기로 들어오면 정리 후 false 반환
const prevRep = replaceCalls;
const handledStale = OverlayHistoryManager.handlePopState({
  state: { roomId: 'r3', overlayId: 'thread-panel', overlayToken: 'stale', imageLightbox: true },
});
assert.strictEqual(handledStale, false);
assert.strictEqual(replaceCalls, prevRep + 1);
assert.strictEqual(currentEntry().overlayId, undefined);
assert.strictEqual(currentEntry().imageLightbox, false);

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
