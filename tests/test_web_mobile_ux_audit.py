"""oshyun-bot 웹 앱 및 모바일 UX/UI 전수 점검 회귀 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class TestStaticHtmlAndThemeSsot(unittest.TestCase):
    def test_no_duplicate_dom_ids_in_index_html(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        dups = {k: v for k, v in Counter(ids).items() if v > 1}
        self.assertEqual(dups, {}, f"중복 DOM id 발견: {dups}")

    def test_sidebar_navigation_targets_existing_views_without_bottom_tabs(self):
        """하단 탭 의존도를 제거하고 좌측 사이드바(.sb-nav)가 모든 실제 화면을 가리킨다."""
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('<nav class="mobile-tabs"', html)
        nav = html.split('<nav class="sb-nav"', 1)[1].split("</nav>", 1)[0]
        buttons = re.findall(r"<button[^>]*>", nav)
        targets = re.findall(r'aria-controls="([^"]+)"', nav)
        self.assertEqual(targets, ["view-chat", "view-vault", "view-automation", "view-settings"])
        self.assertCountEqual(targets, re.findall(r'<section id="(view-[^"]+)"', html))
        self.assertEqual(nav.count('aria-current="page"'), 1)
        self.assertIn('aria-current="page"', buttons[0])
        self.assertIn('마스터', nav.split("</button>", 1)[0])
        self.assertEqual(nav.count('onclick="selectMobileTab(this)"'), len(targets))
        self.assertIn('id="drawer-manage" aria-expanded="false"', html)

    def test_right_sidebar_has_chat_tools_and_existing_tabs(self):
        """대화 탐색 탭과 기존 작업, 볼트, 메모리 탭은 각각 자신의 패널을 연다."""
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        tabs_block = html.split('id="msb-panel-tabs"', 1)[1].split("</div>", 1)[0]
        tabs = re.findall(r'data-panel-tab="([^"]+)"', tabs_block)
        self.assertEqual(tabs, ["chat", "workspace", "vault", "memory"])
        for tab in tabs:
            self.assertIn(f'aria-controls="msb-panel-{tab}"', tabs_block)
            self.assertIn(f'id="msb-panel-{tab}"', html)
        chat = html.split('id="msb-panel-chat"', 1)[1].split("</section>", 1)[0]
        self.assertIn("openChatSearch()", chat)
        self.assertIn('id="drawer-questions"', chat)
        self.assertIn('id="drawer-font-value"', chat)

    def test_minimum_font_size_lowered_below_12px(self):
        """UI 및 채팅방 본문 최소 폰트 사이즈가 12px 미만(9px)으로 설정 가능하다."""
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        prefs_js = (STATIC_DIR / "js" / "core-preferences.js").read_text(encoding="utf-8")
        self.assertIn("const UI_FONT_SIZE_MIN = 9;", prefs_js)
        self.assertIn("const FONT_SIZE_MIN = 9;", prefs_js)
        self.assertIn("parseSize('oshyun_ui_font_size_v1', 9, 18, 14)", html)
        self.assertIn("parseSize('oshyun_font_size_v1', 9, 22, 15)", html)
        self.assertIn('id="range-ui-font-size" class="font-size-slider" min="9"', html)
        self.assertIn('id="range-font-size" class="font-size-slider" min="9"', html)

    def test_theme_color_enforces_light_mode(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="theme-color" content="#FFFFFF">', html)
        self.assertNotIn('content="#141416"', html)

    def test_room_link_chips_and_automation_use_light_theme_contrast(self):
        chat_css = "\n".join(
            (STATIC_DIR / "css" / fname).read_text(encoding="utf-8")
            for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
        )
        for dark_only_pastel in ("#c7d2fe", "#fde68a", "#a7f3d0", "#bfdbfe"):
            self.assertNotIn(dark_only_pastel, chat_css)
        self.assertIn("env(safe-area-inset-top)", chat_css)
        self.assertIn("env(safe-area-inset-bottom)", chat_css)

        auto_css = (STATIC_DIR / "css" / "automation.css").read_text(encoding="utf-8")
        self.assertNotIn("#F87171", auto_css)
        self.assertIn("flex-wrap: wrap", auto_css)
        self.assertIn("--app-height", auto_css)

    def test_mobile_modals_and_panels_use_app_height_and_safe_area(self):
        prompts_css = (STATIC_DIR / "css" / "prompts-center.css").read_text(encoding="utf-8")
        self.assertNotIn("height: 100vh;", prompts_css)
        self.assertIn("var(--app-height, 100dvh)", prompts_css)

        views_css = (STATIC_DIR / "css" / "views-modals.css").read_text(encoding="utf-8")
        self.assertIn("max-height: var(--app-height, 100dvh)", views_css)

        resp_css = (STATIC_DIR / "css" / "responsive.css").read_text(encoding="utf-8")
        self.assertIn("body.kb-open .composer-wrap", resp_css)
        self.assertIn(".editor-bar", resp_css)
        self.assertIn(".agent-cfg-grid-2", resp_css)

        mi_css = (STATIC_DIR / "css" / "master-inspector.css").read_text(encoding="utf-8")
        self.assertIn("env(safe-area-inset-bottom)", mi_css)


class TestFrontendLogicBehavior(unittest.TestCase):
    def test_switch_view_settings_initializes_all_controls_and_topbar_descs_match(self):
        master_js = (STATIC_DIR / "js" / "master-memory.js").read_text(encoding="utf-8")
        settings_js = (STATIC_DIR / "js" / "settings.js").read_text(encoding="utf-8")
        rooms_ui_js = (STATIC_DIR / "js" / "topbar-customizer.js").read_text(encoding="utf-8")

        self.assertNotIn("closeTopbarCustomizerPopover", master_js)
        self.assertEqual(master_js.count("else if (viewName === 'settings')"), 1)

        node_script = r"""
const assert = require('assert');
const fs = require('fs');
const masterCode = fs.readFileSync(process.argv[1], 'utf8');
const settingsCode = fs.readFileSync(process.argv[2], 'utf8');
const roomsUiCode = fs.readFileSync(process.argv[3], 'utf8');

const selectTab = masterCode.match(/function selectMobileTab\(tab\)\s*\{[\s\S]*?\n\}/);
const goMaster = masterCode.match(/function goBackToMasterChat\(\)\s*\{[\s\S]*?\n\}/);
const m1 = masterCode.match(/function switchView\(viewName\)\s*\{[\s\S]*?\n\}/);
assert(m1, 'switchView missing');
const m2 = roomsUiCode.match(/const TOPBAR_ACTION_ITEMS = \[[\s\S]*?\];/);
assert(m2, 'TOPBAR_ACTION_ITEMS missing');
const m3 = settingsCode.match(/const TOPBAR_ITEM_DESCS = \{[\s\S]*?\};/);
assert(m3, 'TOPBAR_ITEM_DESCS missing');

let calls = [];
const sandboxCode = `
let currentView = 'chat';
const CORE_ROOM_ID = '__core__';
let currentRoomId = 'other';
function selectRoom(id) { calls.push(id); currentRoomId = id; }
const window = { innerWidth: 390 };
const document = {
  querySelectorAll: selector => selector.includes('.sb-nav .nav-item') ? tabs : [],
  getElementById: id => ({ id, classList: { toggle() {}, add() {}, remove() {} }, style: {} }),
  querySelector: () => null,
};
const tabs = ['chat', 'vault', 'automation', 'settings'].map(name => ({
  'aria-controls': 'view-' + name,
  getAttribute(k) { return this[k]; },
  setAttribute(k, v) { this[k] = v; },
  removeAttribute(k) { delete this[k]; },
}));
function loadAutomationData() { calls.push('loadAutomationData'); }
function closeFloatingPopoversAndMenus() { calls.push('closePopovers'); }
function cleanCurrentIfUnusedEmpty() {}
function toggleMasterSidebar() {}
function updateTopbarTitle() {}
function closeRoomDrawer() { calls.push('closeDrawer'); }
function loadStatusAndSettings() { calls.push('loadStatusAndSettings'); }
function loadGoogleAuthStatus() { calls.push('loadGoogleAuthStatus'); }
function updatePwaUi() { calls.push('updatePwaUi'); }
function updateNotificationUi() { calls.push('updateNotificationUi'); }
function updateMobileAutofocusUi() { calls.push('updateMobileAutofocusUi'); }
function updateUiFontSizeUi() { calls.push('updateUiFontSizeUi'); }
function updateFontSizeUi() { calls.push('updateFontSizeUi'); }
function updatePtrThresholdUi() { calls.push('updatePtrThresholdUi'); }
function initSettingsTabs() { calls.push('initSettingsTabs'); }
function renderTopbarSettingsManager() { calls.push('renderTopbarSettingsManager'); }
${goMaster[0]}
${selectTab[0]}
${m1[0]}
${m2[0]}
${m3[0]}
selectMobileTab(tabs[0]);
selectMobileTab(tabs[0]);
selectMobileTab(tabs[2]);
selectMobileTab(tabs[2]);
switchView('settings');
const active = tabs.filter(t => t['aria-current'] === 'page').map(t => t['aria-controls']);
return { calls, active, items: TOPBAR_ACTION_ITEMS.map(x => x.id), descKeys: Object.keys(TOPBAR_ITEM_DESCS) };
`;
const res = new Function('calls', sandboxCode)(calls);
assert.deepStrictEqual(res.active, ['view-settings']);
assert.deepStrictEqual(res.calls.slice(0, 2), ['__core__', 'closeDrawer']);
assert.strictEqual(res.calls.filter(c => c === 'loadAutomationData').length, 1);
assert(res.calls.includes('closePopovers'));
assert(res.calls.includes('loadStatusAndSettings'));
assert(res.calls.includes('loadGoogleAuthStatus'));
assert(res.calls.includes('initSettingsTabs'));
assert(res.calls.includes('renderTopbarSettingsManager'));
for (const id of res.items) {
  assert(res.descKeys.includes(id), 'Missing TOPBAR_ITEM_DESCS for ' + id);
}
console.log('OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(STATIC_DIR / "js" / "master-memory.js"), str(STATIC_DIR / "js" / "settings.js"), str(STATIC_DIR / "js" / "topbar-customizer.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_mobile_chat_drawer_prefers_questions_and_defers_memory(self):
        """저장한 메모리 탭은 보존하되 모바일 대화방은 질문 목록부터 열어야 한다."""
        script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const calls = [];
const sidebar = { classList: { toggle() {} } };
const list = { replaceChildren() {} };
const env = {
  window: { innerWidth: 390 },
  currentView: 'chat', currentRoomId: 'master', CORE_ROOM_ID: 'master',
  EXPERT_VAULT_ROOM_ID: 'vault', EXPERT_CODING_ROOM_ID: 'coding',
  localStorage: { getItem: () => 'memory' },
  document: {
    getElementById: id => ({ 'master-sidebar': sidebar, 'drawer-questions': list })[id],
    querySelectorAll: () => [],
  },
  getActiveUserNavIndex: () => 2,
  renderDrawerQuestions: index => calls.push(['questions', index]),
  setTimeout() {},
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), env);
env.loadMasterMemoryFromServer = () => calls.push(['memory', vm.runInNewContext('currentMsbAgent', env)]);
env.toggleMasterSidebar(true);
assert.deepEqual(calls, [['questions', 2]]);
env.switchMsbPanelTab('memory');
assert.deepEqual(calls.pop(), ['memory', 'master']);
env.toggleMasterSidebar(false);
env.openMasterMemoryInspector('bot_dev');
assert.deepEqual(calls.pop(), ['memory', 'bot_dev']);
env.toggleMasterSidebar(false);
env.window.innerWidth = 1280;
env.toggleMasterSidebar(true);
assert.deepEqual(calls, [['questions', 2], ['memory', 'master']]);
"""
        proc = subprocess.run(
            ["node", "-e", script, str(STATIC_DIR / "js" / "master-memory.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_reply_context_and_offline_queue_room_isolation(self):
        composer_js = (STATIC_DIR / "js" / "composer.js").read_text(encoding="utf-8")
        ws_js = (STATIC_DIR / "js" / "ws.js").read_text(encoding="utf-8")

        self.assertIn("roomId: currentRoomId", composer_js)
        self.assertIn("!replyCtx.roomId || replyCtx.roomId === sourceRoomId || replyCtx.roomId === targetRoomId", composer_js)
        self.assertIn("targetRoomId: queued.roomId", ws_js)

    def test_gestures_vertical_scroll_cancels_horizontal_drawer_swipe(self):
        gestures_js = (STATIC_DIR / "js" / "gestures.js").read_text(encoding="utf-8")
        self.assertIn("function isAnyBlockingOverlayOpen()", gestures_js)
        self.assertIn("dy > 14 && dy > dx * 1.15", gestures_js)
        self.assertIn(".table-wrap", gestures_js)
        self.assertIn(".settings-tabs-bar", gestures_js)


class TestJobRecoveryPendingTurns(unittest.TestCase):
    def test_persist_and_restore_preserves_extra_turn_fields(self):
        from bot.web import job_recovery, runtime_state

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                jobs_file = os.path.join(tmp, "web_jobs.json")
                q = asyncio.Queue()
                q.put_nowait({
                    "room_id": "__core__",
                    "user_text": "/npay 테스트",
                    "channel": "web",
                    "raw_prompt": True,
                    "slash_commands": True,
                    "orchestrator": True,
                    "group_id": "g-1",
                    "reply_to_group_id": "g-0",
                    "client_msg_id": "c-123",
                })
                captured = []

                async def fake_enqueue(**kwargs):
                    captured.append(kwargs)
                    return {}

                with (
                    patch.object(runtime_state, "WEB_JOBS_FILE", jobs_file),
                    patch.object(job_recovery, "WEB_JOBS_FILE", jobs_file),
                    patch.dict(runtime_state._room_queues, {"__core__": q}, clear=True),
                    patch.object(job_recovery, "enqueue_room_turn", side_effect=fake_enqueue),
                ):
                    saved = job_recovery.persist_pending_room_turns()
                    self.assertEqual(saved, 1)
                    await job_recovery._restore_pending_room_turns()

                self.assertEqual(len(captured), 1)
                self.assertTrue(captured[0]["raw_prompt"])
                self.assertTrue(captured[0]["slash_commands"])
                self.assertTrue(captured[0]["orchestrator"])
                self.assertEqual(captured[0]["group_id"], "g-1")
                self.assertEqual(captured[0]["reply_to_group_id"], "g-0")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
