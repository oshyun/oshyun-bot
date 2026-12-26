"""test_message_timestamps.py — 사용자 프롬프트와 모델 응답 시각 분리 및 정확한 생성/완료 시각 기록 검증."""

from __future__ import annotations

import asyncio
import json
import os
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


class TestMessageTimestamps(unittest.IsolatedAsyncioTestCase):
    """백엔드 DB 저장, WS payload, 큐/재부착/하위 슬롯 하이드레이션 타임스탬프 검증."""

    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp_dir.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp_dir.name, "master_tasks.json")
        self.memory_path = os.path.join(self._tmp_dir.name, "master_memory.json")
        self.jobs_path = os.path.join(self._tmp_dir.name, "web_jobs.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.memory_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        agent_reporting._recent_reported_rooms.clear()

    def tearDown(self) -> None:
        for p in reversed(self._patchers):
            p.stop()
        self._tmp_dir.cleanup()

    async def test_subagent_slot_hydration_updates_created_at_to_completion_time(self):
        """하위 에이전트 사전 예약 슬롯(inPlaceHydrated) 완료 시 스폰 시각이 아닌 완료 시각으로 갱신된다."""
        spawn_ts = 1700000100.0
        completed_ts = 1700000280.0
        chat_db.get_or_create_room("__expert_coding__", title="봇개발 전문가", db_path=self.db_path)
        slot_id = chat_db.add_message(
            room_id="__expert_coding__",
            role="assistant",
            text="",
            channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "roomId": "room-sub-1", "taskId": "mt-ts-1"}],
            created_at=spawn_ts,
            db_path=self.db_path,
        )
        chat_db.get_or_create_room("room-sub-1", title="하위 작업", parent_agent_id="__expert_coding__", db_path=self.db_path)
        master_tasks.create_task(
            room_id="room-sub-1",
            instruction="테스트",
            title="하위 작업",
            task_id="mt-ts-1",
            origin_room_id="__expert_coding__",
            parent_agent_id="__expert_coding__",
            slot_msg_id=slot_id,
        )

        mock_broadcast = AsyncMock()
        with (
            patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast),
            patch.object(agent_reporting.time, "time", return_value=completed_ts),
        ):
            await agent_reporting._notify_master_agent(
                room_id="room-sub-1",
                task_id="mt-ts-1",
                result_text="작업 완료 보고입니다.",
                is_success=True,
                model="gemini-4-hydrogen",
                effort="medium",
            )

        msgs = chat_db.get_messages("__expert_coding__", db_path=self.db_path)
        self.assertEqual(len(msgs), 1)
        self.assertAlmostEqual(msgs[0]["createdAt"], completed_ts, places=2)
        self.assertNotAlmostEqual(msgs[0]["createdAt"], spawn_ts, places=2)

        result_events = [
            call.args[0]
            for call in mock_broadcast.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "result"
        ]
        self.assertEqual(len(result_events), 1)
        self.assertTrue(result_events[0]["inPlaceHydrated"])
        self.assertAlmostEqual(result_events[0]["createdAt"], completed_ts, places=2)

    async def test_cancel_slot_message_updates_created_at(self):
        """대기열 취소로 사전 슬롯이 취소될 때도 완료/취소 시각으로 created_at을 갱신한다."""
        spawn_ts = 1700000100.0
        cancel_ts = 1700000190.0
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        slot_id = chat_db.add_message(
            room_id="__core__",
            role="assistant",
            text="",
            channel="thread_bypass",
            created_at=spawn_ts,
            db_path=self.db_path,
        )
        master_tasks.create_task(
            room_id="room-sub-cancel",
            instruction="취소 테스트",
            title="취소 작업",
            task_id="mt-cancel-1",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            slot_msg_id=slot_id,
        )
        with patch.object(agent_reporting.time, "time", return_value=cancel_ts):
            agent_reporting.cancel_slot_message_for_task("mt-cancel-1", "room-sub-cancel", reason="취소")

        msgs = chat_db.get_messages("__core__", db_path=self.db_path)
        self.assertEqual(len(msgs), 1)
        self.assertAlmostEqual(msgs[0]["createdAt"], cancel_ts, places=2)

    async def test_stream_watch_finalize_updates_db_and_broadcasts_created_at(self):
        """재부착(watch_and_finalize_web_job) 완료 시 DB created_at과 result WS createdAt을 완료 시각으로 설정한다."""
        start_ts = 1700000500.0
        done_ts = 1700000620.0
        chat_db.get_or_create_room("room-reattach", title="재부착 방", db_path=self.db_path)
        asst_id = chat_db.add_message(
            room_id="room-reattach",
            role="assistant",
            text="",
            created_at=start_ts,
            db_path=self.db_path,
        )
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            out_file = f.name
        err_file = out_file + ".err"

        mock_broadcast = AsyncMock()
        rec = {
            "job_id": "web-reattach-1",
            "room_id": "room-reattach",
            "msg_id": asst_id,
            "user_msg_id": None,
            "client_msg_id": "cli-1",
            "pid": 999999,
            "out_file": out_file,
            "err_file": err_file,
            "started_at": start_ts,
            "session_id": "sess-1",
            "channel": "web",
            "user_text": "질문",
            "model": "gemini-4-hydrogen",
            "effort": "medium",
        }
        try:
            with (
                patch.object(stream_watch, "broadcast_ws_json", mock_broadcast),
                patch.object(stream_watch, "watch_agent", AsyncMock(return_value={"result": "재부착 완료 응답", "session_id": "sess-1"})),
                patch.object(stream_watch, "_remove_web_job"),
                patch.object(stream_watch, "_remove_job_files"),
                patch.object(stream_watch.time, "time", return_value=done_ts),
            ):
                await stream_watch._watch_and_finish_web_job("web-reattach-1", rec, [], 0)
        finally:
            if os.path.exists(out_file):
                os.remove(out_file)

        msgs = chat_db.get_messages("room-reattach", db_path=self.db_path)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["text"], "재부착 완료 응답")
        self.assertAlmostEqual(msgs[0]["createdAt"], done_ts, places=2)

        result_events = [
            call.args[0]
            for call in mock_broadcast.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "result"
        ]
        self.assertEqual(len(result_events), 1)
        self.assertAlmostEqual(result_events[0]["createdAt"], done_ts, places=2)

    async def test_queued_turn_preserves_user_queued_at_timestamp(self):
        """대기열에 적재된 유저 메시지는 실행 시작 시점이 아니라 queued_at 시각을 유지한다."""
        queued_ts = 1700001000.0
        room_id = "room-queue-ts"
        chat_db.get_or_create_room(room_id, title="큐 테스트", db_path=self.db_path)

        mock_broadcast = AsyncMock()
        mock_execute = AsyncMock(return_value={"ok": True})
        room_queue._room_queues.pop(room_id, None)
        room_queue._room_workers.pop(room_id, None)

        with (
            patch.object(room_queue, "is_room_busy", return_value=True),
            patch.object(room_queue, "broadcast_ws_json", mock_broadcast),
            patch.object(room_queue.time, "time", return_value=queued_ts),
            patch.object(room_queue, "run_room_worker", AsyncMock()),
        ):
            await room_queue.enqueue_room_turn(
                room_id=room_id,
                user_text="대기열 질문",
                is_voice_mode=False,
                client_msg_id="cli-q-1",
            )

        queued_events = [
            call.args[0]
            for call in mock_broadcast.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "queued"
        ]
        self.assertEqual(len(queued_events), 1)
        self.assertAlmostEqual(queued_events[0]["createdAt"], queued_ts, places=2)

        # run_room_worker가 큐 아이템에서 user_created_at=queued_at을 execute_chat_turn에 전달하는지 검증
        q = room_queue._room_queues[room_id]
        item = q.get_nowait()
        self.assertAlmostEqual(item["queued_at"], queued_ts, places=2)
        q.task_done()
        await q.put(item)

        with patch.object(turn_execution, "execute_chat_turn", mock_execute):
            worker_task = asyncio.create_task(room_queue.run_room_worker(room_id))
            await asyncio.sleep(0.05)
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass

        self.assertTrue(mock_execute.called)
        self.assertAlmostEqual(mock_execute.call_args.kwargs["user_created_at"], queued_ts, places=2)

    async def test_execute_chat_turn_separates_user_and_assistant_timestamps(self):
        """execute_chat_turn은 user_created_at과 완료 시각(completed_at)을 각각 저장·브로드캐스트한다."""
        user_ts = 1700002000.0
        done_ts = 1700002150.0
        room_id = "room-turn-ts"
        chat_db.get_or_create_room(room_id, title="턴 시각 테스트", db_path=self.db_path)

        mock_broadcast = AsyncMock()
        fake_proc = MagicMock(pid=12345)

        async def _fake_watch(*args, **kwargs):
            return {"text": "응답입니다.", "session_id": "sess-turn-ts", "model": "gemini-4-hydrogen"}

        time_values = iter([user_ts + 10.0, user_ts + 10.0, done_ts, done_ts, done_ts, done_ts, done_ts])

        def _next_time():
            try:
                return next(time_values)
            except StopIteration:
                return done_ts

        with (
            patch.object(turn_execution, "JOBS_DIR", self._tmp_dir.name),
            patch.object(turn_execution, "broadcast_ws_json", mock_broadcast),
            patch.object(turn_execution, "spawn_agent", return_value=fake_proc),
            patch.object(turn_execution, "watch_agent", side_effect=_fake_watch),
            patch.object(turn_execution, "_save_web_job"),
            patch.object(turn_execution, "_remove_web_job"),
            patch.object(turn_execution, "vault_log"),
            patch.object(turn_execution, "get_engine", return_value="agy"),
            patch.object(turn_execution, "get_model", return_value="gemini-4-hydrogen"),
            patch.object(turn_execution, "get_effort", return_value="medium"),
            patch.object(turn_execution.time, "time", side_effect=_next_time),
        ):
            await turn_execution.execute_chat_turn(
                "유저 질문입니다",
                False,
                room_id=room_id,
                user_created_at=user_ts,
                client_msg_id="cli-turn-1",
            )

        msgs = chat_db.get_messages(room_id, db_path=self.db_path)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[1]["role"], "assistant")
        self.assertAlmostEqual(msgs[0]["createdAt"], user_ts, places=2)
        self.assertAlmostEqual(msgs[1]["createdAt"], done_ts, places=2)
        self.assertGreater(msgs[1]["createdAt"], msgs[0]["createdAt"])

        started_events = [
            call.args[0]
            for call in mock_broadcast.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "started"
        ]
        result_events = [
            call.args[0]
            for call in mock_broadcast.call_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "result"
        ]
        self.assertEqual(len(started_events), 1)
        self.assertAlmostEqual(started_events[0]["userCreatedAt"], user_ts, places=2)
        self.assertEqual(len(result_events), 1)
        self.assertAlmostEqual(result_events[0]["createdAt"], done_ts, places=2)

    def test_frontend_ws_timestamp_handling(self):
        """프론트엔드 ws.js가 result/started/queued/activeRuns에서 실제 시각을 덮어쓰거나 보존한다."""
        js_dir = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static" / "js"
        content = (js_dir / "ws-live-state.js").read_text(encoding="utf-8") + "\n" + (js_dir / "ws.js").read_text(encoding="utf-8") + "\n" + (js_dir / "ws-turn-events.js").read_text(encoding="utf-8")
        self.assertIn("updateTimestamp: true", content)
        self.assertNotIn("updateTimestamp: !data.inPlaceHydrated", content)
        self.assertIn("createdAt: data.userCreatedAt || Date.now()", content)
        self.assertIn("createdAt: data.createdAt || Date.now()", content)
        self.assertIn("createdAt: run.userCreatedAt || run.startedAt || Date.now()", content)
        self.assertIn("createdAt: qm.createdAt || Date.now()", content)


if __name__ == "__main__":
    unittest.main()
