"""test_idle_compact — 마스터·전문가 에이전트 유휴 자동 컨텍스트 compact 단위 테스트."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from bot.web import idle_compact, room_queue, runtime_state


class IdleCompactTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._state_file = os.path.join(self._tmpdir.name, "idle_compact_state.json")
        self._orig_state_file = idle_compact.IDLE_COMPACT_STATE_FILE
        idle_compact.IDLE_COMPACT_STATE_FILE = self._state_file

        self._orig_last_turn_times = dict(runtime_state._room_last_turn_times)
        self._orig_session_ids = dict(runtime_state._room_session_ids)
        self._orig_snapshots = dict(runtime_state._room_live_snapshots)
        self._orig_pids = dict(runtime_state._active_agent_pids)
        self._orig_watch = dict(runtime_state._active_watch_tasks)
        self._orig_queues = dict(runtime_state._room_queues)
        self._orig_cooldowns = dict(idle_compact._failure_cooldowns)
        self._orig_shutting_down = runtime_state.is_shutting_down()

        runtime_state._room_last_turn_times.clear()
        runtime_state._room_session_ids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._active_watch_tasks.clear()
        runtime_state._room_queues.clear()
        idle_compact._failure_cooldowns.clear()
        idle_compact._active_compact_tasks.clear()
        idle_compact._active_compact_procs.clear()
        runtime_state.set_shutting_down(False)

    def tearDown(self) -> None:
        idle_compact.IDLE_COMPACT_STATE_FILE = self._orig_state_file
        runtime_state._room_last_turn_times.clear()
        runtime_state._room_last_turn_times.update(self._orig_last_turn_times)
        runtime_state._room_session_ids.clear()
        runtime_state._room_session_ids.update(self._orig_session_ids)
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_live_snapshots.update(self._orig_snapshots)
        runtime_state._active_agent_pids.clear()
        runtime_state._active_agent_pids.update(self._orig_pids)
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_watch_tasks.update(self._orig_watch)
        runtime_state._room_queues.clear()
        runtime_state._room_queues.update(self._orig_queues)
        idle_compact._failure_cooldowns.clear()
        idle_compact._failure_cooldowns.update(self._orig_cooldowns)
        runtime_state.set_shutting_down(self._orig_shutting_down)
        self._tmpdir.cleanup()

    async def test_idle_below_threshold_skips_compact(self) -> None:
        runtime_state._room_session_ids["__core__"] = "11111111-1111-1111-1111-111111111111"
        runtime_state._room_last_turn_times["__core__"] = 1000.0

        mock_runner = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=("__core__",)),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            res = await idle_compact.compact_idle_agent_sessions_once(now=1599.0, idle_seconds=600.0)

        self.assertEqual(res, [])
        mock_runner.assert_not_awaited()

    async def test_idle_above_threshold_compacts_each_agent_once_no_duplicate(self) -> None:
        rooms = ("__core__", "__expert_vault__", "__custom_finance__")
        sids = {
            "__core__": "11111111-1111-1111-1111-111111111111",
            "__expert_vault__": "22222222-2222-2222-2222-222222222222",
            "__custom_finance__": "33333333-3333-3333-3333-333333333333",
        }
        for rid, sid in sids.items():
            runtime_state._room_session_ids[rid] = sid
            runtime_state._room_last_turn_times[rid] = 1000.0

        mock_runner = AsyncMock(return_value=(True, "compacted"))
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=rooms),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            first = await idle_compact.compact_idle_agent_sessions_once(now=1600.0, idle_seconds=600.0)
            second = await idle_compact.compact_idle_agent_sessions_once(now=2000.0, idle_seconds=600.0)

        self.assertEqual(len(first), 3)
        self.assertTrue(all(item["ok"] for item in first))
        self.assertEqual(second, [])
        self.assertEqual(mock_runner.await_count, 3)

    async def test_activity_resets_timer_and_allows_next_compact(self) -> None:
        runtime_state._room_session_ids["__core__"] = "11111111-1111-1111-1111-111111111111"
        idle_compact.record_room_activity("__core__", ts=1000.0)

        mock_runner = AsyncMock(return_value=(True, "compacted"))
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=("__core__",)),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            first = await idle_compact.compact_idle_agent_sessions_once(now=1605.0, idle_seconds=600.0)
            self.assertEqual(len(first), 1)

            # 새 사용자 활동 발생 -> 타이머 리셋
            idle_compact.record_room_activity("__core__", ts=1700.0)
            too_soon = await idle_compact.compact_idle_agent_sessions_once(now=2299.0, idle_seconds=600.0)
            self.assertEqual(too_soon, [])

            # 다시 600초 경과 -> 1회 재실행
            after_reset = await idle_compact.compact_idle_agent_sessions_once(now=2300.0, idle_seconds=600.0)
            self.assertEqual(len(after_reset), 1)
            self.assertEqual(mock_runner.await_count, 2)

    async def test_busy_room_skipped(self) -> None:
        rooms = ("__core__", "__expert_vault__", "__expert_coding__")
        for idx, rid in enumerate(rooms, start=1):
            runtime_state._room_session_ids[rid] = f"{idx}1111111-1111-1111-1111-111111111111"
            runtime_state._room_last_turn_times[rid] = 1000.0

        # 1) PID 활성
        runtime_state._active_agent_pids["__core__"] = 99999
        # 2) 큐에 대기 턴 존재
        q = asyncio.Queue()
        q.put_nowait({"user_text": "hello"})
        runtime_state._room_queues["__expert_vault__"] = q
        # 3) 라이브 스냅샷 활성
        runtime_state._room_live_snapshots["__expert_coding__"] = {"roomId": "__expert_coding__"}

        mock_runner = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=rooms),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            res = await idle_compact.compact_idle_agent_sessions_once(now=2000.0, idle_seconds=600.0)

        self.assertEqual(res, [])
        mock_runner.assert_not_awaited()

    async def test_locked_room_skipped(self) -> None:
        runtime_state._room_session_ids["__core__"] = "11111111-1111-1111-1111-111111111111"
        runtime_state._room_last_turn_times["__core__"] = 1000.0

        lock = room_queue._get_room_queue_lock("__core__")
        mock_runner = AsyncMock(return_value=(True, "ok"))
        async with lock:
            with (
                patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=("__core__",)),
                patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
                patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
            ):
                res = await idle_compact.compact_idle_agent_sessions_once(now=2000.0, idle_seconds=600.0)

        self.assertEqual(res, [])
        mock_runner.assert_not_awaited()

    async def test_failure_backoff_and_activity_reset(self) -> None:
        runtime_state._room_session_ids["__core__"] = "11111111-1111-1111-1111-111111111111"
        idle_compact.record_room_activity("__core__", ts=1000.0)

        mock_runner = AsyncMock(side_effect=[(False, "boom"), (True, "ok")])
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=("__core__",)),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            fail_res = await idle_compact.compact_idle_agent_sessions_once(
                now=1650.0, idle_seconds=600.0, failure_backoff=600.0
            )
            self.assertEqual(len(fail_res), 1)
            self.assertFalse(fail_res[0]["ok"])

            # 백오프 중에는 재시도 안 함
            during_backoff = await idle_compact.compact_idle_agent_sessions_once(
                now=1800.0, idle_seconds=600.0, failure_backoff=600.0
            )
            self.assertEqual(during_backoff, [])

            # 새 활동으로 백오프 해제 + 600초 후 재시도 성공
            idle_compact.record_room_activity("__core__", ts=1850.0)
            ok_res = await idle_compact.compact_idle_agent_sessions_once(
                now=2450.0, idle_seconds=600.0, failure_backoff=600.0
            )
            self.assertEqual(len(ok_res), 1)
            self.assertTrue(ok_res[0]["ok"])

    async def test_enqueue_room_turn_cancels_active_compact_and_updates_activity(self) -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def _slow_compact() -> None:
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(_slow_compact())
        idle_compact._active_compact_tasks["__core__"] = task
        await started.wait()

        with (
            patch.object(room_queue, "run_room_worker", AsyncMock()),
            patch.object(room_queue, "broadcast_ws_json", AsyncMock()),
        ):
            await room_queue.enqueue_room_turn(
                room_id="__core__",
                user_text="긴급 작업",
                is_voice_mode=False,
                client_session_id=None,
                is_new_session=False,
            )

        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(cancelled.is_set())
        self.assertGreater(runtime_state._room_last_turn_times.get("__core__", 0.0), 0.0)

    async def test_shutting_down_skips_compact(self) -> None:
        runtime_state._room_session_ids["__core__"] = "11111111-1111-1111-1111-111111111111"
        runtime_state._room_last_turn_times["__core__"] = 1000.0
        runtime_state.set_shutting_down(True)

        mock_runner = AsyncMock(return_value=(True, "ok"))
        with (
            patch.object(idle_compact.agent_configs, "get_orchestrator_room_ids", return_value=("__core__",)),
            patch.object(idle_compact.chat_db, "is_valid_session_id", return_value=True),
            patch.object(idle_compact, "run_agy_conversation_compact", mock_runner),
        ):
            res = await idle_compact.compact_idle_agent_sessions_once(now=2000.0, idle_seconds=600.0)

        self.assertEqual(res, [])
        mock_runner.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
