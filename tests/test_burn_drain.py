"""토큰 버닝 드레인 모드(주간 잔여 floor 도달 시까지 연속 실행) 단위 테스트."""

import asyncio
import datetime
import unittest
from unittest.mock import AsyncMock, patch

import bot.scheduler.burn_runner as br


def _usage(weekly: float, five: float = 1.0) -> dict:
    return {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": "weekly", "name": "weekly", "remaining_fraction": weekly},
        {"window": "5h", "name": "five hour", "remaining_fraction": five},
    ]}]}}}


class TestBucketExtract(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(br._extract_bucket_pct(_usage(0.31, 0.07), weekly=True), 31)
        self.assertEqual(br._extract_bucket_pct(_usage(0.31, 0.07), weekly=False), 7)
        self.assertIsNone(br._extract_bucket_pct(None, weekly=True))


class TestDrainLoop(unittest.IsolatedAsyncioTestCase):
    def _patches(self, usages, task_statuses):
        state: dict = {}
        tasks = {"t1": {"id": "t1", "status": "pending"}}
        usage_iter = iter(usages)

        async def fake_usage():
            return next(usage_iter), ""

        async def fake_exec(task, **kw):
            tasks["t1"]["status"] = task_statuses.pop(0)
            self.assertEqual(kw["model"], "gemini-4-neon")
            return {}

        return state, tasks, [
            patch.object(br, "get_agy_usage_data", fake_usage),
            patch.object(br, "execute_burn_task", fake_exec),
            patch.object(br, "_get_burn_state", lambda: dict(state)),
            patch.object(br, "_save_burn_state", lambda s: state.update(s)),
            patch.object(br.burn_todo, "list_all", lambda: list(tasks.values())),
            patch.object(br.burn_todo, "get_next_pending", lambda: tasks["t1"]),
            patch.object(br.burn_todo, "get_task", lambda tid: tasks.get(tid)),
        ]

    async def test_stops_at_floor(self):
        state, _, ps = self._patches([_usage(0.40), _usage(0.20), _usage(0.02)], ["completed", "completed"])
        for p in ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in ps])
        notify = AsyncMock()
        reason = await br.run_burn_drain(bot=None, chat_id=0, send_to_chat=notify)
        self.assertTrue(reason.startswith("weekly_floor"))
        self.assertEqual(state["drain"]["iterations"], 2)
        self.assertFalse(state["drain"]["active"])
        notify.assert_awaited()

    async def test_stops_after_consecutive_failures(self):
        state, _, ps = self._patches([_usage(0.5)] * 5, ["failed"] * 3)
        for p in ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in ps])
        reason = await br.run_burn_drain(bot=None, chat_id=0, send_to_chat=AsyncMock())
        self.assertEqual(reason, "consecutive_failures")


class TestDrainSchedule(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_fires_once_when_due(self):
        state: dict = {}
        with patch.object(br, "_get_burn_state", lambda: dict(state)), \
             patch.object(br, "_save_burn_state", lambda s: state.update(s)), \
             patch.object(br, "start_burn_drain", return_value=True) as start:
            past = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=1)).isoformat()
            br.schedule_burn_drain(past, model="gemini-4-neon", floor_pct=2)
            self.assertTrue(await br.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertFalse(await br.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertEqual(start.call_count, 1)

    async def test_future_schedule_waits(self):
        state: dict = {}
        with patch.object(br, "_get_burn_state", lambda: dict(state)), \
             patch.object(br, "_save_burn_state", lambda s: state.update(s)), \
             patch.object(br, "start_burn_drain", return_value=True) as start:
            future = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=1)).isoformat()
            br.schedule_burn_drain(future)
            self.assertFalse(await br.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            start.assert_not_called()

    def test_invalid_start_at_raises(self):
        with self.assertRaises(ValueError):
            br.schedule_burn_drain("not-a-date")


class TestBurnDisabled(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_via_env_blocks_all_triggers(self):
        state = {"drain_schedule": {"start_at": "2020-01-01T00:00:00+09:00", "fired": False}, "drain": {"active": True}}
        with patch.dict("os.environ", {"BURN__ENABLED": "0"}), \
             patch.object(br, "_get_burn_state", lambda: dict(state)), \
             patch.object(br, "start_burn_drain", wraps=br.start_burn_drain) as start:
            self.assertFalse(br.is_burn_enabled())
            ok, reason, _ = br.evaluate_burn_condition(_usage(0.9), force=True)
            self.assertFalse(ok)
            self.assertIn("비활성화", reason)
            self.assertFalse(br.start_burn_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertFalse(await br.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertEqual(await br.recover_stuck_burn_tasks(bot=None, chat_id=0, send_to_chat=AsyncMock()), 0)
            with self.assertRaises(RuntimeError):
                br.schedule_burn_drain("2027-01-01T00:00:00+09:00")
            self.assertEqual(start.call_count, 1)

    async def test_disabled_via_state_file(self):
        with patch.dict("os.environ", {}, clear=False), \
             patch.object(br, "_get_burn_state", lambda: {"enabled": False}):
            self.assertFalse(br.is_burn_enabled())
            ok, _, _ = br.evaluate_burn_condition(_usage(0.9), force=False)
            self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
