"""test_cancel_and_message_delete.py — 실행 중 응답 취소 점검·보완 및 완료된 메시지/턴 삭제·연관 메모리/원장/세션 정리 검증."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import WSMsgType
from aiohttp.test_utils import make_mocked_request

import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.room_queue as room_queue
import bot.web.rooms as web_rooms
import bot.web.runtime_state as runtime_state
import bot.web.ws as web_ws

STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class _FakeWsMsg:
    def __init__(self, payload: dict):
        self.type = WSMsgType.TEXT
        self.data = json.dumps(payload)


class _FakeWebSocket:
    def __init__(self, messages: list[dict]):
        self.closed = False
        self._msgs = [_FakeWsMsg(m) for m in messages]
        self.sent: list[dict] = []
        self.close_code = 1000

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._msgs:
            raise StopAsyncIteration
        return self._msgs.pop(0)

    async def prepare(self, request):
        return None

    async def send_str(self, data: str):
        self.sent.append(json.loads(data))


class TestChatDbMessageDeletion(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_chatdb_del_")
        self.db_path = os.path.join(self.tmp_dir, "chat.db")
        self.orig_db = chat_db.CHAT_DB_FILE
        chat_db.CHAT_DB_FILE = self.db_path
        chat_db.init_db(self.db_path, migrate_legacy=False)

    def tearDown(self):
        chat_db.CHAT_DB_FILE = self.orig_db
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_delete_single_message_and_recompute_preview(self):
        chat_db.get_or_create_room("room-del-1", session_id="sess-1", title="테스트 방", db_path=self.db_path)
        u1 = chat_db.add_message("room-del-1", "user", "질문 1", group_id="g-1", created_at=1000.0, db_path=self.db_path)
        a1 = chat_db.add_message("room-del-1", "assistant", "첫 번째 답변", group_id="g-1", created_at=1001.0, db_path=self.db_path)
        u2 = chat_db.add_message("room-del-1", "user", "질문 2", group_id="g-2", created_at=1002.0, db_path=self.db_path)
        a2 = chat_db.add_message("room-del-1", "assistant", "삭제할 최신 답변", group_id="g-2", created_at=1003.0, db_path=self.db_path)
        chat_db.set_turn_title("g-1", "room-del-1", "턴 1 제목", db_path=self.db_path)
        chat_db.set_turn_title("g-2", "room-del-1", "턴 2 제목", db_path=self.db_path)

        res = chat_db.delete_message(a2, "room-del-1", db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["deletedIds"], [a2])
        self.assertEqual(res["remainingCount"], 3)
        # 최신 어시스턴트 답변이 삭제되었으므로 preview가 직전 답변으로 롤백되어야 함
        self.assertEqual(res["preview"], "첫 번째 답변")
        self.assertEqual(res["emptiedGroupIds"], [])

        # g-2 나머지 유저 질문도 삭제하면 g-2 turn_title/container 정리 확인
        res2 = chat_db.delete_message(u2, "room-del-1", db_path=self.db_path)
        self.assertEqual(res2["emptiedGroupIds"], ["g-2"])
        self.assertEqual(res2["remainingCount"], 2)
        msgs = chat_db.get_messages("room-del-1", db_path=self.db_path)
        self.assertEqual([m["id"] for m in msgs], [u1, a1])

    def test_delete_turn_group_cleans_containers_and_empties_preview(self):
        chat_db.get_or_create_room("room-del-2", session_id="sess-2", title="턴 삭제 방", db_path=self.db_path)
        chat_db.add_message("room-del-2", "user", "턴 질문", group_id="g-only", created_at=2000.0, db_path=self.db_path)
        chat_db.add_message("room-del-2", "assistant", "턴 답변", group_id="g-only", created_at=2001.0, db_path=self.db_path)
        chat_db.set_turn_title("g-only", "room-del-2", "유일한 턴", db_path=self.db_path)

        res = chat_db.delete_messages("room-del-2", group_id="g-only", db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["deletedCount"], 2)
        self.assertEqual(res["remainingCount"], 0)
        self.assertEqual(res["emptiedGroupIds"], ["g-only"])
        self.assertEqual(res["preview"], "")
        self.assertEqual(chat_db.list_turn_groups("room-del-2", db_path=self.db_path), [])


class TestMemoryAndTasksCleanupOnDelete(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_mem_task_del_")
        self.orig_mem_file = master_memory.MASTER_MEMORY_FILE
        self.orig_tasks_file = master_tasks.MASTER_TASKS_FILE
        master_memory.MASTER_MEMORY_FILE = os.path.join(self.tmp_dir, "master_memory.json")
        master_tasks.MASTER_TASKS_FILE = os.path.join(self.tmp_dir, "master_tasks.json")

    def tearDown(self):
        master_memory.MASTER_MEMORY_FILE = self.orig_mem_file
        master_tasks.MASTER_TASKS_FILE = self.orig_tasks_file
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_remove_memories_across_tiers_without_over_pruning(self):
        # 1) HOT에 유지될 턴 + 삭제될 턴 추가
        master_memory.add_memory(
            "Q: 유지할 질문 → A: 이 답변은 계속 보존되어야 하는 중요한 기록입니다.",
            title="유지할 질문",
            kind="turn",
            room_id="__core__",
            tier="hot",
            summarize=False,
            llm_refine=False,
            agent_id="master",
        )
        master_memory.add_memory(
            "Q: 삭제할 질문 → A: 오타가 있어서 지울 예정인 임시 답변 본문입니다.",
            title="삭제할 질문",
            kind="turn",
            room_id="__core__",
            tier="hot",
            summarize=False,
            llm_refine=False,
            agent_id="master",
        )
        # 2) WARM에 하위 태스크 보고 메모리 추가
        master_memory.add_memory(
            "[완료|room-sub-9|mt-deadbeef] 하위 작업 보고 요약입니다.",
            title="하위 작업",
            kind="notify",
            room_id="room-sub-9",
            task_id="mt-deadbeef",
            tier="warm",
            summarize=False,
            llm_refine=False,
            agent_id="master",
        )

        res = master_memory.remove_memories_for_deleted_messages(
            room_id="__core__",
            agent_ids=["master"],
            task_ids=["mt-deadbeef"],
            child_room_ids=["room-sub-9"],
            deleted_texts=["오타가 있어서 지울 예정인 임시 답변 본문입니다."],
            timestamps=[time.time()],
            all_messages_deleted=False,
        )
        self.assertEqual(res["removedCount"], 2)
        snap = master_memory.get_memory_snapshot(agent_id="master")
        hot_texts = [it["text"] for it in snap["tiers"]["hot"]["items"]]
        warm_texts = [it["text"] for it in snap["tiers"]["warm"]["items"]]
        self.assertEqual(len(hot_texts), 1)
        self.assertIn("보존되어야", hot_texts[0])
        self.assertEqual(warm_texts, [])

    def test_cleanup_tasks_and_room_summary_on_delete(self):
        t1 = master_tasks.create_task(
            room_id="room-child-1",
            instruction="첫 번째 지시 내용 정리",
            title="하위 방 1",
            slot_msg_id=101,
        )
        master_tasks.update_task(t1["id"], status="done", resultPreview="첫 번째 결과 요약")

        t2 = master_tasks.create_task(
            room_id="room-child-1",
            instruction="삭제할 두 번째 지시",
            title="하위 방 1",
            slot_msg_id=202,
        )
        master_tasks.update_task(t2["id"], status="done", resultPreview="삭제될 두 번째 결과")

        res = master_tasks.cleanup_tasks_for_deleted_messages(
            "room-child-1",
            deleted_msg_ids=[202],
            task_ids=[t2["id"]],
            deleted_texts=["삭제할 두 번째 지시", "삭제될 두 번째 결과"],
            remaining_count=2,
            latest_remaining_asst_text="첫 번째 결과 요약",
            latest_remaining_msg_id=101,
        )
        self.assertEqual(res["removedTasksCount"], 1)
        self.assertEqual(res["removedTaskIds"], [t2["id"]])
        self.assertIsNotNone(master_tasks.get_task(t1["id"]))
        self.assertIsNone(master_tasks.get_task(t2["id"]))

        summary = master_tasks.get_room_summary("room-child-1")
        self.assertIsNotNone(summary)
        self.assertEqual(summary["lastResult"], "첫 번째 결과 요약")
        self.assertNotIn("삭제할 두 번째 지시", summary["queries"])


class TestWebDeleteAndCancelEndpoints(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_web_del_cancel_")
        self.db_path = os.path.join(self.tmp_dir, "chat.db")
        self.orig_db = chat_db.CHAT_DB_FILE
        self.orig_mem = master_memory.MASTER_MEMORY_FILE
        self.orig_tasks = master_tasks.MASTER_TASKS_FILE
        chat_db.CHAT_DB_FILE = self.db_path
        chat_db.init_db(self.db_path, migrate_legacy=False)
        master_memory.MASTER_MEMORY_FILE = os.path.join(self.tmp_dir, "master_memory.json")
        master_tasks.MASTER_TASKS_FILE = os.path.join(self.tmp_dir, "master_tasks.json")
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_session_ids.clear()
        runtime_state._user_cancelled_rooms.clear()

    def tearDown(self):
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_session_ids.clear()
        runtime_state._user_cancelled_rooms.clear()
        chat_db.CHAT_DB_FILE = self.orig_db
        master_memory.MASTER_MEMORY_FILE = self.orig_mem
        master_tasks.MASTER_TASKS_FILE = self.orig_tasks
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def test_delete_message_cleans_db_memory_tasks_and_resets_session(self):
        chat_db.get_or_create_room("__core__", session_id="core-sess-99", title="마스터 에이전트", db_path=self.db_path)
        u_id = chat_db.add_message("__core__", "user", "세션 오염 테스트 질문", group_id="g-core-1", session_id="core-sess-99", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__",
            "assistant",
            "하위 작업 완료 결과입니다.",
            channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "taskId": "mt-abc123", "roomId": "room-sub-77", "status": "done"}],
            group_id="g-core-1",
            session_id="core-sess-99",
            db_path=self.db_path,
        )
        t = master_tasks.create_task(
            room_id="room-sub-77",
            instruction="하위 작업 실행",
            task_id="mt-abc123",
            slot_msg_id=slot_id,
        )
        master_tasks.update_task(t["id"], status="done", resultPreview="하위 작업 완료 결과입니다.")
        master_memory.add_memory(
            "[완료|room-sub-77|mt-abc123] 하위 작업 완료 결과입니다.",
            title="하위 작업",
            kind="notify",
            room_id="room-sub-77",
            task_id="mt-abc123",
            tier="hot",
            summarize=False,
            llm_refine=False,
            agent_id="master",
        )
        runtime_state._room_session_ids["__core__"] = "core-sess-99"

        mock_broadcast = AsyncMock()
        with patch.object(web_rooms, "broadcast_ws_json", mock_broadcast, create=True), \
             patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast), \
             patch.object(web_rooms, "clear_session") as mock_clear, \
             patch.object(web_rooms, "get_session", return_value="core-sess-99", create=True), \
             patch.object(web_rooms, "vault_log"):
            req = make_mocked_request(
                "POST",
                "/api/chat/message/delete",
                payload=json.dumps({
                    "roomId": "__core__",
                    "groupId": "g-core-1",
                    "resetSession": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            req._payload_override = None
            # aiohttp Request.json mocking via StreamReader or patch
            with patch.object(req, "json", AsyncMock(return_value={
                "roomId": "__core__",
                "groupId": "g-core-1",
                "resetSession": True,
            })):
                resp = await web_rooms.handle_api_delete_message(req)

        self.assertEqual(resp.status, 200)
        body = json.loads(resp.text)
        self.assertTrue(body["ok"])
        self.assertEqual(set(body["deletedIds"]), {u_id, slot_id})
        self.assertEqual(body["memoryRemovedCount"], 1)
        self.assertEqual(body["tasksRemovedCount"], 1)
        self.assertTrue(body["sessionReset"])
        mock_clear.assert_called_once_with(ns="core_")
        self.assertNotIn("__core__", runtime_state._room_session_ids)
        self.assertIsNone(chat_db.get_room("__core__", db_path=self.db_path).get("sessionId"))
        self.assertIsNone(master_tasks.get_task("mt-abc123"))
        self.assertEqual(master_memory.get_memory_snapshot(agent_id="master")["totalItems"], 0)
        self.assertTrue(any(c.args[0].get("type") == "message_deleted" for c in mock_broadcast.await_args_list))

    async def test_delete_message_blocks_actively_running_turn(self):
        chat_db.get_or_create_room("room-busy", title="실행 중 방", db_path=self.db_path)
        asst_id = chat_db.add_message("room-busy", "assistant", "", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-busy"] = {"roomId": "room-busy", "asstMsgId": asst_id}

        req = make_mocked_request("POST", "/api/chat/message/delete")
        with patch.object(req, "json", AsyncMock(return_value={"roomId": "room-busy", "messageId": asst_id})):
            resp = await web_rooms.handle_api_delete_message(req)

        self.assertEqual(resp.status, 409)
        body = json.loads(resp.text)
        self.assertFalse(body["ok"])

    async def test_delete_message_warns_when_session_kept(self):
        chat_db.get_or_create_room("room-keep-sess", session_id="sess-keep-1", title="세션 유지 방", db_path=self.db_path)
        m1 = chat_db.add_message("room-keep-sess", "user", "질문 1", db_path=self.db_path)
        m2 = chat_db.add_message("room-keep-sess", "assistant", "답변 1", session_id="sess-keep-1", db_path=self.db_path)
        runtime_state._room_session_ids["room-keep-sess"] = "sess-keep-1"

        mock_broadcast = AsyncMock()
        with patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast), \
             patch.object(web_rooms, "vault_log"):
            req = make_mocked_request("POST", "/api/chat/message/delete")
            with patch.object(req, "json", AsyncMock(return_value={
                "roomId": "room-keep-sess",
                "messageId": m2,
                "resetSession": False,
            })):
                resp = await web_rooms.handle_api_delete_message(req)

        self.assertEqual(resp.status, 200)
        body = json.loads(resp.text)
        self.assertFalse(body["sessionReset"])
        self.assertTrue(bool(body.get("sessionPollutionWarning")))
        self.assertEqual(runtime_state._room_session_ids.get("room-keep-sess"), "sess-keep-1")

    async def test_ws_cancel_with_empty_room_does_not_cancel_other_rooms(self):
        other_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks["room-other"] = other_task
        runtime_state._active_agent_pids["room-other"] = 99999

        dummy_ws = _FakeWebSocket([{"type": "cancel", "roomId": ""}])
        mock_broadcast = AsyncMock()
        mock_req = MagicMock()
        try:
            with patch("aiohttp.web.WebSocketResponse", return_value=dummy_ws), \
                 patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast), \
                 patch.object(room_queue, "kill_job"):
                await web_ws.handle_websocket(mock_req)

            # room-other 는 취소되지 않아야 함
            self.assertIn("room-other", runtime_state._active_watch_tasks)
            self.assertFalse(other_task.cancelled())
        finally:
            other_task.cancel()
            try:
                await other_task
            except asyncio.CancelledError:
                pass

    async def test_http_cancel_fallback_endpoint(self):
        runtime_state._active_agent_pids["room-http-cancel"] = 42424
        runtime_state._room_live_snapshots["room-http-cancel"] = {
            "roomId": "room-http-cancel",
            "jobId": "web-http-1",
        }
        mock_broadcast = AsyncMock()
        mock_kill = MagicMock()
        req = make_mocked_request("POST", "/api/chat/room/cancel")
        with patch.object(room_queue, "kill_job", mock_kill), \
             patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast):
            with patch.object(req, "json", AsyncMock(return_value={"roomId": "room-http-cancel"})):
                resp = await web_rooms.handle_api_cancel_room(req)

        self.assertEqual(resp.status, 200)
        body = json.loads(resp.text)
        self.assertTrue(body["ok"])
        self.assertTrue(body["cancelled"])
        mock_kill.assert_called_once_with(42424)
        self.assertTrue(any(c.args[0].get("type") == "cancelled" for c in mock_broadcast.await_args_list))

    async def test_finalize_cancelled_watch_turn_broadcasts_enriched_payload(self):
        chat_db.get_or_create_room("room-fin-cancel", title="취소 저장 방", db_path=self.db_path)
        asst_id = chat_db.add_message("room-fin-cancel", "assistant", "", db_path=self.db_path)
        mock_broadcast = AsyncMock()

        await agent_reporting.finalize_cancelled_watch_turn(
            room_id="room-fin-cancel",
            room_key="room-fin-cancel",
            job_id="web-fin-1",
            msg_id=asst_id,
            user_msg_id=11,
            task_id=None,
            channel="web",
            is_orchestrator=False,
            is_steer_interrupt=False,
            stream_text="지금까지 작성된 부분 답변",
            steps=[{"tool": "read_file", "title": "파일 읽기", "status": "done"}],
            model="gemini-4-hydrogen",
            effort="medium",
            current_broadcast=mock_broadcast,
            current_chat_db=chat_db,
        )

        saved = chat_db.get_message(asst_id, db_path=self.db_path)
        self.assertIn("지금까지 작성된 부분 답변", saved["text"])
        self.assertIn("사용자에 의해 실행이 중단되었습니다", saved["text"])
        mock_broadcast.assert_awaited()
        cancelled_evt = mock_broadcast.await_args_list[0].args[0]
        self.assertEqual(cancelled_evt["type"], "cancelled")
        self.assertEqual(cancelled_evt["msgId"], asst_id)
        self.assertIn("지금까지 작성된 부분 답변", cancelled_evt["text"])


class TestFrontendCancelAndDeleteHooks(unittest.TestCase):
    def test_frontend_defines_abort_and_delete_functions(self):
        voice_js = (STATIC_DIR / "js" / "voice.js").read_text(encoding="utf-8")
        messages_js = "\n".join(
            (STATIC_DIR / "js" / fname).read_text(encoding="utf-8")
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
        )
        ws_js = (STATIC_DIR / "js" / "ws.js").read_text(encoding="utf-8")
        chat_css = "\n".join(
            (STATIC_DIR / "css" / fname).read_text(encoding="utf-8")
            for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
        )

        self.assertIn("function handleAbortButtonClick(", voice_js)
        self.assertIn("/api/chat/room/cancel", voice_js)
        self.assertIn("function deleteMessageByIndex(", messages_js)
        self.assertIn("function deleteTurnContainer(", messages_js)
        self.assertIn("function applyMessageDeletedLocal(", messages_js)
        self.assertIn("/api/chat/message/delete", messages_js)
        self.assertNotIn("btn-live-abort", messages_js)
        self.assertNotIn(".btn-live-abort", chat_css)
        self.assertIn("btn-turn-delete", messages_js)
        self.assertIn("data.type === 'message_deleted'", ws_js)
        self.assertIn(".delete-session-warn-box", chat_css)

    def test_frontend_apply_message_deleted_local_runtime(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")

        messages_js = (STATIC_DIR / "js" / "messages-actions.js").read_text(encoding="utf-8")
        start = messages_js.index("function applyMessageDeletedLocal(data)")
        end = messages_js.index("function _buildSessionResetExtraHtml(room)")
        fn_src = messages_js[start:end]

        script = f"""
const assert = require('assert');
let currentRoomId = 'room-1';
let currentThreadRoomId = null;
const chatRooms = [{{
  id: 'room-1',
  sessionId: 'sess-1',
  isNewSession: false,
  messageCount: 2,
  turnTitles: {{ 'g-1': '제목1' }},
  lazyContainers: [{{ containerId: 'g-1' }}, {{ containerId: 'g-2' }}],
  messages: [
    {{ id: 10, role: 'user', text: 'Q1', groupId: 'g-1' }},
    {{ id: 11, role: 'assistant', text: 'A1', groupId: 'g-1' }}
  ]
}}];
function getRoomById(id) {{ return chatRooms.find(r => r.id === id) || null; }}
let rendered = false;
function saveChatRoomsToStorage() {{}}
function renderRoomList() {{}}
function renderMessagesForCurrentRoom() {{ rendered = true; }}
function updateSessionBar() {{}}
function updateRoomConfigBar() {{}}
{fn_src}
applyMessageDeletedLocal({{
  roomId: 'room-1',
  deletedIds: [10, 11],
  emptiedGroupIds: ['g-1'],
  remainingCount: 0,
  preview: '',
  lastMessageAt: null,
  sessionReset: true
}});
assert.strictEqual(chatRooms[0].messages.length, 0);
assert.strictEqual(chatRooms[0].sessionId, null);
assert.strictEqual(chatRooms[0].isNewSession, true);
assert.strictEqual(chatRooms[0].lazyContainers.length, 1);
assert.strictEqual(rendered, true);
console.log('OK');
"""
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
