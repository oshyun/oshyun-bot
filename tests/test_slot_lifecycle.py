"""하위 작업 슬롯 생명주기(사전 예약·비순차 인플레이스 하이드레이션·고아/잔존 복구·런타임 상태 선제 정리) 통합 테스트."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase, make_mocked_request

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.auth as web_auth
import bot.web.execution as web_execution
import bot.web.room_queue as room_queue
import bot.web.runtime_state as runtime_state
import bot.web.server as web_server
import bot.web.stream_watch as stream_watch
import bot.web.turn_execution as turn_execution
from bot.master.master_supervisor import MasterSupervisor
from bot.web.job_recovery import _recover_startup_placeholders
from bot.web.orchestrator import handle_orchestrator_dispatch


class TestSlotPollutionReconciliation(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp(prefix="test_slot_reconcile_")
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        self.state_dir = os.path.join(self.test_dir, "state")
        os.makedirs(self.state_dir, exist_ok=True)
        self.tasks_path = os.path.join(self.state_dir, "master_tasks.json")
        self.memory_path = os.path.join(self.state_dir, "master_memory.json")
        self._patchers = [
            patch("bot.core.paths.CHAT_DB_FILE", self.db_path),
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.core.paths.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.core.paths.MASTER_MEMORY_FILE", self.memory_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.memory_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def test_dispatch_from_expert_targets_expert_room_not_core(self) -> None:
        chat_db.get_or_create_room("__expert_coding__", title="봇개발 에이전트", db_path=self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터 에이전트", db_path=self.db_path)

        payload = {
            "action": "spawn",
            "title": "테스트 전문가 서브태스크",
            "message": "코딩 작업 수행해줘",
            "parentAgentId": "__expert_coding__",
            "wait": False,
        }

        async def mock_json():
            return payload

        req = make_mocked_request("POST", "/api/orchestrator/dispatch")
        req.json = mock_json

        with patch("bot.web.rooms.chat_db", chat_db), \
             patch("bot.web.orchestrator.chat_db", chat_db), \
             patch("bot.web.room_queue.enqueue_room_turn", return_value={"already_running": False, "queue_size": 1}):
            resp = await handle_orchestrator_dispatch(req)
            self.assertEqual(resp.status, 200)

        self.assertEqual(len(chat_db.get_messages("__core__", db_path=self.db_path)), 0)
        coding_msgs = chat_db.get_messages("__expert_coding__", db_path=self.db_path)
        self.assertEqual(len(coding_msgs), 1)
        self.assertEqual(coding_msgs[0]["channel"], "thread_bypass")
        self.assertTrue(coding_msgs[0]["steps"][0]["isSlotPlaceholder"])

    def test_supervisor_reconcile_updates_slot_on_lost_task(self) -> None:
        slot_id = chat_db.add_message(
            room_id="__core__", role="assistant", text="", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-lost-1", "taskId": "mt-lost-1", "status": "running", "title": "유실 작업"}],
            db_path=self.db_path,
        )
        master_tasks.create_task(room_id="room-lost-1", instruction="유실 작업 지시", title="유실 작업", task_id="mt-lost-1", slot_msg_id=slot_id)

        mock_host = MagicMock()
        mock_host.latest_reply = MagicMock(return_value=None)
        supervisor = MasterSupervisor(host=mock_host)
        self.assertGreaterEqual(supervisor._reconcile_now(now=time.time() + 1000, live_runs=[]), 1)

        updated_msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertTrue(updated_msg["text"].startswith("⚠️"))
        self.assertFalse(updated_msg["steps"][0]["isSlotPlaceholder"])
        self.assertEqual(updated_msg["steps"][0]["status"], "lost")

    async def test_recover_startup_placeholders_cleans_orphan_slots(self) -> None:
        chat_db.get_or_create_room("room-ghost-child", title="유령방", db_path=self.db_path)
        old_ts = time.time() - 45.0
        ghost_slot = chat_db.add_message(
            room_id="__core__", role="assistant", text="", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-ghost-child", "taskId": "mt-ghost", "status": "running"}],
            created_at=old_ts, db_path=self.db_path,
        )
        chat_db.get_or_create_room("room-real-child", title="실제방", db_path=self.db_path)
        chat_db.add_message("room-real-child", role="user", text="안녕", created_at=old_ts, db_path=self.db_path)
        real_slot = chat_db.add_message(
            room_id="__core__", role="assistant", text="", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-real-child", "taskId": "mt-real", "status": "running", "title": "실제작업"}],
            created_at=old_ts, db_path=self.db_path,
        )

        with patch("bot.web.job_recovery.chat_db", chat_db):
            self.assertEqual(await _recover_startup_placeholders(), 2)

        self.assertIsNone(chat_db.get_message(ghost_slot, db_path=self.db_path))
        self.assertIsNone(chat_db.get_room("room-ghost-child", db_path=self.db_path))
        self.assertTrue(chat_db.get_message(real_slot, db_path=self.db_path)["text"].startswith("⚠️"))


class TestStaleAndPersistentRunningStatusBackend(unittest.TestCase):
    """잔존 슬롯 하이드레이션 및 완료/취소/예외 시 런타임 상태 선제 정리 검증."""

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
        for store in (
            runtime_state._room_live_snapshots,
            runtime_state._room_live_feeds,
            runtime_state._active_agent_pids,
            runtime_state._active_watch_tasks,
            runtime_state._user_cancelled_rooms,
            runtime_state._steered_rooms,
        ):
            store.clear()

    def tearDown(self) -> None:
        for store in (
            runtime_state._room_live_snapshots,
            runtime_state._room_live_feeds,
            runtime_state._active_agent_pids,
            runtime_state._active_watch_tasks,
            runtime_state._user_cancelled_rooms,
            runtime_state._steered_rooms,
        ):
            store.clear()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def test_cleanup_stale_slot_hydrates_completed_child_room(self) -> None:
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-child-done", title="완료된 하위방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        chat_db.update_room_status("room-child-done", "completed", active_job_id=None, db_path=self.db_path)
        chat_db.add_message("room-child-done", role="assistant", text="실제 완료된 하위 답변 본문입니다.", model="gemini-4-hydrogen", effort="medium", created_at=time.time() - 60, db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__", role="assistant", text="", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "title": "완료된 하위방", "roomId": "room-child-done", "taskId": "mt-done-1", "status": "running", "reason": "백그라운드 실행 중…"}],
            created_at=time.time() - 120, db_path=self.db_path,
        )

        self.assertEqual(chat_db.cleanup_stale_slot_messages(set(), db_path=self.db_path), 1)
        msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertEqual(msg["text"], "실제 완료된 하위 답변 본문입니다.")
        self.assertFalse(msg["steps"][0].get("isSlotPlaceholder"))
        self.assertEqual(msg["steps"][0].get("status"), "done")

    def test_notify_master_agent_hydrates_missing_task_and_excludes_from_active_runs(self) -> None:
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-orphan-task", title="유실 태스크 방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__", role="assistant", text="", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "title": "유실 태스크 방", "roomId": "room-orphan-task", "taskId": "mt-missing-1", "status": "running"}],
            created_at=time.time(), db_path=self.db_path,
        )
        runtime_state._room_live_snapshots["room-orphan-task"] = {"jobId": "job-child-1", "roomId": "room-orphan-task", "startTimestamp": time.time(), "startedAt": int(time.time() * 1000), "feed": "실행 중", "steps": [], "streamText": ""}

        broadcast_mock = AsyncMock()
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", broadcast_mock):
            asyncio.run(agent_reporting._notify_master_agent("room-orphan-task", "mt-missing-1", "유실 태스크 완료 결과입니다.", is_success=True))

        msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertEqual(msg["text"], "유실 태스크 완료 결과입니다.")
        self.assertEqual(msg["steps"][0].get("status"), "done")
        payload = broadcast_mock.await_args.args[0]
        self.assertEqual(payload["slotMsgId"], slot_id)
        self.assertFalse(any(r.get("roomId") == "room-orphan-task" for r in payload.get("activeRuns", [])))

    def test_watch_and_finish_web_job_finalizes_and_clears_runtime_before_broadcast(self) -> None:
        out_file = os.path.join(self._tmp.name, "job.jsonl")
        Path(out_file).write_text("", encoding="utf-8")
        chat_db.get_or_create_room("room-reattach", title="재부착 방", parent_agent_id="__expert_coding__", db_path=self.db_path)
        msg_id = chat_db.add_message("room-reattach", role="assistant", text="", channel="orchestrator", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-reattach"] = {"jobId": "job-1", "roomId": "room-reattach", "asstMsgId": msg_id, "startTimestamp": time.time() - 5, "startedAt": int((time.time() - 5) * 1000), "feed": "실행 중", "steps": [], "streamText": ""}
        runtime_state._active_agent_pids["room-reattach"] = 99999

        observed_runs: list[list[dict]] = []

        def _fake_build_status() -> dict:
            runs = runtime_state.build_active_runs_payload()
            observed_runs.append(runs)
            return {"type": "status", "activeRuns": runs}

        async def _fake_watch(*args, **kwargs):
            return {"result": "재부착 완료 응답", "session_id": "sess-reattach", "model": "gemini-4-hydrogen"}

        rec = {"room_id": "room-reattach", "msg_id": msg_id, "out_file": out_file, "err_file": None, "pid": 99999, "started_at": time.time() - 5, "session_id": "sess-reattach", "channel": "orchestrator", "task_id": "mt-reattach-1", "user_text": "테스트 요청"}
        finalize_mock = AsyncMock()
        with patch.object(stream_watch, "chat_db", chat_db), \
             patch("bot.web.execution.watch_agent", _fake_watch), \
             patch.object(stream_watch, "watch_agent", _fake_watch), \
             patch.object(stream_watch, "broadcast_ws_json", AsyncMock()), \
             patch.object(stream_watch, "_finalize_orchestrator_completion", finalize_mock), \
             patch.object(stream_watch, "_remove_web_job", MagicMock()), \
             patch.object(stream_watch, "_remove_job_files", MagicMock()), \
             patch("bot.web.server.build_status_payload", _fake_build_status, create=True):
            asyncio.run(stream_watch._watch_and_finish_web_job("job-1", rec, [], initial_offset=0))

        self.assertEqual(observed_runs, [[]])
        self.assertNotIn("room-reattach", runtime_state._room_live_snapshots)
        finalize_mock.assert_awaited_once()
        self.assertEqual(finalize_mock.await_args.kwargs["task_id"], "mt-reattach-1")

    def test_finalize_cancelled_watch_turn_clears_runtime_before_status(self) -> None:
        chat_db.get_or_create_room("room-cancel-order", title="취소 순서 테스트", db_path=self.db_path)
        msg_id = chat_db.add_message("room-cancel-order", role="assistant", text="", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-cancel-order"] = {"jobId": "job-c1", "roomId": "room-cancel-order"}
        runtime_state._active_agent_pids["room-cancel-order"] = 88888
        observed_runs: list[list[dict]] = []

        def _fake_build_status() -> dict:
            runs = runtime_state.build_active_runs_payload()
            observed_runs.append(runs)
            return {"type": "status", "activeRuns": runs}

        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch("bot.web.server.build_status_payload", _fake_build_status, create=True):
            asyncio.run(agent_reporting.finalize_cancelled_watch_turn(
                room_id="room-cancel-order", room_key="room-cancel-order", job_id="job-c1",
                msg_id=msg_id, task_id=None, channel="web", is_orchestrator=False,
                current_broadcast=AsyncMock(), current_chat_db=chat_db,
            ))

        self.assertEqual(observed_runs, [[]])
        self.assertNotIn("room-cancel-order", runtime_state._room_live_snapshots)

    def test_run_room_worker_exception_clears_runtime_and_broadcasts_error(self) -> None:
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
        self.assertEqual(chat_db.get_room("room-worker-err", db_path=self.db_path)["status"], "failed")
        self.assertNotIn("room-worker-err", runtime_state._room_live_snapshots)
        sent_types = [c.args[0]["type"] for c in broadcast_mock.await_args_list]
        self.assertIn("error", sent_types)
        self.assertIn("status", sent_types)


class TestPatternESlotHydrationBackend(AioHTTPTestCase):
    """백엔드 디스패치 시점 슬롯 사전 생성 및 비순차 완료 시 인플레이스 하이드레이션 검증."""

    async def get_application(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp_dir.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp_dir.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp_dir.name, "master_memory.json")
        self.jobs_path = os.path.join(self._tmp_dir.name, "web_jobs.json")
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
        web_auth.WEB_TOKEN = "test-slot-secret-token"
        web_auth.AUTH_DELAY_SECONDS = 0.0
        return web_server.create_web_app(static_dir="/nonexistent")

    async def tearDownAsync(self):
        await super().tearDownAsync()
        for p in reversed(getattr(self, "_patchers", [])):
            p.stop()
        if hasattr(self, "_tmp_dir"):
            self._tmp_dir.cleanup()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        agent_reporting._recent_reported_rooms.clear()
        self.client.session.cookie_jar.update_cookies({web_server.AUTH_COOKIE_NAME: web_server._create_session_cookie_value()})

    async def test_out_of_order_completion_preserves_dispatch_slot_order_1_to_5(self):
        mock_enqueue = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        mock_broadcast = AsyncMock()
        chat_db.get_or_create_room("__core__", title="마스터 에이전트", db_path=self.db_path)
        chat_db.add_message("__core__", "user", "5개 독립 작업 병렬 실행해줘", db_path=self.db_path)

        dispatched_tasks: list[dict] = []
        with (
            patch.object(web_execution, "enqueue_room_turn", mock_enqueue),
            patch.object(web_server, "enqueue_room_turn", mock_enqueue),
            patch.object(web_execution, "broadcast_ws_json", mock_broadcast),
            patch.object(web_server, "broadcast_ws_json", mock_broadcast),
            patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast),
        ):
            for i in range(1, 6):
                resp = await self.client.post("/api/orchestrator/dispatch", json={"action": "spawn", "title": f"독립 작업 #{i}", "prompt": f"{i}번째 모듈 점검", "parentAgentId": "__core__", "originRoomId": "__core__", "forceNew": True, "wait": False})
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                self.assertTrue(body["ok"] and body.get("slotMsgId"))
                dispatched_tasks.append(body)

            slot_ids_before = [t["slotMsgId"] for t in dispatched_tasks]
            for num in (3, 1, 5, 2, 4):
                t_info = dispatched_tasks[num - 1]
                await agent_reporting._notify_master_agent(room_id=t_info["roomId"], task_id=t_info["taskId"], result_text=f"작업 #{num} 최종 분석 완료 결론입니다.", is_success=True)

            slot_msgs_after = [m for m in chat_db.get_messages("__core__", db_path=self.db_path) if m["role"] == "assistant"]
            self.assertEqual([m["id"] for m in slot_msgs_after], slot_ids_before)
            for idx, sm in enumerate(slot_msgs_after, start=1):
                self.assertIn(f"작업 #{idx} 최종 분석 완료 결론입니다.", sm["text"])
                self.assertEqual(sm["steps"][0]["status"], "done")

    async def test_reused_old_room_allocates_fresh_bottom_slot(self):
        mock_enqueue = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        mock_broadcast = AsyncMock()
        chat_db.get_or_create_room("__core__", title="마스터 에이전트", db_path=self.db_path)
        chat_db.get_or_create_room("room-old-reused", title="재사용 방", parent_agent_id="__core__", db_path=self.db_path)
        old_slot_id = chat_db.add_message("__core__", "assistant", "과거 1차 보고", channel="thread_bypass", steps=[{"kind": "subagent_bypass", "roomId": "room-old-reused", "status": "done"}], db_path=self.db_path)
        chat_db.add_message("__core__", "user", "새로운 후속 지시", db_path=self.db_path)
        mid_asst_id = chat_db.add_message("__core__", "assistant", "위임하겠습니다.", db_path=self.db_path)

        with (
            patch.object(web_execution, "enqueue_room_turn", mock_enqueue),
            patch.object(web_server, "enqueue_room_turn", mock_enqueue),
            patch.object(web_execution, "broadcast_ws_json", mock_broadcast),
            patch.object(web_server, "broadcast_ws_json", mock_broadcast),
            patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast),
        ):
            resp = await self.client.post("/api/orchestrator/dispatch", json={"action": "send", "target": "room-old-reused", "prompt": "2차 동기화", "parentAgentId": "__core__", "originRoomId": "__core__", "wait": False})
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            new_slot_id = body["slotMsgId"]
            self.assertGreater(new_slot_id, mid_asst_id)

            await agent_reporting._notify_master_agent(room_id="room-old-reused", task_id=body["taskId"], result_text="오늘자 2차 동기화 완료 보고입니다.", is_success=True)
            msgs = chat_db.get_messages("__core__", db_path=self.db_path)
            self.assertEqual(next(m for m in msgs if m["id"] == old_slot_id)["text"], "과거 1차 보고")
            self.assertEqual(next(m for m in msgs if m["id"] == new_slot_id)["text"], "오늘자 2차 동기화 완료 보고입니다.")
            self.assertEqual(msgs[-1]["id"], new_slot_id)


if __name__ == "__main__":
    unittest.main()
