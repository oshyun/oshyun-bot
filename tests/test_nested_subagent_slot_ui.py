import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MESSAGES_JS_FILES = [
    ROOT / "src" / "bot" / "web" / "static" / "js" / fname
    for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
]
CHAT_CSS_FILES = [
    ROOT / "src" / "bot" / "web" / "static" / "css" / fname
    for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
]


class TestNestedSubAgentSlotUI(unittest.TestCase):
    """상위봇 말풍선 내부에 하위봇 진행 상태 카드가 중첩 렌더링되는지 검증."""

    def test_js_syntax_and_css_rules(self):
        for js_path in MESSAGES_JS_FILES:
            res = subprocess.run(
                ["node", "--check", str(js_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
        css_text = "\n".join(p.read_text(encoding="utf-8") for p in CHAT_CSS_FILES)
        self.assertIn(".sub-agent-dock", css_text)
        self.assertIn(".nested-sub-agent-card", css_text)
        self.assertIn(".live-bubble-shell:has(.sub-agent-dock:not(:empty))", css_text)

    def test_nested_slot_rendering_and_fast_path(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');

class FakeClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromAttr(val) {
    this.set = new Set(String(val || '').split(/\s+/).filter(Boolean));
  }
  add(...names) { names.forEach(n => n && this.set.add(n)); this.el._className = Array.from(this.set).join(' '); }
  remove(...names) { names.forEach(n => this.set.delete(n)); this.el._className = Array.from(this.set).join(' '); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) {
    if (force === true) this.add(n);
    else if (force === false) this.remove(n);
    else if (this.contains(n)) this.remove(n);
    else this.add(n);
  }
}

class FakeElement {
  constructor(tagName) {
    this.tagName = String(tagName || 'div').toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.attributes = {};
    this.style = {};
    this._className = '';
    this.classList = new FakeClassList(this);
    this._innerHTML = '';
    this._textContent = '';
    this.listeners = {};
    this.id = '';
  }
  set className(val) {
    this._className = String(val || '');
    this.classList._syncFromAttr(this._className);
  }
  get className() { return this._className; }
  set innerHTML(val) { this._innerHTML = String(val || ''); }
  get innerHTML() { return this._innerHTML; }
  set textContent(val) { this._textContent = String(val || ''); }
  get textContent() { return this._textContent; }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === 'id') this.id = String(v);
    if (k === 'class') this.className = String(v);
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }
  hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k); }
  appendChild(child) {
    if (child.parentNode) {
      const idx = child.parentNode.children.indexOf(child);
      if (idx !== -1) child.parentNode.children.splice(idx, 1);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(newNode, refNode) {
    const idx = this.children.indexOf(refNode);
    if (idx === -1) return this.appendChild(newNode);
    newNode.parentNode = this;
    this.children.splice(idx, 0, newNode);
    return newNode;
  }
  addEventListener(type, fn) {
    this.listeners[type] = this.listeners[type] || [];
    this.listeners[type].push(fn);
  }
  insertAdjacentHTML() {}
  _matches(sel) {
    const parts = sel.split(',').map(s => s.trim());
    return parts.some(p => {
      if (p.startsWith('#')) return this.id === p.slice(1);
      const attrMatch = p.match(/\[([^\]=]+)="([^"]+)"\]/);
      if (attrMatch) {
        if (this.getAttribute(attrMatch[1]) !== attrMatch[2]) return false;
      }
      const clsMatches = p.replace(/\[[^\]]+\]/g, '').match(/\.[a-zA-Z0-9_-]+/g) || [];
      return clsMatches.every(c => this.classList.contains(c.slice(1)));
    });
  }
  querySelector(sel) {
    if (sel.startsWith(':scope > ')) {
      const sub = sel.slice(':scope > '.length);
      return this.children.find(c => c._matches(sub)) || null;
    }
    for (const c of this.children) {
      if (c._matches(sel)) return c;
      const found = c.querySelector(sel);
      if (found) return found;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (node) => {
      for (const c of node.children) {
        if (c._matches(sel)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur._matches(sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
}

const msgContainer = new FakeElement('div');
msgContainer.id = 'messages-container';

const ctx = {
  console,
  Date,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Set,
  Map,
  RegExp,
  JSON,
  window: {},
  document: {
    activeElement: null,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => id === 'messages-container' ? msgContainer : msgContainer.querySelector('#' + id),
    querySelectorAll: (sel) => msgContainer.querySelectorAll(sel),
    querySelector: (sel) => msgContainer.querySelector(sel),
  },
  ICONS: { spark: '<svg/>', tool: '<svg/>', brain: '<svg/>', chevRight: '>', chevDown: 'v', chevUp: '^', copy: '', volume: '', refresh: '', close: '' },
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__', '__expert_vault__', '__expert_general__'],
  CORE_ROOM_ID: '__core__',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  latestMasterTasks: [],
  roomLiveStates: {
    'room-child-1': { isRunning: true, feed: '생각하는 중... (12s)' }
  },
  serverStatus: { effort: 'medium', model: 'gemini-4-hydrogen', activeRuns: [] },
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  formatMarkdown: (s) => `<p>${String(s || '')}</p>`,
  filterToolSteps: (steps) => Array.isArray(steps) ? steps.filter(s => s && s.kind !== 'subagent_bypass' && s.tool !== 'bypass') : [],
  buildMsgTimeHtml: () => '<span class="msg-time">15:26</span>',
  safeAvatarIcon: (x) => x || '<svg/>',
  getChildAgentRoomId: (m) => m.bypassedFromRoomId || (m.steps && m.steps[0] && m.steps[0].roomId) || '',
  getAssistantDisplayInfo: (room, m) => ({
    name: m && m.subagentTitle ? `봇개발 (${m.subagentTitle})` : '마스터 에이전트',
    fullName: '마스터 에이전트',
    role: m && m.channel === 'thread_bypass' ? 'coding' : 'master',
    avatarCls: '',
    avatarIcon: '<svg/>',
    roleBadgeHtml: ''
  }),
  getRoomById: (id) => {
    if (id === '__core__') return { id: '__core__', title: '마스터 에이전트', messages: ctx.currentRoom.messages };
    if (id === 'room-child-1') return { id: 'room-child-1', title: '지연 로딩 구현' };
    if (id === 'room-child-2') return { id: 'room-child-2', title: '추가 점검' };
    return null;
  },
  getCurrentRoom: () => ctx.currentRoom,
  getCurrentLiveState: () => ctx.currentLiveState,
  ensureRoomLiveState: () => ctx.currentLiveState,
  isRoomLazyUnloaded: () => false,
  formatLiveStepsSummaryLabel: () => '0 tools',
  updateScrollBottomButton: () => {},
  scrollToBottom: () => {},
  getMessageDateKey: () => '2026-12-06',
  formatDateDividerLabel: () => '오늘',
  isSubAgentReportMessage: () => false,
  handleSafeChildRoomNavigation: () => {},
  currentRoom: null,
  currentLiveState: { isRunning: false, steps: [], streamText: '', feed: '' },
};
ctx.window = ctx;
vm.createContext(ctx);
for (const fp of process.argv.slice(1)) {
  let code = fs.readFileSync(fp, 'utf8');
  if (fp.endsWith('messages-flat-timeline.js')) {
    code = code.replace('const FLAT_CHAT_TIMELINE_MODE = true;', 'const FLAT_CHAT_TIMELINE_MODE = false;');
  }
  vm.runInContext(code, ctx);
}

// Case 1: Parent finished + 2 child slots in same turn -> both nested inside parent .md > .sub-agent-dock
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 1, role: 'user', sender: 'user', text: '작업 진행해줘', groupId: 'g1', createdAt: 1000 },
    { id: 2, role: 'assistant', sender: 'assistant', text: '하위 작업을 시작했습니다.', groupId: 'g1', createdAt: 2000 },
    {
      id: 3, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'room-child-1', subagentTitle: '지연 로딩 구현',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-child-1', taskId: 'mt-1', title: '지연 로딩 구현', status: 'running', reason: '백그라운드 실행 중…' }],
      groupId: 'g1', createdAt: 3000
    },
    {
      id: 4, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'room-child-2', subagentTitle: '추가 점검',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-child-2', taskId: 'mt-2', title: '추가 점검', status: 'queued', reason: '대기열 대기 중…' }],
      groupId: 'g1', createdAt: 4000
    }
  ]
};
ctx.renderMessagesForCurrentRoom(false);

const topLevelRows = msgContainer.querySelectorAll('.msg');
const standaloneSlotRows = msgContainer.querySelectorAll('.sub-agent-slot-row');
const parentBubble = topLevelRows.find(r => r.classList.contains('assistant')).querySelector(':scope > .md');
const dock = parentBubble ? parentBubble.querySelector(':scope > .sub-agent-dock') : null;
const nestedCards = dock ? dock.querySelectorAll('.nested-sub-agent-card') : [];
const placeholders = msgContainer.querySelectorAll('.msg-slot-placeholder');

// Case 2: Live parent running + child slot spawned -> nested inside liveRow's #live-sub-agent-dock
ctx.currentLiveState = { isRunning: true, asstMsgId: 2, steps: [], streamText: '상위봇 응답 중...', feed: '생각하는 중…', startedAt: Date.now() };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 1, role: 'user', sender: 'user', text: '라이브 테스트', groupId: 'g2', createdAt: 1000 },
    { id: 2, role: 'assistant', sender: 'assistant', text: '', groupId: 'g2', createdAt: 2000 },
    {
      id: 3, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'room-child-1', subagentTitle: '지연 로딩 구현',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-child-1', taskId: 'mt-1', title: '지연 로딩 구현', status: 'running', reason: '백그라운드 실행 중…' }],
      groupId: 'g2', createdAt: 3000
    }
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const liveRowEl = msgContainer.querySelector('.live-generating');
const liveDock = liveRowEl ? (liveRowEl.querySelector('#live-sub-agent-dock') || liveRowEl.querySelector('.sub-agent-dock')) : null;
const liveNestedCount = liveDock ? liveDock.querySelectorAll('.nested-sub-agent-card').length : 0;

// Case 3: Orphan slot (no parent assistant row) -> fallback standalone
ctx.currentLiveState = { isRunning: false, steps: [], streamText: '', feed: '' };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 1, role: 'user', sender: 'user', text: '고아 슬롯 테스트', groupId: 'g3', createdAt: 1000 },
    {
      id: 2, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'room-child-1', subagentTitle: '지연 로딩 구현',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-child-1', taskId: 'mt-1', title: '지연 로딩 구현', status: 'running', reason: '백그라운드 실행 중…' }],
      groupId: 'g3', createdAt: 2000
    }
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const orphanStandaloneCount = msgContainer.querySelectorAll('.sub-agent-slot-row').length;

// Case 4: Multi-turn container with prior thread_bypass slots + new running prompt (with liveAsstId)
// Earlier slots (18:17, 18:37) must NOT be pulled into liveRow's #live-sub-agent-dock!
msgContainer.children = [];
ctx.currentLiveState = { isRunning: true, asstMsgId: 405, steps: [], streamText: '', feed: '생각하는 중…', startedAt: 4005 };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 400, role: 'user', sender: 'user', text: 'pdrn 4% 조사', groupId: 'g4', createdAt: 4000 },
    {
      id: 401, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '18:17 결과', bypassedFromRoomId: 'r-41', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-41', taskId: 't-41', title: '스킨케어', status: 'done' }],
      groupId: 'g4', createdAt: 4001
    },
    { id: 402, role: 'user', sender: 'user', text: '나이아신아마이드 있어?', groupId: 'g4', createdAt: 4002 },
    {
      id: 403, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '18:37 결과', bypassedFromRoomId: 'r-42', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-42', taskId: 't-42', title: '스킨케어', status: 'done' }],
      groupId: 'g4', createdAt: 4003
    },
    { id: 404, role: 'user', sender: 'user', text: '왜 안가지고있는거 대답했어?', groupId: 'g4', createdAt: 4004 },
    { id: 405, role: 'assistant', sender: 'assistant', text: '', groupId: 'g4', createdAt: 4005 },
    {
      id: 406, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'r-43', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'r-43', taskId: 't-43', title: '스킨케어', status: 'running', reason: '확인 중…' }],
      groupId: 'g4', createdAt: 4006
    }
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const case4StandaloneCount = msgContainer.querySelectorAll('.sub-agent-slot-row').length;
const case4LiveRowEl = msgContainer.querySelector('.live-generating');
const case4LiveDock = case4LiveRowEl ? (case4LiveRowEl.querySelector('#live-sub-agent-dock') || case4LiveRowEl.querySelector('.sub-agent-dock')) : null;
const case4LiveNestedIds = case4LiveDock ? case4LiveDock.querySelectorAll('.nested-sub-agent-card').map(c => c.getAttribute('data-task-id')) : [];

// Case 5: Multi-turn container with optimistic send (asstMsgId = null) before started arrives
msgContainer.children = [];
ctx.currentLiveState = { isRunning: true, asstMsgId: null, steps: [], streamText: '', feed: '생각하는 중…', startedAt: 4010 };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 400, role: 'user', sender: 'user', text: 'pdrn 4% 조사', groupId: 'g4', createdAt: 4000 },
    {
      id: 401, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '18:17 결과', bypassedFromRoomId: 'r-41', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-41', taskId: 't-41', title: '스킨케어', status: 'done' }],
      groupId: 'g4', createdAt: 4001
    },
    { id: 404, role: 'user', sender: 'user', text: '새 질문', groupId: 'g4', createdAt: 4010 }
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const case5StandaloneCount = msgContainer.querySelectorAll('.sub-agent-slot-row').length;
const case5LiveRowEl = msgContainer.querySelector('.live-generating');
const case5LiveDock = case5LiveRowEl ? (case5LiveRowEl.querySelector('#live-sub-agent-dock') || case5LiveRowEl.querySelector('.sub-agent-dock')) : null;
const case5LiveNestedCount = case5LiveDock ? case5LiveDock.querySelectorAll('.nested-sub-agent-card').length : 0;

// Case 6: Master 1-line delegation ack vs long hybrid reply vs direct answer
msgContainer.children = [];
ctx.currentLiveState = { isRunning: false, asstMsgId: null, steps: [], streamText: '', feed: '' };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 에이전트',
  messages: [
    { id: 500, role: 'user', sender: 'user', text: '일정 확인해줘', groupId: 'g6a', createdAt: 5000 },
    { id: 501, role: 'assistant', sender: 'assistant', text: '세컨브레인 에이전트에서 확인 중입니다.', turnType: 'delegation_ack', groupId: 'g6a', createdAt: 5001 },
    { id: 502, role: 'user', sender: 'user', text: '복합 질문', groupId: 'g6b', createdAt: 5010 },
    { id: 503, role: 'assistant', sender: 'assistant', text: '첫 번째 줄 안내입니다.\n두 번째 줄 설명입니다.\n세 번째 줄 추가 본문이므로 일반 버블을 유지합니다.', turnType: 'delegation_ack', groupId: 'g6b', createdAt: 5011 },
    { id: 504, role: 'user', sender: 'user', text: '직접 질문', groupId: 'g6c', createdAt: 5020 },
    { id: 505, role: 'assistant', sender: 'assistant', text: '직접 답변입니다.', turnType: 'direct_answer', groupId: 'g6c', createdAt: 5021 }
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const case6AckRow = msgContainer.querySelector('[data-msg-id="501"]');
const case6LongRow = msgContainer.querySelector('[data-msg-id="503"]');
const case6DirectRow = msgContainer.querySelector('[data-msg-id="505"]');

console.log(JSON.stringify({
  case1TopLevelRows: topLevelRows.length,
  case1StandaloneSlotRows: standaloneSlotRows.length,
  case1HasDockInParentBubble: Boolean(dock),
  case1NestedCards: nestedCards.length,
  case1Placeholders: placeholders.length,
  case2LiveNestedCount: liveNestedCount,
  case3OrphanStandaloneCount: orphanStandaloneCount,
  case4StandaloneCount,
  case4LiveNestedIds,
  case5StandaloneCount,
  case5LiveNestedCount,
  case6AckHasClass: Boolean(case6AckRow && case6AckRow.classList.contains('is-delegation-ack')),
  case6LongHasClass: Boolean(case6LongRow && case6LongRow.classList.contains('is-delegation-ack')),
  case6DirectHasClass: Boolean(case6DirectRow && case6DirectRow.classList.contains('is-delegation-ack')),
}));
"""
        res = subprocess.run(
            ["node", "-e", script, *(str(p) for p in MESSAGES_JS_FILES)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip())
        # Case 1: 1 user row + 1 parent assistant row (no standalone slot rows!)
        self.assertEqual(data["case1TopLevelRows"], 2)
        self.assertEqual(data["case1StandaloneSlotRows"], 0)
        self.assertTrue(data["case1HasDockInParentBubble"])
        self.assertEqual(data["case1NestedCards"], 2)
        self.assertEqual(data["case1Placeholders"], 2)
        # Case 2: 1 slot nested inside liveRow's #live-sub-agent-dock
        self.assertEqual(data["case2LiveNestedCount"], 1)
        # Case 3: Orphan slot still renders standalone
        self.assertEqual(data["case3OrphanStandaloneCount"], 1)
        # Case 4: Earlier thread_bypass slots stay standalone; only current turn's slot nests in liveRow
        self.assertEqual(data["case4StandaloneCount"], 2)
        self.assertEqual(data["case4LiveNestedIds"], ["t-43"])
        # Case 5: Optimistic send (asstMsgId=null) does not pull earlier slot into liveRow
        self.assertEqual(data["case5StandaloneCount"], 1)
        self.assertEqual(data["case5LiveNestedCount"], 0)
        # Case 6: Master 1-line delegation ack gets sub-style class, long/direct replies do not
        self.assertTrue(data["case6AckHasClass"])
        self.assertFalse(data["case6LongHasClass"])
        self.assertFalse(data["case6DirectHasClass"])

    def test_collapsed_container_shows_nested_running_card(self):
        css_text = "\n".join(p.read_text(encoding="utf-8") for p in CHAT_CSS_FILES)
        self.assertIn(
            ".chat-turn-container.is-collapsed.has-running-chat .turn-body > .msg:not(.is-running-chat):not(:has(.is-running-chat))",
            css_text,
        )
        self.assertIn(
            ".chat-turn-container.is-collapsed.has-running-chat .turn-body > .msg:not(.is-running-chat):has(.is-running-chat) > :is(.assistant-head, .steps, .msg-actions)",
            css_text,
        )
        self.assertIn(
            ".chat-turn-container.is-collapsed.has-running-chat .sub-agent-dock > .nested-sub-agent-card:not(.is-running-chat)",
            css_text,
        )
        js_text = "\n".join(p.read_text(encoding="utf-8") for p in MESSAGES_JS_FILES)
        self.assertIn("parentCard.classList.toggle('is-running-chat', normStatus === 'running')", js_text)
        self.assertIn("turnContainerEl.classList.toggle('has-running-chat', stillRunning)", js_text)
        self.assertIn(".msg.assistant.is-delegation-ack > .md", css_text)
        self.assertIn(".msg.assistant.is-delegation-ack > .md > :not(.sub-agent-dock)", css_text)


if __name__ == "__main__":
    unittest.main()
