"""test_stale_running_slot_fix.py — 작업 완료 후에도 '실행 중' 상태가 잔존하는 버그(백엔드/프론트엔드) 검증."""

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

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.stream_watch as stream_watch


class TestStaleRunningSlotBackend(unittest.TestCase):
    """백엔드 슬롯 하이드레이션 및 복구 정합성 검증."""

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

    def test_cleanup_stale_slot_hydrates_completed_child_room(self) -> None:
        """하위 방이 이미 completed이고 답변이 있으면 cleanup_stale_slot_messages가 failed 대신 done으로 하이드레이션한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-child-done", title="완료된 하위방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        chat_db.update_room_status("room-child-done", "completed", active_job_id=None, db_path=self.db_path)
        chat_db.add_message(
            room_id="room-child-done",
            role="assistant",
            text="실제 완료된 하위 답변 본문입니다.",
            model="gemini-4-hydrogen",
            effort="medium",
            created_at=time.time() - 60,
            db_path=self.db_path,
        )
        slot_id = chat_db.add_message(
            room_id="__core__",
            role="assistant",
            text="",
            channel="thread_bypass",
            steps=[{
                "kind": "subagent_bypass",
                "tool": "bypass",
                "isSlotPlaceholder": True,
                "title": "완료된 하위방",
                "roomId": "room-child-done",
                "taskId": "mt-done-1",
                "status": "running",
                "reason": "백그라운드 실행 중…",
            }],
            created_at=time.time() - 120,
            db_path=self.db_path,
        )

        fixed = chat_db.cleanup_stale_slot_messages(set(), db_path=self.db_path)
        self.assertEqual(fixed, 1)

        msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertIsNotNone(msg)
        self.assertEqual(msg["text"], "실제 완료된 하위 답변 본문입니다.")
        self.assertFalse(msg["steps"][0].get("isSlotPlaceholder"))
        self.assertEqual(msg["steps"][0].get("status"), "done")
        self.assertEqual(msg["steps"][0].get("reason"), "정상 완료")

    def test_notify_master_agent_hydrates_even_when_task_missing(self) -> None:
        """master_tasks.json에 태스크가 유실되었어도 DB의 미하이드레이션 슬롯을 찾아 정상 하이드레이션·브로드캐스트한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-orphan-task", title="유실 태스크 방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        slot_id = chat_db.add_message(
            room_id="__core__",
            role="assistant",
            text="",
            channel="thread_bypass",
            steps=[{
                "kind": "subagent_bypass",
                "tool": "bypass",
                "isSlotPlaceholder": True,
                "title": "유실 태스크 방",
                "roomId": "room-orphan-task",
                "taskId": "mt-missing-1",
                "status": "running",
                "reason": "백그라운드 실행 중…",
            }],
            created_at=time.time(),
            db_path=self.db_path,
        )

        broadcast_mock = AsyncMock()
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", broadcast_mock):
            asyncio.run(
                agent_reporting._notify_master_agent(
                    "room-orphan-task",
                    "mt-missing-1",
                    "유실 태스크 완료 결과입니다.",
                    is_success=True,
                )
            )

        msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertEqual(msg["text"], "유실 태스크 완료 결과입니다.")
        self.assertEqual(msg["steps"][0].get("status"), "done")
        self.assertFalse(msg["steps"][0].get("isSlotPlaceholder", False))
        broadcast_mock.assert_awaited_once()
        payload = broadcast_mock.await_args.args[0]
        self.assertEqual(payload["roomId"], "__core__")
        self.assertEqual(payload["slotMsgId"], slot_id)
        self.assertEqual(payload["turnType"], "delegation_result")

    def test_watch_and_finish_web_job_calls_finalize_completion(self) -> None:
        """재부착된 백그라운드 작업 완료 시 _finalize_orchestrator_completion을 통해 부모 슬롯까지 정리된다."""
        out_file = os.path.join(self._tmp.name, "job.jsonl")
        Path(out_file).write_text("", encoding="utf-8")

        chat_db.get_or_create_room("room-reattach", title="재부착 방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        msg_id = chat_db.add_message(
            room_id="room-reattach",
            role="assistant",
            text="",
            channel="orchestrator",
            db_path=self.db_path,
        )

        rec = {
            "room_id": "room-reattach",
            "msg_id": msg_id,
            "out_file": out_file,
            "err_file": None,
            "pid": None,
            "started_at": time.time() - 5,
            "session_id": "sess-reattach",
            "channel": "orchestrator",
            "task_id": "mt-reattach-1",
            "user_text": "테스트 요청",
        }

        async def _fake_watch(*args, **kwargs):
            return {"result": "재부착 완료 응답", "session_id": "sess-reattach", "model": "gemini-4-hydrogen"}

        finalize_mock = AsyncMock()
        broadcast_mock = AsyncMock()
        with patch.object(stream_watch, "chat_db", chat_db), \
             patch("bot.web.execution.watch_agent", _fake_watch), \
             patch.object(stream_watch, "watch_agent", _fake_watch), \
             patch.object(stream_watch, "broadcast_ws_json", broadcast_mock), \
             patch.object(stream_watch, "_finalize_orchestrator_completion", finalize_mock), \
             patch.object(stream_watch, "_remove_web_job", MagicMock()), \
             patch.object(stream_watch, "_remove_job_files", MagicMock()):
            asyncio.run(stream_watch._watch_and_finish_web_job("job-1", rec, [], initial_offset=0))

        finalize_mock.assert_awaited_once()
        kw = finalize_mock.await_args.kwargs
        self.assertEqual(kw["room_id"], "room-reattach")
        self.assertEqual(kw["task_id"], "mt-reattach-1")
        self.assertTrue(kw["is_success"])
        self.assertEqual(kw["status"], "done")


class TestStaleRunningSlotFrontend(unittest.TestCase):
    """프론트엔드 JS 문법 및 슬롯 상태 동기화 로직 검증."""

    def test_js_syntax_and_slot_reconciliation(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        js_dir = repo_root / "src" / "bot" / "web" / "static" / "js"
        for fname in (
            "messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js",
            "ws.js", "settings-notifications.js", "settings-google.js", "settings.js",
        ):
            res = subprocess.run(["node", "-c", str(js_dir / fname)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{fname} syntax error: {res.stderr}")

        script = r"""
        const fs = require('fs');
        const vm = require('vm');
        function makeEl(tag) {
          const el = {
            tagName: String(tag || 'div').toUpperCase(),
            className: '',
            innerHTML: '',
            textContent: '',
            style: {},
            children: [],
            dataset: {},
            attrs: {},
            classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k]; },
            addEventListener() {},
            appendChild(c) { if (c) this.children.push(c); return c; },
            querySelectorAll() { return []; },
            querySelector() { return null; },
          };
          return el;
        }
        const ctx = {
          console, Date, Math, Array, Object, String, Number, Boolean, Set, Map, JSON,
          document: { createElement: makeEl, getElementById: () => makeEl('div') },
          window: {},
          ICONS: { chevDown: 'v', chevRight: '>', tool: '', spark: '', brain: '', copy: '', speak: '', refresh: '', reply: '' },
          AGENT_CONFIGS: { __expert_coding__: { name: '봇개발', role: 'expert' } },
          ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__'],
          CORE_ROOM_ID: '__core__',
          EXPERT_VAULT_ROOM_ID: '__expert_vault__',
          EXPERT_CODING_ROOM_ID: '__expert_coding__',
          EXPERT_GENERAL_ROOM_ID: '__expert_general__',
          currentRoomId: '__core__',
          chatRooms: [
            { id: '__core__', title: '마스터', messages: [] },
            { id: 'room-child-1', title: '자식방', status: 'completed', parentAgentId: '__expert_coding__', messages: [] }
          ],
          roomLiveStates: {},
          serverStatus: { activeRuns: [] },
          latestMasterTasks: [{ id: 'mt-1', roomId: 'room-child-1', status: 'done' }],
          getRoomById: (id) => ctx.chatRooms.find(r => r.id === id) || null,
          getCurrentRoom: () => ctx.chatRooms[0],
          getAgentDisplayInfo: () => ({ name: '봇개발', role: 'expert', badge: '' }),
          getAssistantDisplayInfo: () => ({ name: '봇개발', role: 'expert', badge: '' }),
          escapeHtml: (s) => String(s || ''),
          formatMarkdown: (s) => String(s || ''),
          formatMessageTime: () => '12:33',
          buildMsgTimeHtml: () => '',
          safeAvatarIcon: (s) => String(s || ''),
          filterToolSteps: (s) => Array.isArray(s) ? s.filter(x => x && x.kind !== 'subagent_bypass') : [],
          isValidChildRoomId: (id) => String(id || '').startsWith('room-'),
          renderMessagesForCurrentRoom: () => { ctx._rendered = true; },
          renderMessageFooter: () => makeEl('div'),
        };
        vm.createContext(ctx);
        for (const mf of ['src/bot/web/static/js/messages-subagent-parse.js', 'src/bot/web/static/js/messages-subagents.js', 'src/bot/web/static/js/messages-actions.js', 'src/bot/web/static/js/messages.js', 'src/bot/web/static/js/messages-flat-timeline.js', 'src/bot/web/static/js/messages-flat-render.js', 'src/bot/web/static/js/messages-turn-groups.js', 'src/bot/web/static/js/messages-turns.js']) {
          vm.runInContext(fs.readFileSync(mf, 'utf8'), ctx);
        }
        const slotMsg = {
          id: 100,
          role: 'assistant',
          sender: 'assistant',
          channel: 'thread_bypass',
          text: '',
          isSlotPlaceholder: true,
          bypassedFromRoomId: 'room-child-1',
          slotTaskId: 'mt-1',
          createdAt: Date.now() - 30000,
          steps: [{
            kind: 'subagent_bypass',
            tool: 'bypass',
            isSlotPlaceholder: true,
            roomId: 'room-child-1',
            taskId: 'mt-1',
            status: 'running',
            reason: '백그라운드 실행 중…'
          }]
        };
        const row = ctx.buildMessageRowDom(slotMsg, { isNested: true });
        const serialized = JSON.stringify(row);
        if (serialized.includes('slot-status-pill is-running') || serialized.includes('spinner sm')) {
          throw new Error('Stale running spinner/pill should not render when task is done and room is completed: ' + serialized);
        }
        if (!serialized.includes('하위 작업이 완료되었습니다')) {
          throw new Error('Expected completed fallback text, got: ' + serialized);
        }
        """
        res = subprocess.run(["node", "-e", script], cwd=str(repo_root), capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"JS logic test failed: {res.stderr}\n{res.stdout}")
