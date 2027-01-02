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

    def test_compute_burn_profile_keeps_top_quality_and_scales_scope(self):
        # 잔여량 적음(18%) -> 모델/에포트는 최상위(high) 유지, 대신 light 범위(1파일·10분)로 조절
        p_light = burn_runner.compute_burn_profile(18, five_h_pct=80, pct_per_hour=2.0, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_light["intensity"], "light")
        self.assertEqual(p_light["model"], burn_runner.DEFAULT_BURN_MODEL)
        self.assertEqual(p_light["effort"], "high")
        self.assertEqual(p_light["timeout"], 600)
        self.assertEqual(p_light["max_files"], 1)

        # 잔여량 중간(40%) -> 최상위 에포트 유지, medium 범위(3파일·25분)
        p_med = burn_runner.compute_burn_profile(40, five_h_pct=80, pct_per_hour=2.0, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_med["intensity"], "medium")
        self.assertEqual(p_med["effort"], "high")
        self.assertEqual(p_med["timeout"], 1500)
        self.assertEqual(p_med["max_files"], 3)

        # 잔여량 충분(75%, 5h 80%, 3.5%/h) -> 최상위 에포트 유지, heavy 범위(10파일·60분)
        p_heavy = burn_runner.compute_burn_profile(75, five_h_pct=80, pct_per_hour=3.5, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_heavy["intensity"], "heavy")
        self.assertEqual(p_heavy["effort"], "high")
        self.assertEqual(p_heavy["timeout"], 3600)
        self.assertEqual(p_heavy["max_files"], 10)

        # 주간 잔여 충분해도 5시간 한도 낮으면(25%) 에포트는 유지하되 범위만 light로 축소
        p_5h_cap = burn_runner.compute_burn_profile(75, five_h_pct=25, pct_per_hour=3.5, supported_efforts=("low", "medium", "high"))
        self.assertEqual(p_5h_cap["intensity"], "light")
        self.assertEqual(p_5h_cap["effort"], "high")
        self.assertEqual(p_5h_cap["max_files"], 1)

    def test_no_cooldown_only_lock_and_quota_gate_execution(self):
        now = datetime.datetime(2027, 1, 2, 14, 0, 0, tzinfo=datetime.timezone.utc)
        reset_time = (now + datetime.timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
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
        # 직전 실행이 5분 전이어도 락이 없고 쿼터 조건 충족 시 즉시 허용 (쿨다운 없음)
        burn_runner._save_burn_state({"last_run_at": (now - datetime.timedelta(minutes=5)).isoformat()})
        ok, reason, meta = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
        self.assertTrue(ok, reason)
        self.assertEqual(meta["recommended_effort"], "high")

        # 원자적 락 보유 중이면 즉시 차단
        locked, lmeta = burn_runner.acquire_burn_lock(owner="active-run")
        self.assertTrue(locked)
        try:
            ok2, reason2, _ = evaluate_burn_condition(mock_usage, force=False, now_utc=now)
            self.assertFalse(ok2)
            self.assertIn("이미 실행 중", reason2)
        finally:
            burn_runner.release_burn_lock(lmeta["owner"])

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

    def test_extract_bucket_pct_prioritizes_gemini_over_other_groups(self):
        # Claude 그룹이 먼저 오고 높은 잔여율을 갖더라도 Gemini 그룹 잔여율을 SSOT로 추출해야 한다.
        multi_group_usage = {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Claude Models",
                            "buckets": [
                                {"window": "weekly", "name": "Weekly", "remaining_fraction": 0.95, "reset_time": "2027-01-03T00:00:00Z"},
                                {"window": "5h", "name": "Five Hour", "remaining_fraction": 0.90},
                            ],
                        },
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"window": "weekly", "name": "Weekly", "remaining_fraction": 0.08, "reset_time": "2027-01-03T00:00:00Z"},
                                {"window": "5h", "name": "Five Hour", "remaining_fraction": 0.22},
                            ],
                        },
                    ]
                }
            }
        }
        self.assertEqual(burn_runner._extract_bucket_pct(multi_group_usage, weekly=True), 8)
        self.assertEqual(burn_runner._extract_bucket_pct(multi_group_usage, weekly=False), 22)
        self.assertEqual(burn_runner._extract_weekly_pct(multi_group_usage), 8)
        self.assertEqual(burn_runner._extract_quota_snapshot(multi_group_usage)["weekly_pct"], 8)

        # Gemini 그룹이 없을 때 첫 그룹 폴백 + None fraction 방어
        fallback_usage = {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Other Models",
                            "buckets": [
                                {"window": "weekly", "name": "Weekly", "remaining_fraction": 0.44, "reset_time": "2027-01-03T00:00:00Z"},
                                {"window": "5h", "name": "Five Hour", "remaining_fraction": None},
                            ],
                        }
                    ]
                }
            }
        }
        self.assertEqual(burn_runner._extract_bucket_pct(fallback_usage, weekly=True), 44)
        self.assertIsNone(burn_runner._extract_bucket_pct(fallback_usage, weekly=False))
        tmp_dir = tempfile.mkdtemp()
        try:
            cache_path = os.path.join(tmp_dir, "cache.json")
            self.assertTrue(burn_runner._sync_quota_cache_file(fallback_usage, cache_file=cache_path))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_refresh_burn_lock_extends_ttl_and_rejects_non_owner(self):
        tmp_dir = tempfile.mkdtemp()
        lock_path = os.path.join(tmp_dir, "burn.lock")
        try:
            ok, meta = burn_runner.acquire_burn_lock(owner="drain-1", lock_file=lock_path, max_ttl=60)
            self.assertTrue(ok)
            # acquired_at 을 과거로 돌려 TTL 만료 직전 상태 시뮬레이션
            meta["acquired_at"] = 100.0
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump(meta, f)
            self.assertTrue(burn_runner.get_burn_lock_status(lock_file=lock_path, max_ttl=60)["stale"])

            # 타 소유자는 하트비트 갱신 불가
            self.assertFalse(burn_runner.refresh_burn_lock("other-owner", lock_file=lock_path, max_ttl=60))
            self.assertTrue(burn_runner.get_burn_lock_status(lock_file=lock_path, max_ttl=60)["stale"])

            # 본인 소유자 갱신 시 acquired_at 갱신되어 live 복구
            self.assertTrue(burn_runner.refresh_burn_lock("drain-1", lock_file=lock_path, max_ttl=60))
            st = burn_runner.get_burn_lock_status(lock_file=lock_path, max_ttl=60)
            self.assertTrue(st["locked"])
            self.assertFalse(st["stale"])
            saved = burn_runner._read_lock_file(lock_path)
            self.assertIn("heartbeat_at_iso", saved)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def test_run_exec_timeout_kills_process_and_returns_124(self):
        rc, out, err = await burn_runner._run_exec(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            timeout=0.1,
        )
        self.assertEqual(rc, 124)
        self.assertEqual(out, "")
        self.assertIn("시간 초과", err)

    async def test_execute_burn_task_releases_lock_and_saves_state_before_detached_restart(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        tmp_dir = tempfile.mkdtemp()
        fake_repo_root = os.path.join(tmp_dir, "repo")
        os.makedirs(os.path.join(fake_repo_root, "scripts"), exist_ok=True)
        with open(os.path.join(fake_repo_root, "scripts", "restart.sh"), "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env bash\nexit 0\n")
        orig_state = burn_runner.BURN_STATE_FILE
        orig_lock = burn_runner.BURN_LOCK_FILE
        orig_jobs = burn_runner.JOBS_DIR
        orig_root = burn_runner.ROOT_DIR
        burn_runner.BURN_STATE_FILE = os.path.join(tmp_dir, "burn_state.json")
        burn_runner.BURN_LOCK_FILE = os.path.join(tmp_dir, "burn.lock")
        burn_runner.JOBS_DIR = os.path.join(tmp_dir, "jobs")
        burn_runner.ROOT_DIR = fake_repo_root
        os.makedirs(burn_runner.JOBS_DIR, exist_ok=True)

        events: list[str] = []
        fake_proc = MagicMock(pid=43210)

        async def fake_run_exec(cmd, *, cwd=None):
            if "worktree" in cmd and "add" in cmd:
                # 워크트리 경로 생성 시뮬레이션
                os.makedirs(cmd[-2], exist_ok=True)
                return 0, "", ""
            if "status" in cmd:
                return 0, "", ""
            if "diff" in cmd and "--stat" in cmd:
                return 0, "1 file changed", ""
            if "rev-parse" in cmd:
                return 0, "abc1234", ""
            return 0, "", ""

        async def fake_deploy(**kw):
            self.assertTrue(kw.get("defer_restart"))
            events.append("deploy_merge_push")
            return {
                "merged": True,
                "pushed": True,
                "restarted": None,
                "restart_target": "web",
                "ota_published": False,
                "worktree_removed": True,
                "changed_files": ["src/bot/scheduler/burn_runner.py"],
                "error": None,
            }

        async def fake_send(bot, chat_id, text):
            if "완료" in text:
                events.append("send_report")
                # 보고 시점에 active_job 은 이미 해제되고 history 에 기록되어 있어야 한다
                self.assertIsNone(burn_runner.get_active_burn_job())
                self.assertEqual(burn_runner._get_burn_state()["history"][-1]["status"], "completed")

        async def fake_trigger_restart(target, *, repo_root=None, detached=False):
            events.append(f"restart:{target}:detached={detached}")
            # 자기 프로세스 재시작 기동 시점에는 원자적 락이 이미 완전히 해제되어 있어야 한다
            self.assertFalse(burn_runner.get_burn_lock_status()["locked"])
            self.assertIsNone(burn_runner.get_active_burn_job())
            return True

        try:
            task = burn_runner.build_autonomous_burn_task(prompt="테스트 개선", title="순서 검증")
            with patch.object(burn_runner, "get_agy_usage_data", AsyncMock(return_value=(_drain_usage(0.70, 0.80), ""))), \
                 patch.object(burn_runner, "get_engine", return_value="agy"), \
                 patch.object(burn_runner, "get_supported_efforts", return_value=("low", "medium", "high")), \
                 patch.object(burn_runner, "spawn_agent", return_value=fake_proc), \
                 patch.object(burn_runner, "watch_agent", AsyncMock(return_value={"result": "완료", "returncode": 0})), \
                 patch.object(burn_runner, "_run_exec", side_effect=fake_run_exec), \
                 patch.object(burn_runner, "_finalize_and_deploy_repo_worktree", side_effect=fake_deploy), \
                 patch.object(burn_runner, "_trigger_service_restart", side_effect=fake_trigger_restart):
                res = await burn_runner.execute_burn_task(
                    task,
                    bot=None,
                    chat_id=0,
                    send_to_chat=fake_send,
                )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["pending_restart"], "web")
            self.assertEqual(events, ["deploy_merge_push", "send_report", "restart:web:detached=True"])
        finally:
            burn_runner.BURN_STATE_FILE = orig_state
            burn_runner.BURN_LOCK_FILE = orig_lock
            burn_runner.JOBS_DIR = orig_jobs
            burn_runner.ROOT_DIR = orig_root
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def test_drain_preserves_active_releases_lock_and_triggers_detached_restart(self):
        from unittest.mock import AsyncMock, patch

        tmp_dir = tempfile.mkdtemp()
        lock_file = os.path.join(tmp_dir, "drain.lock")
        state: dict = {}
        restart_calls: list[tuple[str, bool, bool]] = []

        async def fake_usage():
            return _drain_usage(0.65, 0.85), ""

        async def fake_exec(task, **kw):
            return {"status": "completed", "pending_restart": "web"}

        async def fake_trigger_restart(target, *, repo_root=None, detached=False):
            lock_is_locked = burn_runner.get_burn_lock_status(lock_file=lock_file)["locked"]
            restart_calls.append((target, detached, lock_is_locked))
            return True

        notify = AsyncMock()
        try:
            with patch.object(burn_runner, "get_agy_usage_data", fake_usage), \
                 patch.object(burn_runner, "execute_burn_task", fake_exec), \
                 patch.object(burn_runner, "_get_burn_state", lambda: dict(state)), \
                 patch.object(burn_runner, "_save_burn_state", lambda s: state.update(s)), \
                 patch.object(burn_runner, "BURN_LOCK_FILE", lock_file), \
                 patch.object(burn_runner, "_trigger_service_restart", side_effect=fake_trigger_restart):
                reason = await burn_runner.run_burn_drain(bot=None, chat_id=0, send_to_chat=notify)

            self.assertEqual(reason, "restart_for_deploy(web)")
            # 재기동 후 자동 이어달리기를 위해 active=True 유지
            self.assertTrue(state["drain"]["active"])
            self.assertEqual(state["drain"]["iterations"], 1)
            # 재시작 시점에 락은 이미 해제되어 있어야 함
            self.assertEqual(restart_calls, [("web", True, False)])
            # 드레인 완전 종료 알림은 보내지 않음
            notify.assert_not_awaited()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_spawn_detached_restart_uses_new_session_without_shell(self):
        from unittest.mock import patch
        import subprocess
        import bot.scheduler.burn_deploy as burn_deploy

        with patch.object(burn_deploy.subprocess, "Popen") as mock_popen:
            ok = burn_runner._spawn_detached_restart(["/repo/scripts/restart.sh", "web"], repo_root="/nonexistent", delay_sec=1.5)
        self.assertTrue(ok)
        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        self.assertIsInstance(args[0], list)
        self.assertEqual(args[0][0], sys.executable)
        self.assertIn("/repo/scripts/restart.sh", args[0])
        self.assertEqual(args[0][-1], "web")
        self.assertTrue(kwargs["start_new_session"])
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("shell", kwargs)

    def test_facade_patch_propagation_across_submodules(self):
        from unittest.mock import patch
        import bot.scheduler.burn_state as burn_state
        import bot.scheduler.burn_quota as burn_quota
        import bot.scheduler.burn_deploy as burn_deploy
        import bot.scheduler.burn_exec as burn_exec
        import bot.scheduler.burn_drain as burn_drain

        with patch.object(burn_runner, "BURN_STATE_FILE", "/tmp/facade-state-check.json"), \
             patch.object(burn_runner, "is_burn_running", return_value=True):
            self.assertEqual(burn_state.BURN_STATE_FILE, "/tmp/facade-state-check.json")
            self.assertTrue(burn_quota.is_burn_running())
        # 모든 책임 모듈이 로드 및 Facade 연결 상태인지 확인
        self.assertTrue(callable(burn_deploy._finalize_and_deploy_repo_worktree))
        self.assertTrue(callable(burn_exec.execute_burn_task))
        self.assertTrue(callable(burn_drain.run_burn_drain))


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

        # 직전 실행 직후에도 쿨다운 없이 쿼터 조건 충족 시 허용
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump({"last_run_at": (now - datetime.timedelta(minutes=5)).isoformat()}, f)
        ok_no_cd, _, _ = self.skill.evaluate_cached_condition(quota_ok, burn_state_file=state_file, now_utc=now)
        self.assertTrue(ok_no_cd)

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
            quota_ok, burn_state_file=state_file, lock_file=lock_file, now_utc=now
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

    def test_build_detached_cmd_uses_venv_and_forwards_flags(self):
        import argparse
        from unittest.mock import patch

        args = argparse.Namespace(
            force=True,
            no_refresh=False,
            force_refresh=True,
            once=True,
            max_iterations=5,
            prompt="개선 지시",
            title="테스트",
            workdir_type="vault",
        )
        with patch.object(self.skill, "_resolve_python_executable", return_value="/fake/.venv/bin/python3"):
            cmd = self.skill._build_detached_cmd(args)
        self.assertEqual(cmd[0], "/fake/.venv/bin/python3")
        self.assertEqual(cmd[1], "-u")
        self.assertIn("--foreground", cmd)
        self.assertIn("--force", cmd)
        self.assertIn("--force-refresh", cmd)
        self.assertIn("--once", cmd)
        self.assertNotIn("--detach", cmd)
        self.assertIn("--max-iterations", cmd)
        self.assertIn("5", cmd)
        self.assertIn("--prompt", cmd)
        self.assertIn("개선 지시", cmd)
        self.assertIn("--workdir-type", cmd)
        self.assertIn("vault", cmd)

    def test_run_burn_loop_refreshes_lock_and_triggers_pending_restart(self):
        from contextlib import ExitStack
        from unittest.mock import patch
        import bot.scheduler.burn_runner as burn_runner

        events: list[str] = []

        def _fake_refresh(owner):
            events.append(f"refresh:{owner}")
            return True

        def _fake_release(owner):
            events.append(f"release:{owner}")
            return True

        async def _fake_exec(*_args, **_kwargs):
            events.append("exec")
            return {"status": "completed", "pending_restart": "all"}

        async def _fake_restart(target, **_kwargs):
            events.append(f"restart:{target}")
            return True

        with ExitStack() as stack:
            stack.enter_context(patch.object(burn_runner, "acquire_burn_lock", return_value=(True, {"owner": "own-1", "pid": 123})))
            stack.enter_context(patch.object(burn_runner, "refresh_burn_lock", side_effect=_fake_refresh))
            stack.enter_context(patch.object(burn_runner, "release_burn_lock", side_effect=_fake_release))
            stack.enter_context(patch.object(burn_runner, "execute_burn_task", side_effect=_fake_exec))
            stack.enter_context(patch.object(burn_runner, "_trigger_service_restart", side_effect=_fake_restart))
            stack.enter_context(patch.object(burn_runner, "_get_burn_state", return_value={}))
            stack.enter_context(patch.object(burn_runner, "_save_burn_state"))
            stack.enter_context(patch.object(self.skill, "load_quota_data", return_value=({}, "refreshed")))
            rc = self.skill._run_burn_loop(
                force=True,
                prompt=None,
                title="테스트",
                workdir_type="repo",
                initial_meta={},
                once=False,
                max_iterations=3,
            )

        self.assertEqual(rc, 0)
        # 하트비트 갱신 -> 실행 -> 락 해제 -> all 재시작 순서 보장
        self.assertEqual(events, ["refresh:own-1", "exec", "release:own-1", "restart:all"])

    def test_main_defaults_to_detached_and_respects_foreground(self):
        from unittest.mock import patch

        with patch.object(sys, "argv", ["burn_check_and_run.py", "--force"]), \
             patch.object(self.skill, "evaluate_cached_condition", return_value=(True, "ok", {})), \
             patch.object(self.skill, "_spawn_detached_burn", return_value=0) as mock_detach, \
             patch.object(self.skill, "_run_burn_loop", return_value=0) as mock_fg:
            rc = self.skill.main()
        self.assertEqual(rc, 0)
        mock_detach.assert_called_once()
        mock_fg.assert_not_called()

        with patch.object(sys, "argv", ["burn_check_and_run.py", "--force", "--foreground"]), \
             patch.object(self.skill, "evaluate_cached_condition", return_value=(True, "ok", {})), \
             patch.object(self.skill, "_spawn_detached_burn", return_value=0) as mock_detach2, \
             patch.object(self.skill, "_run_burn_loop", return_value=0) as mock_fg2:
            rc2 = self.skill.main()
        self.assertEqual(rc2, 0)
        mock_detach2.assert_not_called()
        mock_fg2.assert_called_once()

    def test_evaluate_cached_condition_blocks_live_active_job_even_without_lock(self):
        now = datetime.datetime(2026, 11, 18, 12, 0, 0, tzinfo=datetime.timezone.utc)
        state_file = os.path.join(self.test_dir, "burn_state_live_job.json")
        lock_file = os.path.join(self.test_dir, "burn_missing.lock")
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(
                {"active_job": {"id": "auto-1", "status": "running", "session_id": "burn-live", "pid": os.getpid()}},
                f,
            )
        ok, reason, _ = self.skill.evaluate_cached_condition(
            None, burn_state_file=state_file, lock_file=lock_file, force=True, now_utc=now
        )
        self.assertFalse(ok)
        self.assertIn("burn-live", reason)

    def test_run_burn_loop_waits_for_web_restart_and_releases_lock_on_sigterm(self):
        import signal
        from contextlib import ExitStack
        from unittest.mock import patch
        import bot.scheduler.burn_runner as burn_runner

        restart_calls: list[tuple[str, bool]] = []
        released: list[str] = []

        async def _fake_exec_web(*_args, **_kwargs):
            return {"status": "completed", "pending_restart": "web"}

        async def _fake_restart(target, **kwargs):
            restart_calls.append((str(target), bool(kwargs.get("detached"))))
            return True

        with ExitStack() as stack:
            stack.enter_context(patch.object(burn_runner, "acquire_burn_lock", return_value=(True, {"owner": "own-web", "pid": os.getpid()})))
            stack.enter_context(patch.object(burn_runner, "refresh_burn_lock", return_value=True))
            stack.enter_context(patch.object(burn_runner, "release_burn_lock", side_effect=lambda o: released.append(o) or True))
            stack.enter_context(patch.object(burn_runner, "execute_burn_task", side_effect=_fake_exec_web))
            stack.enter_context(patch.object(burn_runner, "_trigger_service_restart", side_effect=_fake_restart))
            stack.enter_context(patch.object(burn_runner, "_get_burn_state", return_value={}))
            stack.enter_context(patch.object(burn_runner, "_save_burn_state"))
            stack.enter_context(patch.object(self.skill, "load_quota_data", return_value=({}, "refreshed")))
            rc = self.skill._run_burn_loop(
                force=True, prompt=None, title="웹재시작", workdir_type="repo", initial_meta={}, once=True
            )
        self.assertEqual(rc, 0)
        self.assertEqual(restart_calls, [("web", False)])
        self.assertEqual(released, ["own-web"])

        # SIGTERM 수신 시에도 finally가 실행되어 원자적 락이 반드시 해제되어야 함
        released_sig: list[str] = []

        async def _fake_exec_sigterm(*_args, **_kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            return {"status": "completed"}

        with ExitStack() as stack:
            stack.enter_context(patch.object(burn_runner, "acquire_burn_lock", return_value=(True, {"owner": "own-sig", "pid": os.getpid()})))
            stack.enter_context(patch.object(burn_runner, "refresh_burn_lock", return_value=True))
            stack.enter_context(patch.object(burn_runner, "release_burn_lock", side_effect=lambda o: released_sig.append(o) or True))
            stack.enter_context(patch.object(burn_runner, "execute_burn_task", side_effect=_fake_exec_sigterm))
            stack.enter_context(patch.object(burn_runner, "_get_burn_state", return_value={}))
            stack.enter_context(patch.object(burn_runner, "_save_burn_state"))
            with self.assertRaises(SystemExit) as cm:
                self.skill._run_burn_loop(
                    force=True, prompt=None, title="시그널", workdir_type="repo", initial_meta={}, once=True
                )
        self.assertEqual(cm.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(released_sig, ["own-sig"])


class TestBurnRecoveryAndTimeoutHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.orig_state = burn_runner.BURN_STATE_FILE
        self.orig_lock = burn_runner.BURN_LOCK_FILE
        burn_runner.BURN_STATE_FILE = os.path.join(self.tmp_dir, "burn_state.json")
        burn_runner.BURN_LOCK_FILE = os.path.join(self.tmp_dir, "burn.lock")

    def tearDown(self):
        burn_runner.BURN_STATE_FILE = self.orig_state
        burn_runner.BURN_LOCK_FILE = self.orig_lock
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_is_agent_run_failed_detects_timeout_and_interrupted(self):
        self.assertTrue(burn_runner._is_agent_run_failed({"result": "⏱ 시간 초과(600s)로 중단했습니다.", "interrupted": False}, "⏱ 시간 초과(600s)로 중단했습니다."))
        self.assertTrue(burn_runner._is_agent_run_failed({"result": "부분 출력", "interrupted": True}, "부분 출력"))
        self.assertFalse(burn_runner._is_agent_run_failed({"result": "정상 완료", "returncode": 0, "interrupted": False}, "정상 완료"))

    def test_is_burn_running_ignores_dead_active_job_pid_when_unlocked(self):
        from unittest.mock import patch

        burn_runner._set_active_burn_job({"id": "auto-dead", "status": "running", "session_id": "s-dead", "pid": -305099999})
        with patch.object(burn_runner, "detached_pid_alive", return_value=False):
            self.assertFalse(burn_runner.is_burn_running())
        with patch.object(burn_runner, "detached_pid_alive", return_value=True):
            self.assertTrue(burn_runner.is_burn_running())

    async def test_recover_skips_when_live_burn_lock_held(self):
        from unittest.mock import AsyncMock, patch

        burn_runner._set_active_burn_job({"id": "auto-live", "status": "running", "session_id": "burn-s-live", "pid": -305000001})
        ok, meta = burn_runner.acquire_burn_lock(owner="cli-owner")
        self.assertTrue(ok)
        sent = AsyncMock()
        try:
            with patch.dict(os.environ, {"BURN__ENABLED": "1", "BURN_ENABLED": "1"}):
                count = await burn_runner.recover_stuck_burn_tasks(bot=None, chat_id=0, send_to_chat=sent)
            self.assertEqual(count, 0)
            sent.assert_not_awaited()
            self.assertIsNotNone(burn_runner.get_active_burn_job())
        finally:
            burn_runner.release_burn_lock(meta["owner"])

    async def test_recover_live_job_acquires_lock_and_releases_before_restart(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        out_file = os.path.join(self.tmp_dir, "burn-live.jsonl")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("{}\n")

        burn_runner._set_active_burn_job({
            "id": "auto-rec",
            "title": "복구 대상",
            "status": "running",
            "session_id": "burn-rec-1",
            "pid": -305000002,
            "out_file": out_file,
            "workdir_type": "repo",
            "branch_name": "auto-burn-rec",
            "wt_path": None,
        })
        events: list[tuple[str, bool]] = []

        async def _fake_watch(*_args, **_kwargs):
            events.append(("watch", burn_runner.get_burn_lock_status()["locked"]))
            return {"result": "완료", "returncode": 0}

        async def _fake_finish(*_args, **kwargs):
            self.assertTrue(kwargs.get("defer_self_restart"))
            events.append(("finish", burn_runner.get_burn_lock_status()["locked"]))
            return {"status": "completed", "pending_restart": "web"}

        async def _fake_restart(target, **_kwargs):
            events.append((f"restart:{target}", burn_runner.get_burn_lock_status()["locked"]))
            return True

        with patch.dict(os.environ, {"BURN__ENABLED": "1", "BURN_ENABLED": "1"}), \
             patch.object(burn_runner, "detached_pid_alive", return_value=True), \
             patch.object(burn_runner, "watch_agent", side_effect=_fake_watch), \
             patch.object(burn_runner, "_finish_burn_task", side_effect=_fake_finish), \
             patch.object(burn_runner, "_trigger_service_restart", side_effect=_fake_restart):
            count = await burn_runner.recover_stuck_burn_tasks(bot=None, chat_id=0, send_to_chat=AsyncMock())
            self.assertEqual(count, 1)
            # 백그라운드 _resume_watcher 태스크 완료 대기
            await asyncio.sleep(0.05)

        self.assertEqual(events, [("watch", True), ("finish", True), ("restart:web", False)])
        self.assertFalse(burn_runner.get_burn_lock_status()["locked"])


if __name__ == "__main__":
    unittest.main()
