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
  CORE_ROOM_TITLE: '마스터 오케스트레이터',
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
    { id: '__core__', title: '마스터 오케스트레이터', messages: [], updatedAt: 100 },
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


if __name__ == "__main__":
    unittest.main()
