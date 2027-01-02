"""test_burn — burn_todo 및 burn_runner 핵심 로직 단위 테스트."""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest

# src(패키지 루트) 경로 추가
_SRC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
)
sys.path.insert(0, _SRC_DIR)

import bot.core.burn_todo as burn_todo
import bot.core.paths as paths
import bot.scheduler.burn_runner as burn_runner
from bot.scheduler.burn_runner import evaluate_burn_condition


class TestBurnTodo(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_burn_file = paths.BURN_TODO_FILE
        paths.BURN_TODO_FILE = os.path.join(self.test_dir, "test_burn_todo.json")
        # reset module internal if needed
        burn_todo.BURN_TODO_FILE = paths.BURN_TODO_FILE

    def tearDown(self):
        paths.BURN_TODO_FILE = self.orig_burn_file
        burn_todo.BURN_TODO_FILE = self.orig_burn_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_init_defaults(self):
        tasks = burn_todo.list_all()
        self.assertGreaterEqual(len(tasks), 5)
        first = tasks[0]
        self.assertEqual(first["id"], "burn-test-suite")
        self.assertEqual(first["status"], "pending")

    def test_add_and_remove(self):
        added = burn_todo.add("새 작업 테스트", "테스트 프롬프트", priority=1)
        self.assertIn("id", added)
        self.assertEqual(added["title"], "새 작업 테스트")

        # get_next_pending should return this priority 1 item
        pending = burn_todo.get_next_pending()
        self.assertIsNotNone(pending)
        self.assertEqual(pending["id"], added["id"])

        # remove
        ok = burn_todo.remove(added["id"])
        self.assertTrue(ok)
        self.assertIsNone(burn_todo.get_task(added["id"]))

    def test_update_and_reset(self):
        tasks = burn_todo.list_all()
        target_id = tasks[0]["id"]

        burn_todo.update_task(target_id, status="completed", result_summary="성공")
        task = burn_todo.get_task(target_id)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["result_summary"], "성공")

        cnt = burn_todo.reset_all()
        self.assertGreaterEqual(cnt, 1)
        task_reset = burn_todo.get_task(target_id)
        self.assertEqual(task_reset["status"], "pending")


class TestBurnCondition(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_burn_file = paths.BURN_TODO_FILE
        self.orig_burn_state_file = paths.BURN_STATE_FILE
        self.orig_runner_state_file = burn_runner.BURN_STATE_FILE
        self._orig_env = {k: os.environ.pop(k, None) for k in ("BURN__ENABLED", "BURN_ENABLED")}
        paths.BURN_TODO_FILE = os.path.join(self.test_dir, "test_burn_todo.json")
        burn_todo.BURN_TODO_FILE = paths.BURN_TODO_FILE
        paths.BURN_STATE_FILE = os.path.join(self.test_dir, "test_burn_state.json")
        burn_runner.BURN_STATE_FILE = paths.BURN_STATE_FILE

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        paths.BURN_TODO_FILE = self.orig_burn_file
        burn_todo.BURN_TODO_FILE = self.orig_burn_file
        paths.BURN_STATE_FILE = self.orig_burn_state_file
        burn_runner.BURN_STATE_FILE = self.orig_runner_state_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_force_execution(self):
        should_burn, reason, _ = evaluate_burn_condition(None, force=True)
        self.assertTrue(should_burn)
        self.assertIn("수동 강제", reason)

    def test_no_data(self):
        should_burn, reason, _ = evaluate_burn_condition(None, force=False)
        self.assertFalse(should_burn)

    def test_burn_condition_matching(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        # 3시간 뒤 리셋 (6시간 미만)
        reset_time = (now + datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")

        mock_usage = {
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.50,  # 50% 남음
                                    "reset_time": reset_time,
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.80,  # 80% 남음
                                },
                            ],
                        }
                    ]
                },
            }
        }

        should_burn, reason, meta = evaluate_burn_condition(mock_usage, force=False)
        self.assertTrue(should_burn)
        self.assertEqual(meta["weekly_pct"], 50)
        self.assertAlmostEqual(meta["hours_left"], 3.0, delta=0.1)

    def test_burn_condition_not_matching_when_time_too_far(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        # 12시간 뒤 리셋 (> 6시간)
        reset_time = (now + datetime.timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")

        mock_usage = {
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.60,
                                    "reset_time": reset_time,
                                }
                            ],
                        }
                    ]
                },
            }
        }

        should_burn, reason, _ = evaluate_burn_condition(mock_usage, force=False)
        self.assertFalse(should_burn)
        self.assertIn("6시간 이하", reason)

    def test_burn_condition_not_matching_when_quota_exhausted(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        # 2시간 뒤 리셋이지만 잔여 쿼터 10% (< 30%)
        reset_time = (now + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        mock_usage = {
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.10,
                                    "reset_time": reset_time,
                                }
                            ],
                        }
                    ]
                },
            }
        }

        should_burn, reason, _ = evaluate_burn_condition(mock_usage, force=False)
        self.assertFalse(should_burn)
        self.assertIn("부족", reason)

    def test_recover_stuck_tasks(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from bot.scheduler.burn_runner import recover_stuck_burn_tasks

        # 가상 태스크 추가 후 running 상태로 설정
        added = burn_todo.add("중단된 작업", "프롬프트", priority=1)
        burn_todo.update_task(added["id"], status="running")

        sent_messages = []
        async def mock_send_to_chat(bot, chat_id, text):
            sent_messages.append((chat_id, text))

        with patch("bot.scheduler.burn_runner.run_auto_burn_pipeline", new_callable=AsyncMock) as mock_pipeline:
            loop = asyncio.new_event_loop()
            count = loop.run_until_complete(
                recover_stuck_burn_tasks(
                    bot=object(),
                    chat_id=12345,
                    send_to_chat=mock_send_to_chat,
                )
            )
            pending = asyncio.all_tasks(loop)
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            mock_pipeline.assert_awaited_once()

        self.assertEqual(count, 1)
        task = burn_todo.get_task(added["id"])
        self.assertEqual(task["status"], "pending")
        self.assertEqual(len(sent_messages), 1)
        self.assertIn("재트리거", sent_messages[0][1])

    def test_format_token_usage(self):
        from bot.engine.agent_engine import format_token_usage

        self.assertEqual(format_token_usage(None), "토큰 정보 없음")

        usage = {
            "input_tokens": 12500,
            "output_tokens": 3400,
            "thinking_tokens": 8200,
            "total_tokens": 24100,
        }
        res = format_token_usage(usage)
        self.assertIn("총 24,100 tokens", res)
        self.assertIn("입력 12,500", res)
        self.assertIn("출력 3,400", res)
        self.assertIn("사고 8,200", res)


def _drain_usage(weekly: float, five: float = 1.0) -> dict:
    return {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": "weekly", "name": "weekly", "remaining_fraction": weekly},
        {"window": "5h", "name": "five hour", "remaining_fraction": five},
    ]}]}}}


class TestBurnDrainAndDisabled(unittest.IsolatedAsyncioTestCase):
    def test_extract_bucket_pct(self):
        self.assertEqual(burn_runner._extract_bucket_pct(_drain_usage(0.31, 0.07), weekly=True), 31)
        self.assertEqual(burn_runner._extract_bucket_pct(_drain_usage(0.31, 0.07), weekly=False), 7)
        self.assertIsNone(burn_runner._extract_bucket_pct(None, weekly=True))

    def _drain_patches(self, usages, task_statuses):
        from unittest.mock import patch

        state: dict = {}
        tasks = {"t1": {"id": "t1", "status": "pending"}}
        usage_iter = iter(usages)

        async def fake_usage():
            return next(usage_iter), ""

        async def fake_exec(task, **kw):
            tasks["t1"]["status"] = task_statuses.pop(0)
            self.assertEqual(kw["model"], "gemini-4-neon")
            return {}

        return state, [
            patch.object(burn_runner, "get_agy_usage_data", fake_usage),
            patch.object(burn_runner, "execute_burn_task", fake_exec),
            patch.object(burn_runner, "_get_burn_state", lambda: dict(state)),
            patch.object(burn_runner, "_save_burn_state", lambda s: state.update(s)),
            patch.object(burn_runner.burn_todo, "list_all", lambda: list(tasks.values())),
            patch.object(burn_runner.burn_todo, "get_next_pending", lambda: tasks["t1"]),
            patch.object(burn_runner.burn_todo, "get_task", lambda tid: tasks.get(tid)),
        ]

    async def test_stops_at_floor_and_consecutive_failures(self):
        from unittest.mock import AsyncMock

        state, ps = self._drain_patches([_drain_usage(0.40), _drain_usage(0.20), _drain_usage(0.02)], ["completed", "completed"])
        for p in ps:
            p.start()
        try:
            notify = AsyncMock()
            reason = await burn_runner.run_burn_drain(bot=None, chat_id=0, send_to_chat=notify)
            self.assertTrue(reason.startswith("weekly_floor"))
            self.assertEqual(state["drain"]["iterations"], 2)
            self.assertFalse(state["drain"]["active"])
            notify.assert_awaited()
        finally:
            for p in ps:
                p.stop()

        _, ps2 = self._drain_patches([_drain_usage(0.5)] * 5, ["failed"] * 3)
        for p in ps2:
            p.start()
        try:
            reason2 = await burn_runner.run_burn_drain(bot=None, chat_id=0, send_to_chat=AsyncMock())
            self.assertEqual(reason2, "consecutive_failures")
        finally:
            for p in ps2:
                p.stop()

    async def test_drain_schedule_and_disabled_guards(self):
        from unittest.mock import AsyncMock, patch

        state: dict = {}
        with patch.object(burn_runner, "_get_burn_state", lambda: dict(state)), \
             patch.object(burn_runner, "_save_burn_state", lambda s: state.update(s)), \
             patch.object(burn_runner, "start_burn_drain", return_value=True) as start:
            past = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=1)).isoformat()
            burn_runner.schedule_burn_drain(past, model="gemini-4-neon", floor_pct=2)
            self.assertTrue(await burn_runner.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertFalse(await burn_runner.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertEqual(start.call_count, 1)

            future = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=1)).isoformat()
            burn_runner.schedule_burn_drain(future)
            self.assertFalse(await burn_runner.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            with self.assertRaises(ValueError):
                burn_runner.schedule_burn_drain("not-a-date")

        disabled_state = {"drain_schedule": {"start_at": "2020-01-01T00:00:00+09:00", "fired": False}, "drain": {"active": True}}
        with patch.dict("os.environ", {"BURN__ENABLED": "0"}), \
             patch.object(burn_runner, "_get_burn_state", lambda: dict(disabled_state)):
            self.assertFalse(burn_runner.is_burn_enabled())
            ok, reason, _ = burn_runner.evaluate_burn_condition(_drain_usage(0.9), force=True)
            self.assertFalse(ok)
            self.assertIn("비활성화", reason)
            self.assertFalse(burn_runner.start_burn_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertFalse(await burn_runner.maybe_start_scheduled_drain(bot=None, chat_id=0, send_to_chat=AsyncMock()))
            self.assertEqual(await burn_runner.recover_stuck_burn_tasks(bot=None, chat_id=0, send_to_chat=AsyncMock()), 0)
            with self.assertRaises(RuntimeError):
                burn_runner.schedule_burn_drain("2027-01-01T00:00:00+09:00")

        with patch.object(burn_runner, "_get_burn_state", lambda: {"enabled": False}):
            self.assertFalse(burn_runner.is_burn_enabled())
            ok, _, _ = burn_runner.evaluate_burn_condition(_drain_usage(0.9), force=False)
            self.assertFalse(ok)


class TestTokenBurnSkill(unittest.TestCase):
    def setUp(self):
        import importlib.util
        import bot.core.schedules as schedules

        self._schedules = schedules
        self.test_dir = tempfile.mkdtemp()
        self.orig_sched_file = schedules.SCHEDULES_FILE
        self._orig_env = {k: os.environ.pop(k, None) for k in ("BURN__ENABLED", "BURN_ENABLED")}
        schedules.SCHEDULES_FILE = os.path.join(self.test_dir, "schedules.json")
        skill_path = os.path.join(
            os.getenv("AGENT_WORKDIR", "/Users/user/obsidian/oshyun"),
            "_agents/skills/token-burn/scripts/burn_check_and_run.py",
        )
        spec = importlib.util.spec_from_file_location("burn_check_and_run", skill_path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        self.skill = mod

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        self._schedules.SCHEDULES_FILE = self.orig_sched_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_ensure_default_burn_schedule_is_normal_prompt(self):
        entry = self._schedules.ensure_default_burn_schedule()
        self.assertIsNotNone(entry)
        self.assertEqual(entry["id"], "burn-auto")
        self.assertEqual(entry["cron"], "0 * * * *")
        self.assertEqual(entry["prompt"], "토큰 버닝 점검 및 실행")
        self.assertNotIn("kind", entry)
        self.assertIsNone(self._schedules.ensure_default_burn_schedule())

    def test_evaluate_cached_condition_pass_and_match(self):
        now = datetime.datetime(2026, 11, 18, 12, 0, 0, tzinfo=datetime.timezone.utc)
        state_file = os.path.join(self.test_dir, "burn_state.json")

        def _q(pct, reset_iso):
            return {"Gemini Models": {
                "Weekly Limit Remaining": {"pct": pct, "window": "weekly", "reset_time": reset_iso},
                "Five Hour Limit Remaining": {"pct": 90.0, "window": "5h"},
            }}

        ok, reason, _ = self.skill.evaluate_cached_condition(_q(80.0, "2026-11-18T22:00:00Z"), burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("6시간 미만", reason)

        ok, reason, _ = self.skill.evaluate_cached_condition(_q(20.0, "2026-11-18T15:00:00Z"), burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("부족", reason)

        quota_ok = _q(55.0, "2026-11-18T15:00:00Z")
        ok, _, meta = self.skill.evaluate_cached_condition(quota_ok, burn_state_file=state_file, now_utc=now)
        self.assertTrue(ok)
        self.assertEqual(meta["weekly_pct"], 55.0)

        with open(state_file, "w", encoding="utf-8") as f:
            json.dump({"last_burned_cycle": "2026-11-18T15:00:00Z"}, f)
        ok, reason, _ = self.skill.evaluate_cached_condition(quota_ok, burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("이미 버닝", reason)

        ok, _, _ = self.skill.evaluate_cached_condition(None, burn_state_file=state_file, force=True, now_utc=now)
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
