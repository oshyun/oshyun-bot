"""test_room_queue_and_reporting.py — 룸 큐/선점/취소/워커 종료·완료 보고 재시도·턴 종료 장애 격리 회귀 테스트."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.core.child_error_report as child_error_report
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.fanout_coordinator as fanout_coordinator
import bot.web.room_queue as room_queue
import bot.web.runtime_state as runtime_state
import bot.web.subagent_slots as subagent_slots
import bot.web.turn_execution as turn_execution
import bot.web.turn_finalize as turn_finalize
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL


def _clear_room_runtime_maps() -> None:
    runtime_state.set_shutting_down(False)
    for w in list(runtime_state._room_workers.values()):
        if isinstance(w, asyncio.Task) and not w.done():
            w.cancel()
    for t in list(runtime_state._active_watch_tasks.values()):
        if isinstance(t, asyncio.Task) and not t.done():
            t.cancel()
    for store in (
        runtime_state._room_queues,
        runtime_state._room_workers,
        runtime_state._active_watch_tasks,
        runtime_state._active_agent_pids,
        runtime_state._room_live_snapshots,
        runtime_state._room_live_feeds,
        runtime_state._room_session_ids,
        runtime_state._user_cancelled_rooms,
        runtime_state._steered_rooms,
        runtime_state._reaped_rooms,
        runtime_state._cancelled_jobs,
        room_queue._draining_watch_tasks,
    ):
        store.clear()


class TestRoomQueueHardening(unittest.IsolatedAsyncioTestCase):
    """room_queue 선점·워커 취소 전파·draining 직렬화·브로드캐스트 장애·고아 작업 슬롯 취소 검증."""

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
        _clear_room_runtime_maps()

    def tearDown(self) -> None:
        _clear_room_runtime_maps()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    async def test_patrol_preemption_preserves_non_patrol_queued_items_and_unfinished_tasks(self) -> None:
        """코어 방에서 patrol 선점 시 대기 중 비-점검 항목과 unfinished_tasks 카운트가 파괴되지 않아야 한다."""
        core_id = runtime_state.CORE_ORCHESTRATOR_ROOM_ID
        q: asyncio.Queue = asyncio.Queue()
        patrol_q_fut = asyncio.get_running_loop().create_future()
        report_fut = asyncio.get_running_loop().create_future()
        web_fut = asyncio.get_running_loop().create_future()

        await q.put({"user_text": "대기 점검", "channel": MASTER_PATROL_CHANNEL, "result_future": patrol_q_fut})
        await q.put({"user_text": "하위 보고", "channel": "task_report", "result_future": report_fut})
        await q.put({"user_text": "기존 사용자 질문", "channel": "web", "result_future": web_fut})
        runtime_state._room_queues[core_id] = q

        active_patrol_task = asyncio.create_task(asyncio.sleep(30))
        runtime_state._active_watch_tasks[core_id] = active_patrol_task
        runtime_state._active_agent_pids[core_id] = 77701
        runtime_state._room_live_snapshots[core_id] = {
            "roomId": core_id,
            "jobId": "job-patrol-1",
            "channel": MASTER_PATROL_CHANNEL,
        }
        dummy_worker = asyncio.create_task(asyncio.sleep(30))
        runtime_state._room_workers[core_id] = dummy_worker

        with patch.object(room_queue, "kill_job") as mock_kill, \
             patch.object(room_queue, "broadcast_ws_json", new_callable=AsyncMock):
            await room_queue.enqueue_room_turn(
                room_id=core_id,
                user_text="새 사용자 요청",
                channel="web",
            )

        # 활성 patrol 은 중단·종료되고 대기 patrol future 도 취소된다.
        mock_kill.assert_called_once_with(77701)
        with self.assertRaises(asyncio.CancelledError):
            await patrol_q_fut
        with self.assertRaises(asyncio.CancelledError):
            await active_patrol_task

        # 기존 비-점검 대기 항목 2건 + 신규 요청 1건이 순서대로 보존되어야 한다.
        self.assertEqual(q.qsize(), 3)
        self.assertEqual(getattr(q, "_unfinished_tasks"), 3)
        self.assertFalse(report_fut.done())
        self.assertFalse(web_fut.done())
        items = [q.get_nowait()["user_text"] for _ in range(3)]
        self.assertEqual(items, ["하위 보고", "기존 사용자 질문", "새 사용자 요청"])

        dummy_worker.cancel()
        await asyncio.gather(dummy_worker, return_exceptions=True)

    async def test_run_room_worker_exits_cleanly_when_cancelled_during_existing_watch(self) -> None:
        """existing_watch 대기 중 워커 자체가 취소되면 CancelledError를 삼키지 않고 즉시 종료한다."""
        rid = "room-worker-watch-cancel"
        q: asyncio.Queue = asyncio.Queue()
        await q.put({"room_id": rid, "user_text": "실행되면 안 되는 항목"})
        runtime_state._room_queues[rid] = q

        started_watch = asyncio.Event()

        async def _slow_watch():
            started_watch.set()
            await asyncio.sleep(30)

        existing_watch = asyncio.create_task(_slow_watch())
        runtime_state._active_watch_tasks[rid] = existing_watch
        await started_watch.wait()

        exec_mock = AsyncMock()
        with patch.object(turn_execution, "execute_chat_turn", exec_mock):
            worker = asyncio.create_task(room_queue.run_room_worker(rid))
            runtime_state._room_workers[rid] = worker
            await asyncio.sleep(0.02)
            worker.cancel()
            await asyncio.wait_for(worker, timeout=1.0)

        # 워커 취소로 종료되었으며 대기 항목을 꺼내지 않았어야 한다.
        self.assertEqual(q.qsize(), 1)
        exec_mock.assert_not_awaited()
        self.assertNotIn(rid, runtime_state._room_workers)

        existing_watch.cancel()
        await asyncio.gather(existing_watch, return_exceptions=True)

    async def test_run_room_worker_propagates_cancel_to_turn_task_when_worker_cancelled(self) -> None:
        """실행 중인 워커 자체가 취소되면 내부 turn_task에도 취소를 전파하고 워커가 정상 종료한다."""
        rid = "room-worker-self-cancel"
        q: asyncio.Queue = asyncio.Queue()
        fut = asyncio.get_running_loop().create_future()
        await q.put({"room_id": rid, "user_text": "긴 작업", "result_future": fut})
        runtime_state._room_queues[rid] = q

        turn_entered = asyncio.Event()
        turn_cancelled = False

        async def _slow_turn(*args, **kwargs):
            nonlocal turn_cancelled
            turn_entered.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                turn_cancelled = True
                raise

        with patch.object(turn_execution, "execute_chat_turn", _slow_turn):
            worker = asyncio.create_task(room_queue.run_room_worker(rid))
            runtime_state._room_workers[rid] = worker
            await asyncio.wait_for(turn_entered.wait(), timeout=1.0)
            worker.cancel()
            await asyncio.wait_for(worker, timeout=1.0)

        self.assertTrue(turn_cancelled)
        self.assertTrue(fut.done())
        with self.assertRaises(asyncio.CancelledError):
            await fut
        self.assertNotIn(rid, runtime_state._room_workers)

    async def test_run_room_worker_stays_alive_after_single_turn_cancel_and_processes_next_turn(self) -> None:
        """cancel_active_run으로 단일 turn_task만 취소되면 워커는 살아 남아 후속 턴을 정상 처리한다."""
        rid = "room-worker-survives-turn-cancel"
        first_entered = asyncio.Event()
        call_n = 0

        async def _fake_turn(user_text, *args, **kwargs):
            nonlocal call_n
            call_n += 1
            if call_n == 1:
                first_entered.set()
                await asyncio.sleep(30)
            return {"ok": True, "reply": f"ok:{user_text}"}

        fut1 = asyncio.get_running_loop().create_future()
        fut2 = asyncio.get_running_loop().create_future()
        with patch.object(turn_execution, "execute_chat_turn", _fake_turn), \
             patch.object(room_queue, "broadcast_ws_json", new_callable=AsyncMock):
            await room_queue.enqueue_room_turn(room_id=rid, user_text="첫 턴", result_future=fut1)
            await asyncio.wait_for(first_entered.wait(), timeout=1.0)
            worker_before = runtime_state._room_workers.get(rid)
            self.assertIsNotNone(worker_before)
            self.assertTrue(room_queue.cancel_active_run(rid))
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(fut1, timeout=1.0)

            await room_queue.enqueue_room_turn(room_id=rid, user_text="두 번째 턴", result_future=fut2)
            res2 = await asyncio.wait_for(fut2, timeout=1.0)

        self.assertTrue(res2["ok"])
        self.assertEqual(res2["reply"], "ok:두 번째 턴")
        self.assertIs(runtime_state._room_workers.get(rid), worker_before)

    async def test_steer_waits_for_draining_non_worker_watch_task_before_starting_next_turn(self) -> None:
        """재부착 recovery watch 태스크를 steer할 때 이전 태스크의 취소 정리 완료 후 새 턴이 시작된다."""
        rid = "room-steer-drain"
        events: list[str] = []
        old_entered = asyncio.Event()

        async def _reattached_watch():
            old_entered.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
                events.append("old_cleanup_done")
                raise

        reattached = asyncio.create_task(_reattached_watch())
        await old_entered.wait()
        runtime_state._active_watch_tasks[rid] = reattached
        runtime_state._room_live_snapshots[rid] = {"roomId": rid, "jobId": "job-reattach-1", "taskId": "mt-old"}

        async def _new_turn(*args, **kwargs):
            events.append("new_turn_started")
            return {"ok": True, "reply": "steered ok"}

        fut = asyncio.get_running_loop().create_future()
        with patch.object(turn_execution, "execute_chat_turn", _new_turn), \
             patch.object(room_queue, "broadcast_ws_json", new_callable=AsyncMock), \
             patch("bot.web.agent_reporting.cancel_slot_message_for_task"):
            await room_queue.enqueue_room_turn(
                room_id=rid,
                user_text="방향 전환 실행",
                delivery_mode="steer",
                result_future=fut,
            )
            res = await asyncio.wait_for(fut, timeout=2.0)

        self.assertTrue(res["ok"])
        self.assertEqual(events, ["old_cleanup_done", "new_turn_started"])

    async def test_enqueue_starts_worker_even_when_broadcast_raises(self) -> None:
        """queued 이벤트 브로드캐스트가 예외를 던져도 방 워커가 정상 기동되어 항목이 고립되지 않는다."""
        rid = "room-bcast-fail"
        runtime_state._room_live_snapshots[rid] = {"roomId": rid, "jobId": "job-busy-1"}
        fut = asyncio.get_running_loop().create_future()

        async def _fake_turn(*args, **kwargs):
            return {"ok": True, "reply": "실행 완료"}

        with patch.object(room_queue, "broadcast_ws_json", AsyncMock(side_effect=RuntimeError("ws down"))), \
             patch.object(turn_execution, "execute_chat_turn", _fake_turn):
            res = await room_queue.enqueue_room_turn(
                room_id=rid,
                user_text="브로드캐스트 실패에도 실행",
                delivery_mode="queue",
                result_future=fut,
            )
            # 스냅샷 해제 시 워커가 정상 소비 완료
            runtime_state._room_live_snapshots.pop(rid, None)
            turn_res = await asyncio.wait_for(fut, timeout=2.0)

        self.assertTrue(res["already_running"])
        self.assertTrue(turn_res["ok"])
        self.assertEqual(turn_res["reply"], "실행 완료")

    async def test_cancel_and_steer_clean_orphan_web_jobs_and_update_parent_slot(self) -> None:
        """watch_task 없는 고아 web_jobs 정리 시 cancel/steer 모두 부모 슬롯과 태스크 원장을 갱신한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-orphan-c", title="고아취소", db_path=self.db_path)
        chat_db.get_or_create_room("room-orphan-s", title="고아스티어", db_path=self.db_path)

        slot_c = chat_db.add_message(
            "__core__", "assistant", "", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-orphan-c", "taskId": "mt-orph-c", "status": "running"}],
            db_path=self.db_path,
        )
        slot_s = chat_db.add_message(
            "__core__", "assistant", "", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-orphan-s", "taskId": "mt-orph-s", "status": "running"}],
            db_path=self.db_path,
        )
        master_tasks.create_task(room_id="room-orphan-c", instruction="c", title="고아취소", task_id="mt-orph-c", slot_msg_id=slot_c)
        master_tasks.create_task(room_id="room-orphan-s", instruction="s", title="고아스티어", task_id="mt-orph-s", slot_msg_id=slot_s)

        fake_jobs = {
            "job-orph-c": {"room_id": "room-orphan-c", "pid": 51001, "task_id": "mt-orph-c"},
            "job-orph-s": {"room_id": "room-orphan-s", "pid": 51002, "task_id": "mt-orph-s"},
        }
        removed_jobs: list[str] = []
        killed_pids: list[int] = []

        with patch.object(room_queue, "kill_job", side_effect=killed_pids.append), \
             patch("bot.web.job_recovery._load_web_jobs", side_effect=lambda: dict(fake_jobs)), \
             patch("bot.web.job_recovery._remove_web_job", side_effect=lambda jid: (fake_jobs.pop(jid, None), removed_jobs.append(jid))), \
             patch.object(agent_reporting, "chat_db", chat_db):
            self.assertTrue(room_queue.cancel_active_run("room-orphan-c"))
            room_queue.interrupt_active_run_for_steer("room-orphan-s")

        self.assertEqual(killed_pids, [51001, 51002])
        self.assertEqual(removed_jobs, ["job-orph-c", "job-orph-s"])
        self.assertEqual(master_tasks.get_task("mt-orph-c")["status"], "cancelled")
        self.assertEqual(master_tasks.get_task("mt-orph-s")["status"], "superseded")
        self.assertEqual(chat_db.get_message(slot_c, db_path=self.db_path)["steps"][0]["status"], "cancelled")
        self.assertEqual(chat_db.get_message(slot_s, db_path=self.db_path)["steps"][0]["status"], "superseded")


class TestAgentReportingAndSlotsHardening(unittest.IsolatedAsyncioTestCase):
    """완료 보고·바이패스 영속화 실패 롤백·오류 보고 재시도·중복 배치 브로드캐스트 방지 검증."""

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
        child_error_report._reported.clear()
        _clear_room_runtime_maps()

    def tearDown(self) -> None:
        agent_reporting._recent_reported_rooms.clear()
        child_error_report._reported.clear()
        _clear_room_runtime_maps()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    async def test_finalize_completion_forwards_error_text_without_model_or_effort(self) -> None:
        """실패 보고 시 model/effort가 없어도 빈 result_text 대신 error_text를 _notify_master_agent에 전달한다."""
        notify_mock = AsyncMock()
        chat_db.get_or_create_room("room-err-nomodel", title="오류방", parent_agent_id="__core__", db_path=self.db_path)
        with patch.object(agent_reporting, "_notify_master_agent", notify_mock), \
             patch.object(agent_reporting, "chat_db", chat_db):
            await agent_reporting._finalize_orchestrator_completion(
                room_id="room-err-nomodel",
                task_id=None,
                channel="web",
                is_orchestrator=False,
                is_success=False,
                result_text="",
                status="failed",
                error_text="명시적 오류 메시지",
                model=None,
                effort=None,
            )

        notify_mock.assert_awaited_once_with("room-err-nomodel", None, "명시적 오류 메시지", is_success=False)

    async def test_aborted_batch_task_broadcasts_fanout_progress_only_once(self) -> None:
        """취소된 배치 태스크의 finalize_cancelled_watch_turn 경로에서 fanout_progress가 중복 브로드캐스트되지 않는다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-b-cancel", title="배치취소방", parent_agent_id="__core__", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__", "assistant", "", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-b-cancel", "taskId": "mt-bc-1", "status": "running"}],
            db_path=self.db_path,
        )
        master_tasks.create_batch(
            "batch-cancel-1",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["mt-bc-1", "mt-bc-2"],
            aggregate=False,
            expected_count=2,
            sealed=True,
        )
        master_tasks.create_task(
            room_id="room-b-cancel", instruction="취소될 작업", title="배치취소방",
            task_id="mt-bc-1", slot_msg_id=slot_id, batch_id="batch-cancel-1",
        )
        master_tasks.create_task(
            room_id="room-b-other", instruction="다른 작업", title="다른방",
            task_id="mt-bc-2", batch_id="batch-cancel-1",
        )

        fanout_bcast = AsyncMock()
        turn_bcast = AsyncMock()
        with patch.object(fanout_coordinator, "broadcast_ws_json", fanout_bcast), \
             patch.object(agent_reporting, "chat_db", chat_db):
            await subagent_slots.finalize_cancelled_watch_turn(
                room_id="room-b-cancel",
                room_key="room-b-cancel",
                job_id="job-bc-1",
                msg_id=None,
                task_id="mt-bc-1",
                channel="orchestrator",
                is_orchestrator=False,
                current_broadcast=turn_bcast,
                current_chat_db=chat_db,
            )
            await asyncio.sleep(0.02)

        self.assertEqual(fanout_bcast.await_count, 1)
        ev = fanout_bcast.await_args.args[0]
        self.assertEqual(ev["type"], "fanout_progress")
        self.assertEqual(ev["latestTaskId"], "mt-bc-1")
        self.assertEqual(ev["latestStatus"], "cancelled")

    async def test_finalize_cancelled_watch_turn_cleans_job_and_temp_files_on_hook_error(self) -> None:
        """취소 완료 훅이 예외를 던져도 web_job 제거와 임시파일 삭제는 finally에서 보장된다."""
        tmp_out = Path(self._tmp.name) / "cancel_temp.jsonl"
        tmp_out.write_text("partial", encoding="utf-8")
        remove_job_mock = MagicMock()

        with patch.object(agent_reporting, "_finalize_orchestrator_completion", AsyncMock(side_effect=RuntimeError("hook fail"))):
            await subagent_slots.finalize_cancelled_watch_turn(
                room_id="room-fin-err",
                room_key="room-fin-err",
                job_id="job-fin-err",
                msg_id=None,
                task_id="mt-fin-err",
                channel="web",
                is_orchestrator=False,
                current_broadcast=AsyncMock(),
                current_chat_db=chat_db,
                remove_job_fn=remove_job_mock,
                temp_paths=(str(tmp_out),),
            )

        remove_job_mock.assert_called_once_with("job-fin-err")
        self.assertFalse(tmp_out.exists())

    async def test_notify_master_agent_db_failure_rolls_back_claim_and_allows_retry(self) -> None:
        """바이패스 DB 저장 실패 시 bypassedAt·중복방지 캐시를 오염시키지 않고 재시도 시 슬롯을 정상 하이드레이션한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-db-fail", title="DB실패복구", parent_agent_id="__core__", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__", "assistant", "", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-db-fail", "taskId": "mt-dbf-1", "status": "running"}],
            db_path=self.db_path,
        )
        master_tasks.create_task(
            room_id="room-db-fail", instruction="작업", title="DB실패복구",
            task_id="mt-dbf-1", slot_msg_id=slot_id, origin_room_id="__core__", parent_agent_id="__core__",
        )

        flaky_db = MagicMock()
        flaky_db.get_room.side_effect = lambda rid: chat_db.get_room(rid, db_path=self.db_path)
        flaky_db.get_message.side_effect = lambda mid: chat_db.get_message(mid, db_path=self.db_path)
        flaky_db.find_unhydrated_slot_msg.side_effect = lambda rid, tid: chat_db.find_unhydrated_slot_msg(rid, tid, db_path=self.db_path)
        flaky_db.update_message.side_effect = RuntimeError("sqlite locked")

        with patch.object(agent_reporting, "chat_db", flaky_db), \
             patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()), \
             patch.object(agent_reporting.master_memory, "add_memory"):
            await agent_reporting._notify_master_agent("room-db-fail", "mt-dbf-1", "최종 보고 내용", is_success=True)

        rec_after_fail = master_tasks.get_task("mt-dbf-1")
        self.assertIsNone(rec_after_fail.get("bypassedAt"))
        self.assertIsNone(rec_after_fail.get("reportedAt"))
        self.assertFalse(agent_reporting.is_room_completion_recently_reported("room-db-fail", content="최종 보고 내용"))

        # 정상 DB로 재시도 시 슬롯 하이드레이션·bypassedAt·보고 완료 마킹 성공
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()), \
             patch.object(agent_reporting.master_memory, "add_memory"):
            await agent_reporting._notify_master_agent("room-db-fail", "mt-dbf-1", "최종 보고 내용", is_success=True)

        rec_after_retry = master_tasks.get_task("mt-dbf-1")
        self.assertIsNotNone(rec_after_retry.get("bypassedAt"))
        self.assertIsNotNone(rec_after_retry.get("reportedAt"))
        self.assertTrue(agent_reporting.is_room_completion_recently_reported("room-db-fail", content="최종 보고 내용"))
        slot_msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertEqual(slot_msg["text"], "최종 보고 내용")
        self.assertEqual(slot_msg["steps"][0]["status"], "done")

    async def test_notify_master_agent_error_report_retry_avoids_duplicate_bypass_and_dedup_poison(self) -> None:
        """오류 보고 enqueue 실패 시 dedup 캐시를 오염시키지 않으며 재시도 시 바이패스 중복 없이 오류 보고만 재전송한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-err-retry", title="오류재시도", parent_agent_id="__core__", db_path=self.db_path)
        master_tasks.create_task(
            room_id="room-err-retry", instruction="작업", title="오류재시도",
            task_id="mt-er-1", origin_room_id="__core__", parent_agent_id="__core__",
        )

        # 1차 시도: 바이패스 DB 저장 성공, 부모 오류 보고 enqueue 실패
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()), \
             patch.object(agent_reporting.master_memory, "add_memory"), \
             patch.object(room_queue, "enqueue_room_turn", AsyncMock(side_effect=RuntimeError("queue error"))):
            await agent_reporting._notify_master_agent("room-err-retry", "mt-er-1", "실행 중 타임아웃 오류", is_success=False)

        self.assertFalse(agent_reporting.is_room_completion_recently_reported("room-err-retry", content="실행 중 타임아웃 오류"))
        self.assertEqual(len(chat_db.get_messages("__core__", db_path=self.db_path)), 1)
        rec1 = master_tasks.get_task("mt-er-1")
        self.assertIsNotNone(rec1.get("bypassedAt"))
        self.assertIsNone(rec1.get("reportedAt"))
        self.assertIsNone(rec1.get("errorReportedAt"))

        # 2차 재시도: 바이패스 메시지 중복 없이 오류 보고만 큐잉 완료
        enq_ok = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()), \
             patch.object(agent_reporting.master_memory, "add_memory"), \
             patch.object(room_queue, "enqueue_room_turn", enq_ok):
            await agent_reporting._notify_master_agent("room-err-retry", "mt-er-1", "실행 중 타임아웃 오류", is_success=False)

        enq_ok.assert_awaited_once()
        self.assertEqual(len(chat_db.get_messages("__core__", db_path=self.db_path)), 1)
        self.assertIsNotNone(master_tasks.get_task("mt-er-1").get("errorReportedAt"))
        self.assertTrue(agent_reporting.is_room_completion_recently_reported("room-err-retry", content="실행 중 타임아웃 오류"))

    async def test_notify_master_agent_unhydrated_slot_retry_completes_batch_and_uses_room_model(self) -> None:
        """이미 보고 선점된 미하이드레이션 슬롯 복구 시 배치 집계 완료와 방 모델/effort 폴백이 동작한다."""
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room(
            "room-retry-batch", title="배치복구방", parent_agent_id="__core__",
            model="gemini-4-neon", effort="high", db_path=self.db_path,
        )
        slot_id = chat_db.add_message(
            "__core__", "assistant", "", channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "tool": "bypass", "isSlotPlaceholder": True, "roomId": "room-retry-batch", "taskId": "mt-rb-1", "status": "running"}],
            db_path=self.db_path,
        )
        master_tasks.create_batch(
            "batch-rb-1", origin_room_id="__core__", parent_agent_id="__core__",
            task_ids=["mt-rb-1"], aggregate=True, expected_count=1, sealed=True,
        )
        master_tasks.create_task(
            room_id="room-retry-batch", instruction="복구작업", title="배치복구방",
            task_id="mt-rb-1", slot_msg_id=slot_id, batch_id="batch-rb-1",
            origin_room_id="__core__", parent_agent_id="__core__", aggregate=True,
        )
        # 선행 시도에서 claim_report만 성공하고 슬롯 하이드레이션·배치 집계 전 크래시된 상태 모사
        self.assertTrue(master_tasks.claim_report("mt-rb-1"))

        bcast_mock = AsyncMock()
        enq_mock = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        with patch.object(agent_reporting, "chat_db", chat_db), \
             patch.object(agent_reporting, "broadcast_ws_json", bcast_mock), \
             patch.object(fanout_coordinator, "broadcast_ws_json", AsyncMock()), \
             patch.object(room_queue, "enqueue_room_turn", enq_mock), \
             patch.object(agent_reporting.master_memory, "add_memory"):
            await agent_reporting._notify_master_agent("room-retry-batch", "mt-rb-1", "복구된 배치 결론", is_success=True)

        slot_msg = chat_db.get_message(slot_id, db_path=self.db_path)
        self.assertEqual(slot_msg["text"], "복구된 배치 결론")
        self.assertEqual(slot_msg["model"], "gemini-4-neon")
        self.assertEqual(slot_msg["effort"], "high")
        # 팬아웃 배치가 교착하지 않고 allDone + 마스터 집계 Wake-up 이 실행되어야 한다.
        batch = master_tasks.get_batch("batch-rb-1")
        self.assertTrue(batch["allDone"])
        enq_mock.assert_awaited_once()
        self.assertEqual(enq_mock.await_args.kwargs["task_id"], "batch-rb-1")


class TestTurnFinalizeHardening(unittest.IsolatedAsyncioTestCase):
    """turn_finalize 공백 응답 복구·기동 실패 격리/임시파일 정리·완료 장애 격리 및 msgId 전파 검증."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        chat_db.init_db(self.db_path)
        _clear_room_runtime_maps()

    def tearDown(self) -> None:
        _clear_room_runtime_maps()
        self._tmp.cleanup()

    def test_recover_reply_text_treats_whitespace_only_as_empty(self) -> None:
        """공백/개행만 있는 reply_text를 유효 응답으로 오판하지 않고 스트림/폴백 복구한다."""
        recovered_stream = turn_finalize._recover_reply_text(
            "   \n\t  ",
            {"interrupted": False},
            {"streamText": "실제 스트림 응답"},
            None,
            [],
        )
        self.assertEqual(recovered_stream, "실제 스트림 응답")

        recovered_empty = turn_finalize._recover_reply_text(
            "   \n  ",
            {"interrupted": False},
            {"streamText": ""},
            None,
            [],
        )
        self.assertEqual(recovered_empty, "(응답 없음)")

        recovered_steps = turn_finalize._recover_reply_text(
            " \t ",
            {"interrupted": False},
            {},
            None,
            [{"tool": "read_file", "status": "done"}],
        )
        self.assertEqual(recovered_steps, "(도구 실행이 완료되었습니다)")

        recovered_interrupted = turn_finalize._recover_reply_text(
            "\n\n",
            {"interrupted": True},
            {},
            None,
            [],
        )
        self.assertEqual(recovered_interrupted, "⚠️ 응답이 중단되었습니다.")

    async def test_handle_spawn_failure_isolates_db_error_cleans_temp_files_and_forwards_model(self) -> None:
        """spawn 실패 시 DB 예외가 발생해도 job/임시파일/런타임 정리·완료훅(model/effort 포함)·오류 브로드캐스트가 실행된다."""
        tmp_out = Path(self._tmp.name) / "spawn_fail.jsonl"
        tmp_err = Path(self._tmp.name) / "spawn_fail.err"
        tmp_out.write_text("", encoding="utf-8")
        tmp_err.write_text("", encoding="utf-8")

        runtime_state._room_live_snapshots["room-sf"] = {"jobId": "job-sf-1", "roomId": "room-sf"}
        bad_db = MagicMock()
        bad_db.update_message.side_effect = RuntimeError("db write failed")
        bcast_mock = AsyncMock()
        fin_mock = AsyncMock()
        remove_job_mock = MagicMock()

        res = await turn_finalize._handle_spawn_failure(
            RuntimeError("invalid model"),
            asst_msg_id=55,
            job_id="job-sf-1",
            room_id="room-sf",
            room_key="room-sf",
            task_id="mt-sf-1",
            channel="orchestrator",
            is_orchestrator=False,
            on_complete=None,
            current_chat_db=bad_db,
            current_broadcast=bcast_mock,
            active_temp_files=[str(tmp_out), str(tmp_err)],
            model="bad-model",
            effort="high",
            finalize_completion_fn=fin_mock,
            remove_job_fn=remove_job_mock,
            get_mod_attr_fn=lambda name, default=None: (lambda: {"type": "status"}) if name == "build_status_payload" else default,
        )

        self.assertFalse(res["ok"])
        remove_job_mock.assert_called_once_with("job-sf-1")
        self.assertFalse(tmp_out.exists())
        self.assertFalse(tmp_err.exists())
        self.assertNotIn("room-sf", runtime_state._room_live_snapshots)
        fin_mock.assert_awaited_once()
        self.assertEqual(fin_mock.await_args.kwargs["model"], "bad-model")
        self.assertEqual(fin_mock.await_args.kwargs["effort"], "high")
        sent_types = [c.args[0]["type"] for c in bcast_mock.await_args_list]
        self.assertEqual(sent_types, ["error", "status"])

    async def test_finalize_turn_captures_inserted_msg_id_and_isolates_failures(self) -> None:
        """asst_msg_id=None일 때 신규 삽입 ID를 전파하고, DB/로그/완료훅 예외에도 정리·브로드캐스트를 완료한다."""
        # 1) append_room_message_fn 반환 ID 전파 검증
        fin_mock = AsyncMock()
        bcast_mock = AsyncMock()
        with patch.object(turn_finalize, "poke_master_supervisor"), \
             patch("bot.web.orchestrator.classify_turn_notification", return_value=("final", "normal", False, [])):
            res = await turn_finalize._finalize_and_broadcast_turn_result(
                room_id="room-ins-id",
                room_key="room-ins-id",
                job_id="job-ins-1",
                current_pid=None,
                active_temp_files=[],
                asst_msg_id=None,
                actual_user_msg_id=10,
                client_msg_id="cli-1",
                user_text="질문",
                reply_text="정상 답변",
                agent_output={"model": "gemini-helium"},
                collected_steps=[],
                is_dev_task=False,
                is_orchestrator=False,
                is_voice_mode=False,
                channel="web",
                task_id=None,
                resolved_session_id="sess-1",
                active_model="gemini-helium",
                active_effort="medium",
                turn_group_state={},
                active_group_id=None,
                full_raw_prompt="질문",
                elapsed_seconds=2,
                on_complete=None,
                current_chat_db=chat_db,
                current_broadcast=bcast_mock,
                current_vault_log=MagicMock(),
                load_hidden_rooms_fn=lambda: set(),
                append_room_message_fn=MagicMock(return_value=777),
                update_room_metadata_fn=MagicMock(),
                finalize_completion_fn=fin_mock,
                remove_job_fn=MagicMock(),
                remove_job_files_fn=MagicMock(),
                get_engine_fn=lambda: "agy",
                get_model_fn=lambda: "gemini-helium",
                get_effort_fn=lambda: "medium",
                schedule_quota_refresh_fn=MagicMock(),
                get_mod_attr_fn=lambda _k, d=None: d,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(fin_mock.await_args.kwargs["asst_msg_id"], 777)
        self.assertEqual(bcast_mock.await_args.args[0]["msgId"], 777)

        # 2) DB·vault_log·finalize_completion_fn 모두 실패해도 job/임시파일/런타임 정리 및 result+status 브로드캐스트 보장
        runtime_state._room_live_snapshots["room-iso"] = {"jobId": "job-iso-1", "roomId": "room-iso"}
        bad_db = MagicMock()
        bad_db.update_message.side_effect = RuntimeError("db error")
        remove_job_mock = MagicMock()
        remove_files_mock = MagicMock()
        bcast_iso = AsyncMock()
        with patch.object(turn_finalize, "poke_master_supervisor"), \
             patch("bot.web.orchestrator.classify_turn_notification", side_effect=RuntimeError("cls fail")):
            res2 = await turn_finalize._finalize_and_broadcast_turn_result(
                room_id="room-iso",
                room_key="room-iso",
                job_id="job-iso-1",
                current_pid=None,
                active_temp_files=["/tmp/a.jsonl"],
                asst_msg_id=88,
                actual_user_msg_id=11,
                client_msg_id="cli-2",
                user_text="질문",
                reply_text="복원 응답",
                agent_output={"model": "gemini-helium"},
                collected_steps=[],
                is_dev_task=False,
                is_orchestrator=False,
                is_voice_mode=False,
                channel="web",
                task_id=None,
                resolved_session_id="sess-2",
                active_model="gemini-helium",
                active_effort="medium",
                turn_group_state={},
                active_group_id="g-deleted",
                full_raw_prompt="질문",
                elapsed_seconds=3,
                on_complete=None,
                current_chat_db=bad_db,
                current_broadcast=bcast_iso,
                current_vault_log=MagicMock(side_effect=RuntimeError("vault io error")),
                load_hidden_rooms_fn=lambda: set(),
                append_room_message_fn=MagicMock(),
                update_room_metadata_fn=MagicMock(),
                finalize_completion_fn=AsyncMock(side_effect=RuntimeError("hook crash")),
                remove_job_fn=remove_job_mock,
                remove_job_files_fn=remove_files_mock,
                get_engine_fn=lambda: "agy",
                get_model_fn=lambda: "gemini-helium",
                get_effort_fn=lambda: "medium",
                schedule_quota_refresh_fn=MagicMock(side_effect=RuntimeError("quota err")),
                get_mod_attr_fn=lambda name, d=None: (lambda: {"type": "status"}) if name == "build_status_payload" else d,
            )

        self.assertTrue(res2["ok"])
        remove_job_mock.assert_called_once_with("job-iso-1")
        remove_files_mock.assert_called_once_with("/tmp/a.jsonl")
        self.assertNotIn("room-iso", runtime_state._room_live_snapshots)
        self.assertEqual([c.args[0]["type"] for c in bcast_iso.await_args_list], ["result", "status"])

    async def test_finalize_turn_skips_turn_title_update_when_room_deleted(self) -> None:
        """삭제된(hidden) 일반 방은 완료 시 turn_title 백그라운드 갱신을 예약하지 않는다."""
        title_mock = MagicMock()
        with patch.object(turn_finalize, "poke_master_supervisor"), \
             patch("bot.web.orchestrator.classify_turn_notification", return_value=("final", "normal", False, [])), \
             patch("bot.web.turn_title.schedule_turn_title_update", title_mock):
            await turn_finalize._finalize_and_broadcast_turn_result(
                room_id="room-del-title",
                room_key="room-del-title",
                job_id="job-dt-1",
                current_pid=None,
                active_temp_files=[],
                asst_msg_id=12,
                actual_user_msg_id=11,
                client_msg_id=None,
                user_text="질문",
                reply_text="답변",
                agent_output={"model": "gemini-helium"},
                collected_steps=[],
                is_dev_task=False,
                is_orchestrator=False,
                is_voice_mode=False,
                channel="web",
                task_id=None,
                resolved_session_id="sess-del",
                active_model="gemini-helium",
                active_effort="medium",
                turn_group_state={"group_id": "g-1"},
                active_group_id="g-1",
                full_raw_prompt="질문",
                elapsed_seconds=1,
                on_complete=None,
                current_chat_db=chat_db,
                current_broadcast=AsyncMock(),
                current_vault_log=MagicMock(),
                load_hidden_rooms_fn=lambda: {"room-del-title"},
                append_room_message_fn=MagicMock(),
                update_room_metadata_fn=MagicMock(),
                finalize_completion_fn=AsyncMock(),
                remove_job_fn=MagicMock(),
                remove_job_files_fn=MagicMock(),
                get_engine_fn=lambda: "agy",
                get_model_fn=lambda: "gemini-helium",
                get_effort_fn=lambda: "medium",
                schedule_quota_refresh_fn=MagicMock(),
                get_mod_attr_fn=lambda _k, d=None: d,
            )

        title_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
