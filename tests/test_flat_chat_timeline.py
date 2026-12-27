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
        turns_js = ""
        for fname in ("messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
            with open(os.path.join(static_dir, "js", fname), "r", encoding="utf-8") as fh:
                turns_js += fh.read() + "\n"
        self.assertIn("const FLAT_CHAT_TIMELINE_MODE = true;", turns_js)
        self.assertIn("function resolveReplyTargetForFlatEntry(", turns_js)
        self.assertIn("function shouldShowReplyQuote(", turns_js)
        self.assertIn("function jumpToMessageByIndex(", turns_js)
        self.assertIn("function renderFlatChronologicalThread(", turns_js)
        self.assertIn("function hasLinkedSubAgentInFlatEntries(", turns_js)
        self.assertIn("function getFlatDelegationAckDisposition(", turns_js)
        self.assertIn("function buildCompactDelegationStatusDom(", turns_js)
        self.assertIn("function stripLeadingInterimPreamble(", turns_js)
        self.assertIn("function buildFlatTimelineRenderItems(", turns_js)
        self.assertIn("function buildConsolidatedFlatBubbleDom(", turns_js)
        self.assertIn("function openAllResponsesModal(", turns_js)
        self.assertIn("에 대한 응답", turns_js)

        with open(os.path.join(static_dir, "css", "chat-turns.css"), "r", encoding="utf-8") as fh:
            turns_css = fh.read()
        self.assertIn(".thread.is-flat-timeline", turns_css)
        self.assertIn(".msg-reply-quote", turns_css)
        self.assertIn(".flat-delegation-status", turns_css)
        self.assertIn(".flat-delegation-dot", turns_css)
        self.assertIn(".btn-view-all-responses", turns_css)
        self.assertIn(".is-consolidated-bubble", turns_css)
        self.assertIn(".all-responses-modal-body", turns_css)
        self.assertIn("jumpHighlightPulse", turns_css)
        # 다크 테마 색상 하드코딩 금지 검증
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden, turns_css)

        with open(os.path.join(static_dir, "index.html"), "r", encoding="utf-8") as fh:
            index_html = fh.read()
        self.assertIn('id="modal-all-responses"', index_html)
        self.assertIn('id="modal-all-responses-body"', index_html)

    def test_single_bubble_per_question_and_view_all_modal(self) -> None:
        root = Path(__file__).resolve().parent.parent
        js_files = [
            root / "src" / "bot" / "web" / "static" / "js" / fname
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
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
const modalTitleEl = new FakeElement('div');
modalTitleEl.id = 'modal-all-responses-title';
const modalBodyEl = new FakeElement('div');
modalBodyEl.id = 'modal-all-responses-body';
const openedModals = [];

const serializeText = (el) => {
  if (!el) return '';
  let out = el.innerHTML + ' ' + el.textContent;
  el.children.forEach(c => { out += ' ' + serializeText(c); });
  return out;
};

const ctx = {
  console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, RegExp, JSON,
  setTimeout, clearTimeout,
  window: {},
  document: {
    activeElement: null,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => {
      if (id === 'messages-container') return msgContainer;
      if (id === 'modal-all-responses-title') return modalTitleEl;
      if (id === 'modal-all-responses-body') return modalBodyEl;
      return msgContainer.querySelector('#' + id);
    },
    querySelectorAll: (sel) => msgContainer.querySelectorAll(sel),
    querySelector: (sel) => msgContainer.querySelector(sel),
  },
  openModal: (id) => { openedModals.push(id); },
  closeModal: () => {},
  ICONS: { spark: '<svg/>', tool: '<svg/>', brain: '<svg/>', chevRight: '>', chevDown: 'v', chevUp: '^', copy: '', volume: '', refresh: '', close: '', edit: '', trash: '', stop: '', share: '' },
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__', '__expert_vault__', '__expert_general__'],
  CORE_ROOM_ID: '__core__',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  latestMasterTasks: [],
  roomLiveStates: { 'r-skin': { isRunning: true, feed: '생각하는 중...' }, 'r-live': { isRunning: true, feed: '실행 중...' } },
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
  getRoomById: (id) => (id === '__core__' ? ctx.currentRoom : { id, title: id }),
  getCurrentRoom: () => ctx.currentRoom,
  getCurrentLiveState: () => ctx.currentLiveState,
  ensureRoomLiveState: () => ctx.currentLiveState,
  isRoomLazyUnloaded: () => false,
  formatLiveStepsSummaryLabel: () => '0 tools',
  updateScrollBottomButton: () => {},
  scrollToBottom: () => {},
  scrollToBottomIfNear: () => {},
  initMessagesScrollListeners: () => {},
  getMessageDateKey: () => '2026-12-25',
  formatDateDividerLabel: () => '2026년 12월 25일',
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

// Scenario A: single delegation replace + preamble strip + parallel consolidated + interleaved A/B + direct + independent schedule + modal
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 오케스트레이션',
  messages: [
    // 1. 단일 위임 대체 + 진행 중 서두 제거
    { id: 101, role: 'user', sender: 'user', text: '오늘 피부 루틴 알려줘', groupId: 'g1', createdAt: 1000 },
    { id: 102, role: 'assistant', sender: 'assistant', text: '스킨케어 에이전트에서 오늘 밤 루틴을 추천 중입니다.', groupId: 'g1', createdAt: 1100 },
    {
      id: 103, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '`gemini-consult`로 오늘(12/24 목) 레티날 루틴을 검증 중입니다. 완료되는 대로 답변드리겠습니다.\n\n**결론: 오늘 밤은 넘버즈인 3번 + 레티날 300ppm 샌드위치를 추천합니다.**',
      bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-skin', taskId: 't-1', title: '스킨케어', status: 'done' }],
      groupId: 'g1', createdAt: 1200
    },
    // 2. 병렬 다중 하위 응답 통합
    { id: 201, role: 'user', sender: 'user', text: '캘린더 자동 등록해줘', groupId: 'g2', createdAt: 2000 },
    { id: 202, role: 'assistant', sender: 'assistant', text: '세컨브레인과 봇개발 에이전트에서 병렬로 진행 중입니다.', groupId: 'g2', createdAt: 2100 },
    {
      id: 203, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '구글 캘린더 등록 및 볼트 동기화를 완료했습니다.',
      bypassedFromRoomId: 'r-vault', subagentTitle: '세컨브레인',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-vault', taskId: 't-2a', title: '세컨브레인', status: 'done' }],
      groupId: 'g2', createdAt: 2200
    },
    {
      id: 204, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '단위 테스트 실행 결과를 기다리고 있습니다.\n3개 계층 지침에 자동 등록 규칙을 영구 반영했습니다.',
      bypassedFromRoomId: 'r-code', subagentTitle: '봇개발',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-code', taskId: 't-2b', title: '봇개발', status: 'done' }],
      groupId: 'g2', createdAt: 2300
    },
    // 3. 동시 다중 질문 A, B (B가 먼저 완료, A가 나중에 완료)
    { id: 301, role: 'user', sender: 'user', text: '질문 A 내용', groupId: 'gA', createdAt: 3000 },
    { id: 302, role: 'assistant', sender: 'assistant', text: '에이전트에서 A를 처리 중입니다.', groupId: 'gA', createdAt: 3100 },
    { id: 303, role: 'user', sender: 'user', text: '질문 B 내용', groupId: 'gB', createdAt: 3200 },
    { id: 304, role: 'assistant', sender: 'assistant', text: '에이전트에서 B를 처리 중입니다.', groupId: 'gB', createdAt: 3300 },
    {
      id: 305, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: 'B에 대한 최종 답변입니다.',
      bypassedFromRoomId: 'r-b', subagentTitle: '세컨브레인',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-b', taskId: 't-b', title: '세컨브레인', status: 'done' }],
      groupId: 'gB', createdAt: 3400
    },
    {
      id: 306, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: 'A에 대한 최종 답변입니다.',
      bypassedFromRoomId: 'r-a', subagentTitle: '봇개발',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-a', taskId: 't-a', title: '봇개발', status: 'done' }],
      groupId: 'gA', createdAt: 3500
    },
    // 4. 직접 짧은 답변 (노이즈 없음)
    { id: 401, role: 'user', sender: 'user', text: '상태 어때?', groupId: 'gDirect', createdAt: 4000 },
    { id: 402, role: 'assistant', sender: 'assistant', text: '정상 동작 중입니다.', groupId: 'gDirect', createdAt: 4100 },
    // 5. 독립 정기 스케줄 보고 (이전 user와 다른 groupId)
    { id: 501, role: 'assistant', sender: 'assistant', channel: 'schedule_trigger', text: '스킨케어 에이전트에서 저녁 루틴을 작성 중입니다.', groupId: 'grp-sched', createdAt: 5000 },
    {
      id: 502, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '정기 스케줄 저녁 스킨케어 브리핑 결과입니다.',
      bypassedFromRoomId: 'r-skin', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'r-skin', taskId: 't-sched', title: '스킨케어', status: 'done' }],
      groupId: 'grp-sched', createdAt: 5100
    },
  ]
};
ctx.renderMessagesForCurrentRoom(false);

const thread = msgContainer.querySelector('.thread');
const rows = thread ? thread.children.filter(c => c.classList.contains('msg')) : [];
const rowIds = rows.map(r => r.getAttribute('data-msg-id'));
const byId = (id) => rows.find(r => r.getAttribute('data-msg-id') === String(id));

const el103 = byId(103);
const text103 = serializeText(el103);
const btn103 = el103 ? el103.querySelector('.btn-view-all-responses') : null;

const el204 = byId(204);
const text204 = serializeText(el204);
const btn204 = el204 ? el204.querySelector('.btn-view-all-responses') : null;

const el306 = byId(306);
const quote306 = el306 ? el306.querySelector('.msg-reply-quote') : null;

const el402 = byId(402);
const el502 = byId(502);

// Modal check for bucket 1 (id 103)
if (btn103) {
  ctx.openAllResponsesModal(btn103.getAttribute('data-bucket-key'));
}
const modalTitle = modalTitleEl.textContent;
const modalBodyHtml = modalBodyEl.innerHTML;

// Scenario B: live running + existing pending slot -> no duplicate liveRow
msgContainer.children = [];
ctx.currentLiveState = { isRunning: true, asstMsgId: null, steps: [], streamText: '', feed: '실행 중…', startedAt: 6000 };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 오케스트레이션',
  messages: [
    { id: 601, role: 'user', sender: 'user', text: '라이브 테스트 질문', groupId: 'gLive', createdAt: 6000 },
    {
      id: 602, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'r-live', subagentTitle: '스킨케어',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'r-live', taskId: 't-live', title: '스킨케어', status: 'running' }],
      groupId: 'gLive', createdAt: 6100
    },
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const liveRowCount = msgContainer.querySelectorAll('.live-generating').length;
const pendingSlotCount = msgContainer.querySelectorAll('[data-msg-id="602"]').length;

// Scenario C: consolidated bubble with substantive master reply + pending subagent slot shows actions and live preview
msgContainer.children = [];
ctx.roomLiveStates = {
  'r-dev': {
    isRunning: true,
    feed: 'messages-turns.js 수정 중…',
    steps: [{ kind: 'tool', tool: 'edit_file', title: 'edit_file(messages-turns.js)', status: 'running' }],
    streamText: '하위 채팅 실시간 진행 내용을 마스터 타임라인에 표시합니다.',
  }
};
ctx.currentLiveState = { isRunning: false, asstMsgId: null, steps: [], streamText: '', feed: '' };
ctx.currentRoom = {
  id: '__core__',
  title: '마스터 오케스트레이션',
  messages: [
    { id: 701, role: 'user', sender: 'user', text: '하위 채팅 내용 왜 안 보여?', groupId: 'gConsPending', createdAt: 7000 },
    { id: 702, role: 'assistant', sender: 'assistant', text: '제 판단 실수였습니다. 상단 헤더와 실행 중 배지 제거를 같은 작업으로 오인했습니다.\n- 완료됨: 상단 메시지 헤더 중복 배지 제거\n- 재시작함: 봇개발 에이전트에서 상단 헤더 2줄 개편 작업을 다시 진행 중입니다.', groupId: 'gConsPending', createdAt: 7100 },
    {
      id: 703, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
      text: '', isSlotPlaceholder: true, bypassedFromRoomId: 'r-dev', subagentTitle: '봇개발',
      steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'r-dev', taskId: 't-dev', title: '봇개발', status: 'running', instructionPreview: '원인 분석 후 수정' }],
      groupId: 'gConsPending', createdAt: 7200
    },
  ]
};
ctx.renderMessagesForCurrentRoom(false);
const el702 = msgContainer.querySelector('[data-msg-id="702"]');
const pendingSec703 = el702 ? el702.querySelector('.consolidated-section.is-pending-section[data-child-room-id="r-dev"]') : null;
const pendingSec703Text = serializeText(pendingSec703);

console.log(JSON.stringify({
  rowIds,
  has102: Boolean(byId(102)),
  text103HasConclusion: text103.includes('**결론: 오늘 밤은 넘버즈인 3번'),
  text103HasPreamble: text103.includes('검증 중입니다'),
  btn103Text: btn103 ? btn103.textContent : '',
  quote103Text: el103 && el103.querySelector('.msg-reply-quote') ? el103.querySelector('.msg-reply-quote').innerHTML : '',
  has202: Boolean(byId(202)),
  has203: Boolean(byId(203)),
  is204Consolidated: Boolean(el204 && el204.classList.contains('is-consolidated-bubble')),
  text204HasVault: text204.includes('구글 캘린더 등록 및 볼트 동기화를 완료했습니다.'),
  text204HasCode: text204.includes('3개 계층 지침에 자동 등록 규칙을 영구 반영했습니다.'),
  text204HasPreamble: text204.includes('단위 테스트 실행 결과를 기다리고 있습니다'),
  btn204Text: btn204 ? btn204.textContent : '',
  interleavedOrderOk: rowIds.indexOf('301') < rowIds.indexOf('303') && rowIds.indexOf('303') < rowIds.indexOf('305') && rowIds.indexOf('305') < rowIds.indexOf('306'),
  quote306HasA: Boolean(quote306 && quote306.innerHTML.includes('질문 A 내용')),
  has402: Boolean(el402),
  el402Text: serializeText(el402),
  el402HasBtn: Boolean(el402 && el402.querySelector('.btn-view-all-responses')),
  has501: Boolean(byId(501)),
  has502: Boolean(el502),
  el502HasQuote: Boolean(el502 && el502.querySelector('.msg-reply-quote')),
  openedModals,
  modalTitle,
  modalHasQuestion: modalBodyHtml.includes('오늘 피부 루틴 알려줘'),
  modalHasAck: modalBodyHtml.includes('스킨케어 에이전트에서 오늘 밤 루틴을 추천 중입니다.'),
  modalHasRawPreamble: modalBodyHtml.includes('검증 중입니다. 완료되는 대로 답변드리겠습니다.'),
  liveRowCount,
  pendingSlotCount,
  hasPendingSec703: Boolean(pendingSec703),
  pendingSec703HasThreadBtn: pendingSec703Text.includes('consolidated-thread-link') && pendingSec703Text.includes('스레드 ↗'),
  pendingSec703HasOpenRoomBtn: pendingSec703Text.includes('consolidated-open-room-link') && pendingSec703Text.includes('원본 방 열기'),
  pendingSec703HasFeed: pendingSec703Text.includes('messages-turns.js 수정 중…'),
  pendingSec703HasStep: pendingSec703Text.includes('edit_file(messages-turns.js)'),
  pendingSec703HasStream: pendingSec703Text.includes('하위 채팅 실시간 진행 내용을 마스터 타임라인에 표시합니다.'),
}));
"""
        res = subprocess.run(
            ["node", "-e", script, *(str(p) for p in js_files)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip())
        # 1. 단일 위임 대체 + 서두 제거
        self.assertFalse(data["has102"])
        self.assertTrue(data["text103HasConclusion"])
        self.assertFalse(data["text103HasPreamble"])
        self.assertEqual(data["btn103Text"], "모든 응답 보기 (2)")
        self.assertIn("오늘 피부 루틴 알려줘", data["quote103Text"])
        # 2. 병렬 다중 하위 응답 통합 (1말풍선)
        self.assertFalse(data["has202"])
        self.assertFalse(data["has203"])
        self.assertTrue(data["is204Consolidated"])
        self.assertTrue(data["text204HasVault"])
        self.assertTrue(data["text204HasCode"])
        self.assertFalse(data["text204HasPreamble"])
        self.assertEqual(data["btn204Text"], "모든 응답 보기 (3)")
        # 3. 동시 다중 질문 A, B 도착순 대체
        self.assertTrue(data["interleavedOrderOk"], f"Unexpected order: {data['rowIds']}")
        self.assertTrue(data["quote306HasA"])
        # 4. 직접 짧은 답변 유지
        self.assertTrue(data["has402"])
        self.assertIn("정상 동작 중입니다.", data["el402Text"])
        self.assertFalse(data["el402HasBtn"])
        # 5. 독립 정기 스케줄 보고 분리
        self.assertFalse(data["has501"])
        self.assertTrue(data["has502"])
        self.assertFalse(data["el502HasQuote"])
        # 6. 모든 응답 보기 모달
        self.assertEqual(data["openedModals"], ["modal-all-responses"])
        self.assertEqual(data["modalTitle"], "모든 응답 보기 (2건)")
        self.assertTrue(data["modalHasQuestion"])
        self.assertTrue(data["modalHasAck"])
        self.assertTrue(data["modalHasRawPreamble"])
        # 7. 대기 중 liveRow 중복 제거
        self.assertEqual(data["liveRowCount"], 0)
        self.assertEqual(data["pendingSlotCount"], 1)
        # 8. 통합 말풍선 내 대기 슬롯 스레드 버튼 및 실시간 진행 내용 표시 (원본 방 열기는 상세 모달로 통합)
        self.assertTrue(data["hasPendingSec703"])
        self.assertTrue(data["pendingSec703HasThreadBtn"])
        self.assertFalse(data["pendingSec703HasOpenRoomBtn"])
        self.assertTrue(data["pendingSec703HasFeed"])
        self.assertFalse(data["pendingSec703HasStep"])
        self.assertTrue(data["pendingSec703HasStream"])


if __name__ == "__main__":
    unittest.main()
