"""test_persistent_running_status_fix.py — 작업 완료 후 '답변 중/실행 중' 잔존 버그 근본 해결 회귀 테스트."""

from __future__ import annotations

import asyncio
import glob
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.room_queue as room_queue
import bot.web.runtime_state as runtime_state
import bot.web.stream_watch as stream_watch
import bot.web.turn_execution as turn_execution


class TestPersistentRunningStatusBackend(unittest.TestCase):
    """백엔드 완료/취소/예외 경로에서 런타임 상태 선제 정리 및 activeRuns 정합성 검증."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self.jobs_file = os.path.join(self._tmp.name, "web_jobs.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.mem_path),
            patch("bot.web.runtime_state.WEB_JOBS_FILE", self.jobs_file),
            patch("bot.web.job_recovery.WEB_JOBS_FILE", self.jobs_file),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        agent_reporting._recent_reported_rooms.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_live_feeds.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._active_watch_tasks.clear()
        runtime_state._user_cancelled_rooms.clear()
        runtime_state._steered_rooms.clear()

    def tearDown(self) -> None:
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_live_feeds.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._active_watch_tasks.clear()
        runtime_state._user_cancelled_rooms.clear()
        runtime_state._steered_rooms.clear()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def test_watch_and_finish_clears_runtime_before_status_broadcast(self) -> None:
        """_watch_and_finish_web_job은 status/activeRuns 브로드캐스트 전에 런타임 스냅샷·PID·태스크를 먼저 제거해야 한다."""
        out_file = os.path.join(self._tmp.name, "reattach.jsonl")
        Path(out_file).write_text("", encoding="utf-8")

        chat_db.get_or_create_room("room-reattach-order", title="재부착 순서 테스트", db_path=self.db_path)
        msg_id = chat_db.add_message(
            room_id="room-reattach-order",
            role="assistant",
            text="",
            channel="web",
            db_path=self.db_path,
        )
        runtime_state._room_live_snapshots["room-reattach-order"] = {
            "jobId": "job-order-1",
            "roomId": "room-reattach-order",
            "asstMsgId": msg_id,
            "startTimestamp": time.time() - 5,
            "startedAt": int((time.time() - 5) * 1000),
            "feed": "실행 중",
            "steps": [],
            "streamText": "",
        }
        runtime_state._room_live_feeds["room-reattach-order"] = "실행 중"
        runtime_state._active_agent_pids["room-reattach-order"] = 99999

        observed_active_runs: list[list[dict]] = []

        def _fake_build_status() -> dict:
            runs = runtime_state.build_active_runs_payload()
            observed_active_runs.append(runs)
            return {"type": "status", "activeRuns": runs}

        async def _fake_watch(*args, **kwargs):
            return {"result": "정상 완료 답변", "session_id": "sess-1", "model": "gemini-4-hydrogen"}

        rec = {
            "room_id": "room-reattach-order",
            "msg_id": msg_id,
            "out_file": out_file,
            "err_file": None,
            "pid": 99999,
            "started_at": time.time() - 5,
            "session_id": "sess-1",
            "channel": "web",
            "user_text": "질문",
        }

        broadcast_mock = AsyncMock()
        with patch.object(stream_watch, "chat_db", chat_db), \
             patch.object(stream_watch, "watch_agent", _fake_watch), \
             patch.object(stream_watch, "broadcast_ws_json", broadcast_mock), \
             patch.object(stream_watch, "_remove_web_job", MagicMock()), \
             patch.object(stream_watch, "_remove_job_files", MagicMock()), \
             patch("bot.web.server.build_status_payload", _fake_build_status, create=True):
            asyncio.run(stream_watch._watch_and_finish_web_job("job-order-1", rec, [], initial_offset=0))

        self.assertEqual(len(observed_active_runs), 1)
        self.assertEqual(observed_active_runs[0], [])
        self.assertNotIn("room-reattach-order", runtime_state._room_live_snapshots)
        self.assertNotIn("room-reattach-order", runtime_state._active_agent_pids)

    def test_finalize_cancelled_watch_turn_clears_runtime_before_status(self) -> None:
        """finalize_cancelled_watch_turn은 취소 status 브로드캐스트 전에 런타임 상태를 선제 제거해야 한다."""
        chat_db.get_or_create_room("room-cancel-order", title="취소 순서 테스트", db_path=self.db_path)
        msg_id = chat_db.add_message(room_id="room-cancel-order", role="assistant", text="", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-cancel-order"] = {"jobId": "job-c1", "roomId": "room-cancel-order"}
        runtime_state._room_live_feeds["room-cancel-order"] = "생각하는 중…"
        runtime_state._active_agent_pids["room-cancel-order"] = 88888

        observed_runs: list[list[dict]] = []

        def _fake_build_status() -> dict:
            runs = runtime_state.build_active_runs_payload()
            observed_runs.append(runs)
            return {"type": "status", "activeRuns": runs}

        broadcast_mock = AsyncMock()
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch("bot.web.server.build_status_payload", _fake_build_status, create=True):
            asyncio.run(
                agent_reporting.finalize_cancelled_watch_turn(
                    room_id="room-cancel-order",
                    room_key="room-cancel-order",
                    job_id="job-c1",
                    msg_id=msg_id,
                    task_id=None,
                    channel="web",
                    is_orchestrator=False,
                    current_broadcast=broadcast_mock,
                    current_chat_db=chat_db,
                )
            )

        self.assertEqual(len(observed_runs), 1)
        self.assertEqual(observed_runs[0], [])
        self.assertNotIn("room-cancel-order", runtime_state._room_live_snapshots)
        self.assertNotIn("room-cancel-order", runtime_state._active_agent_pids)

    def test_notify_master_agent_excludes_completed_child_from_active_runs(self) -> None:
        """_notify_master_agent는 방금 완료된 하위 방(queueCount=0)이 activeRuns에 잔존하지 않게 제외한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-child-snap", title="자식 방", parent_agent_id="__core__", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-child-snap"] = {
            "jobId": "job-child-1",
            "roomId": "room-child-snap",
            "startTimestamp": time.time(),
            "startedAt": int(time.time() * 1000),
            "feed": "실행 중",
            "steps": [],
            "streamText": "",
        }
        broadcast_mock = AsyncMock()
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", broadcast_mock):
            asyncio.run(
                agent_reporting._notify_master_agent(
                    "room-child-snap",
                    None,
                    "하위 완료 결과",
                    is_success=True,
                )
            )

        broadcast_mock.assert_awaited_once()
        payload = broadcast_mock.await_args.args[0]
        self.assertFalse(any(r.get("roomId") == "room-child-snap" for r in payload.get("activeRuns", [])))

    def test_run_room_worker_exception_clears_runtime_and_broadcasts_error(self) -> None:
        """run_room_worker에서 execute_chat_turn 예외 발생 시 런타임 정리 + DB failed + error/status 브로드캐스트가 수행된다."""
        chat_db.get_or_create_room("room-worker-err", title="에러 방", db_path=self.db_path)
        chat_db.update_room_status("room-worker-err", "running", active_job_id="job-err", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-worker-err"] = {"jobId": "job-err", "roomId": "room-worker-err"}

        broadcast_mock = AsyncMock()

        async def _boom(*args, **kwargs):
            raise RuntimeError("boom error")

        async def _run() -> None:
            q: asyncio.Queue = asyncio.Queue()
            runtime_state._room_queues["room-worker-err"] = q
            fut = asyncio.get_running_loop().create_future()
            await q.put({"room_id": "room-worker-err", "user_text": "안녕", "result_future": fut})
            worker = asyncio.create_task(room_queue.run_room_worker("room-worker-err"))
            with self.assertRaises(RuntimeError):
                await fut
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

        with patch.object(turn_execution, "execute_chat_turn", _boom), \
             patch.object(room_queue, "broadcast_ws_json", broadcast_mock), \
             patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path), \
             patch("bot.web.server.build_status_payload", lambda: {"type": "status", "activeRuns": runtime_state.build_active_runs_payload()}, create=True):
            asyncio.run(_run())

        runtime_state._room_queues.pop("room-worker-err", None)
        room_rec = chat_db.get_room("room-worker-err", db_path=self.db_path)
        self.assertEqual(room_rec["status"], "failed")
        self.assertNotIn("room-worker-err", runtime_state._room_live_snapshots)
        sent_types = [c.args[0]["type"] for c in broadcast_mock.await_args_list]
        self.assertIn("error", sent_types)
        self.assertIn("status", sent_types)


def _find_node_bin() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    for cand in sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/node")), reverse=True):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


class TestPersistentRunningStatusFrontend(unittest.TestCase):
    """프론트엔드 상태 수렴·재연결 동기화·대기열/바이패스 경합 방어 검증."""

    def test_js_syntax_all_modified_files(self) -> None:
        node_bin = _find_node_bin()
        if not node_bin:
            self.skipTest("node not installed")
        repo_root = Path(__file__).resolve().parent.parent
        js_dir = repo_root / "src" / "bot" / "web" / "static" / "js"
        for fname in (
            "core-icons.js", "core.js", "core-preferences.js",
            "rooms-sync.js", "rooms-history.js", "ws-live-state.js", "ws.js", "ws-turn-events.js", "image-lightbox.js", "composer.js",
            "messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js",
            "voice.js", "settings-notifications.js", "settings-google.js", "settings.js",
        ):
            res = subprocess.run([node_bin, "-c", str(js_dir / fname)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{fname} syntax error: {res.stderr}")

    def test_screenshot_repro_and_race_conditions_in_node_vm(self) -> None:
        node_bin = _find_node_bin()
        if not node_bin:
            self.skipTest("node not installed")
        repo_root = Path(__file__).resolve().parent.parent
        script = r"""
        const fs = require('fs');
        const vm = require('vm');
        const assert = require('assert');

        function makeEl(tag) {
          const el = {
            tagName: String(tag || 'div').toUpperCase(),
            id: '',
            className: '',
            innerHTML: '',
            innerText: '',
            textContent: '',
            style: {},
            children: [],
            dataset: {},
            attrs: {},
            value: '',
            classList: {
              _set: new Set(),
              add(...xs) { xs.forEach(x => this._set.add(x)); },
              remove(...xs) { xs.forEach(x => this._set.delete(x)); },
              toggle(x, force) {
                if (force === undefined) { if (this._set.has(x)) this._set.delete(x); else this._set.add(x); }
                else if (force) this._set.add(x); else this._set.delete(x);
              },
              contains(x) { return this._set.has(x); },
            },
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k] !== undefined ? this.attrs[k] : null; },
            removeAttribute(k) { delete this.attrs[k]; },
            addEventListener() {},
            appendChild(c) { if (c) { c.parentNode = this; this.children.push(c); } return c; },
            insertBefore(c, ref) { if (c) { c.parentNode = this; this.children.push(c); } return c; },
            insertAdjacentHTML(_pos, html) { this.innerHTML += String(html || ''); },
            querySelectorAll() { return []; },
            querySelector() { return null; },
            closest() { return null; },
            getBoundingClientRect() { return { top: 0 }; },
            focus() {},
            blur() {},
          };
          return el;
        }

        const domById = {
          'messages-container': makeEl('div'),
          'composer-status-bar': makeEl('div'),
          'composer-status-content': makeEl('div'),
          'composer-status-action': makeEl('button'),
        };

        const storage = {};
        let fetchHandler = async () => ({ ok: true, json: async () => ({ ok: true }) });

        const ctx = {
          console, Date, Math, Array, Object, String, Number, Boolean, Set, Map, JSON, Promise, RegExp, Error, AbortController,
          URLSearchParams: class { get() { return ''; } },
          WebSocket: { OPEN: 1, CONNECTING: 0, CLOSED: 3 },
          setTimeout, clearTimeout, setInterval, clearInterval,
          requestAnimationFrame: (fn) => fn(),
          navigator: { userAgent: 'Mozilla/5.0' },
          location: { protocol: 'https:', host: 'localhost', search: '' },
          localStorage: {
            getItem: (k) => (k in storage ? storage[k] : null),
            setItem: (k, v) => { storage[k] = String(v); },
            removeItem: (k) => { delete storage[k]; },
          },
          sessionStorage: { getItem: () => null, setItem: () => {} },
          fetch: (...args) => fetchHandler(...args),
          document: {
            hidden: false,
            activeElement: null,
            body: makeEl('body'),
            createElement: makeEl,
            getElementById: (id) => domById[id] || null,
            querySelectorAll: () => [],
            querySelector: () => null,
            addEventListener() {},
          },
          window: null,
          // Stubs for UI functions defined in other files
          renderRoomList() {},
          updateSessionBar() {},
          syncMasterModeUi() {},
          updateRoomConfigBar() {},
          focusChatInput() {},
          updateSendButtonState() {},
          updateScrollBottomButton() {},
          initMessagesScrollListeners() {},
          scrollToBottomIfNear() {},
          updateTopbarTitle() {},
          markAppReady() {},
          syncRoomHistory() {},
          getAssistantDisplayInfo: (_r, m) => ({
            name: (m && m.agentName) || '마스터',
            fullName: '마스터',
            role: 'master',
            avatarCls: 'is-master',
            avatarIcon: '',
            roleBadgeHtml: '',
          }),
          escapeHtml: (s) => String(s || ''),
          formatMarkdown: (s) => String(s || ''),
          formatMessageTime: () => '00:50',
          buildMsgTimeHtml: () => '<span>00:50</span>',
          buildTurnActivityTimeHtml: () => '',
          safeAvatarIcon: (s) => String(s || ''),
          filterToolSteps: (s) => Array.isArray(s) ? s.filter(x => x && x.kind !== 'subagent_bypass') : [],
          formatLiveStepsSummaryLabel: (arr) => (Array.isArray(arr) ? arr.length : 0) + ' tools',
          parseTimestampMs: (ts) => {
            const n = Number(ts) || 0;
            return n > 0 && n < 1e12 ? n * 1000 : n;
          },
          getMessageDateKey: () => '2026-12-20',
          formatDateDividerLabel: () => '오늘',
          latestMasterTasks: [],
          loadMasterTasksFromServer() {},
          updateMasterTopbarBadge() {},
          getTtsMode: () => 'off',
          playTts() {},
          showToast() {},
          addEventListener() {},
          removeEventListener() {},
        };
        ctx.window = ctx;
        vm.createContext(ctx);

        for (const f of [
          'core-icons.js', 'core.js', 'rooms-sync.js', 'rooms-history.js', 'ws-live-state.js', 'ws.js', 'ws-turn-events.js',
          'messages-subagent-parse.js', 'messages-subagents.js', 'messages-actions.js', 'messages.js', 'messages-flat-timeline.js', 'messages-flat-render.js', 'messages-turn-groups.js', 'messages-turns.js',
        ]) {
          vm.runInContext(fs.readFileSync('src/bot/web/static/js/' + f, 'utf8'), ctx);
        }
        vm.runInContext('function getCurrentRoom() { return getRoomById(currentRoomId); }', ctx);
        ctx.socket = { readyState: 1, send() {} };
        ctx.isAutoScrollPinned = true;

        async function runTests() {
          // ── 시나리오 1: 스크린샷 재현 — WS 끊김 중 마스터 턴 완료 후 syncRoomsWithServer() 복귀 ──
          vm.runInContext(`chatRooms = [{
            id: '__core__',
            roomId: '__core__',
            title: '마스터 에이전트',
            status: 'running',
            messages: [
              { id: 20403, role: 'user', sender: 'user', text: '드림 단계 신설해', containerId: 'grp-1', groupId: 'grp-1', createdAt: 1797695441 },
            ],
          }]; currentRoomId = '__core__';`, ctx);
          const coreLive = ctx.ensureRoomLiveState('__core__');
          coreLive.isRunning = true;
          coreLive.jobId = 'web-core-20404';
          coreLive.asstMsgId = 20404;
          coreLive.feed = '답변을 준비하고 있어요…';
          coreLive.startedAt = Date.now() - 25000;

          fetchHandler = async (url) => {
            if (String(url).startsWith('/api/chat/rooms')) {
              return {
                ok: true,
                json: async () => ({
                  ok: true,
                  rooms: [{
                    id: '__core__',
                    roomId: '__core__',
                    title: '마스터 에이전트',
                    status: 'completed',
                    activeJobId: null,
                    messageCount: 3,
                    updatedAt: 1797695561,
                  }],
                  activeRuns: [],
                }),
              };
            }
            if (String(url).startsWith('/api/chat/history')) {
              return {
                ok: true,
                json: async () => ({
                  ok: true,
                  roomId: '__core__',
                  liveRun: null,
                  messages: [
                    { id: 20403, role: 'user', text: '드림 단계 신설해', groupId: 'grp-1', containerId: 'grp-1', createdAt: 1797695441 },
                    { id: 20404, role: 'assistant', channel: 'web', text: '봇개발 에이전트에서 마스터 자체 드리밍 스케줄 신설 작업을 진행 중입니다.', groupId: 'grp-1', containerId: 'grp-1', createdAt: 1797695459 },
                    {
                      id: 20405,
                      role: 'assistant',
                      channel: 'thread_bypass',
                      text: '결론: master-dreaming 스케줄 신설 완료',
                      groupId: 'grp-1',
                      containerId: 'grp-1',
                      bypassedFromRoomId: 'room-child-1',
                      steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-child-1', status: 'done', reason: '정상 완료', title: '봇개발' }],
                      createdAt: 1797695561,
                    },
                  ],
                }),
              };
            }
            return { ok: true, json: async () => ({ ok: true }) };
          };

          await ctx.syncRoomsWithServer();
          const coreRoom = ctx.getRoomById('__core__');

          assert.strictEqual(ctx.ensureRoomLiveState('__core__').isRunning, false, 'syncRoomsWithServer must NOT resurrect isRunning=true');
          assert.strictEqual(ctx.ensureRoomLiveState('__core__').asstMsgId, null, 'asstMsgId must be cleared after completion');
          assert.ok(coreRoom.messages.some(m => m.id === 20404 && m.text.includes('진행 중입니다')), '20404 must NOT be spliced out');
          const renderedJson = JSON.stringify(domById['messages-container'], (k, v) => (k === 'parentNode' ? undefined : v));
          assert.ok(!renderedJson.includes('live-generating'), 'live-generating loading bubble must NOT remain after completion');
          assert.ok(renderedJson.includes('결론: master-dreaming 스케줄 신설 완료'), '20405 final result must render in flat timeline');
          assert.ok(renderedJson.includes('모든 응답 보기 (2)'), '20404 delegation ack must remain accessible via view-all-responses bucket');

          // ── 시나리오 2: 15초 미만 턴 종료 후 activeRuns=[] 수신 시 즉시 해제 + 종결 jobId 재활성화 차단 ──
          const fastLive = ctx.ensureRoomLiveState('__core__');
          fastLive.isRunning = true;
          fastLive.jobId = 'web-fast-1';
          fastLive.asstMsgId = 20500;
          fastLive.startedAt = Date.now() - 3000; // 3초 경과 (< 15초)
          ctx.applyActiveRunsSnapshot([], true);
          assert.strictEqual(fastLive.isRunning, false, 'assigned jobId absent from activeRuns must clear immediately without 15s grace');
          assert.strictEqual(ctx.isJobTerminal('web-fast-1'), true, 'web-fast-1 must be marked terminal');

          // 지연 도착한 WS progress 및 stale activeRuns 재유입 차단 검증
          ctx.handleWsEvent({ type: 'progress', roomId: '__core__', jobId: 'web-fast-1', feed: '뒤늦은 진행' });
          assert.strictEqual(fastLive.isRunning, false, 'stale progress for terminal jobId must be dropped');
          ctx.applyActiveRunsSnapshot([{ roomId: '__core__', jobId: 'web-fast-1', isRunning: true }], true);
          assert.strictEqual(fastLive.isRunning, false, 'stale activeRuns for terminal jobId must be dropped');

          // ── 시나리오 3: 부모 턴 실행 중 하위 delegation_result 수신 시 부모 liveState 유지 + 자식만 종료 ──
          vm.runInContext(`chatRooms.push({ id: 'room-sub-99', title: '자식99', status: 'running', parentAgentId: '__core__', messages: [] });`, ctx);
          const subLive = ctx.ensureRoomLiveState('room-sub-99');
          subLive.isRunning = true;
          subLive.jobId = 'web-sub-99';

          ctx.handleWsEvent({ type: 'started', roomId: '__core__', jobId: 'web-parent-new', asstMsgId: 20600, startedAt: Date.now() });
          assert.strictEqual(ctx.ensureRoomLiveState('__core__').isRunning, true);
          assert.strictEqual(ctx.ensureRoomLiveState('__core__').jobId, 'web-parent-new');

          ctx.handleWsEvent({
            type: 'result',
            roomId: '__core__',
            turnType: 'delegation_result',
            bypassedFromRoomId: 'room-sub-99',
            msgId: 20601,
            text: '자식99 완료 보고',
            steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-sub-99', status: 'done' }],
            isSuccess: true,
          });
          assert.strictEqual(ctx.ensureRoomLiveState('__core__').isRunning, true, 'delegation_result must NOT kill parent running turn');
          assert.strictEqual(ctx.ensureRoomLiveState('__core__').jobId, 'web-parent-new');
          assert.strictEqual(ctx.ensureRoomLiveState('room-sub-99').isRunning, false, 'child room liveState must be finalized');

          // ── 시나리오 4: 재사용된 하위 방 슬롯은 taskId를 우선 매칭하고 고착된 childLive를 자동 치유 ──
          vm.runInContext(`
            chatRooms.push({ id: 'room-reused-1', title: '재사용 방', status: 'completed', parentAgentId: '__expert_coding__', messages: [] });
            serverStatus = { activeRuns: [] };
            latestMasterTasks = [
              { id: 'mt-old', roomId: 'room-reused-1', status: 'running' },
              { id: 'mt-new', roomId: 'room-reused-1', status: 'done' },
            ];
          `, ctx);
          const reusedLive = ctx.ensureRoomLiveState('room-reused-1');
          reusedLive.isRunning = true;
          reusedLive.jobId = 'web-reused-done';
          const meta = ctx.extractSlotMetadata({
            id: 20700,
            role: 'assistant',
            channel: 'thread_bypass',
            text: '',
            isSlotPlaceholder: true,
            bypassedFromRoomId: 'room-reused-1',
            slotTaskId: 'mt-new',
            steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-reused-1', taskId: 'mt-new', status: 'running', isSlotPlaceholder: true }],
          });
          assert.strictEqual(meta.isSlotPending, false, 'completed reused slot must NOT show running');
          // extractSlotMetadata 는 순수 렌더 함수로 상태를 변이하지 않으며, 서버 activeRuns 스냅샷 반영 시 고착 childLive 가 정리됨
          assert.strictEqual(ctx.ensureRoomLiveState('room-reused-1').isRunning, true, 'pure extractSlotMetadata must not mutate roomLiveStates');
          ctx.applyActiveRunsSnapshot([], true);
          assert.strictEqual(ctx.ensureRoomLiveState('room-reused-1').isRunning, false, 'stale child liveState must be cleared by activeRuns snapshot');
        }

        runTests().catch(err => {
          console.error(err);
          process.exit(1);
        });
        """
        res = subprocess.run([node_bin, "-e", script], cwd=str(repo_root), capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Frontend VM test failed:\nSTDERR: {res.stderr}\nSTDOUT: {res.stdout}")


if __name__ == "__main__":
    unittest.main()
