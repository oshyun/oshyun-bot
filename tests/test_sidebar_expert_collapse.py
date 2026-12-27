"""사이드바 2-Level 세그먼트 플랫 리스트 및 토픽 컨테이너 상태 영속화 단위 테스트."""
import os
import shutil
import subprocess
import unittest


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(REPO_ROOT, "src", "bot", "web", "static")


class TestSidebarSegmentedFlat(unittest.TestCase):
    def test_static_assets_include_segmented_flat_controls_and_styles(self):
        with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        css = ""
        for css_name in ("layout.css", "layout-master-tree.css", "layout-topbar.css", "responsive.css"):
            with open(os.path.join(STATIC_DIR, "css", css_name), "r", encoding="utf-8") as f:
                css += f.read() + "\n"
        with open(os.path.join(STATIC_DIR, "js", "rooms-sync.js"), "r", encoding="utf-8") as f:
            rooms_sync = f.read()
        with open(os.path.join(STATIC_DIR, "js", "rooms-ui.js"), "r", encoding="utf-8") as f:
            rooms_ui = f.read()

        # 1. HTML 구조: 에이전트 칩 바 + 핀 고정 카드 + 플랫 리스트 + 마스터 복귀 버튼
        self.assertIn('id="sb-agent-chip-bar"', html)
        self.assertIn('id="sb-pinned-agent-wrap"', html)
        self.assertIn('id="sb-flat-room-list"', html)
        self.assertIn('id="btn-topbar-back-master"', html)

        # 2. CSS 스타일: 칩 바, 핀 고정 영역, 토픽 컨테이너 카드, 모바일 44px 터치 타겟
        self.assertIn(".sb-agent-chip-bar", css)
        self.assertIn(".sb-agent-chip.active", css)
        self.assertIn(".sb-pinned-agent-wrap", css)
        self.assertIn(".sb-flat-room-list", css)
        self.assertIn(".sb-topic-container", css)
        self.assertIn(".sb-tree-item, .sb-topic-header { min-height: 44px;", css)

        # 3. JS 로직: 세그먼트 필터 + 토픽 접힘 localStorage 영속화
        self.assertIn("function setSidebarAgentFilter(", rooms_sync)
        self.assertIn("function getAllSidebarAgents(", rooms_sync)
        self.assertIn("oshyun_sidebar_agent_filter", rooms_sync)
        self.assertIn("function toggleTopicContainerCollapsed(", rooms_ui)
        self.assertIn("oshyun_sidebar_collapsed_topics", rooms_ui)
        self.assertIn("sb-inline-topic-tag", rooms_ui)

    def test_js_syntax_and_runtime_segmented_flat_behavior(self):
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

const elements = new Map();
function makeEl(id) {
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    innerText: '',
    title: '',
    style: {},
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    setAttribute() {},
    removeAttribute() {},
    querySelectorAll() { return []; },
  };
  elements.set(id, el);
  return el;
}

['sb-agent-chip-bar', 'sb-pinned-agent-wrap', 'sb-flat-room-list', 'room-list-pc'].forEach(makeEl);

const storage = new Map();
const sandbox = {
  console,
  window: { _justMergedSidebarRoom: null },
  document: {
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null,
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  ICONS: { trash: '<svg></svg>' },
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
  roomSearchQuery: '',
  isRoomSelectionMode: false,
  serverStatus: null,
  agentConfigs: [],
  chatRooms: [
    { id: '__core__', title: '마스터', messages: [], updatedAt: 100 },
    { id: '__expert_general__', title: '일반 대화', messages: [], updatedAt: 100 },
    { id: '__expert_vault__', title: '세컨브레인', messages: [], updatedAt: 100 },
    { id: '__expert_coding__', title: '봇개발', messages: [], updatedAt: 100 },
    { id: 'room-1', title: '단일 주제 방', parentAgentId: '__expert_coding__', containerId: 'c-single', containerTitle: '단일토픽', updatedAt: 500 },
    { id: 'room-2', title: '묶음 방 A', parentAgentId: '__expert_coding__', containerId: 'c-multi', containerTitle: '멀티토픽', updatedAt: 400 },
    { id: 'room-3', title: '묶음 방 B', parentAgentId: '__expert_coding__', containerId: 'c-multi', containerTitle: '멀티토픽', updatedAt: 350, unread: true },
    { id: 'room-4', title: '볼트 방', parentAgentId: '__expert_vault__', updatedAt: 300 },
  ],
  roomLiveStates: {
    'room-2': { isRunning: true },
  },
  latestMasterTasks: [],
  isPendingMasterTask: () => false,
  escapeHtml: (s) => String(s == null ? '' : s),
  formatRelativeTime: () => '방금',
  ensureCoreRoom: () => sandbox.chatRooms[0],
  getAgentConfigById: () => null,
  _formatAgentSlotSubMeta: () => ({ text: '대기', title: '' }),
  saveChatRoomsToStorage: () => {},
  getFilteredUniqueRooms: () => sandbox.chatRooms,
  getAgentMonolineIconSvg: () => '<svg></svg>',
  updateTopbarTitle: () => {},
  updateRoomSelectionUi: () => {},
};
sandbox.window = sandbox;

vm.createContext(sandbox);
vm.runInContext(syncCode, sandbox);
vm.runInContext(uiCode, sandbox);

// 1. 전체 필터에서 단일 토픽은 인라인 태그로 평탄화되고, 2건 이상 토픽은 .sb-topic-container 로 묶인다.
sandbox.renderRoomList();
const chipHtml = elements.get('sb-agent-chip-bar').innerHTML;
assert(chipHtml.includes('data-agent-filter="__all__"'), 'All chip missing');
assert(chipHtml.includes('data-agent-filter="__expert_coding__"'), 'Coding chip missing');

const flatHtmlAll = elements.get('sb-flat-room-list').innerHTML;
assert(flatHtmlAll.includes('sb-inline-topic-tag'), '1-item container should flatten with inline topic tag');
assert(flatHtmlAll.includes('sb-topic-container'), 'Multi-item container should render .sb-topic-container');
assert(flatHtmlAll.includes('sb-topic-running-dot'), 'Running indicator missing on topic header');
assert(flatHtmlAll.includes('sb-topic-unread-badge'), 'Unread count badge missing on topic header');

// 2. 세그먼트 필터 전환: __expert_vault__ 선택 시 볼트 방만 노출되고 핀 고정 카드가 세컨브레인으로 변경된다.
sandbox.setSidebarAgentFilter('__expert_vault__');
assert.strictEqual(storage.get('oshyun_sidebar_agent_filter'), '__expert_vault__');
const flatHtmlVault = elements.get('sb-flat-room-list').innerHTML;
assert(flatHtmlVault.includes('볼트 방'), 'Vault room should be visible');
assert(!flatHtmlVault.includes('묶음 방 A'), 'Coding room should be filtered out');
assert(elements.get('sb-pinned-agent-wrap').innerHTML.includes('세컨브레인'), 'Pinned card should switch to 세컨브레인');

// 3. 토픽 컨테이너 토글 시 localStorage 영속화 확인
sandbox.setSidebarAgentFilter('__expert_coding__');
sandbox.toggleTopicContainerCollapsed('flat____expert_coding____c-multi', false);
assert.strictEqual(sandbox.window._topicContainerCollapsedMap['flat____expert_coding____c-multi'], true);
assert(storage.get('oshyun_sidebar_collapsed_topics').includes('c-multi'), 'Collapse state should persist to localStorage');
console.log('OK');
"""
        res = subprocess.run(
            [node_bin, "-e", script, STATIC_DIR],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"Node test failed:\n{res.stdout}\n{res.stderr}")
        self.assertIn("OK", res.stdout)

    def test_unified_sort_interleaves_flat_rooms_and_containers(self):
        node_bin = shutil.which("node") or "/Users/user/.nvm/versions/node/v24.18.0/bin/node"
        if not os.path.isfile(node_bin):
            self.skipTest("node binary not available")

        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
const syncCode = fs.readFileSync(path.join(staticDir, 'js/rooms-sync.js'), 'utf8');
const uiCode = fs.readFileSync(path.join(staticDir, 'js/rooms-ui.js'), 'utf8');

const elements = new Map();
function makeEl(id) {
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    innerText: '',
    title: '',
    style: {},
    classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
    setAttribute() {},
    removeAttribute() {},
    querySelectorAll() { return []; },
  };
  elements.set(id, el);
  return el;
}
['sb-agent-chip-bar', 'sb-pinned-agent-wrap', 'sb-flat-room-list', 'room-list-pc'].forEach(makeEl);

const storage = new Map();
const sandbox = {
  console,
  window: { _justMergedSidebarRoom: null },
  document: {
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null,
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  ICONS: { trash: '<svg></svg>' },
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
  roomSearchQuery: '',
  isRoomSelectionMode: false,
  serverStatus: null,
  agentConfigs: [],
  chatRooms: [
    // 의도적으로 비정렬 상태로 넣어 컨테이너 내부/외부 통합 정렬 검증
    { id: 'room-old-flat', title: '오래된 일반방', parentAgentId: '__expert_coding__', updatedAt: 100 },
    { id: 'room-mid-c2-a', title: '중간 컨테이너 A', parentAgentId: '__expert_vault__', containerId: 'c-mid', containerTitle: '중간토픽', updatedAt: 200 },
    { id: 'room-mid-c2-b', title: '중간 컨테이너 B', parentAgentId: '__expert_vault__', containerId: 'c-mid', containerTitle: '중간토픽', updatedAt: 300 },
    { id: 'room-mid-flat', title: '중간 일반방', parentAgentId: '__expert_coding__', updatedAt: 400 },
    { id: 'room-top-c1-old', title: '최신 컨테이너 구방', parentAgentId: '__expert_vault__', containerId: 'c-top', containerTitle: '최신토픽', updatedAt: 150 },
    { id: 'room-top-c1-new', title: '최신 컨테이너 신방', parentAgentId: '__expert_vault__', containerId: 'c-top', containerTitle: '최신토픽', updatedAt: 500 },
    { id: 'room-pinned-flat', title: '고정 일반방', parentAgentId: '__expert_coding__', updatedAt: 50, pinned: true },
  ],
  roomLiveStates: {},
  latestMasterTasks: [],
  isPendingMasterTask: () => false,
  escapeHtml: (s) => String(s == null ? '' : s),
  formatRelativeTime: () => '방금',
  ensureCoreRoom: () => sandbox.chatRooms[0],
  getAgentConfigById: () => null,
  _formatAgentSlotSubMeta: () => ({ text: '대기', title: '' }),
  saveChatRoomsToStorage: () => {},
  getFilteredUniqueRooms: () => sandbox.chatRooms,
  getAgentMonolineIconSvg: () => '<svg></svg>',
  updateTopbarTitle: () => {},
  updateRoomSelectionUi: () => {},
};
sandbox.window = sandbox;

vm.createContext(sandbox);
vm.runInContext(syncCode, sandbox);
vm.runInContext(uiCode, sandbox);

sandbox.renderRoomList();
const html = elements.get('sb-flat-room-list').innerHTML;

const posPinned = html.indexOf('고정 일반방');
const posTopContainer = html.indexOf('data-container-id="c-top"');
const posTopNew = html.indexOf('최신 컨테이너 신방');
const posTopOld = html.indexOf('최신 컨테이너 구방');
const posMidFlat = html.indexOf('중간 일반방');
const posMidContainer = html.indexOf('data-container-id="c-mid"');
const posMidB = html.indexOf('중간 컨테이너 B');
const posMidA = html.indexOf('중간 컨테이너 A');
const posOldFlat = html.indexOf('오래된 일반방');

assert(posPinned > -1 && posTopContainer > -1 && posMidFlat > -1 && posMidContainer > -1 && posOldFlat > -1, 'All items must render');
assert(html.includes('sb-sort-meta-bar') && html.includes('고정 우선 · 최신 활동순'), 'Sort header should indicate pinned-first latest sort');
assert(html.includes('2건 · 펼침'), 'Expanded container should show count and state summary');
assert(html.includes('is-flat-item') && html.includes('is-child-item'), 'Flat and child items should have distinct classes');
assert(html.includes('sb-tree-time is-recent') && html.includes('sb-topic-time is-recent'), 'Recent timestamps should be highlighted');
assert(posPinned < posTopContainer, 'Pinned room must stay above unpinned container');
assert(posTopContainer < posMidFlat, 'Newer container (500) must appear above older flat room (400)');
assert(posMidFlat < posMidContainer, 'Newer flat room (400) must appear above older container (300)');
assert(posMidContainer < posOldFlat, 'Container (300) must appear above oldest flat room (100)');
assert(posTopNew < posTopOld, 'Rooms inside container c-top must be sorted newest first');
assert(posMidB < posMidA, 'Rooms inside container c-mid must be sorted newest first');

// 고정된 방이 컨테이너 안에 있으면 해당 컨테이너 자체가 최상단(고정 그룹)으로 끌어올려짐
sandbox.chatRooms[6].pinned = false;
sandbox.chatRooms[1].pinned = true; // room-mid-c2-a inside c-mid
sandbox.renderRoomList();
const html2 = elements.get('sb-flat-room-list').innerHTML;
assert(
  html2.indexOf('data-container-id="c-mid"') < html2.indexOf('data-container-id="c-top"'),
  'Container with pinned room must be lifted above unpinned container'
);
assert(
  html2.indexOf('중간 컨테이너 A') < html2.indexOf('중간 컨테이너 B'),
  'Pinned room inside container must appear first within the container'
);

// 고정 방이 없으면 정렬 헤더는 단순 '최신 활동순'을 표시
sandbox.chatRooms[1].pinned = false;
sandbox.renderRoomList();
const html3 = elements.get('sb-flat-room-list').innerHTML;
assert(html3.includes('↓ 최신 활동순') && !html3.includes('고정 우선'), 'Sort header should show plain latest sort when no pinned room exists');

console.log('OK');
"""
        res = subprocess.run(
            [node_bin, "-e", script, STATIC_DIR],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"Node test failed:\n{res.stdout}\n{res.stderr}")
        self.assertIn("OK", res.stdout)

    def test_sidebar_pin_badge_and_unpin_controls(self):
        """고정된 방/컨테이너의 핀 아이콘 배지, 고정 해제 버튼, 다중선택 고정 해제 라벨 전환 검증."""
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")

        with open(os.path.join(STATIC_DIR, "css/layout-master-tree.css"), encoding="utf-8") as f:
            tree_css = f.read()
        with open(os.path.join(STATIC_DIR, "css/layout.css"), encoding="utf-8") as f:
            layout_css = f.read()

        self.assertIn(".sb-pin-indicator svg.i", tree_css)
        self.assertIn(".sb-tree-item.is-pinned", tree_css)
        self.assertIn(".sb-tree-item.selected", tree_css)
        self.assertIn(".sb-topic-container.has-pinned > .sb-topic-header", tree_css)
        self.assertIn(".sb-tree-pin-btn.is-pinned", tree_css)
        self.assertIn(".sb-topic-pin-btn.is-pinned", tree_css)
        self.assertIn(".sb-bulk-btn.is-unpin", layout_css)

        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
const selCode = fs.readFileSync(path.join(staticDir, 'js/rooms-selection.js'), 'utf8');
const syncCode = fs.readFileSync(path.join(staticDir, 'js/rooms-sync.js'), 'utf8');
const uiCode = fs.readFileSync(path.join(staticDir, 'js/rooms-ui.js'), 'utf8');

const elements = new Map();
function makeEl(id) {
  const classes = new Set();
  const el = {
    id,
    innerHTML: '',
    textContent: '',
    innerText: '',
    title: '',
    disabled: false,
    style: {},
    classList: {
      toggle(c, force) {
        const add = force === undefined ? !classes.has(c) : Boolean(force);
        if (add) classes.add(c); else classes.delete(c);
      },
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    setAttribute() {},
    removeAttribute() {},
    querySelectorAll() { return []; },
  };
  elements.set(id, el);
  return el;
}
[
  'sb-agent-chip-bar', 'sb-pinned-agent-wrap', 'sb-flat-room-list', 'room-list-pc',
  'room-selected-count', 'btn-select-all-rooms', 'btn-bulk-pin',
  'btn-bulk-rename', 'btn-bulk-delete', 'btn-bulk-delete-label',
].forEach(makeEl);

const storage = new Map();
let lastToast = '';
const sandbox = {
  console,
  window: { _justMergedSidebarRoom: null },
  document: {
    getElementById: (id) => elements.get(id) || null,
    querySelector: () => null,
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  ICONS: { trash: '<svg></svg>' },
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
  roomSearchQuery: '',
  isRoomSelectionMode: false,
  selectedRoomIds: new Set(),
  serverStatus: null,
  agentConfigs: [],
  chatRooms: [
    { id: 'r-pin', title: '고정 방', parentAgentId: '__expert_coding__', updatedAt: 100, pinned: true },
    { id: 'r-free', title: '일반 방', parentAgentId: '__expert_coding__', updatedAt: 200, pinned: false },
    { id: 'r-c1', title: '컨테이너 방1', parentAgentId: '__expert_vault__', containerId: 'c-1', containerTitle: '토픽1', updatedAt: 150, pinned: true },
    { id: 'r-c2', title: '컨테이너 방2', parentAgentId: '__expert_vault__', containerId: 'c-1', containerTitle: '토픽1', updatedAt: 140, pinned: false },
  ],
  roomLiveStates: {},
  latestMasterTasks: [],
  isPendingMasterTask: () => false,
  escapeHtml: (s) => String(s == null ? '' : s),
  formatRelativeTime: () => '방금',
  ensureCoreRoom: () => sandbox.chatRooms[0],
  getAgentConfigById: () => null,
  _formatAgentSlotSubMeta: () => ({ text: '대기', title: '' }),
  saveChatRoomsToStorage: () => {},
  sortChatRooms: () => {},
  showToast: (m) => { lastToast = m; },
  getAgentMonolineIconSvg: () => '<svg></svg>',
  updateTopbarTitle: () => {},
};
sandbox.window = sandbox;

vm.createContext(sandbox);
vm.runInContext(selCode, sandbox);
vm.runInContext(syncCode, sandbox);
vm.runInContext(uiCode, sandbox);

// 1. 고정된 방/컨테이너에 SVG 핀 배지와 고정 해제 버튼이 렌더링된다.
sandbox.renderRoomList();
const html = elements.get('sb-flat-room-list').innerHTML;
assert(html.includes('class="sb-pin-indicator is-pinned"'), 'Pinned room/container must render pin indicator button');
assert(!html.includes('>•</span>'), 'Legacy plain bullet dot must be replaced with SVG pin badge');
assert(html.includes('title="고정 해제"'), 'Pinned room must render unpin button');
assert(html.includes('title="상단 고정"'), 'Unpinned room must render pin button');
assert(html.includes('title="컨테이너 고정 해제"'), 'Container with pinned room must render container unpin button');

// 2. 다중 선택 바: 고정 방만 선택 시 '고정 해제' 라벨/스타일로 전환된다.
sandbox.selectedRoomIds = new Set(['r-pin']);
sandbox.updateRoomSelectionUi();
const pinBtn = elements.get('btn-bulk-pin');
assert(pinBtn.innerHTML.includes('고정 해제'), 'Bulk pin button must show 고정 해제 when all selected rooms are pinned');
assert(pinBtn.classList.contains('is-unpin'), 'Bulk pin button must have is-unpin class');

// 일반 방을 함께 선택하면 '고정' 모드로 전환된다.
sandbox.selectedRoomIds = new Set(['r-pin', 'r-free']);
sandbox.updateRoomSelectionUi();
assert(!pinBtn.innerHTML.includes('고정 해제') && pinBtn.innerHTML.includes('고정'), 'Bulk pin button must show 고정 when any selected room is unpinned');
assert(!pinBtn.classList.contains('is-unpin'), 'Bulk pin button must remove is-unpin class');

// 3. 개별 방 고정 해제 토글 (재정렬되므로 ID로 조회)
const byId = (id) => sandbox.chatRooms.find(r => r && r.id === id);
sandbox.togglePinRoom({ stopPropagation() {} }, 'r-pin');
assert.strictEqual(byId('r-pin').pinned, false, 'togglePinRoom must unpin pinned room');
assert(lastToast.includes('해제'), 'Toast must confirm unpin');

// 4. 컨테이너 일괄 고정 / 해제 토글
sandbox.togglePinContainer({ stopPropagation() {} }, 'c-1');
assert.strictEqual(byId('r-c1').pinned, true, 'togglePinContainer must pin remaining unpinned rooms first');
assert.strictEqual(byId('r-c2').pinned, true, 'togglePinContainer must pin all rooms in container');
sandbox.togglePinContainer({ stopPropagation() {} }, 'c-1');
assert.strictEqual(byId('r-c1').pinned, false, 'togglePinContainer must unpin all when all are pinned');
assert.strictEqual(byId('r-c2').pinned, false, 'togglePinContainer must unpin all when all are pinned');

// 5. syncRoomSelectionDom은 .sb-tree-item[data-room-id]도 함께 선택해야 한다.
let queriedSelector = '';
elements.set('room-sidebar', {
  querySelectorAll(sel) {
    queriedSelector = sel;
    return [];
  },
});
sandbox.syncRoomSelectionDom();
assert(queriedSelector.includes('.sb-tree-item[data-room-id]'), 'syncRoomSelectionDom must include .sb-tree-item[data-room-id]');

console.log('OK');
"""
        res = subprocess.run(
            [node_bin, "-e", script, STATIC_DIR],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"Node test failed:\n{res.stdout}\n{res.stderr}")
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
