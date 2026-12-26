"""test_audit_fix_orchestrator — 오케스트레이터·fanout·엔진·마스터·스케줄러 결함 16건 수정 검증 테스트."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bot.core import paths
from bot.engine import acp_daemon, agent_engine, agy_acp, stream_parser
from bot.master import master_supervisor, master_tasks, memory_rebalance
from bot.scheduler import burn_runner
from bot.web import (
    agent_reporting,
    fanout_coordinator,
    orchestrator_api,
    orchestrator_dispatch,
    orchestrator_similarity,
    orchestrator_state,
)


class TestItem01LatestReplySinceTs(unittest.TestCase):
    def test_latest_reply_filters_by_since_ts_and_uses_latest_page(self):
        host = orchestrator_state._WebServerSupervisorHost()
        fake_db = MagicMock()
        fake_db.get_messages_page.return_value = {
            "messages": [
                {"id": 1, "role": "assistant", "text": "old reply", "createdAt": 100.0},
                {"id": 2, "role": "user", "text": "new prompt", "createdAt": 200.0},
            ]
        }
        with patch.object(orchestrator_state, "chat_db", fake_db):
            # since_ts=150 -> old reply (100.0) must be ignored
            self.assertIsNone(host.latest_reply("room-1", 150.0))
            # since_ts=90 -> old reply (100.0) qualifies
            self.assertEqual(host.latest_reply("room-1", 90.0), "old reply")

        fake_db.get_messages_page.return_value = {
            "messages": [
                {"id": 1, "role": "assistant", "text": "old reply", "createdAt": 100.0},
                {"id": 2, "role": "assistant", "text": "fresh reply", "createdAt": 250.0},
            ]
        }
        with patch.object(orchestrator_state, "chat_db", fake_db):
            self.assertEqual(host.latest_reply("room-1", 200.0), "fresh reply")


class TestItem02FanoutSimilarityDedup(unittest.TestCase):
    def test_find_similar_room_respects_exclude_room_ids(self):
        rooms = [
            {"id": "room-a", "title": "스킨케어 루틴 정리", "messageCount": 3, "updatedAt": 1000.0},
            {"id": "room-b", "title": "스킨케어 루틴 정리", "messageCount": 3, "updatedAt": 900.0},
        ]
        with patch.object(orchestrator_similarity, "_load_room_summaries_map", return_value={}), \
             patch.object(orchestrator_similarity, "_is_room_currently_running", return_value=(False, 0, "")), \
             patch.object(orchestrator_similarity.master_tasks, "list_tasks", return_value=[]):
            matched1, _ = orchestrator_similarity._find_similar_orchestrator_room(
                "스킨케어 루틴 정리", "스킨케어 루틴 정리", rooms=rooms
            )
            self.assertIsNotNone(matched1)
            self.assertEqual(matched1["id"], "room-a")

            matched2, _ = orchestrator_similarity._find_similar_orchestrator_room(
                "스킨케어 루틴 정리", "스킨케어 루틴 정리", rooms=rooms, exclude_room_ids={"room-a"}
            )
            self.assertIsNotNone(matched2)
            self.assertEqual(matched2["id"], "room-b")


class TestItem03And14ACPDaemonAndClient(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_queued_job_does_not_cancel_active_session_of_other_job(self):
        srv = acp_daemon.ACPDaemonServer(prewarm=False)
        fake_client = MagicMock()
        fake_client.is_alive = True
        fake_client.cancel_session = AsyncMock()
        slot = acp_daemon._WorkerSlot(
            pool_key="unsandboxed", use_sandbox=False, is_agent_mode=False, worker_env={}, client=fake_client
        )
        srv._workers["unsandboxed"] = slot

        # Job 2 is waiting on sess_lock: session_id is set, active_prompt_session_id is None
        wait_task = asyncio.create_task(asyncio.sleep(10))
        rec2 = acp_daemon._JobRecord(
            handle_id=-20001,
            pool_key="unsandboxed",
            out_file="/tmp/out2.jsonl",
            err_file=None,
            session_id="sess-shared",
            active_prompt_session_id=None,
            task=wait_task,
        )
        srv._jobs[rec2.handle_id] = rec2

        resp = await srv.handle_rpc({"action": "job_cancel", "handle_id": rec2.handle_id})
        self.assertTrue(resp["ok"])
        self.assertTrue(rec2.cancel_requested)
        fake_client.cancel_session.assert_not_awaited()
        await asyncio.sleep(0)
        self.assertTrue(wait_task.cancelled())

        # Job 1 IS in prompt_turn: active_prompt_session_id is set -> cancel_session IS called
        rec1 = acp_daemon._JobRecord(
            handle_id=-20002,
            pool_key="unsandboxed",
            out_file="/tmp/out1.jsonl",
            err_file=None,
            session_id="sess-shared",
            active_prompt_session_id="sess-shared",
        )
        srv._jobs[rec1.handle_id] = rec1
        await srv.handle_rpc({"action": "job_cancel", "handle_id": rec1.handle_id})
        fake_client.cancel_session.assert_awaited_once_with("sess-shared")

    async def test_worker_env_change_restarts_idle_worker(self):
        srv = acp_daemon.ACPDaemonServer(prewarm=False)
        old_client = MagicMock()
        old_client.is_alive = True
        old_client.close = AsyncMock()
        new_client = MagicMock()
        new_client.is_alive = True

        slot = acp_daemon._WorkerSlot(
            pool_key="agent:__core__",
            use_sandbox=False,
            is_agent_mode=True,
            worker_env={"OSHYUN_ORCHESTRATOR_TOKEN": "tok-old"},
            client=old_client,
            active_jobs=0,
        )
        srv._workers["agent:__core__"] = slot

        with patch.object(srv, "_spawn_worker_client", AsyncMock(return_value=new_client)):
            _, client = await srv._get_or_create_worker(
                "agent:__core__",
                use_sandbox=False,
                is_agent_mode=True,
                worker_env={"OSHYUN_ORCHESTRATOR_TOKEN": "tok-new"},
            )
        old_client.close.assert_awaited_once()
        self.assertIs(client, new_client)

    async def test_open_session_resume_sets_last_used_and_preserves_lock(self):
        proc = MagicMock()
        proc.returncode = None
        client = agy_acp.ACPClient(proc)
        client.request = AsyncMock(return_value={"sessionId": "sid-1"})

        lock_before = client.get_session_lock("sid-1")
        resolved = await client.open_session(cwd="/tmp", session_id="sid-1")
        self.assertEqual(resolved, "sid-1")
        self.assertIn("last_used", client._open_sessions["sid-1"])
        # Even after evicting from _open_sessions, lock object must be preserved
        client._open_sessions.pop("sid-1", None)
        self.assertIs(client.get_session_lock("sid-1"), lock_before)


class TestItem04FinalizeCancelledPassesJobId(unittest.IsolatedAsyncioTestCase):
    async def test_finalize_cancelled_watch_turn_passes_job_id(self):
        clear_mock = MagicMock()
        with patch.object(agent_reporting, "clear_room_live_runtime", clear_mock), \
             patch.object(agent_reporting, "_finalize_orchestrator_completion", AsyncMock()), \
             patch.object(agent_reporting, "poke_master_supervisor"):
            await agent_reporting.finalize_cancelled_watch_turn(
                room_id="room-x",
                room_key="room-x",
                job_id="job-123",
                msg_id=None,
                task_id=None,
                channel="web",
                is_orchestrator=False,
                current_broadcast=AsyncMock(),
                current_chat_db=MagicMock(),
            )
        clear_mock.assert_called_once_with("room-x", job_id="job-123")


class TestItem05And10BatchAndUpdateTask(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tasks_file = os.path.join(self._tmp.name, "master_tasks.json")
        self._patch = patch.object(master_tasks, "MASTER_TASKS_FILE", self._tasks_file)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_unsealed_batch_and_expected_count_block_premature_all_done(self):
        master_tasks.create_batch(
            "b-1",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["t1"],
            aggregate=True,
            expected_count=2,
            sealed=False,
        )
        snap1 = master_tasks.record_batch_task_result(
            "b-1", task_id="t1", room_id="r1", room_title="R1",
            status="done", is_success=True, result_text="ok1",
        )
        self.assertFalse(snap1["allDone"])

        master_tasks.create_batch(
            "b-1",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["t1", "t2"],
            aggregate=True,
            expected_count=2,
            sealed=True,
        )
        snap2 = master_tasks.record_batch_task_result(
            "b-1", task_id="t2", room_id="r2", room_title="R2",
            status="done", is_success=True, result_text="ok2",
        )
        self.assertTrue(snap2["allDone"])

    async def test_fanout_coordinator_releases_aggregation_on_enqueue_error(self):
        master_tasks.create_batch(
            "b-2",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["t1"],
            aggregate=True,
            expected_count=1,
            sealed=True,
        )
        with patch.object(fanout_coordinator, "_get_mod_attr", side_effect=lambda name, default=None: AsyncMock(side_effect=RuntimeError("boom")) if name == "enqueue_room_turn" else AsyncMock()):
            await fanout_coordinator.on_batch_child_completed(
                batch_id="b-2", task_id="t1", room_id="r1", room_title="R1",
                status="done", is_success=True, result_text="ok",
            )
        batch = master_tasks.get_batch("b-2")
        self.assertFalse(batch["aggregationTriggered"])

    def test_update_task_blocks_aborted_overwrite_and_separates_user_confirmed(self):
        t = master_tasks.create_task(room_id="r1", instruction="do x", task_id="t-abort")
        master_tasks.update_task("t-abort", status="cancelled")
        # Attempting to overwrite cancelled task with done/failed/lost must be blocked
        for st in ("done", "failed", "lost", "running"):
            res = master_tasks.update_task("t-abort", status=st)
            self.assertEqual(res["status"], "cancelled")

        # user_confirmed alone must NOT force status="cancelled"
        t2 = master_tasks.create_task(room_id="r2", instruction="do y", task_id="t-conf")
        master_tasks.update_task("t-conf", status="done")
        res2 = master_tasks.update_task("t-conf", user_confirmed=True)
        self.assertEqual(res2["status"], "done")
        self.assertTrue(res2["user_confirmed"])


class TestItem06StreamParserErrorWithPartialText(unittest.TestCase):
    def test_acp_emit_result_error_with_partial_text_parsed_as_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_file = os.path.join(tmp, "stream.jsonl")
            w = agy_acp.ACPStreamJsonWriter(out_file, model="gemini-helium")
            w.open()
            w.emit_init("conv-1", model="gemini-helium")
            w.handle_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "부분 응답"}})
            w.emit_result(text="부분 응답", status="ERROR", error="강제 중단")
            w.close()
            with open(out_file, "r", encoding="utf-8") as fp:
                raw = fp.read()

        with patch.object(stream_parser, "_append_session_log"):
            parsed = stream_parser._parse_stream(raw)
        self.assertTrue(parsed["result"].startswith("⚠️"))
        self.assertIn("강제 중단", parsed["result"])


class TestItem07ACPJobStatusTransientError(unittest.TestCase):
    def test_transient_uds_error_returns_unknown_and_requires_3_strikes(self):
        with patch.object(acp_daemon, "_uds_request_sync", side_effect=TimeoutError("uds busy")):
            self.assertEqual(acp_daemon.get_acp_job_status_sync(-100001), (None, None))
            proc = acp_daemon.ACPJobProcess(-100001)
            self.assertIsNone(proc.poll())  # strike 1
            self.assertIsNone(proc.poll())  # strike 2
            self.assertEqual(proc.poll(), -1)  # strike 3 -> aborted


class TestItem08NotifyMasterIdempotentBypass(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tasks_file = os.path.join(self._tmp.name, "master_tasks.json")
        self._patch = patch.object(master_tasks, "MASTER_TASKS_FILE", self._tasks_file)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    async def test_retry_after_error_enqueue_failure_skips_duplicate_bypass(self):
        master_tasks.create_task(
            room_id="room-err", instruction="fail job", task_id="t-err", origin="dispatch"
        )
        master_tasks.update_task("t-err", status="failed", error="boom")

        fake_db = MagicMock()
        fake_db.get_room.return_value = {"id": "room-err", "title": "오류방", "parentAgentId": "__core__"}
        fake_db.add_message.return_value = 99
        fake_db.find_unhydrated_slot_msg.return_value = None
        fake_bcast = AsyncMock()
        enqueue_fail = AsyncMock(side_effect=RuntimeError("queue down"))

        with patch.object(agent_reporting, "_get_mod_attr", side_effect=lambda name, default=None: {
            "chat_db": fake_db,
            "broadcast_ws_json": fake_bcast,
            "enqueue_room_turn": enqueue_fail,
            "build_active_runs_payload": lambda: [],
        }.get(name, default)), \
             patch.object(agent_reporting.master_memory, "add_memory") as mem_mock, \
             patch("bot.web.bypass_summary.schedule_bypass_summary_update"), \
             patch.object(agent_reporting, "poke_master_supervisor"):
            # 1st attempt: bypass succeeds, error enqueue fails -> release_report
            await agent_reporting._notify_master_agent("room-err", "t-err", "boom", is_success=False)
            self.assertEqual(fake_db.add_message.call_count, 1)
            self.assertEqual(mem_mock.call_count, 1)
            rec_mid = master_tasks.get_task("t-err")
            self.assertIsNotNone(rec_mid.get("bypassedAt"))
            self.assertIsNone(rec_mid.get("errorReportedAt"))

        enqueue_ok = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        with patch.object(agent_reporting, "_get_mod_attr", side_effect=lambda name, default=None: {
            "chat_db": fake_db,
            "broadcast_ws_json": fake_bcast,
            "enqueue_room_turn": enqueue_ok,
            "build_active_runs_payload": lambda: [],
        }.get(name, default)), \
             patch.object(agent_reporting.master_memory, "add_memory") as mem_mock2, \
             patch("bot.web.bypass_summary.schedule_bypass_summary_update"), \
             patch.object(agent_reporting, "poke_master_supervisor"):
            # 2nd attempt (retry): bypass MUST NOT duplicate, error enqueue succeeds
            await agent_reporting._notify_master_agent("room-err", "t-err", "boom", is_success=False)
            self.assertEqual(fake_db.add_message.call_count, 1)  # still 1!
            self.assertEqual(mem_mock2.call_count, 0)  # skipped!
            enqueue_ok.assert_awaited_once()
            rec_end = master_tasks.get_task("t-err")
            self.assertIsNotNone(rec_end.get("errorReportedAt"))


class TestItem09TaskEventsIdempotency(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tasks_file = os.path.join(self._tmp.name, "master_tasks.json")
        self._state_file = os.path.join(self._tmp.name, "master_state.json")
        self._p1 = patch.object(master_tasks, "MASTER_TASKS_FILE", self._tasks_file)
        self._p2 = patch.object(orchestrator_state, "MASTER_STATE_FILE", self._state_file)
        self._p1.start()
        self._p2.start()
        orchestrator_api._seen_task_event_keys.clear()

    def tearDown(self):
        self._p1.stop()
        self._p2.stop()
        self._tmp.cleanup()

    async def test_duplicate_task_event_returns_duplicate(self):
        req = MagicMock()
        req.json = AsyncMock(return_value={
            "task_id": "wrap-1",
            "event_type": "COMPLETED",
            "attempt": 1,
            "verdict": "PASS",
            "summary": "all good",
        })
        enqueue_mock = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        bcast_mock = AsyncMock()
        with patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
            "enqueue_room_turn": enqueue_mock,
            "broadcast_ws_json": bcast_mock,
        }.get(name, default)), \
             patch.object(orchestrator_api.master_memory, "add_memory"):
            resp1 = await orchestrator_api.handle_task_events_callback(req)
            body1 = json.loads(resp1.text)
            self.assertNotEqual(body1["status"], "duplicate")

            resp2 = await orchestrator_api.handle_task_events_callback(req)
            body2 = json.loads(resp2.text)
            self.assertEqual(body2["status"], "duplicate")
            self.assertEqual(enqueue_mock.await_count, 1)


class TestItem12BurnResetTimeAndItem13RecentReported(unittest.TestCase):
    def test_burn_reset_time_normalized_utc_minute(self):
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        target_dt = (now_utc + datetime.timedelta(hours=3)).replace(second=15, microsecond=0)
        reset_z = target_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        same_min_offset = target_dt.replace(second=45).isoformat()
        usage = {
            "command": {
                "data": {
                    "groups": [{
                        "name": "default",
                        "buckets": [{
                            "window": "weekly",
                            "remaining_fraction": 0.5,
                            "reset_time": reset_z,
                        }],
                    }]
                }
            }
        }
        with patch.object(burn_runner, "_get_burn_state", return_value={"last_burned_cycle": same_min_offset}):
            ok, reason, _ = burn_runner.evaluate_burn_condition(usage)
        self.assertFalse(ok)
        self.assertIn("이미 버닝을 완료", reason)

    def test_recent_reported_distinguishes_different_content(self):
        agent_reporting._recent_reported_rooms.clear()
        agent_reporting.mark_room_completion_reported("room-reuse", content="첫 번째 결과")
        self.assertTrue(agent_reporting.is_room_completion_recently_reported("room-reuse", content="첫 번째 결과"))
        self.assertFalse(agent_reporting.is_room_completion_recently_reported("room-reuse", content="두 번째 다른 결과"))


class TestItem15And16MemoryRebalanceAndPaths(unittest.IsolatedAsyncioTestCase):
    async def test_memory_rebalance_skips_concurrently_modified_item(self):
        sample_data = {
            "tiers": {
                "hot": [{"id": "m1", "text": "orig", "updatedAt": 100.0}],
                "warm": [],
                "cold": [],
                "freeze": [],
            }
        }
        load_calls = 0

        def fake_load(agent_id):
            nonlocal load_calls
            load_calls += 1
            if load_calls == 1:
                return json.loads(json.dumps(sample_data))
            # Simulate concurrent update while LLM was running
            updated = json.loads(json.dumps(sample_data))
            updated["tiers"]["hot"][0]["text"] = "concurrently updated"
            updated["tiers"]["hot"][0]["updatedAt"] = 200.0
            return updated

        saved_holder: dict = {}

        def fake_save(data, *, now, agent_id):
            saved_holder["data"] = data
            saved_holder["now"] = now

        with patch.object(memory_rebalance, "LLM_SUMMARY_ENABLED", True), \
             patch.object(memory_rebalance, "_load_unlocked", side_effect=fake_load), \
             patch.object(memory_rebalance, "_save_unlocked", side_effect=fake_save), \
             patch.object(memory_rebalance, "_reconcile_task_statuses_unlocked", return_value=False), \
             patch.object(memory_rebalance, "_compact_and_dedup_unlocked", return_value={"merged": 0, "compacted": 0, "cleaned": 0, "purged": 0}), \
             patch.object(memory_rebalance, "_cascade_overflow_unlocked", return_value={"cascaded": 0, "dropped": 0}), \
             patch.object(memory_rebalance, "_snapshot_unlocked", return_value={}), \
             patch.object(memory_rebalance, "_run_flash_low_rebalance_batch", AsyncMock(return_value={"m1": {"tier": "delete", "summary": "", "category": "", "topic": ""}})), \
             patch.object(memory_rebalance, "_now", side_effect=[100.0, 250.0]):
            await memory_rebalance.rebalance_memory_with_llm(agent_id="master")

        # m1 must NOT be deleted because updatedAt changed from 100.0 -> 200.0
        self.assertEqual(len(saved_holder["data"]["tiers"]["hot"]), 1)
        self.assertEqual(saved_holder["data"]["tiers"]["hot"][0]["text"], "concurrently updated")
        # Fresh now (250.0) must be used when saving
        self.assertEqual(saved_holder["now"], 250.0)

    def test_agy_brain_dir_unified_in_paths(self):
        self.assertTrue(hasattr(paths, "AGY_BRAIN_DIR"))
        self.assertEqual(orchestrator_state.AGY_BRAIN_DIR, paths.AGY_BRAIN_DIR)


if __name__ == "__main__":
    unittest.main()
