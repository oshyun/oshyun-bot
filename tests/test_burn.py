"""test_burn — burn_runner 상태·락·복구·자율개선 및 token-burning 스킬 단위 테스트."""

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

import bot.core.paths as paths
import bot.scheduler.burn_runner as burn_runner
from bot.scheduler.burn_runner import evaluate_burn_condition


class TestBurnStateAndAutonomousTask(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.orig_state_file = burn_runner.BURN_STATE_FILE
        self.orig_lock_file = burn_runner.BURN_LOCK_FILE
        burn_runner.BURN_STATE_FILE = os.path.join(self.test_dir, "burn_state.json")
        burn_runner.BURN_LOCK_FILE = os.path.join(self.test_dir, "burn.lock")

    def tearDown(self):
        burn_runner.BURN_STATE_FILE = self.orig_state_file
        burn_runner.BURN_LOCK_FILE = self.orig_lock_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_atomic_lock_mutual_exclusion_owner_release_and_concurrency(self):
        import concurrent.futures

        # 1. 동시 다중 스레드 경합 시 정확히 1개만 획득 성공
        def _try_acquire(idx: int):
            ok, meta = burn_runner.acquire_burn_lock(owner=f"worker-{idx}")
            return ok, meta.get("owner")

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            results = list(ex.map(_try_acquire, range(10)))
        winners = [owner for ok, owner in results if ok]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        self.assertTrue(burn_runner.is_burn_running())
        self.assertTrue(burn_runner.get_burn_lock_status()["locked"])

        # 2. 타 소유자는 락 해제 불가, 본인 소유자만 해제 가능
        self.assertFalse(burn_runner.release_burn_lock("wrong-owner"))
        self.assertTrue(burn_runner.get_burn_lock_status()["locked"])
        self.assertTrue(burn_runner.release_burn_lock(winner))
        self.assertFalse(burn_runner.get_burn_lock_status()["locked"])

    def test_atomic_lock_reclaims_dead_pid_and_expired_ttl_stale_locks(self):
        # 1. 죽은 PID stale 락 안전 회수
        with open(burn_runner.BURN_LOCK_FILE, "w", encoding="utf-8") as f:
            json.dump({"owner": "dead-owner", "pid": 99999999, "acquired_at": 1.0, "max_ttl": 3600}, f)
        self.assertTrue(burn_runner.get_burn_lock_status()["stale"])
        ok, meta = burn_runner.acquire_burn_lock(owner="fresh-1")
        self.assertTrue(ok)
        self.assertEqual(meta["owner"], "fresh-1")
        self.assertTrue(burn_runner.release_burn_lock("fresh-1"))

        # 2. 살아있는 PID여도 TTL 만료 시 stale 회수
        with open(burn_runner.BURN_LOCK_FILE, "w", encoding="utf-8") as f:
            json.dump({"owner": "expired-owner", "pid": os.getpid(), "acquired_at": 1.0, "max_ttl": 10}, f)
        self.assertTrue(burn_runner.get_burn_lock_status()["stale"])
        ok2, meta2 = burn_runner.acquire_burn_lock(owner="fresh-2")
        self.assertTrue(ok2)
        self.assertEqual(meta2["owner"], "fresh-2")
        self.assertTrue(burn_runner.release_burn_lock("fresh-2"))

    def test_active_job_lock_and_history_in_burn_state(self):
        self.assertFalse(burn_runner.is_burn_running())
        self.assertIsNone(burn_runner.get_active_burn_job())

        burn_runner._set_active_burn_job({"id": "auto-1", "status": "running", "session_id": "burn-s1"})
        self.assertTrue(burn_runner.is_burn_running())
        self.assertEqual(burn_runner.get_active_burn_job()["session_id"], "burn-s1")

        burn_runner._set_active_burn_job(None)
        self.assertFalse(burn_runner.is_burn_running())

        for i in range(25):
            burn_runner._append_burn_history({"id": f"h-{i}", "status": "completed"})
        hist = burn_runner._get_burn_state()["history"]
        self.assertEqual(len(hist), 20)
        self.assertEqual(hist[-1]["id"], "h-24")

    def test_build_autonomous_burn_task_repo_and_custom(self):
        t = burn_runner.build_autonomous_burn_task(iteration=2)
        self.assertTrue(t["id"].startswith("auto-"))
        self.assertEqual(t["workdir_type"], "repo")
        self.assertIn("unittest", t["prompt"])
        self.assertIn("#2", t["title"])

        t_custom = burn_runner.build_autonomous_burn_task(prompt="특정 파일 정리", title="커스텀", workdir_type="vault")
        self.assertEqual(t_custom["title"], "커스텀")
        self.assertEqual(t_custom["workdir_type"], "vault")
        self.assertEqual(t_custom["prompt"], "특정 파일 정리")


class TestBurnCondition(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        self.test_dir = tempfile.mkdtemp()
        self.orig_burn_state_file = paths.BURN_STATE_FILE
        self.orig_runner_state_file = burn_runner.BURN_STATE_FILE
        self.orig_runner_lock_file = burn_runner.BURN_LOCK_FILE
        paths.BURN_STATE_FILE = os.path.join(self.test_dir, "test_burn_state.json")
        burn_runner.BURN_STATE_FILE = paths.BURN_STATE_FILE
        burn_runner.BURN_LOCK_FILE = os.path.join(self.test_dir, "test_burn.lock")
        self._env_patch = patch.dict(os.environ, {"BURN__ENABLED": "1", "BURN_ENABLED": "1"})
        self._env_patch.start()

    def tearDown(self):
        self._env_patch.stop()
        paths.BURN_STATE_FILE = self.orig_burn_state_file
        burn_runner.BURN_STATE_FILE = self.orig_runner_state_file
        burn_runner.BURN_LOCK_FILE = self.orig_runner_lock_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_force_execution(self):
        should_burn, reason, _ = evaluate_burn_condition(None, force=True)
        self.assertTrue(should_burn)
        self.assertIn("수동 강제", reason)

    def test_no_data(self):
        should_burn, reason, _ = evaluate_burn_condition(None, force=False)
        self.assertFalse(should_burn)

    def test_burn_condition_matching_anytime_when_pct_per_hour_ge_1(self):
        now = datetime.datetime(2027, 1, 2, 14, 0, 0, tzinfo=datetime.timezone.utc)
        # 24시간 뒤 리셋(새벽 아님/6시간 초과), 잔여 36% -> 1.5%/h >= 1.0%/h -> 발동
        reset_time = (now + datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")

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
                                    "remaining_fraction": 0.36,
                                    "reset_time": reset_time,
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.80,
                                },
                            ],
                        }
                    ]
                },
            }
        }

        should_burn, reason, meta = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertTrue(should_burn, reason)
        self.assertEqual(meta["weekly_pct"], 36)
        self.assertAlmostEqual(meta["hours_left"], 24.0, delta=0.05)
        self.assertAlmostEqual(meta["pct_per_hour"], 1.5, delta=0.05)
        self.assertEqual(meta["intensity"], "medium")

    def test_burn_condition_not_matching_when_pct_per_hour_below_1(self):
        now = datetime.datetime(2027, 1, 2, 14, 0, 0, tzinfo=datetime.timezone.utc)
        # 50시간 뒤 리셋, 잔여 40% -> 0.80%/h < 1.0%/h -> 미발동
        reset_time = (now + datetime.timedelta(hours=50)).strftime("%Y-%m-%dT%H:%M:%SZ")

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
                                    "remaining_fraction": 0.40,
                                    "reset_time": reset_time,
                                }
                            ],
                        }
                    ]
                },
            }
        }

        should_burn, reason, meta = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertFalse(should_burn)
        self.assertIn("1.0%/h", reason)
        self.assertLess(meta["pct_per_hour"], 1.0)

    def test_burn_condition_not_matching_when_below_safety_floor(self):
        now = datetime.datetime(2027, 1, 2, 14, 0, 0, tzinfo=datetime.timezone.utc)
        # 2시간 뒤 리셋(5%/h >= 1%/h)이지만 잔여 10% 이하 -> 0% 고갈 방지 안전 하한선으로 보류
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

        should_burn, reason, _ = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertFalse(should_burn)
        self.assertIn("안전 하한선", reason)

    def test_compute_burn_profile_keeps_top_quality_and_scales_scope_and_cooldown(self):
        # 잔여량 적음(18%) -> 모델/에포트는 최상위(high) 유지, 대신 light 범위(1파일·10분·3시간 쿨다운)로 조절
        p_light = burn_runner.compute_burn_profile(18, five_h_pct=80, pct_per_hour=2.0, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_light["intensity"], "light")
        self.assertEqual(p_light["model"], burn_runner.DEFAULT_BURN_MODEL)
        self.assertEqual(p_light["effort"], "high")
        self.assertEqual(p_light["timeout"], 600)
        self.assertEqual(p_light["max_files"], 1)
        self.assertEqual(p_light["cooldown_seconds"], 10800)

        # 잔여량 중간(40%) -> 최상위 에포트 유지, medium 범위(3파일·25분·90분 쿨다운)
        p_med = burn_runner.compute_burn_profile(40, five_h_pct=80, pct_per_hour=2.0, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_med["intensity"], "medium")
        self.assertEqual(p_med["effort"], "high")
        self.assertEqual(p_med["timeout"], 1500)
        self.assertEqual(p_med["max_files"], 3)
        self.assertEqual(p_med["cooldown_seconds"], 5400)

        # 잔여량 충분(75%, 5h 80%, 3.5%/h) -> 최상위 에포트 유지, heavy 범위(10파일·60분·50분 쿨다운)
        p_heavy = burn_runner.compute_burn_profile(75, five_h_pct=80, pct_per_hour=3.5, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_heavy["intensity"], "heavy")
        self.assertEqual(p_heavy["effort"], "high")
        self.assertEqual(p_heavy["timeout"], 3600)
        self.assertEqual(p_heavy["max_files"], 10)
        self.assertEqual(p_heavy["cooldown_seconds"], 3000)

        # 주간 잔여 충분해도 5시간 한도 낮으면(25%) 에포트는 유지하되 범위·빈도만 light로 축소
        p_5h_cap = burn_runner.compute_burn_profile(75, five_h_pct=25, pct_per_hour=3.5, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_5h_cap["intensity"], "light")
        self.assertEqual(p_5h_cap["effort"], "high")
        self.assertEqual(p_5h_cap["max_files"], 1)
        self.assertEqual(p_5h_cap["cooldown_seconds"], 10800)

    def test_burn_cooldown_scales_dynamically_with_remaining_quota(self):
        now = datetime.datetime(2027, 1, 2, 14, 0, 0, tzinfo=datetime.timezone.utc)
        reset_time = (now + datetime.timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        # 잔여 40% (medium -> 90분 쿨다운)
        mock_usage = {
            "command": {
                "data": {
                    "groups": [{
                        "name": "Gemini Models",
                        "buckets": [{
                            "window": "weekly",
                            "name": "Weekly Limit Remaining",
                            "remaining_fraction": 0.40,
                            "reset_time": reset_time,
                        }],
                    }]
                }
            }
        }
        # 60분 경과 -> medium 쿨다운(90분) 내이므로 보류
        burn_runner._save_burn_state({"last_run_at": (now - datetime.timedelta(minutes=60)).isoformat()})
        ok, reason, _ = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("쿨다운", reason)

        # 95분 경과 -> medium 쿨다운(90분) 통과하여 실행 가능
        burn_runner._save_burn_state({"last_run_at": (now - datetime.timedelta(minutes=95)).isoformat()})
        ok2, reason2, meta2 = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertTrue(ok2, reason2)
        self.assertEqual(meta2["recommended_effort"], "high")

    def test_recover_stuck_tasks(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from bot.scheduler.burn_runner import recover_stuck_burn_tasks

        burn_runner._set_active_burn_job({
            "id": "auto-stuck",
            "title": "중단된 작업",
            "prompt": "프롬프트",
            "status": "running",
            "session_id": "burn-auto-stuck",
            "pid": None,
            "workdir_type": "repo",
        })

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
        self.assertIsNone(burn_runner.get_active_burn_job())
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
        usage_iter = iter(usages)

        async def fake_usage():
            return next(usage_iter), ""

        async def fake_exec(task, **kw):
            st = task_statuses.pop(0)
            self.assertEqual(kw["model"], "gemini-4-neon")
            return {"status": st}

        return state, [
            patch.object(burn_runner, "get_agy_usage_data", fake_usage),
            patch.object(burn_runner, "execute_burn_task", fake_exec),
            patch.object(burn_runner, "_get_burn_state", lambda: dict(state)),
            patch.object(burn_runner, "_save_burn_state", lambda s: state.update(s)),
            patch.object(burn_runner, "BURN_LOCK_FILE", os.path.join(tempfile.mkdtemp(), "drain.lock")),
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
        with patch.dict("os.environ", {"BURN__ENABLED": "1", "BURN_ENABLED": "1"}), \
             patch.object(burn_runner, "_get_burn_state", lambda: dict(state)), \
             patch.object(burn_runner, "_save_burn_state", lambda s: state.update(s)), \
             patch.object(burn_runner, "start_burn_drain", return_value=True) as start:
            past = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=1)).isoformat()
            burn_runner.schedule_burn_drain(past, model="gemini-4-neon", floor_pct=10)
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

    async def test_finish_burn_task_marks_failed_and_clears_stale_wt(self):
        from unittest.mock import AsyncMock, patch

        tmp_dir = tempfile.mkdtemp()
        orig_state = burn_runner.BURN_STATE_FILE
        burn_runner.BURN_STATE_FILE = os.path.join(tmp_dir, "burn_state.json")
        try:
            task = burn_runner.build_autonomous_burn_task(prompt="테스트용 실패 과제", title="실패 분기 검증")
            burn_runner._set_active_burn_job({"id": task["id"], "status": "running", "session_id": "burn-fail"})
            sent = AsyncMock()
            with patch.object(burn_runner, "get_agy_usage_data", AsyncMock(return_value=(None, ""))):
                res = await burn_runner._finish_burn_task(
                    task,
                    bot=None,
                    chat_id=0,
                    send_to_chat=sent,
                    agent_output="실행 중 예외 발생: timeout",
                    workdir_type="repo",
                    branch_name="auto-burn-fail",
                    wt_path="/nonexistent/stale-wt-dir",
                    failed=True,
                )
            self.assertEqual(res["status"], "failed")
            self.assertIsNone(res["wt_path"])
            self.assertIsNone(burn_runner.get_active_burn_job())
            hist = burn_runner._get_burn_state()["history"]
            self.assertEqual(hist[-1]["status"], "failed")
            self.assertIsNone(hist[-1]["wt_path"])
            self.assertIn("실패", sent.call_args.args[2])
        finally:
            burn_runner.BURN_STATE_FILE = orig_state
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_detect_restart_target_and_sync_quota_cache(self):
        self.assertIsNone(burn_runner._detect_restart_target([]))
        self.assertIsNone(burn_runner._detect_restart_target(["tests/test_burn.py", "docs/README.md"]))
        self.assertEqual(burn_runner._detect_restart_target(["src/bot/web/server.py"]), "web")
        self.assertEqual(burn_runner._detect_restart_target(["src/bot/google/calendar_sync.py"]), "cal")
        self.assertEqual(burn_runner._detect_restart_target(["src/bot/engine/acp_daemon.py"]), "all")

        tmp_dir = tempfile.mkdtemp()
        try:
            cache_path = os.path.join(tmp_dir, "agy_quota_cache.json")
            usage_with_reset = {
                "command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
                    {"window": "weekly", "name": "weekly", "remaining_fraction": 0.64, "reset_time": "2027-01-03T00:00:00Z"},
                    {"window": "5h", "name": "five hour", "remaining_fraction": 0.72, "reset_time": "2027-01-02T05:00:00Z"},
                ]}]}}
            }
            ok = burn_runner._sync_quota_cache_file(usage_with_reset, cache_file=cache_path)
            self.assertTrue(ok)
            with open(cache_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["data"]["Gemini Models"]["weekly"]["pct"], 64.0)
            self.assertEqual(saved["data"]["Gemini Models"]["five hour"]["pct"], 72.0)
            # reset_time 없는 불완전 데이터는 캐시를 덮어쓰지 않음
            self.assertFalse(burn_runner._sync_quota_cache_file(_drain_usage(0.10, 0.10), cache_file=cache_path))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def test_finalize_and_deploy_repo_worktree_merges_pushes_and_restarts(self):
        from unittest.mock import AsyncMock, patch

        cmds: list[list[str]] = []

        async def fake_run_exec(cmd, *, cwd=None):
            cmds.append(list(cmd))
            if "rev-list" in cmd:
                return 0, "1", ""
            if "diff" in cmd and "--name-only" in cmd:
                return 0, "src/bot/scheduler/burn_runner.py\n", ""
            return 0, "", ""

        with patch.object(burn_runner, "_run_exec", side_effect=fake_run_exec), \
             patch.object(os.path, "exists", return_value=True):
            info = await burn_runner._finalize_and_deploy_repo_worktree(
                title="테스트",
                branch_name="auto-burn-test",
                wt_path="/tmp/wt-auto-burn-test",
                repo_root="/tmp/repo",
            )
        self.assertTrue(info["merged"])
        self.assertTrue(info["pushed"])
        self.assertTrue(info["worktree_removed"])
        self.assertEqual(info["restarted"], "web")
        self.assertIsNone(info["error"])
        self.assertTrue(any("merge" in c and "auto-burn-test" in c for c in cmds))
        self.assertTrue(any("push" in c and "origin" in c and "main" in c for c in cmds))
        self.assertTrue(any(c[-1] == "web" and "restart.sh" in c[0] for c in cmds))


class TestTokenBurnSkill(unittest.TestCase):
    def setUp(self):
        import importlib.util
        from unittest.mock import patch
        import bot.core.schedules as schedules

        self._schedules = schedules
        self.test_dir = tempfile.mkdtemp()
        self.orig_sched_file = schedules.SCHEDULES_FILE
        schedules.SCHEDULES_FILE = os.path.join(self.test_dir, "schedules.json")
        self._env_patch = patch.dict(os.environ, {"BURN__ENABLED": "1", "BURN_ENABLED": "1"})
        self._env_patch.start()
        skill_path = os.path.expanduser(
            "~/.agents/skills/token-burning/scripts/burn_check_and_run.py"
        )
        spec = importlib.util.spec_from_file_location("burn_check_and_run", skill_path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        self.skill = mod

    def tearDown(self):
        self._env_patch.stop()
        self._schedules.SCHEDULES_FILE = self.orig_sched_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_ensure_default_burn_schedule_is_normal_prompt(self):
        entry = self._schedules.ensure_default_burn_schedule()
        self.assertIsNotNone(entry)
        self.assertEqual(entry["id"], "burn-auto")
        self.assertEqual(entry["cron"], "0 * * * *")
        self.assertEqual(entry["prompt"], "token-burning 스킬을 실행해.")
        self.assertEqual(entry["target_agent"], "__expert_coding__")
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

        # 50시간 남음, 잔여 40% -> 0.8%/h < 1.0%/h -> 미달
        ok, reason, _ = self.skill.evaluate_cached_condition(_q(40.0, "2026-11-20T14:00:00Z"), burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("1.0%/h", reason)

        # 3시간 남음(3.3%/h)이지만 잔여 10% 이하 -> 안전 하한선으로 보류
        ok, reason, _ = self.skill.evaluate_cached_condition(_q(10.0, "2026-11-18T15:00:00Z"), burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("안전 하한선", reason)

        # 20시간 남음, 잔여 55% -> 2.75%/h >= 1.0%/h -> 충족(medium)
        quota_ok = _q(55.0, "2026-11-19T08:00:00Z")
        ok, _, meta = self.skill.evaluate_cached_condition(quota_ok, burn_state_file=state_file, now_utc=now)
        self.assertTrue(ok)
        self.assertEqual(meta["weekly_pct"], 55.0)
        self.assertEqual(meta["intensity"], "medium")

        # 쿨다운 내 재실행 차단 (ignore_cooldown=True이면 반복 루프 내부에서 허용)
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump({"last_run_at": (now - datetime.timedelta(minutes=15)).isoformat()}, f)
        ok, reason, _ = self.skill.evaluate_cached_condition(quota_ok, burn_state_file=state_file, now_utc=now)
        self.assertFalse(ok)
        self.assertIn("쿨다운", reason)

        ok_loop, _, _ = self.skill.evaluate_cached_condition(
            quota_ok, burn_state_file=state_file, ignore_cooldown=True, now_utc=now
        )
        self.assertTrue(ok_loop)

        ok, _, _ = self.skill.evaluate_cached_condition(None, burn_state_file=state_file, force=True, now_utc=now)
        self.assertTrue(ok)

        # 살아있는 원자적 락이 있으면 CLI 선제 점검도 즉시 차단(force 포함), 죽은 PID stale 락은 통과
        lock_file = os.path.join(self.test_dir, "burn.lock")
        with open(lock_file, "w", encoding="utf-8") as f:
            json.dump({"owner": "live-proc", "pid": os.getpid(), "acquired_at": 9999999999.0, "max_ttl": 3600}, f)
        ok_locked, reason_locked, _ = self.skill.evaluate_cached_condition(
            quota_ok, burn_state_file=state_file, lock_file=lock_file, force=True, now_utc=now
        )
        self.assertFalse(ok_locked)
        self.assertIn("원자적 락", reason_locked)

        with open(lock_file, "w", encoding="utf-8") as f:
            json.dump({"owner": "dead-proc", "pid": 99999999, "acquired_at": 1.0, "max_ttl": 3600}, f)
        ok_stale, _, _ = self.skill.evaluate_cached_condition(
            quota_ok, burn_state_file=state_file, lock_file=lock_file, ignore_cooldown=True, now_utc=now
        )
        self.assertTrue(ok_stale)

    def test_load_quota_data_force_refresh_bypasses_fresh_cache(self):
        from unittest.mock import MagicMock, patch

        cache_file = os.path.join(self.test_dir, "quota_cache.json")
        self.skill._save_cached_quota(
            {"Gemini Models": {"Weekly Limit Remaining": {"pct": 90.0, "window": "weekly", "reset_time": "2027-01-03T00:00:00Z"}}},
            cache_file=cache_file,
        )
        # 일반 조회는 캐시 히트
        data, src = self.skill.load_quota_data(cache_file=cache_file, allow_refresh=True, force_refresh=False)
        self.assertTrue(src.startswith("cache"))
        self.assertEqual(data["Gemini Models"]["Weekly Limit Remaining"]["pct"], 90.0)

        # force_refresh=True는 캐시 무시하고 agy /usage 재조회 후 캐시 덮어쓰기
        fake_proc = MagicMock(
            returncode=0,
            stdout=json.dumps({
                "command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
                    {"name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.42, "reset_time": "2027-01-03T00:00:00Z"}
                ]}]}}
            }),
        )
        with patch.object(self.skill.subprocess, "run", return_value=fake_proc) as mock_run:
            data2, src2 = self.skill.load_quota_data(cache_file=cache_file, allow_refresh=True, force_refresh=True)
        self.assertEqual(src2, "refreshed")
        self.assertEqual(data2["Gemini Models"]["Weekly Limit Remaining"]["pct"], 42.0)
        mock_run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
