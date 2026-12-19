"""사이드바 마스터 및 전문가 에이전트 노드 접기/펼치기 기능 단위 테스트."""
import os
import shutil
import subprocess
import unittest


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(REPO_ROOT, "src", "bot", "web", "static")


class TestSidebarExpertCollapse(unittest.TestCase):
    def test_static_assets_include_collapse_controls_and_styles(self):
        with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        css = ""
        for css_name in ("layout.css", "layout-master-tree.css", "layout-topbar.css"):
            with open(os.path.join(STATIC_DIR, "css", css_name), "r", encoding="utf-8") as f:
                css += f.read() + "\n"
        with open(os.path.join(STATIC_DIR, "js", "rooms-sync.js"), "r", encoding="utf-8") as f:
            rooms_sync = f.read()
        with open(os.path.join(STATIC_DIR, "js", "rooms-ui.js"), "r", encoding="utf-8") as f:
            rooms_ui = f.read()

        # 1. 마스터 및 기본 전문가 토글 버튼 + 1-스텝 펼치기 바 + 마스터 복귀 버튼
        self.assertIn('id="btn-toggle-__core__"', html)
        self.assertIn("toggleAgentNodeCollapsed(event, '__core__')", html)
        self.assertIn('id="sb-sub-expand-bar"', html)
        self.assertIn('class="sb-master-branch is-collapsed" id="sb-master-branch"', html)
        self.assertIn('id="btn-topbar-back-master"', html)
        self.assertIn('id="btn-toggle-__expert_vault__"', html)
        self.assertIn('id="btn-toggle-__expert_coding__"', html)

        # 2. CSS 접힘/리프 스타일
        self.assertIn(".sb-master-branch.is-collapsed", css)
        self.assertIn(".sb-agent-branch.is-collapsed", css)
        self.assertIn(".sb-node-toggle-btn.is-leaf", css)

        # 3. JS 토글/영속화/실행 중 노출 로직
        self.assertIn("function toggleAgentNodeCollapsed(", rooms_sync)
        self.assertIn("function applyAgentNodeCollapseUi(", rooms_sync)
        self.assertIn("oshyun_sidebar_collapsed_agents", rooms_sync)
        self.assertIn("computeNodeCollapseState", rooms_ui)
        self.assertIn("effectiveCollapsed = hasChildren && isCollapsed && !hasActiveOrRunningDescendant", rooms_ui)

    def test_js_syntax_and_runtime_collapse_behavior(self):
        node_bin = shutil.which("node") or "/Users/user/.nvm/versions/node/v24.18.0/bin/node"
        if not os.path.isfile(node_bin):
            self.skipTest("node binary not available")

        for rel in ("js/rooms-sync.js", "js/rooms-ui.js"):
            res = subprocess.run(
                [node_bin, "--check", os.path.join(STATIC_DIR, rel)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Syntax error in {rel}: {res.stderr}")

        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
const syncCode = fs.readFileSync(path.join(staticDir, 'js/rooms-sync.js'), 'utf8');
const uiCode = fs.readFileSync(path.join(staticDir, 'js/rooms-ui.js'), 'utf8');

function makeClassList(el) {
  const set = new Set();
  return {
    add: (...cls) => cls.forEach(c => c && set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
  };
}

function makeEl(id) {
  const attrs = {};
  const chevEl = { textContent: '▸' };
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    title: '',
    style: {},
    classList: makeClassList(),
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => attrs[k],
    removeAttribute: (k) => { delete attrs[k]; },
    querySelector: (sel) => (sel === '.sb-node-chev' ? chevEl : null),
    _chev: chevEl,
  };
  return el;
}

const elements = new Map();
function ensureEl(id) {
  if (!elements.has(id)) elements.set(id, makeEl(id));
  return elements.get(id);
}

const storage = {};
const sandbox = {
  console,
  Date,
  Math,
  Set,
  Map,
  JSON,
  Array,
  Object,
  String,
  Boolean,
  Number,
  window: {
    _topicContainerCollapsedMap: {},
    addEventListener: () => {},
  },
  document: {
    getElementById: (id) => ensureEl(id),
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null),
    setItem: (k, v) => { storage[k] = String(v); },
  },
  CORE_ROOM_ID: '__core__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_general__', '__expert_vault__', '__expert_coding__'],
  currentRoomId: '__core__',
  currentView: 'chat',
  roomSearchQuery: '',
  isRoomSelectionMode: false,
  agentConfigs: [
    { id: '__core__', name: '마스터' },
    { id: '__expert_general__', name: '일반 대화', parentAgentId: '__core__' },
    { id: '__expert_vault__', name: '세컨브레인', parentAgentId: '__core__' },
    { id: '__expert_coding__', name: '봇개발', parentAgentId: '__core__' },
    { id: '__custom_skincare__', name: '스킨케어', parentAgentId: '__core__' },
    { id: '__custom_sheet_music__', name: '악보', parentAgentId: '__core__' },
  ],
  chatRooms: [
    { id: '__core__', title: '마스터' },
    { id: 'room_vault_1', title: '볼트 노트', parentAgentId: '__expert_vault__', isOrchestratorChild: true, updatedAt: '2026-12-06T10:00:00Z' },
    { id: 'room_coding_1', title: '코드 작업', parentAgentId: '__expert_coding__', isOrchestratorChild: true, updatedAt: '2026-12-06T10:00:00Z' },
    { id: 'room_skin_1', title: '루틴 점검', parentAgentId: '__custom_skincare__', isOrchestratorChild: true, updatedAt: '2026-12-06T10:00:00Z' },
  ],
  roomLiveStates: {},
  latestMasterTasks: [],
  serverStatus: {},
  ICONS: { trash: '', chevDown: '', chevUp: '' },
  escapeHtml: (s) => String(s || ''),
  formatRelativeTime: () => '방금',
  formatMessageFullDateTime: () => '',
  getAgentConfigById: (id) => sandbox.agentConfigs.find(a => a.id === id) || null,
  getAgentMonolineIconSvg: () => '<svg></svg>',
  isPendingMasterTask: () => false,
  isMasterSubtaskRoom: (r) => r && r.id !== '__core__' && !r.id.startsWith('__expert_') && !r.id.startsWith('__custom_'),
  getFilteredUniqueRooms: () => sandbox.chatRooms,
  ensureCoreRoom: () => sandbox.chatRooms[0],
  updateArchivedRoomsUi: () => {},
  updateRoomBulkActionBar: () => {},
  updateRoomSelectionUi: () => {},
  updateTopbarTitle: () => {},
  initRoomSwipeHandlers: () => {},
};
sandbox.window.window = sandbox.window;
vm.createContext(sandbox);
vm.runInContext(syncCode, sandbox);
vm.runInContext(uiCode, sandbox);

// 초기 렌더링(마스터 중심): 마스터 및 하위 노드는 모두 기본 접힘(is-collapsed === true), 리프 노드는 is-leaf
sandbox.renderRoomList();
assert.strictEqual(ensureEl('btn-toggle-__expert_vault__').classList.contains('is-leaf'), false);
assert.strictEqual(ensureEl('btn-toggle-__custom_skincare__').classList.contains('is-leaf'), false);
assert.strictEqual(ensureEl('btn-toggle-__custom_sheet_music__').classList.contains('is-leaf'), true);
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), true);
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), true);
assert.strictEqual(ensureEl('branch-__expert_coding__').classList.contains('is-collapsed'), true);
assert.strictEqual(ensureEl('branch-__custom_skincare__').classList.contains('is-collapsed'), true);

// 1. 마스터 및 전문가 노드 1-스텝 펼치기/접기 토글 & localStorage 영속화
sandbox.toggleAgentNodeCollapsed(null, '__core__');
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), false);
assert.strictEqual(ensureEl('sb-sub-expand-chev').textContent, '▾');
// 마스터만 펼쳐도 하위 전문가의 직속 채팅 트리는 여전히 접힘 유지
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), true);

sandbox.toggleAgentNodeCollapsed(null, '__expert_vault__');
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), false);
assert.strictEqual(ensureEl('btn-toggle-__expert_vault__')._chev.textContent, '▾');

// 다시 접기
sandbox.toggleAgentNodeCollapsed(null, '__expert_vault__');
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), true);
assert.strictEqual(ensureEl('btn-toggle-__expert_vault__')._chev.textContent, '▸');
sandbox.toggleAgentNodeCollapsed(null, '__core__');
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), true);

// localStorage 영속화 확인
const saved = JSON.parse(storage['oshyun_sidebar_collapsed_agents']);
assert.strictEqual(saved['__core__'], true);
assert.strictEqual(saved['__expert_vault__'], true);

// 2. 접힌 노드 하위 채팅이 실행 중이면 마스터+전문가 계층 자동 노출 (effectiveCollapsed === false)
sandbox.roomLiveStates['room_vault_1'] = { isRunning: true };
sandbox.renderRoomList();
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), false);
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), false);
assert.strictEqual(ensureEl('btn-toggle-__expert_vault__')._chev.textContent, '▾');
// 다른 접힌 노드는 여전히 접힘 유지
assert.strictEqual(ensureEl('branch-__custom_skincare__').classList.contains('is-collapsed'), true);

// 3. 실행 종료 시 기존 접힘 상태로 자동 복원
sandbox.roomLiveStates['room_vault_1'] = { isRunning: false };
sandbox.renderRoomList();
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), true);
assert.strictEqual(ensureEl('branch-__expert_vault__').classList.contains('is-collapsed'), true);

// 4. 딥링크/선택 등으로 하위 방(room_skin_1)이 현재 방이면 상위 브랜치 자동 노출
sandbox.currentRoomId = 'room_skin_1';
sandbox.renderRoomList();
assert.strictEqual(ensureEl('sb-master-branch').classList.contains('is-collapsed'), false);
assert.strictEqual(ensureEl('branch-__custom_skincare__').classList.contains('is-collapsed'), false);
"""
        res = subprocess.run(
            [node_bin, "-e", script, STATIC_DIR],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"Node test failed:\n{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
