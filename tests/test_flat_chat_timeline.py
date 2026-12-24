"""플랫 카톡방 타임라인 및 질문-응답 1:1 인용바 단위 테스트."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, unittest_run_loop

from bot.web import rooms_queries, turn_context


class TestFlatTimelineBackend(unittest.TestCase):
    def test_resolve_turn_group_context_assigns_unique_locked_group_id(self) -> None:
        fake_db = MagicMock()
        fake_db.get_messages.return_value = [
            {"id": 1, "role": "user", "text": "첫 질문", "groupId": "grp-first", "createdAt": 100.0},
            {"id": 2, "role": "assistant", "text": "첫 답", "groupId": "grp-first", "createdAt": 101.0},
        ]
        with patch.dict(os.environ, {"WEB_TURN_CONTAINER_CLASSIFY": "0"}, clear=False):
            ctx1 = turn_context.resolve_turn_group_context(
                room_key="__core__",
                channel="web",
                is_new_session=False,
                user_msg_id=None,
                group_id=None,
                reply_to_group_id=None,
                current_chat_db=fake_db,
            )
            ctx2 = turn_context.resolve_turn_group_context(
                room_key="__core__",
                channel="web",
                is_new_session=False,
                user_msg_id=None,
                group_id=None,
                reply_to_group_id=None,
                current_chat_db=fake_db,
            )
        self.assertTrue(ctx1["active_group_id"].startswith("grp-"))
        self.assertTrue(ctx2["active_group_id"].startswith("grp-"))
        self.assertNotEqual(ctx1["active_group_id"], ctx2["active_group_id"])
        self.assertTrue(ctx1["turn_group_state"]["locked"])
        self.assertTrue(ctx2["turn_group_state"]["locked"])


class TestFlatTimelineHistoryRoute(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/chat/history", rooms_queries.handle_chat_history)
        return app

    @unittest_run_loop
    async def test_non_lazy_history_attaches_delegated_subagents(self) -> None:
        fake_db = MagicMock()
        fake_db.get_room.return_value = {"id": "__core__", "workdir": "/tmp"}
        sample_msgs = [{"id": 10, "role": "assistant", "text": "위임합니다"}]
        with (
            patch.object(rooms_queries, "_load_hidden_rooms", return_value=set()),
            patch.object(rooms_queries, "chat_db", fake_db),
            patch.object(rooms_queries, "_load_room_messages", return_value=sample_msgs),
            patch.object(rooms_queries, "_attach_delegated_subagents") as mock_attach,
            patch("bot.web.runtime_state.get_live_run_for_room", return_value=None),
        ):
            resp = await self.client.get("/api/chat/history?roomId=__core__")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            mock_attach.assert_called_once()


class TestFlatTimelineFrontendContract(unittest.TestCase):
    def test_flat_timeline_js_and_light_css(self) -> None:
        static_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "src", "bot", "web", "static",
        )
        with open(os.path.join(static_dir, "js", "messages-turns.js"), "r", encoding="utf-8") as fh:
            turns_js = fh.read()
        self.assertIn("const FLAT_CHAT_TIMELINE_MODE = true;", turns_js)
        self.assertIn("function resolveReplyTargetForFlatEntry(", turns_js)
        self.assertIn("function shouldShowReplyQuote(", turns_js)
        self.assertIn("function jumpToMessageByIndex(", turns_js)
        self.assertIn("function renderFlatChronologicalThread(", turns_js)
        self.assertIn("function hasLinkedSubAgentInFlatEntries(", turns_js)
        self.assertIn("function getFlatDelegationAckDisposition(", turns_js)
        self.assertIn("function buildCompactDelegationStatusDom(", turns_js)
        self.assertIn("에 대한 응답", turns_js)

        with open(os.path.join(static_dir, "css", "chat-turns.css"), "r", encoding="utf-8") as fh:
            turns_css = fh.read()
        self.assertIn(".thread.is-flat-timeline", turns_css)
        self.assertIn(".msg-reply-quote", turns_css)
        self.assertIn(".flat-delegation-status", turns_css)
        self.assertIn(".flat-delegation-dot", turns_css)
        self.assertIn("jumpHighlightPulse", turns_css)
        # 다크 테마 색상 하드코딩 금지 검증
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden, turns_css)

    def test_flat_timeline_hides_noisy_delegation_ack_preserves_quote_and_direct_answers(self) -> None:
        root = Path(__file__).resolve().parent.parent
        js_files = [
            root / "src" / "bot" / "web" / "static" / "js" / fname
            for fname in ("messages-subagents.js", "messages-actions.js", "messages.js", "messages-turns.js")
        ]
        script = r"""
const fs = require('fs');
const vm = require('vm');

class FakeClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromAttr(val) { this.set = new Set(String(val || '').split(/\s+/).filter(Boolean)); }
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
  get nextSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return (i >= 0 && i + 1 < this.parentNode.children.length) ? this.parentNode.children[i + 1] : null;
  }
  get firstChild() { return this.children.length > 0 ? this.children[0] : null; }
  set className(val) { this._className = String(val || ''); this.classList._syncFromAttr(this._className); }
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
      if (attrMatch && this.getAttribute(attrMatch[1]) !== attrMatch[2]) return false;
      const clsMatches = p.replace(/\[[^\]]+\]/g, '').match(/\.[a-zA-Z0-9_-]+/g) || [];
      return clsMatches.every(c => this.classList.contains(c.slice(1)));
    });
  }
  querySelector(sel) {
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
  console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, RegExp, JSON,
  setTimeout, clearTimeout,
  window: {},
  document: {
    activeElement: null,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => id === 'messages-container' ? msgContainer : msgContainer.querySelector('#' + id),
    querySelectorAll: (sel) => msgContainer.querySelectorAll(sel),
    querySelector: (sel) => msgContainer.querySelector(sel),
  },
  ICONS: { spark: '<svg/>', tool: '<svg/>', brain: '<svg/>', chevRight: '>', chevDown: 'v', chevUp: '^', copy: '', volume: '', refresh: '', close: '', edit: '', trash: '', stop: '', share: '' },
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__', '__expert_vault__', '__expert_general__'],
  CORE_ROOM_ID: '__core__',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  latestMasterTasks: [],
  roomLiveStates: { 'r-skin': { isRunning: true, feed: '생각하는 중...' } },
  serverStatus: { effort: 'medium', model: 'gemini-4-hydrogen', activeRuns: [] },
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  formatMarkdown: (s) => `<p>${String(s || '')}</p>`,
  filterToolSteps: (steps) => Array.isArray(steps) ? steps.filter(s => s && s.kind !== 'subagent_bypass' && s.tool !== 'bypass') : [],
  buildMsgTimeHtml: () => '<span class="msg-time">00:29</span>',
  safeAvatarIcon: (x) => x || '<svg/>',
  getChildAgentRoomId: (m) => m.bypassedFromRoomId || (m.steps && m.steps[0] && m.steps[0].roomId) || '',
  getAssistantDisplayInfo: (room, m) => ({
    name: m && m.subagentTitle ? m.subagentTitle : '마스터',
    fullName: m && m.subagentTitle ? m.subagentTitle : '마스터 에이전트',
    role: m && m.channel === 'thread_bypass' ? 'skincare' : 'master',
    avatarCls: '', avatarIcon: '<svg/>', roleBadgeHtml: ''
  }),
  getRoomById: (id) => (id === '__core__' ? ctx.currentRoom : { id, title: '스킨케어' }),
  getCurrentRoom: () => ctx.currentRoom,
  getCurrentLiveState: () => ctx.currentLiveState,
  ensureRoomLiveState: () => ctx.currentLiveState,
  isRoomLazyUnloaded: () => false,
  formatLiveStepsSummaryLabel: () => '0 tools',
  updateScrollBottomButton: () => {},
  scrollToBottom: () => {},
  scrollToBottomIfNear: () => {},
  initMessagesScrollListeners: () => {},
  getMessageDateKey: (ts) => ts >= 90000 ? '2026-12-26' : '2026-12-25',
  formatDateDividerLabel: (ts) => ts >= 90000 ? '2026년 12월 26일' : '2026년 12월 25일',
  isSubAgentReportMessage: () => false,
  handleSafeChildRoomNavigation: () => {},
  isAutoScrollPinned: true,
  isProgrammaticScroll: false,
  _lastScrollTop: 0,
  currentRoom: null,
  currentLiveState: { isRunning: false, steps: [], streamText: '', feed: '' },
};
ctx.window = ctx;
vm.createContext(ctx);
for (const fp of process.argv.slice(1)) {
  vm.runInContext(fs.readFileSync(fp, 'utf8'), ctx);
}

ctx.currentRoom = {
  id: '__core__',
  title: '마스터 오케스트레이션',
  messages: [
    // 1. user -> master ack -> thread_bypass done (same groupId)
    { id: 101, role: 'user', sender: 'user', text: '어제레티날안하고 그냥 러션만 바르고잤어', groupId: 'g1', createdAt: 1000 },
    { id: 102, role: 'assistant', sender: 'assistant', text: '스킨케어 에이전트에서 12/23 이력을 정정하고 오늘 밤(12/24 PM) 루틴을 다시 추천 중입니다.', groupId: 'g1', createdAt: 2000 },
    {
      id: 103, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '결론: 오늘 밤 루틴 확정', bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-skin', taskId: 't-1', title: '스킨케어', status: 'done' }],
      groupId: 'g1', createdAt: 3000
    },
    // 2. user -> running slot placeholder -> master ack (live WS reverse order)
    { id: 201, role: 'user', sender: 'user', text: '아침 루틴 알려줘', groupId: 'g2', createdAt: 4000 },
    {
      id: 202, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'r-skin', taskId: 't-2', title: '스킨케어', status: 'running' }],
      groupId: 'g2', createdAt: 5000
    },
    { id: 203, role: 'assistant', sender: 'assistant', text: '스킨케어 에이전트에서 확인 중입니다.', groupId: 'g2', createdAt: 5500 },
    // 3. direct short answer (no subagent)
    { id: 301, role: 'user', sender: 'user', text: '상태 어때?', groupId: 'g3', createdAt: 6000 },
    { id: 302, role: 'assistant', sender: 'assistant', text: '정상 동작 중입니다.', groupId: 'g3', createdAt: 6500 },
    // 4. hybrid 3-line answer + subagent
    { id: 401, role: 'user', sender: 'user', text: '복합 질문', groupId: 'g4', createdAt: 7000 },
    { id: 402, role: 'assistant', sender: 'assistant', text: '첫 줄 설명입니다.\n두 번째 줄 설명입니다.\n세 번째 줄이므로 일반 버블 유지합니다.', groupId: 'g4', createdAt: 7500 },
    {
      id: 403, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '하위 완료 답변', bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-skin', taskId: 't-4', title: '스킨케어', status: 'done' }],
      groupId: 'g4', createdAt: 8000
    },
    // 5. legacy same groupId across two user turns
    { id: 501, role: 'user', sender: 'user', text: '첫 레거시 질문', groupId: 'g5', createdAt: 9000 },
    { id: 502, role: 'assistant', sender: 'assistant', text: '하위 에이전트에서 처리 중입니다.', groupId: 'g5', createdAt: 9100 },
    {
      id: 503, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '첫 레거시 완료', bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-skin', taskId: 't-5', title: '스킨케어', status: 'done' }],
      groupId: 'g5', createdAt: 9200
    },
    { id: 504, role: 'user', sender: 'user', text: '고마워', groupId: 'g5', createdAt: 9300 },
    { id: 505, role: 'assistant', sender: 'assistant', text: '확인했습니다.', groupId: 'g5', createdAt: 9400 },
    // 6. explicit delegation_ack without linked slot yet
    { id: 601, role: 'user', sender: 'user', text: '일정 확인해줘', groupId: 'g6', createdAt: 10000 },
    { id: 602, role: 'assistant', sender: 'assistant', text: '세컨브레인 에이전트에서 확인 중입니다.', turnType: 'delegation_ack', delegatedRooms: [{ roomId: 'r-pending', status: 'running' }], groupId: 'g6', createdAt: 10100 },
  ]
};

ctx.renderMessagesForCurrentRoom(false);
const byId = (id) => msgContainer.querySelector(`[data-msg-id="${id}"]`);
const el103 = byId(103);
const quote103 = el103 ? el103.querySelector('.msg-reply-quote') : null;
const el602 = byId(602);

console.log(JSON.stringify({
  has102: Boolean(byId(102)),
  has103: Boolean(el103),
  quote103Html: quote103 ? quote103.innerHTML : '',
  has202: Boolean(byId(202)),
  has203: Boolean(byId(203)),
  has302: Boolean(byId(302)),
  is302Normal: Boolean(byId(302) && !byId(302).classList.contains('flat-delegation-status')),
  has402: Boolean(byId(402)),
  has403: Boolean(byId(403)),
  has502: Boolean(byId(502)),
  has505: Boolean(byId(505)),
  is505Normal: Boolean(byId(505) && !byId(505).classList.contains('flat-delegation-status')),
  has602: Boolean(el602),
  is602Compact: Boolean(el602 && el602.classList.contains('flat-delegation-status')),
  el602HasActions: Boolean(el602 && el602.querySelector('.msg-actions')),
  el602HasModelTag: Boolean(el602 && el602.querySelector('.model-tag')),
  el602HasRunningDot: Boolean(el602 && el602.innerHTML.includes('is-running')),
}));
"""
        res = subprocess.run(
            ["node", "-e", script, *(str(p) for p in js_files)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip())
        # Case 1: noisy master ack hidden, subagent result keeps quote bar pointing to original user question
        self.assertFalse(data["has102"])
        self.assertTrue(data["has103"])
        self.assertIn("어제레티날안하고 그냥 러션만 바르고잤어", data["quote103Html"])
        # Case 2: reverse-order ack hidden, running slot kept
        self.assertTrue(data["has202"])
        self.assertFalse(data["has203"])
        # Case 3: direct short answer kept as normal bubble
        self.assertTrue(data["has302"])
        self.assertTrue(data["is302Normal"])
        # Case 4: long hybrid master reply kept alongside subagent response
        self.assertTrue(data["has402"])
        self.assertTrue(data["has403"])
        # Case 5: legacy shared groupId hides only Turn 1 ack, keeps Turn 2 direct answer
        self.assertFalse(data["has502"])
        self.assertTrue(data["has505"])
        self.assertTrue(data["is505Normal"])
        # Case 6: unlinked explicit delegation_ack renders as compact 1-line status without actions/model tag
        self.assertTrue(data["has602"])
        self.assertTrue(data["is602Compact"])
        self.assertFalse(data["el602HasActions"])
        self.assertFalse(data["el602HasModelTag"])
        self.assertTrue(data["el602HasRunningDot"])


if __name__ == "__main__":
    unittest.main()
