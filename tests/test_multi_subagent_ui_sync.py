"""다중 하위 에이전트 동시 스폰 UI 통일·순서 고정·깜박임 방지 전체 파이프라인 회귀 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.auth as web_auth
import bot.web.execution as web_execution
import bot.web.orchestrator_dispatch as orchestrator_dispatch
import bot.web.rooms_queries as rooms_queries
import bot.web.runtime_state as runtime_state
import bot.web.server as web_server


class TestMultiSubagentBackendPipeline(unittest.TestCase):
    """백엔드 정렬키·groupId·seq·히스토리 슬롯 보존·브로드캐스트 순서 검증."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.mem_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        agent_reporting._recent_reported_rooms.clear()

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def test_filter_active_live_messages_preserves_subagent_slot_while_running(self) -> None:
        """오케스트레이터가 실행 중(live_run.isRunning=True)일 때도 마지막 thread_bypass 슬롯은 절대 제거되지 않는다."""
        msgs = [
            {"id": 10, "role": "user", "text": "두 작업 병렬로 해줘"},
            {"id": 11, "role": "assistant", "text": "", "channel": "web"},  # 오케스트레이터 빈 플레이스홀더
            {
                "id": 12,
                "role": "assistant",
                "text": "",
                "channel": "thread_bypass",
                "steps": [{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-sub-1"}],
            },
        ]
        live_run = {"isRunning": True, "asstMsgId": 11}
        with patch("bot.web.job_recovery._load_web_jobs", return_value={}):
            filtered = rooms_queries._filter_active_live_messages(msgs, live_run)
        self.assertEqual([m["id"] for m in filtered], [10, 12])

        # live_run.asstMsgId가 없더라도 마지막 슬롯 메시지는 보존되어야 함
        msgs_without_orch = [msgs[0], msgs[2]]
        with patch("bot.web.job_recovery._load_web_jobs", return_value={}):
            filtered2 = rooms_queries._filter_active_live_messages(msgs_without_orch, {"isRunning": True})
        self.assertEqual([m["id"] for m in filtered2], [10, 12])

    def test_broadcast_ws_json_attaches_monotonic_seq_without_mutating_caller(self) -> None:
        """broadcast_ws_json은 호출자 dict를 변이시키지 않고 단조 증가하는 seq를 부여한다."""
        sent_payloads: list[dict] = []

        class _FakeWs:
            closed = False

            async def send_str(self, data: str) -> None:
                sent_payloads.append(json.loads(data))

        ws = _FakeWs()
        runtime_state._connected_websockets.add(ws)  # type: ignore[arg-type]
        try:
            caller_a = {"type": "progress", "roomId": "room-1", "feed": "a"}
            caller_b = {"type": "progress", "roomId": "room-1", "feed": "b"}
            with patch("bot.web.push.schedule_push_for_ws_payload"):
                asyncio.run(runtime_state.broadcast_ws_json(caller_a))
                asyncio.run(runtime_state.broadcast_ws_json(caller_b))
            self.assertNotIn("seq", caller_a)
            self.assertNotIn("seq", caller_b)
            self.assertEqual(len(sent_payloads), 2)
            self.assertIsInstance(sent_payloads[0]["seq"], int)
            self.assertGreater(sent_payloads[1]["seq"], sent_payloads[0]["seq"])
        finally:
            runtime_state._connected_websockets.discard(ws)  # type: ignore[arg-type]

    def test_dispatch_propagates_room_group_id_and_preserves_on_hydration(self) -> None:
        """명시적 groupId가 없어도 _room_group_ids에서 슬롯·태스크·이벤트로 일관 전파되고 완료 시 보존된다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-sub-a", title="알림 정리", parent_agent_id="__expert_coding__", db_path=self.db_path)
        prev_gid = runtime_state._room_group_ids.get("__core__")
        runtime_state._room_group_ids["__core__"] = "grp-turn-1"
        try:
            opts = {
                "action": "spawn",
                "message": "알림 정리 작업",
                "effective_message": "알림 정리 작업",
                "wait_for_result": False,
                "delivery_mode_req": "auto",
                "parent_agent_id": "__expert_coding__",
                "origin_room_id": "__core__",
                "parent_cfg": {"name": "봇개발"},
                "batch_id": None,
                "group_id": None,
                "aggregate": False,
                "aggregate_prompt": "",
            }
            tgt = {
                "room_id": "room-sub-a",
                "session_id": None,
                "room_title": "알림 정리",
                "clean_model": "gemini-4-hydrogen",
                "clean_effort": "medium",
                "reused_existing": False,
                "is_orchestrator_target": False,
                "effective_message": "알림 정리 작업",
                "user_msg_id": 1,
                "assigned_cid": None,
                "assigned_ctitle": None,
                "matched_similarity": None,
            }
            ctx = orchestrator_dispatch._create_dispatch_slot_and_task(opts, tgt, chat_db, "orch-test-1")
            ev = ctx["dispatch_event"]
            self.assertEqual(ev.get("groupId"), "grp-turn-1")
            self.assertEqual(ev.get("agentName"), "봇개발")
            self.assertIsInstance(ev.get("slotCreatedAt"), float)
            self.assertIsNotNone(ctx["slot_msg_id"])

            task_rec = master_tasks.get_task(ctx["task_id"])
            self.assertEqual(task_rec.get("groupId"), "grp-turn-1")

            # 마스터 방이 다음 턴(grp-turn-2)으로 이동한 뒤 하위 작업이 완료돼도 원래 슬롯의 grp-turn-1을 유지해야 함
            runtime_state._room_group_ids["__core__"] = "grp-turn-2"
            broadcast_mock = AsyncMock()
            with patch.object(agent_reporting, "chat_db", chat_db), \
                 patch.object(agent_reporting, "broadcast_ws_json", broadcast_mock):
                asyncio.run(
                    agent_reporting._notify_master_agent(
                        "room-sub-a",
                        ctx["task_id"],
                        "알림 정리 완료했습니다.",
                        is_success=True,
                    )
                )
            hydrated = chat_db.get_message(ctx["slot_msg_id"], db_path=self.db_path)
            self.assertEqual(hydrated["groupId"], "grp-turn-1")
            self.assertIsNotNone(hydrated["steps"][0].get("spawnedAt"))
            self.assertIsNotNone(hydrated["steps"][0].get("completedAt"))
            payload = broadcast_mock.await_args.args[0]
            self.assertEqual(payload.get("groupId"), "grp-turn-1")
        finally:
            if prev_gid is None:
                runtime_state._room_group_ids.pop("__core__", None)
            else:
                runtime_state._room_group_ids["__core__"] = prev_gid


class TestMultiSubagentFanoutBroadcastOrder(AioHTTPTestCase):
    """Fan-out 병렬 발주 시 dispatch_event가 발주 순서(1..N)대로 브로드캐스트되는지 검증."""

    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self.jobs_path = os.path.join(self._tmp.name, "web_jobs.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.mem_path),
            patch.object(web_execution, "WEB_JOBS_FILE", self.jobs_path),
            patch.object(web_server, "WEB_JOBS_FILE", self.jobs_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        web_auth.WEB_TOKEN = "test-fanout-order-token"
        web_auth.AUTH_DELAY_SECONDS = 0.0
        return web_server.create_web_app(static_dir="/nonexistent")

    async def tearDownAsync(self):
        await super().tearDownAsync()
        for p in reversed(getattr(self, "_patchers", [])):
            p.stop()
        if hasattr(self, "_tmp"):
            self._tmp.cleanup()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        cookie_val = web_server._create_session_cookie_value()
        self.client.session.cookie_jar.update_cookies({web_server.AUTH_COOKIE_NAME: cookie_val})

    async def test_fanout_broadcasts_dispatch_events_in_strict_slot_order(self):
        """enqueue 지연이 역순으로 발생해도 orchestrator_dispatch 브로드캐스트는 1->2->3 순서로 전송된다."""
        delays = {"작업 1": 0.06, "작업 2": 0.03, "작업 3": 0.0}

        async def _staggered_enqueue(**kwargs):
            text = str(kwargs.get("user_text") or "")
            for title, sec in delays.items():
                if title in text:
                    await asyncio.sleep(sec)
                    break
            return {"already_running": False, "queue_size": 0}

        dispatched_events: list[dict] = []

        async def _capture_broadcast(ev: dict):
            if ev.get("type") == "orchestrator_dispatch":
                dispatched_events.append(dict(ev))

        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        with (
            patch.object(web_execution, "enqueue_room_turn", _staggered_enqueue),
            patch.object(web_server, "enqueue_room_turn", _staggered_enqueue),
            patch.object(web_execution, "broadcast_ws_json", _capture_broadcast),
            patch.object(web_server, "broadcast_ws_json", _capture_broadcast),
        ):
            resp = await self.client.post(
                "/api/orchestrator/fanout",
                json={
                    "parentAgentId": "__expert_coding__",
                    "originRoomId": "__core__",
                    "tasks": [
                        {"title": "작업 1", "prompt": "작업 1 실행", "forceNew": True},
                        {"title": "작업 2", "prompt": "작업 2 실행", "forceNew": True},
                        {"title": "작업 3", "prompt": "작업 3 실행", "forceNew": True},
                    ],
                },
            )
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertTrue(body["ok"])
            self.assertEqual([e["title"] for e in dispatched_events], ["작업 1", "작업 2", "작업 3"])
            slot_ids = [e["slotMsgId"] for e in dispatched_events]
            self.assertEqual(slot_ids, sorted(slot_ids))


class TestMultiSubagentFrontendUniformityAndOrder(unittest.TestCase):
    """Node.js VM으로 다중 하위 에이전트 동시 스폰 UI 통일·비순차 완료 순서 유지·깜박임 방지 검증."""

    def test_concurrent_pending_slots_uniform_ui_stable_order_and_no_flicker(self) -> None:
        root = Path(__file__).resolve().parent.parent
        js_files = [
            root / "src" / "bot" / "web" / "static" / "js" / fname
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js", "ws-live-state.js", "ws.js", "ws-turn-events.js")
        ]

        # CSS 라이트 테마 검증
        css_text = (root / "src" / "bot" / "web" / "static" / "css" / "chat-turns.css").read_text(encoding="utf-8")
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden, css_text)

        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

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
    this.innerHTMLWriteCount = 0;
    this.textContentWriteCount = 0;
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
    this.innerHTMLWriteCount += 1;
    this._innerHTML = String(val || '');
    if (this._innerHTML === '') this.children = [];
  }
  get innerHTML() { return this._innerHTML; }
  set textContent(val) { this.textContentWriteCount += 1; this._textContent = String(val || ''); }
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
  messages: [
    { id: 100, role: 'user', sender: 'user', text: '알림 개선하고 위젯도 추가해줘', groupId: 'grp-1', createdAt: 1000 }
  ]
};

let renderCallCount = 0;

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
  chatRooms: [masterRoom],
  latestMasterTasks: [],
  roomLiveStates: { '__core__': { isRunning: false, steps: [], streamText: '', feed: '' } },
  serverStatus: { effort: 'medium', model: 'gemini-4-hydrogen', activeRuns: [] },
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  formatMarkdown: (s) => `<p>${String(s || '')}</p>`,
  filterToolSteps: (steps) => Array.isArray(steps) ? steps.filter(s => s && s.kind !== 'subagent_bypass' && s.tool !== 'bypass') : [],
  buildMsgTimeHtml: () => '<span class="msg-time">04:53</span>',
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

const origRender = ctx.renderMessagesForCurrentRoom;
ctx.renderMessagesForCurrentRoom = function(...args) {
  renderCallCount += 1;
  return origRender.apply(this, args);
};

// 1. 두 하위 에이전트 동시 스폰 — 심지어 WS 도착 순서가 역순(202 -> 201)이어도!
ctx.handleWsEvent({
  type: 'orchestrator_dispatch',
  seq: 10,
  action: 'spawn',
  roomId: 'room-sub-2',
  title: '안드로이드 위젯 추가',
  agentName: '봇개발',
  text: '바탕화면에 안드로이드 위젯 기능 추가',
  parentAgentId: '__expert_coding__',
  originRoomId: '__core__',
  targetUiRoomId: '__core__',
  taskId: 'mt-sub-2',
  slotMsgId: 202,
  slotCreatedAt: 1002,
  groupId: 'grp-1',
  slotStatus: 'running',
  wait: false
});
ctx.handleWsEvent({
  type: 'orchestrator_dispatch',
  seq: 11,
  action: 'spawn',
  roomId: 'room-sub-1',
  title: '알림 직관화 개선',
  agentName: '봇개발',
  text: '알림 UI 직관화',
  parentAgentId: '__expert_coding__',
  originRoomId: '__core__',
  targetUiRoomId: '__core__',
  taskId: 'mt-sub-1',
  slotMsgId: 201,
  slotCreatedAt: 1001,
  groupId: 'grp-1',
  slotStatus: 'running',
  wait: false
});

// room.messages가 slotMsgId 오름차순(100, 201, 202)으로 고정되어야 함
assert.deepStrictEqual(masterRoom.messages.map(m => m.id), [100, 201, 202]);
assert.strictEqual(masterRoom.messages[1].groupId, 'grp-1');
assert.strictEqual(masterRoom.messages[2].groupId, 'grp-1');

// 통합 말풍선 1개로 렌더링되고 두 슬롯 모두 동일한 .consolidated-section.is-pending-section UI + 201 -> 202 순서!
const thread1 = msgContainer.querySelector('.thread');
const consolidatedRows1 = thread1.children.filter(c => c.classList.contains('is-consolidated-bubble'));
assert.strictEqual(consolidatedRows1.length, 1, '동시 스폰된 2개 슬롯은 단일 통합 말풍선으로 통일되어야 함');
const sections1 = consolidatedRows1[0].querySelectorAll('.consolidated-section');
assert.strictEqual(sections1.length, 2);
assert.strictEqual(sections1[0].getAttribute('data-msg-id'), '201');
assert.strictEqual(sections1[1].getAttribute('data-msg-id'), '202');
assert.ok(sections1[0].classList.contains('is-pending-section'));
assert.ok(sections1[1].classList.contains('is-pending-section'));
assert.ok(consolidatedRows1[0].querySelector('.assistant-head').innerHTML.includes('봇개발'));
assert.ok(sections1[0].querySelector('.consolidated-section-head').innerHTML.includes('알림 직관화 개선'));
assert.ok(sections1[1].querySelector('.consolidated-section-head').innerHTML.includes('안드로이드 위젯 추가'));

// 2. 실시간 진행 중 중복 progress/seq 역전은 DOM thrash 없이 처리되어야 함 + 스켈레톤 바 숨김 검증
const fakeSlotCard = ctx.document.createElement('div');
fakeSlotCard.className = 'msg-slot-placeholder';
fakeSlotCard.setAttribute('data-child-room-id', 'room-sub-1');
fakeSlotCard.setAttribute('data-task-id', 'mt-sub-1');
const fakePreviewEl = ctx.document.createElement('div');
fakePreviewEl.className = 'slot-live-preview-body';
fakePreviewEl.setAttribute('data-child-room-id', 'room-sub-1');
const fakeSkelEl = ctx.document.createElement('div');
fakeSkelEl.className = 'slot-skeleton-bars';
fakeSlotCard.appendChild(fakePreviewEl);
fakeSlotCard.appendChild(fakeSkelEl);
msgContainer.appendChild(fakeSlotCard);

ctx.handleWsEvent({ type: 'started', seq: 12, roomId: 'room-sub-1', jobId: 'j-1' });
ctx.handleWsEvent({ type: 'agent_step', seq: 14, roomId: 'room-sub-1', jobId: 'j-1', step: { kind: 'tool_call', tool: 'read_file', title: 'read_file: ws.js', status: 'running' } });
assert.strictEqual(ctx.roomLiveStates['room-sub-1'].feed, 'read_file: ws.js', 'agent_step은 상단 단일 feed 줄을 갱신해야 함');
ctx.handleWsEvent({ type: 'progress', seq: 15, roomId: 'room-sub-1', jobId: 'j-1', feed: '생각하는 중… (6s)' });
ctx.handleWsEvent({ type: 'progress', seq: 13, roomId: 'room-sub-1', jobId: 'j-1', feed: '생각하는 중… (2s)' }); // stale seq!
assert.strictEqual(ctx.roomLiveStates['room-sub-1'].feed, '생각하는 중… (6s)', '오래된 seq의 progress 이벤트는 무시되어야 함');
ctx.handleWsEvent({ type: 'stream_chunk', seq: 16, roomId: 'room-sub-1', jobId: 'j-1', text: '실시간 분석 중…' });
const writesAfterFirst = fakePreviewEl.innerHTMLWriteCount;
assert.ok(writesAfterFirst >= 1, '최초 stream 도착 시 live preview가 갱신되어야 함');
assert.strictEqual(fakeSkelEl.style.display, 'none', '실시간 프리뷰가 채워지면 스켈레톤 바가 숨겨져야 함');
ctx.handleWsEvent({ type: 'progress', seq: 17, roomId: 'room-sub-1', jobId: 'j-1', feed: '생각하는 중… (7s)' });
assert.strictEqual(fakePreviewEl.innerHTMLWriteCount, writesAfterFirst, '동일한 live preview HTML은 중복 innerHTML 쓰기(DOM thrash)를 건너뛰어야 함');

// 3. 비순차 완료: 202번이 먼저 완료되어도 순서는 201(실행 중) -> 202(완료) 유지 + 단일 리렌더(더블 렌더 없음)!
const beforeResultRenderCount = renderCallCount;
ctx.handleWsEvent({
  type: 'result',
  seq: 20,
  roomId: '__core__',
  msgId: 202,
  slotMsgId: 202,
  taskId: 'mt-sub-2',
  inPlaceHydrated: true,
  text: '안드로이드 위젯 기능 추가 완료했습니다.',
  bypassedFromRoomId: 'room-sub-2',
  agentName: '봇개발',
  subagentTitle: '안드로이드 위젯 추가',
  turnType: 'delegation_result',
  groupId: 'grp-1',
  isSuccess: true,
  activeRuns: [{ roomId: 'room-sub-1', isRunning: true, feed: '생각하는 중… (8s)', steps: [] }],
  steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-sub-2', taskId: 'mt-sub-2', status: 'done', title: '안드로이드 위젯 추가' }],
  createdAt: 1020
});
assert.strictEqual(renderCallCount - beforeResultRenderCount, 1, 'delegation_result + activeRuns 수신 시 이중 리렌더가 발생하면 안 됨');

const consolidatedRow2 = msgContainer.querySelector('.is-consolidated-bubble');
const sections2 = consolidatedRow2.querySelectorAll('.consolidated-section');
assert.strictEqual(sections2.length, 2);
assert.strictEqual(sections2[0].getAttribute('data-msg-id'), '201', '비순차 완료 시에도 #1(201)이 위에 고정되어야 함');
assert.ok(sections2[0].classList.contains('is-pending-section'));
assert.strictEqual(sections2[1].getAttribute('data-msg-id'), '202', '비순차 완료된 #2(202)는 자기 자리에서 완료로 전환되어야 함');
assert.ok(!sections2[1].classList.contains('is-pending-section'));

// 4. 후속 질문(grp-2)이 들어와도 grp-1의 실행 중 슬롯(201)은 grp-1 버킷에 그대로 고정!
masterRoom.messages.push({ id: 205, role: 'user', sender: 'user', text: '별개 후속 질문', groupId: 'grp-2', createdAt: 1030 });
ctx.renderMessagesForCurrentRoom(false);
const rowsAfterQ2 = msgContainer.querySelector('.thread').children.filter(c => c.classList.contains('msg'));
assert.strictEqual(rowsAfterQ2[0].getAttribute('data-msg-id'), '100');
assert.ok(rowsAfterQ2[1].classList.contains('is-consolidated-bubble'));
assert.strictEqual(rowsAfterQ2[2].getAttribute('data-msg-id'), '205');

// 5. #1(201) 완료 후에도 201 -> 202 순서 불변!
ctx.handleWsEvent({
  type: 'result',
  seq: 30,
  roomId: '__core__',
  msgId: 201,
  slotMsgId: 201,
  taskId: 'mt-sub-1',
  inPlaceHydrated: true,
  text: '알림 UI 직관화 완료했습니다.',
  bypassedFromRoomId: 'room-sub-1',
  agentName: '봇개발',
  subagentTitle: '알림 직관화 개선',
  turnType: 'delegation_result',
  groupId: 'grp-1',
  isSuccess: true,
  activeRuns: [],
  steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-sub-1', taskId: 'mt-sub-1', status: 'done', title: '알림 직관화 개선' }],
  createdAt: 1040
});
const finalBubble = msgContainer.querySelector('.is-consolidated-bubble');
const finalSections = finalBubble.querySelectorAll('.consolidated-section');
assert.deepStrictEqual(finalSections.map(s => s.getAttribute('data-msg-id')), ['201', '202']);
assert.ok(!finalSections[0].classList.contains('is-pending-section'));
assert.ok(!finalSections[1].classList.contains('is-pending-section'));

console.log('MULTI_SUBAGENT_UI_SYNC_PASSED');
"""
        proc = subprocess.run(
            ["node", "-e", script, *(str(p) for p in js_files)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("MULTI_SUBAGENT_UI_SYNC_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
