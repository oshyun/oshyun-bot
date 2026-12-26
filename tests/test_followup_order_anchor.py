"""후속 지시(send/steer/queue/reply) 정렬 고정·버킷 앵커 불변·슬롯 taskId 격리 회귀 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.room_queue as room_queue
import bot.web.runtime_state as runtime_state
import bot.web.turn_context as turn_context


class TestFollowupOrderingBackend(unittest.TestCase):
    """백엔드 후속 지시 groupId 격리·steer 슬롯 메타 브로드캐스트·liveRun taskId 직렬화 검증."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def test_flat_mode_explicit_reply_gets_fresh_group_id_while_keeping_reply_context(self) -> None:
        """플랫 모드에서 reply_to_group_id 후속 지시는 이전 맥락 참조를 유지하되 고유 group_id로 격리된다."""
        fake_db = MagicMock()
        fake_db.get_messages.return_value = [
            {"id": 1, "role": "user", "text": "첫 지시", "groupId": "grp-orig", "createdAt": 100.0},
            {"id": 2, "role": "assistant", "text": "첫 응답", "groupId": "grp-orig", "createdAt": 101.0},
        ]
        with patch.dict(os.environ, {"WEB_TURN_CONTAINER_CLASSIFY": "0"}, clear=False):
            ctx = turn_context.resolve_turn_group_context(
                room_key="__core__",
                channel="web",
                is_new_session=False,
                user_msg_id=None,
                group_id="grp-orig",
                reply_to_group_id="grp-orig",
                current_chat_db=fake_db,
            )
        self.assertEqual(ctx["explicit_reply_gid"], "grp-orig")
        self.assertTrue(ctx["active_group_id"].startswith("grp-"))
        self.assertNotEqual(ctx["active_group_id"], "grp-orig")
        self.assertTrue(ctx["turn_group_state"]["locked"])

    def test_serialize_live_run_entry_includes_task_id(self) -> None:
        """_serialize_live_run_entry는 taskId를 포함해 프론트엔드가 동일 방의 다중 슬롯을 정확히 구분하게 한다."""
        r_key = "room-test-taskid-serial"
        runtime_state._room_live_snapshots[r_key] = {
            "roomId": r_key,
            "jobId": "web-job-1",
            "taskId": "mt-task-42",
            "userText": "후속 작업",
            "feed": "생각하는 중…",
            "steps": [],
            "streamText": "",
            "startTimestamp": 1000.0,
            "startedAt": 1000000,
        }
        try:
            entry = runtime_state._serialize_live_run_entry(r_key)
            self.assertIsNotNone(entry)
            self.assertEqual(entry["taskId"], "mt-task-42")
        finally:
            runtime_state._room_live_snapshots.pop(r_key, None)

    def test_steer_enqueue_broadcasts_superseded_slot_metadata(self) -> None:
        """steer 발주 시 steered 브로드캐스트에 supersededSlotMsgId/supersededUiRoomId/supersededTitle이 포함된다."""
        child_room = "room-steer-meta-test"
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room(child_room, title="기존 스킨케어 작업", parent_agent_id="__core__", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__",
            "assistant",
            "",
            channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": child_room, "taskId": "mt-old-1"}],
            db_path=self.db_path,
        )
        master_tasks.create_task(
            room_id=child_room,
            instruction="기존 지시",
            title="기존 스킨케어 작업",
            task_id="mt-old-1",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            slot_msg_id=slot_id,
        )
        runtime_state._room_live_snapshots[child_room] = {"roomId": child_room, "taskId": "mt-old-1", "jobId": "j-old"}
        bcast = AsyncMock()
        dummy_worker = MagicMock()
        dummy_worker.done.return_value = False
        runtime_state._room_workers[child_room] = dummy_worker
        try:
            with patch.object(room_queue, "broadcast_ws_json", bcast), \
                 patch("bot.web.agent_reporting.chat_db", chat_db):
                asyncio.run(
                    room_queue.enqueue_room_turn(
                        room_id=child_room,
                        user_text="바쿠치올도 추가해서 반영해줘",
                        channel="orchestrator",
                        task_id="mt-new-2",
                        delivery_mode="steer",
                    )
                )
            bcast.assert_awaited_once()
            ev = bcast.await_args.args[0]
            self.assertEqual(ev["type"], "steered")
            self.assertEqual(ev["supersededTaskId"], "mt-old-1")
            self.assertEqual(ev["supersededSlotMsgId"], slot_id)
            self.assertEqual(ev["supersededUiRoomId"], "__core__")
            self.assertEqual(ev["supersededTitle"], "기존 스킨케어 작업")
            self.assertEqual(ev["taskId"], "mt-new-2")
        finally:
            runtime_state._room_live_snapshots.pop(child_room, None)
            runtime_state._room_workers.pop(child_room, None)
            runtime_state._room_queues.pop(child_room, None)
            runtime_state._steered_rooms.discard(child_room)


class TestFollowupOrderingFrontend(unittest.TestCase):
    """Node.js VM으로 후속 지시(steer/queue/anchor/optimistic) 점프·위아래 교차 갱신 완전 차단 검증."""

    def test_followup_steer_queue_anchor_and_handover_never_jump(self) -> None:
        root = Path(__file__).resolve().parent.parent
        js_files = [
            root / "src" / "bot" / "web" / "static" / "js" / fname
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js", "ws-live-state.js", "ws.js", "ws-turn-events.js")
        ]

        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

class FakeClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromAttr(val) { this.set = new Set(String(val || '').split(/\s+/).filter(Boolean)); }
  add(...names) { names.forEach(n => n && this.set.add(n)); this.el._className = Array.from(this.set).join(' '); }
  remove(...names) { names.forEach(n => n && this.set.delete(n)); this.el._className = Array.from(this.set).join(' '); }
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
  set innerHTML(val) {
    this._innerHTML = String(val || '');
    if (this._innerHTML === '') this.children = [];
  }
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
      const attrMatches = [...p.matchAll(/\[([^\]=]+)="([^"]+)"\]/g)];
      for (const m of attrMatches) {
        if (this.getAttribute(m[1]) !== m[2]) return false;
      }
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

const masterRoom = {
  id: '__core__',
  title: '마스터',
  historyLoaded: true,
  activeGroupId: 'grp-1',
  messages: []
};
const childRoom = {
  id: 'room-shared-1',
  title: '스킨케어 루틴',
  parentAgentId: '__core__',
  isOrchestratorChild: true,
  historyLoaded: true,
  messages: []
};

const ctx = {
  console, Date, Math, Number, String, Boolean, Array, Object, Set, Map, RegExp, JSON,
  setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
  fetch: () => Promise.resolve({ json: () => Promise.resolve({ ok: true }) }),
  location: { protocol: 'https:', host: 'localhost' },
  window: {},
  document: {
    activeElement: null,
    createElement: (tag) => new FakeElement(tag),
    getElementById: (id) => id === 'messages-container' ? msgContainer : msgContainer.querySelector('#' + id),
    querySelectorAll: (sel) => msgContainer.querySelectorAll(sel),
    querySelector: (sel) => msgContainer.querySelector(sel),
  },
  ICONS: { spark: '<svg/>', tool: '<svg/>', brain: '<svg/>', terminal: '<svg/>', chevRight: '>', chevDown: 'v', chevUp: '^', copy: '', volume: '', refresh: '', close: '', edit: '', trash: '', stop: '', share: '' },
  ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__', '__expert_vault__', '__expert_general__'],
  CORE_ROOM_ID: '__core__',
  CORE_ROOM_TITLE: '마스터',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  currentRoomId: '__core__',
  chatRooms: [masterRoom, childRoom],
  latestMasterTasks: [],
  roomLiveStates: {
    '__core__': { isRunning: false, jobId: '', taskId: '', steps: [], streamText: '', feed: '' },
    'room-shared-1': { isRunning: false, jobId: '', taskId: '', steps: [], streamText: '', feed: '' }
  },
  serverStatus: { effort: 'medium', model: 'gemini-helium', activeRuns: [] },
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  formatMarkdown: (s) => `<p>${String(s || '')}</p>`,
  filterToolSteps: (steps) => Array.isArray(steps) ? steps.filter(s => s && s.kind !== 'subagent_bypass' && s.tool !== 'bypass') : [],
  buildMsgTimeHtml: () => '<span class="msg-time">05:50</span>',
  formatLiveStepsSummaryLabel: () => '0 tools',
  safeAvatarIcon: (x) => x || '<svg/>',
  getRoomById: (id) => ctx.chatRooms.find(r => r && (r.id === id || r.roomId === id)) || null,
  findChatRoom: (q) => ctx.chatRooms.find(r => r && r.title === q) || null,
  ensureCoreRoom: () => masterRoom,
  getCurrentRoom: () => masterRoom,
  getAgentConfigById: () => null,
  isMasterSubtaskRoom: () => true,
  isDevTaskRoom: () => true,
  saveChatRoomsToStorage: () => {},
  renderRoomList: () => {},
  sortChatRooms: () => {},
  updateRoomConfigBar: () => {},
  updateComposerStatusBar: () => {},
  updateSendButtonState: () => {},
  updateSessionBar: () => {},
  setAgentAvatarStatus: () => {},
  setOrbState: () => {},
  getTtsMode: () => 'off',
  getGatewayToken: () => '',
  isVoiceRecording: false,
  updateScrollBottomButton: () => {},
  scrollToBottomIfNear: () => {},
  initMessagesScrollListeners: () => {},
  getMessageDateKey: () => '2026-12-26',
  formatDateDividerLabel: () => '2026년 12월 26일',
  handleSafeChildRoomNavigation: () => {},
  loadChatHistoryFromServer: () => Promise.resolve(),
  loadMasterTasksFromServer: () => {},
  isAutoScrollPinned: true,
  isProgrammaticScroll: false,
  _lastScrollTop: 0,
};
ctx.window = ctx;
vm.createContext(ctx);
for (const fp of process.argv.slice(1)) {
  vm.runInContext(fs.readFileSync(fp, 'utf8'), ctx);
}

// ─── 시나리오 1: 동일 하위 방에 대한 후속 지시(steer) 시 이전 슬롯이 즉시 superseded 처리되고 위아래 중복 갱신이 없어야 함 ───
masterRoom.messages = [
  { id: 100, role: 'user', sender: 'user', text: '테마 D 진정 루틴 기록해줘', groupId: 'grp-1', createdAt: 1000 },
  {
    id: 102, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
    text: '', isSlotPlaceholder: true, slotTaskId: 'mt-1', bypassedFromRoomId: 'room-shared-1',
    agentName: '스킨케어', subagentTitle: '스킨케어 루틴', groupId: 'grp-1',
    steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-shared-1', taskId: 'mt-1', status: 'running', title: '스킨케어 루틴' }],
    createdAt: 1002
  },
  { id: 105, role: 'user', sender: 'user', text: '여기에 바쿠치올도 추가해서 했음', groupId: 'grp-2', createdAt: 1005 }
];
ctx.roomLiveStates['room-shared-1'] = { isRunning: true, jobId: 'j-1', taskId: 'mt-1', steps: [], streamText: '', feed: '생각하는 중… (4s)' };
ctx.renderMessagesForCurrentRoom(false);

// steer 이벤트 + 새 슬롯(107, mt-2) 디스패치
ctx.handleWsEvent({
  type: 'steered',
  roomId: 'room-shared-1',
  supersededTaskId: 'mt-1',
  supersededSlotMsgId: 102,
  supersededUiRoomId: '__core__',
  supersededTitle: '스킨케어 루틴',
  taskId: 'mt-2',
  text: '바쿠치올 추가 반영',
  channel: 'orchestrator',
  createdAt: 1006
});
ctx.handleWsEvent({
  type: 'orchestrator_dispatch',
  action: 'send',
  roomId: 'room-shared-1',
  title: '스킨케어 루틴',
  agentName: '스킨케어',
  text: '바쿠치올 추가 반영',
  parentAgentId: '__core__',
  originRoomId: '__core__',
  targetUiRoomId: '__core__',
  taskId: 'mt-2',
  slotMsgId: 107,
  slotCreatedAt: 1007,
  groupId: 'grp-2',
  slotStatus: 'running',
  steered: true,
  supersededTaskId: 'mt-1',
  supersededSlotMsgId: 102,
  wait: false
});

const slot102 = masterRoom.messages.find(m => m.id === 102);
const slot107 = masterRoom.messages.find(m => m.id === 107);
assert.strictEqual(slot102.isSlotPlaceholder, false, 'steer 된 이전 슬롯(102)은 즉시 비-대기 상태여야 함');
assert.ok(slot102.text.includes('방향 전환'), '이전 슬롯(102)은 방향 전환 텍스트를 가져야 함');
assert.strictEqual(slot102.steps[0].status, 'superseded');
assert.strictEqual(slot107.isSlotPlaceholder, true, '새 슬롯(107)만 실행 중 플레이스홀더여야 함');

// 화면에 실행 중 플레이스홀더는 오직 mt-2(107) 1개뿐이어야 하며 순서도 100 -> 102 -> 105 -> 107 고정!
const placeholdersAfterSteer = msgContainer.querySelectorAll('.msg-slot-placeholder');
assert.strictEqual(placeholdersAfterSteer.length, 1, '위아래 두 카드가 동시에 실행 중으로 뜨면 안 됨');
assert.strictEqual(placeholdersAfterSteer[0].getAttribute('data-task-id'), 'mt-2');
const steerRowIds = msgContainer.querySelector('.thread').children.filter(c => c.classList.contains('msg')).map(c => c.getAttribute('data-msg-id'));
assert.deepStrictEqual(steerRowIds, ['100', '102', '105', '107']);

// ─── 시나리오 2: 동일 하위 방 대기열(queue) 후속 지시 시 mt-1의 진행·완료가 mt-2(대기열) 슬롯을 오염시키지 않아야 함 ───
masterRoom.messages = [
  { id: 200, role: 'user', sender: 'user', text: '1차 작업', groupId: 'grp-q1', createdAt: 2000 },
  {
    id: 201, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
    text: '', isSlotPlaceholder: true, slotTaskId: 'mt-q1', bypassedFromRoomId: 'room-shared-1',
    agentName: '봇개발', subagentTitle: '공용 작업방', groupId: 'grp-q1',
    steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-shared-1', taskId: 'mt-q1', status: 'running', title: '공용 작업방' }],
    createdAt: 2001
  },
  { id: 202, role: 'user', sender: 'user', text: '2차 후속 작업 (대기열)', groupId: 'grp-q2', createdAt: 2002 },
  {
    id: 203, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
    text: '', isSlotPlaceholder: true, slotTaskId: 'mt-q2', bypassedFromRoomId: 'room-shared-1',
    agentName: '봇개발', subagentTitle: '공용 작업방', groupId: 'grp-q2',
    steps: [{ kind: 'subagent_bypass', tool: 'bypass', isSlotPlaceholder: true, roomId: 'room-shared-1', taskId: 'mt-q2', status: 'queued', reason: '대기열 대기 중…', title: '공용 작업방' }],
    createdAt: 2003
  }
];
ctx.roomLiveStates['room-shared-1'] = { isRunning: true, jobId: 'j-q1', taskId: 'mt-q1', steps: [{ kind: 'tool_call', title: 'read_file: a.js', status: 'running' }], streamText: '1차 작업 스트림', feed: 'read_file: a.js' };
ctx.renderMessagesForCurrentRoom(false);

const ph201 = msgContainer.querySelector('.msg-slot-placeholder[data-task-id="mt-q1"]');
const ph203 = msgContainer.querySelector('.msg-slot-placeholder[data-task-id="mt-q2"]');
assert.ok(ph201 && ph201.innerHTML.includes('read_file: a.js'), '실행 중인 mt-q1 슬롯만 실시간 프리뷰를 표시해야 함');
assert.ok(ph203 && ph203.getAttribute('data-slot-status') === 'queued', '대기열 mt-q2 슬롯은 queued 상태를 유지해야 함');
assert.ok(!ph203.innerHTML.includes('1차 작업 스트림'), '대기열 mt-q2 슬롯에 mt-q1의 스트림 내용이 침범하면 안 됨');

// mt-q1 완료 result 이벤트가 와도 mt-q2 슬롯은 절대 덮어쓰지 않아야 함
ctx.handleWsEvent({
  type: 'result',
  roomId: 'room-shared-1',
  taskId: 'mt-q1',
  text: '1차 작업 최종 완료 결과',
  createdAt: 2010
});
const msg201 = masterRoom.messages.find(m => m.id === 201);
const msg203 = masterRoom.messages.find(m => m.id === 203);
assert.strictEqual(msg201.text, '1차 작업 최종 완료 결과');
assert.strictEqual(msg203.text, '', 'mt-q1 완료가 대기열 mt-q2 슬롯을 덮어쓰면 안 됨');
assert.strictEqual(msg203.isSlotPlaceholder, true);

// ─── 시나리오 3: 이전 질문 버킷에 후속 보고가 뒤늦게 합류해도 버킷이 후속 질문 아래로 순간이동하지 않아야 함 ───
masterRoom.messages = [
  { id: 300, role: 'user', sender: 'user', text: '질문 1', groupId: 'grp-a', createdAt: 3000 },
  {
    id: 301, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
    text: '질문 1의 첫 번째 하위 응답', bypassedFromRoomId: 'room-a1', subagentTitle: '하위 1',
    steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-a1', taskId: 'mt-a1', status: 'done', title: '하위 1' }],
    groupId: 'grp-a', createdAt: 3001
  },
  { id: 302, role: 'user', sender: 'user', text: '새로 생긴 후속 질문 2', groupId: 'grp-b', createdAt: 3002 },
  {
    id: 303, role: 'assistant', sender: 'assistant', channel: 'thread_bypass',
    text: '질문 1의 뒤늦은 두 번째 하위 응답', bypassedFromRoomId: 'room-a2', subagentTitle: '하위 2',
    steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-a2', taskId: 'mt-a2', status: 'done', title: '하위 2' }],
    groupId: 'grp-a', createdAt: 3005
  }
];
ctx.roomLiveStates['__core__'] = { isRunning: false, jobId: '', taskId: '', steps: [], streamText: '', feed: '' };
ctx.renderMessagesForCurrentRoom(false);
const anchorRows = msgContainer.querySelector('.thread').children.filter(c => c.classList.contains('msg'));
assert.strictEqual(anchorRows[0].getAttribute('data-msg-id'), '300');
assert.ok(anchorRows[1].classList.contains('is-consolidated-bubble'), '질문 1 버킷은 최초 앵커 위치(질문 2 위)에 고정되어야 함');
assert.strictEqual(anchorRows[2].getAttribute('data-msg-id'), '302', '새 후속 질문(302)이 질문 1 버킷 위로 뒤집히면 안 됨');

// ─── 시나리오 4: 대기열 질문 U2 전환(U1 result -> U2 started) 시 liveRow가 U2 위->아래로 점프하지 않아야 함 ───
masterRoom.messages = [
  { id: 400, role: 'user', sender: 'user', text: '1번 질문', groupId: 'grp-h1', createdAt: 4000 },
  { clientMsgId: 'c-q2', role: 'user', sender: 'user', text: '2번 대기열 질문', queued: true, queuePos: 1, createdAt: 4001 }
];
ctx.roomLiveStates['__core__'] = { isRunning: true, jobId: 'j-h1', taskId: '', steps: [], streamText: '', feed: '생각하는 중…', startedAt: 4000 };
ctx.handleWsEvent({
  type: 'result',
  roomId: '__core__',
  jobId: 'j-h1',
  msgId: 401,
  text: '1번 질문 답변 완료',
  groupId: 'grp-h1',
  createdAt: 4002
});
const handoverNodes = msgContainer.querySelector('.thread').children.filter(c => c.classList.contains('msg'));
const idxU2Handover = handoverNodes.findIndex(n => n.classList.contains('user') && n.classList.contains('queued'));
const idxLiveHandover = handoverNodes.findIndex(n => n.classList.contains('live-generating'));
assert.ok(idxU2Handover >= 0 && idxLiveHandover > idxU2Handover, '대기열 전환 시 liveRow는 2번 질문(U2) 아래에 배치되어야 점프가 없음');

// ─── 시나리오 5: 낙관적 후속 질문(id 없음) 전송 직후 이전 턴의 서버 ID 메시지가 도착해도 위아래 순서가 고정되어야 함 ───
masterRoom.messages = [
  { id: 500, role: 'user', sender: 'user', text: '첫 질문', groupId: 'grp-opt1', createdAt: 5000 },
  { clientMsgId: 'c-opt2', role: 'user', sender: 'user', text: '방금 보낸 후속 질문', createdAt: 5002 }
];
ctx.upsertRoomMessage(masterRoom, {
  id: 501, role: 'assistant', sender: 'assistant', text: '첫 질문의 뒤늦은 응답', groupId: 'grp-opt1', createdAt: 5001
}, { beforeQueued: true });
assert.deepStrictEqual(
  masterRoom.messages.map(m => m.id || m.clientMsgId),
  [500, 501, 'c-opt2'],
  '이전 턴 서버 ID(501)는 낙관적 후속 질문(c-opt2) 위에 삽입되어야 함'
);

console.log('FOLLOWUP_ORDER_ANCHOR_PASSED');
"""
        proc = subprocess.run(
            ["node", "-e", script, *(str(p) for p in js_files)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("FOLLOWUP_ORDER_ANCHOR_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
