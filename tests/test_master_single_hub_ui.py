"""마스터 단일 창구 UI 단순화, 전문가 프로필 재정의, 명시적 심화 진입 단위 테스트."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

_WT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = str(_WT_ROOT / "src")
_STATIC_DIR = _WT_ROOT / "src" / "bot" / "web" / "static"
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from bot.web import turn_context


class TestMasterSingleHubStaticAndCss(unittest.TestCase):
    def test_html_contains_master_hub_profiles_and_expanded_active_sidebar(self) -> None:
        html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        responsive_css = (_STATIC_DIR / "css" / "responsive.css").read_text(encoding="utf-8")
        gestures_js = (_STATIC_DIR / "js" / "gestures.js").read_text(encoding="utf-8")

        # 어색한 '대화방 관리' 접힘 장벽 제거 확인
        self.assertNotIn("대화방 관리", html)
        self.assertNotIn('id="drawer-manage"', html)
        self.assertNotIn(".managing-rooms", responsive_css)
        self.assertNotIn("toggleDrawerManagement", gestures_js)

        # 실행 중 대화 즉시 노출 & 최근 대화 기본 펼침 구조
        self.assertIn('id="sb-running-peek-list"', html)
        self.assertIn('class="sb-aux-history-toggle" id="sb-aux-history-toggle"', html)
        self.assertIn('aria-expanded="true"', html)
        self.assertIn("최근 대화", html)
        self.assertIn('class="sb-aux-history-body" id="sb-aux-history-body"', html)
        self.assertIn('id="sb-manage-row"', html)
        self.assertIn('id="btn-sidebar-expert-profiles"', html)
        self.assertIn('onclick="openExpertProfilesHub()"', html)
        self.assertIn('id="settings-group-expert-profiles"', html)
        self.assertIn('id="settings-expert-profiles-grid"', html)
        self.assertIn('id="agent-cfg-profile-bar"', html)
        self.assertIn('id="btn-agent-cfg-open-room"', html)
        # 실행 중 영역이 검색창·최근 대화보다 상단에 배치
        self.assertLess(html.find('id="sb-running-peek-list"'), html.find('class="sb-rooms-toolbar"'))
        # 기존 세그먼트 플랫 리스트 및 프롬프트 센터 배너 유지
        self.assertIn('id="sb-agent-chip-bar"', html)
        self.assertIn('id="sb-pinned-agent-wrap"', html)
        self.assertIn('id="sb-flat-room-list"', html)
        self.assertIn('settings-prompts-banner-card', html)
        # 스레드 패널 읽기 전용 계약 유지
        self.assertNotIn('id="thread-panel-footer"', html)
        self.assertNotIn('id="thread-user-input"', html)
        self.assertNotIn("🧵", html)

    def test_css_light_theme_ssot_no_dark_hardcoding(self) -> None:
        forbidden = (
            "#18181b",
            "#09090b",
            "#121215",
            "#161b26",
            "#1c1c1e",
            "#1e293b",
            "rgba(0, 0, 0, 0.25)",
            "@media (prefers-color-scheme: dark)",
        )
        for name in (
            "layout.css",
            "layout-master-tree.css",
            "responsive.css",
            "chat-turns.css",
            "views-modals.css",
            "automation.css",
            "master-inspector.css",
        ):
            css = (_STATIC_DIR / "css" / name).read_text(encoding="utf-8")
            low = css.lower()
            for token in forbidden:
                self.assertNotIn(token, low, f"{name} contains forbidden dark token: {token}")

        tree_css = (_STATIC_DIR / "css" / "layout-master-tree.css").read_text(encoding="utf-8")
        self.assertIn(".sb-aux-history-body.is-collapsed", tree_css)
        self.assertIn(".sb-running-header", tree_css)
        self.assertIn(".sb-tree-item.is-live-card", tree_css)
        self.assertIn(".sb-manage-row", tree_css)
        self.assertIn(".thread-card-action-bar", (_STATIC_DIR / "css" / "chat-turns.css").read_text(encoding="utf-8"))
        self.assertIn(".expert-profiles-grid", (_STATIC_DIR / "css" / "views-modals.css").read_text(encoding="utf-8"))
        self.assertIn(".auto-agent-filter-bar", (_STATIC_DIR / "css" / "automation.css").read_text(encoding="utf-8"))


class TestMasterSingleHubFrontendVm(unittest.TestCase):
    def _node(self) -> str:
        node_bin = shutil.which("node") or "/Users/user/.nvm/versions/node/v24.18.0/bin/node"
        if not os.path.isfile(node_bin):
            self.skipTest("node binary not available")
        return node_bin

    def test_js_syntax_check_modified_files(self) -> None:
        node_bin = self._node()
        files = (
            "js/gestures.js",
            "js/rooms-sync.js",
            "js/rooms-ui.js",
            "js/agent-config-modal.js",
            "js/settings.js",
            "js/automation.js",
            "js/master-memory.js",
            "js/messages.js",
            "js/messages-subagent-parse.js", "js/messages-subagents.js",
            "js/messages-flat-timeline.js", "js/messages-flat-render.js", "js/messages-turn-groups.js", "js/messages-turns.js",
            "js/messages-actions.js",
            "js/composer.js",
        )
        for rel in files:
            res = subprocess.run([node_bin, "--check", str(_STATIC_DIR / rel)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Syntax error in {rel}: {res.stderr}")

    def test_sidebar_aux_collapse_running_peek_and_profile_navigation(self) -> None:
        node_bin = self._node()
        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...c) => c.forEach(x => x && set.add(x)),
    remove: (...c) => c.forEach(x => set.delete(x)),
    toggle: (x, force) => {
      const next = force === undefined ? !set.has(x) : Boolean(force);
      if (next) set.add(x); else set.delete(x);
      return next;
    },
    contains: (x) => set.has(x),
  };
}
const els = new Map();
function mkEl(id, cls = []) {
  const el = {
    id, innerHTML: '', textContent: '', innerText: '', title: '', style: {},
    classList: makeClassList(cls),
    attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] || null; },
    removeAttribute(k) { delete this.attrs[k]; },
    querySelectorAll() { return []; },
    scrollIntoView() {},
  };
  els.set(id, el);
  return el;
}
[
  ['sb-agent-chip-bar', []],
  ['sb-pinned-agent-wrap', []],
  ['sb-flat-room-list', []],
  ['sb-aux-history-body', []],
  ['sb-aux-history-toggle', []],
  ['sb-aux-history-chev', []],
  ['sb-aux-history-count', []],
  ['sb-running-peek-list', []],
  ['btn-sidebar-expert-profiles', []],
  ['room-list-pc', []],
  ['settings-expert-profiles-grid', []],
].forEach(([id, cls]) => mkEl(id, cls));

const calls = { selectRoom: [], openThread: [], openAgentCfg: [], closeThread: [], closeAgentCfg: [] };
const storage = new Map();
const sandbox = {
  console, Date, Math, Set, Map, Array, Object, String, Boolean, Number, JSON, setTimeout, clearTimeout,
  window: { _justMergedSidebarRoom: null, innerWidth: 1200 },
  document: {
    getElementById: (id) => els.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => storage.has(k) ? storage.get(k) : null,
    setItem: (k, v) => storage.set(k, String(v)),
  },
  ICONS: { trash: '<svg/>' },
  CORE_ROOM_ID: '__core__',
  CORE_ROOM_TITLE: '마스터',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  EXPERT_GENERAL_TITLE: '일반 대화',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_VAULT_TITLE: '세컨브레인',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_CODING_TITLE: '봇개발',
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_general__', '__expert_vault__', '__expert_coding__'],
  isOrchestratorAgentRoomId: (id) => ['__core__', '__expert_general__', '__expert_vault__', '__expert_coding__'].includes(id),
  currentRoomId: '__core__',
  currentView: 'chat',
  roomSearchQuery: '',
  isRoomSelectionMode: false,
  awaitingRoomLongPressRelease: false,
  suppressRoomClickUntil: 0,
  suppressNextRoomClick: false,
  serverStatus: { model: 'gemini-4-hydrogen', effort: 'medium' },
  agentConfigs: [],
  chatRooms: [
    { id: '__core__', title: '마스터', messages: [], updatedAt: 100 },
    { id: '__expert_vault__', title: '세컨브레인', messages: [], updatedAt: 100 },
    { id: 'room-sub-run', title: '진행 중 작업', parentAgentId: '__expert_coding__', isOrchestratorChild: true, updatedAt: 500 },
    { id: 'room-sub-done', title: '완료된 작업', parentAgentId: '__expert_vault__', isOrchestratorChild: true, updatedAt: 400 },
  ],
  roomLiveStates: { 'room-sub-run': { isRunning: true } },
  latestMasterTasks: [],
  isPendingMasterTask: () => false,
  escapeHtml: (s) => String(s == null ? '' : s),
  formatRelativeTime: () => '방금',
  ensureCoreRoom: () => sandbox.chatRooms[0],
  getAgentConfigById: () => null,
  _formatAgentSlotSubMeta: () => ({ text: '대기', title: '' }),
  saveChatRoomsToStorage: () => {},
  getFilteredUniqueRooms: () => sandbox.chatRooms,
  getRoomById: (id) => sandbox.chatRooms.find(r => r.id === id) || null,
  getAgentMonolineIconSvg: () => '<svg/>',
  updateTopbarTitle: () => {},
  updateRoomSelectionUi: () => {},
  closeSwipedRoom: () => false,
  closeRoomDrawer: () => {},
  openThreadPanel: (tid, rid, title) => calls.openThread.push({ tid, rid, title }),
  closeThreadPanel: () => calls.closeThread.push(true),
  openAgentConfigModal: (aid) => calls.openAgentCfg.push(aid),
  closeAgentConfigModal: () => calls.closeAgentCfg.push(true),
  closeModal: () => {},
  selectRoom: (rid) => calls.selectRoom.push(rid),
};
sandbox.window = Object.assign(sandbox, sandbox.window);
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(staticDir, 'js/rooms-sync.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(path.join(staticDir, 'js/rooms-ui.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(path.join(staticDir, 'js/thread-panel.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(path.join(staticDir, 'js/settings.js'), 'utf8'), sandbox);
// selectRoom / openThreadPanel / closeThreadPanel are defined in rooms-ui.js; wrap them after loading to record calls
sandbox.selectRoom = (rid) => calls.selectRoom.push(rid);
sandbox.openThreadPanel = (tid, rid, title) => calls.openThread.push({ tid, rid, title });
sandbox.closeThreadPanel = () => calls.closeThread.push(true);

// 1. 기본 펼침 상태: 실행 중인 방은 최상단 #sb-running-peek-list에 즉시 노출되고, 최근 대화 목록(#sb-flat-room-list)도 접힘 없이 바로 보이며 중복 없음
sandbox.renderRoomList();
assert.strictEqual(els.get('sb-aux-history-body').classList.contains('is-collapsed'), false);
assert.strictEqual(els.get('sb-running-peek-list').style.display, 'flex');
assert(els.get('sb-running-peek-list').innerHTML.includes('실행 중'));
assert(els.get('sb-running-peek-list').innerHTML.includes('room-sub-run'));
assert(!els.get('sb-running-peek-list').innerHTML.includes('room-sub-done'));
assert(!els.get('sb-flat-room-list').innerHTML.includes('room-sub-run'));
assert(els.get('sb-flat-room-list').innerHTML.includes('room-sub-done'));
assert.strictEqual(els.get('sb-aux-history-count').textContent, '1건');

// 2. 최근 대화 접기 시 localStorage 영속화, 그러나 실행 중인 대화(#sb-running-peek-list)는 여전히 항상 노출
sandbox.toggleSidebarAuxHistory(null);
assert.strictEqual(storage.get('oshyun_sidebar_recent_open_v2'), 'false');
assert.strictEqual(els.get('sb-aux-history-body').classList.contains('is-collapsed'), true);
assert.strictEqual(els.get('sb-running-peek-list').style.display, 'flex');
assert(els.get('sb-running-peek-list').innerHTML.includes('room-sub-run'));

// 다시 펼침 시 복원
sandbox.toggleSidebarAuxHistory(null);
assert.strictEqual(storage.get('oshyun_sidebar_recent_open_v2'), 'true');
assert.strictEqual(els.get('sb-aux-history-body').classList.contains('is-collapsed'), false);

// 3. 전문가 필터 선택 시 핀 고정 카드가 selectRoom이 아닌 openExpertProfileModal을 호출
sandbox.setSidebarAgentFilter('__expert_vault__');
const pinnedHtml = els.get('sb-pinned-agent-wrap').innerHTML;
assert(pinnedHtml.includes("openExpertProfileModal(event, '__expert_vault__')"));
assert(!pinnedHtml.includes("selectRoom('__expert_vault__')"));
assert(pinnedHtml.includes('세컨브레인'));

// 4. onRoomItemClick: 하위 방 -> openThreadPanel, 전문가 방 -> openAgentConfigModal, 마스터 -> selectRoom
sandbox.onRoomItemClick(null, 'room-sub-done');
assert.strictEqual(calls.openThread.length, 1);
assert.strictEqual(calls.openThread[0].rid, 'room-sub-done');
assert.strictEqual(calls.selectRoom.length, 0);

sandbox.onRoomItemClick(null, '__expert_vault__');
assert.strictEqual(calls.openAgentCfg[0], '__expert_vault__');
assert.strictEqual(calls.selectRoom.length, 0);

sandbox.onRoomItemClick(null, '__core__');
assert.strictEqual(calls.selectRoom[0], '__core__');

// 5. 명시적 openOriginalSubRoom만 selectRoom 호출 및 패널/모달 정리
sandbox.openOriginalSubRoom('room-sub-done');
assert.strictEqual(calls.closeThread.length, 1);
assert.strictEqual(calls.closeAgentCfg.length, 1);
assert.strictEqual(calls.selectRoom[1], 'room-sub-done');

// 6. 설정 탭 전문가 프로필 카드 그리드 렌더링
sandbox.renderExpertProfilesInSettings();
const gridHtml = els.get('settings-expert-profiles-grid').innerHTML;
assert(gridHtml.includes('세컨브레인'));
assert(gridHtml.includes('지침 · 설정'));
assert(gridHtml.includes('메모리'));
assert(gridHtml.includes('정기작업'));
assert(gridHtml.includes("openOriginalSubRoom('__expert_vault__')"));
console.log('OK');
"""
        res = subprocess.run([node_bin, "-e", script, str(_STATIC_DIR)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("OK", res.stdout)

    def test_timeline_thread_actions_and_reply_context_followup(self) -> None:
        node_bin = self._node()
        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...n) { n.forEach(x => x && this.set.add(x)); }
  remove(...n) { n.forEach(x => this.set.delete(x)); }
  contains(x) { return this.set.has(x); }
  toggle(x, f) { const next = f === undefined ? !this.set.has(x) : Boolean(f); if (next) this.set.add(x); else this.set.delete(x); return next; }
}
class FakeEl {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.children = [];
    this.attrs = {};
    this.style = {};
    this.classList = new FakeClassList();
    this.className = '';
    this.innerHTML = '';
    this.textContent = '';
    this.listeners = {};
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] || null; }
  appendChild(c) { this.children.push(c); return c; }
  insertBefore(c) { this.children.unshift(c); return c; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  focus() {}
}
const replyBar = new FakeEl('div');
const replyTxt = new FakeEl('span');
const chatInput = new FakeEl('div');
const sandbox = {
  console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, RegExp, JSON, setTimeout, clearTimeout,
  window: {},
  document: {
    activeElement: null,
    createElement: (t) => new FakeEl(t),
    getElementById: (id) => {
      if (id === 'reply-context-bar') return replyBar;
      if (id === 'reply-context-text') return replyTxt;
      if (id === 'chat-input') return chatInput;
      return null;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
  },
  ICONS: { spark: '<svg/>', tool: '<svg/>', brain: '<svg/>', copy: '', volume: '', refresh: '', edit: '', trash: '', close: '', chevRight: '>', chevDown: 'v' },
  CORE_ROOM_ID: '__core__',
  CORE_ROOM_TITLE: '마스터',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  EXPERT_GENERAL_TITLE: '일반 대화',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_VAULT_TITLE: '세컨브레인',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_CODING_TITLE: '봇개발',
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_general__', '__expert_vault__', '__expert_coding__'],
  currentRoomId: '__core__',
  currentView: 'chat',
  chatRooms: [
    {
      id: '__core__',
      title: '마스터',
      messages: [
        {
          id: 11, role: 'assistant', channel: 'thread_bypass', bypassedFromRoomId: 'room-child-1',
          subagentTitle: '스킨케어 루틴', groupId: 'grp-abc', text: '추천 완료', createdAt: 1000,
          steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-child-1', taskId: 't-1', title: '스킨케어 루틴', status: 'done' }],
        },
      ],
    },
    { id: 'room-child-1', title: '스킨케어 루틴', parentAgentId: '__core__', messages: [] },
  ],
  roomLiveStates: { 'room-child-1': { isRunning: true, feed: '분석 중' } },
  latestMasterTasks: [],
  serverStatus: { effort: 'medium', model: 'gemini-4-hydrogen', activeRuns: [] },
  escapeHtml: (s) => String(s || ''),
  formatMarkdown: (s) => `<p>${s}</p>`,
  filterToolSteps: () => [],
  buildMsgTimeHtml: () => '',
  getRoomById: (id) => sandbox.chatRooms.find(r => r.id === id) || null,
  getCurrentRoom: () => sandbox.chatRooms[0],
  findChatRoom: () => null,
  getAgentConfigById: () => null,
  isMasterSubtaskRoom: () => false,
  isTouchOrMobileDevice: () => true,
  isDevTaskRoom: () => false,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const rel of ['js/messages-subagent-parse.js', 'js/messages-subagents.js', 'js/messages-actions.js', 'js/messages.js', 'js/messages-flat-timeline.js', 'js/messages-flat-render.js', 'js/messages-turn-groups.js', 'js/messages-turns.js', 'js/composer.js']) {
  vm.runInContext(fs.readFileSync(path.join(staticDir, rel), 'utf8'), sandbox);
}

// 1. 마스터 방 단일 하위 응답 카드에 액션바([↩ 후속 지시], [원본 방 열기 ↗]) 부착 확인
const row = sandbox.buildMessageRowDom(sandbox.chatRooms[0].messages[0], 0);
const actionBar = row.children.find(c => c.className === 'thread-card-action-bar');
assert(actionBar, 'thread-card-action-bar should be rendered on master subagent card');
assert(actionBar.children.some(b => b.textContent.includes('후속 지시')));
assert(actionBar.children.some(b => b.textContent.includes('원본 방 열기')));

// 2. 후속 지시 클릭 -> replyContext에 groupId + childRoomId + 실행 중 안내 반영
sandbox.startMasterThreadFollowup({ childRoomId: 'room-child-1', title: '스킨케어 루틴' });
assert.strictEqual(sandbox.window._replyContext.groupId, 'grp-abc');
assert.strictEqual(sandbox.window._replyContext.childRoomId, 'room-child-1');
assert.strictEqual(replyBar.style.display, 'flex');
assert(replyTxt.textContent.includes('실행 중'));
console.log('OK');
"""
        res = subprocess.run([node_bin, "-e", script, str(_STATIC_DIR)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("OK", res.stdout)


class TestReplyGroupThreadReferenceBackend(unittest.TestCase):
    def test_build_reply_group_context_includes_bypass_and_explicit_thread_ref(self) -> None:
        fake_db = MagicMock()
        fake_db.get_messages.return_value = [
            {
                "id": 1,
                "role": "user",
                "text": "루틴 정리해줘",
                "groupId": "grp-123",
            },
            {
                "id": 2,
                "role": "assistant",
                "text": "완료했습니다.",
                "groupId": "grp-123",
                "steps": [
                    {
                        "kind": "subagent_bypass",
                        "roomId": "room-skin-1",
                        "title": "스킨케어 루틴",
                    }
                ],
            },
        ]
        ctx = turn_context._build_reply_group_context(
            fake_db,
            "__core__",
            "grp-123",
            reply_child_room_id="room-explicit-2",
            reply_thread_title="명시 스레드",
        )
        self.assertIn("이어서 답장 맥락", ctx)
        self.assertIn("[참조 스레드: 명시 스레드 (Room: room-explicit-2)", ctx)
        self.assertIn("[참조 스레드: 스킨케어 루틴 (Room: room-skin-1)", ctx)
        self.assertIn("session-ctl send", ctx)

    def test_build_reply_group_context_with_child_room_only(self) -> None:
        fake_db = MagicMock()
        fake_db.get_room.return_value = {"id": "room-only-1", "title": "단독 스레드"}
        fake_db.get_messages.return_value = [
            {"id": 10, "role": "user", "text": "분석해줘"},
            {"id": 11, "role": "assistant", "text": "분석 결과입니다."},
        ]
        ctx = turn_context._build_reply_group_context(
            fake_db,
            "__core__",
            None,
            reply_child_room_id="room-only-1",
        )
        self.assertIn("단독 스레드", ctx)
        self.assertIn("분석 결과입니다.", ctx)
        self.assertIn("Room: room-only-1", ctx)


if __name__ == "__main__":
    unittest.main()
