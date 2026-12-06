"""test_queue_vs_steer.py — 실행 중 하위 방에 대한 queue vs steer 판별·인터럽트·완료훅 정합성 테스트."""

from __future__ import annotations

import asyncio
from importlib import machinery as importlib_machinery, util as importlib_util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import AioHTTPTestCase

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.auth as web_auth
import bot.web.orchestrator as web_orchestrator
import bot.web.room_queue as room_queue
import bot.web.runtime_state as runtime_state
import bot.web.server as web_server


def _load_session_ctl():
    script_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts/session-ctl"))
    loader = importlib_machinery.SourceFileLoader("session_ctl_qvs", script_path)
    spec = importlib_util.spec_from_loader(loader.name, loader)
    mod = importlib_util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


session_ctl = _load_session_ctl()


class TestAutoDeliveryModeClassification(unittest.TestCase):
    """유휴/실행 중 상태 및 지시 문구에 따른 queue vs steer 자동 판별 검증."""

    def test_idle_room_always_immediate(self):
        for mode in (None, "auto", "queue", "steer"):
            resolved, reason = room_queue.resolve_dispatch_delivery_mode(
                mode=mode,
                message="잠깐 중단하고 바꿔줘",
                is_busy=False,
            )
            self.assertEqual(resolved, "immediate")
            self.assertEqual(reason, "room_idle")

    def test_explicit_modes_when_busy(self):
        self.assertEqual(
            room_queue.resolve_dispatch_delivery_mode(mode="steer", message="끝나면 해줘", is_busy=True),
            ("steer", "explicit_steer"),
        )
        self.assertEqual(
            room_queue.resolve_dispatch_delivery_mode(mode="queue", message="지금 당장 중단해", is_busy=True),
            ("queue", "explicit_queue"),
        )

    def test_auto_steer_cues(self):
        steer_prompts = [
            "잠깐, 방향 전환해서 B안으로 구현해줘",
            "대신 pytest 기반으로 작성해",
            "중단하고 다른 파일부터 확인해",
            "stop and pivot to option B instead",
        ]
        for msg in steer_prompts:
            resolved, _ = room_queue.resolve_dispatch_delivery_mode(mode="auto", message=msg, is_busy=True)
            self.assertEqual(resolved, "steer", f"Expected steer for: {msg}")

    def test_auto_queue_and_negation_safe_cues(self):
        queue_prompts = [
            "끝나면 단위 테스트도 돌려줘",
            "완료 후 문서 업데이트 부탁해",
            "이어서 로그도 정리해줘",
            "취소하지 말고 계속 진행하면서 이 부분도 참고해",
            "don't stop, also check the config later",
            "참고로 이 옵션도 있더라",
        ]
        for msg in queue_prompts:
            resolved, _ = room_queue.resolve_dispatch_delivery_mode(mode="auto", message=msg, is_busy=True)
            self.assertEqual(resolved, "queue", f"Expected queue for: {msg}")


class TestSteerQueueMechanics(unittest.IsolatedAsyncioTestCase):
    """steer 시 기존 실행 중단 + 대기열 보존 + 최우선 삽입 + superseded 완료 훅 검증."""

    def setUp(self):
        self.room_id = "room-steer-test-1"
        runtime_state._room_queues.pop(self.room_id, None)
        runtime_state._active_agent_pids.pop(self.room_id, None)
        runtime_state._active_watch_tasks.pop(self.room_id, None)
        runtime_state._room_live_snapshots.pop(self.room_id, None)
        runtime_state._room_live_feeds.pop(self.room_id, None)
        runtime_state._steered_rooms.discard(self.room_id)
        runtime_state._user_cancelled_rooms.discard(self.room_id)
        w = runtime_state._room_workers.pop(self.room_id, None)
        if w and not w.done():
            w.cancel()

    def tearDown(self):
        self.setUp()

    async def test_steer_interrupts_active_and_prepends_preserving_queue(self):
        q = asyncio.Queue()
        await q.put({"user_text": "기존 대기 항목", "task_id": "mt-queued-1", "client_msg_id": "c-q1"})
        runtime_state._room_queues[self.room_id] = q
        runtime_state._active_agent_pids[self.room_id] = 99999
        runtime_state._room_live_snapshots[self.room_id] = {"taskId": "mt-running-0"}

        dummy_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks[self.room_id] = dummy_task
        dummy_worker = asyncio.create_task(asyncio.sleep(10))
        runtime_state._room_workers[self.room_id] = dummy_worker

        with patch.object(room_queue, "kill_job") as mock_kill, \
             patch.object(room_queue, "broadcast_ws_json", new_callable=AsyncMock) as mock_bcast, \
             patch("bot.web.agent_reporting.cancel_slot_message_for_task") as mock_slot_cancel:
            res = await room_queue.enqueue_room_turn(
                room_id=self.room_id,
                user_text="대신 새 방향으로 진행해",
                task_id="mt-steer-2",
                delivery_mode="steer",
            )

        self.assertTrue(res["already_running"])
        self.assertEqual(res["delivery_mode"], "steer")
        self.assertEqual(res["superseded_task_id"], "mt-running-0")
        self.assertEqual(res["queue_size"], 2)
        mock_kill.assert_called_once_with(99999)
        self.assertIn(self.room_id, runtime_state._steered_rooms)
        mock_slot_cancel.assert_called_once()
        self.assertEqual(mock_slot_cancel.call_args.kwargs.get("status"), "superseded")

        # 선두에 steer 항목, 그 뒤에 기존 대기 항목 보존 확인
        first = q.get_nowait()
        second = q.get_nowait()
        self.assertEqual(first["task_id"], "mt-steer-2")
        self.assertEqual(second["task_id"], "mt-queued-1")

        # broadcast type="steered" 확인
        bcast_payload = mock_bcast.call_args[0][0]
        self.assertEqual(bcast_payload["type"], "steered")
        self.assertEqual(bcast_payload["supersededTaskId"], "mt-running-0")

        dummy_worker.cancel()
        try:
            await dummy_task
        except asyncio.CancelledError:
            pass

    async def test_superseded_completion_does_not_notify_parent(self):
        hook_events = []

        async def _hook(ev):
            hook_events.append(ev)

        with patch.object(agent_reporting, "cancel_slot_message_for_task") as mock_slot, \
             patch.object(agent_reporting, "_notify_master_agent", new_callable=AsyncMock) as mock_notify, \
             patch.object(master_tasks, "get_task", return_value={"id": "mt-old-1", "status": "running"}), \
             patch.object(chat_db, "update_room_status"):
            await agent_reporting._finalize_orchestrator_completion(
                room_id=self.room_id,
                task_id="mt-old-1",
                channel="orchestrator",
                is_orchestrator=False,
                is_success=False,
                result_text="후속 지시(steer)로 방향 전환되었습니다.",
                status="superseded",
                error_text="후속 지시(steer)로 방향 전환되었습니다.",
                on_complete=_hook,
            )

        mock_slot.assert_called_once()
        self.assertEqual(mock_slot.call_args.kwargs.get("status"), "superseded")
        mock_notify.assert_not_called()
        self.assertEqual(len(hook_events), 1)
        self.assertEqual(hook_events[0]["status"], "superseded")
        self.assertFalse(hook_events[0]["ok"])


class TestOrchestratorDispatchDeliveryModeAPI(AioHTTPTestCase):
    """POST /api/orchestrator/dispatch 의 mode(auto|queue|steer) API 동작 검증."""

    async def get_application(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", os.path.join(self._tmp_dir.name, "chat.db")),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", os.path.join(self._tmp_dir.name, "master_tasks.json")),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", os.path.join(self._tmp_dir.name, "master_memory.json")),
        ]
        for p in self._patchers:
            p.start()
        web_auth.WEB_TOKEN = "test-secret-token-1234"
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
        cookie_val = web_server._create_session_cookie_value()
        self.client.session.cookie_jar.update_cookies({web_server.AUTH_COOKIE_NAME: cookie_val})

    async def test_invalid_mode_returns_400(self):
        res = await self.client.post(
            "/api/orchestrator/dispatch",
            json={"action": "send", "target": "room-1", "message": "hello", "mode": "invalid_mode"},
        )
        self.assertEqual(res.status, 400)
        data = await res.json()
        self.assertFalse(data["ok"])

    async def test_send_steer_and_queue_responses(self):
        matched_room = {"id": "room-target-1", "title": "타겟 방", "sessionId": "sess-1"}
        with patch.object(web_orchestrator, "_resolve_orchestrator_target_room", return_value=matched_room), \
             patch("bot.web.room_queue.is_room_busy", return_value=True), \
             patch("bot.web.room_queue.enqueue_room_turn", new_callable=AsyncMock) as mock_enq, \
             patch.object(runtime_state, "broadcast_ws_json", new_callable=AsyncMock), \
             patch.object(web_server, "broadcast_ws_json", new_callable=AsyncMock), \
             patch.object(chat_db, "update_room"), \
             patch.object(chat_db, "add_message", return_value=101), \
             patch.object(master_tasks, "create_task", return_value={"id": "mt-new-1"}), \
             patch.object(master_tasks, "update_task"):
            mock_enq.return_value = {
                "already_running": True,
                "queue_size": 1,
                "delivery_mode": "steer",
                "superseded_task_id": "mt-prev-0",
            }
            res = await self.client.post(
                "/api/orchestrator/dispatch",
                json={"action": "send", "target": "room-target-1", "message": "대신 이렇게 해", "mode": "steer"},
            )
            self.assertEqual(res.status, 200)
            data = await res.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["status"], "steered")
            self.assertEqual(data["deliveryMode"], "steer")
            self.assertTrue(data["steered"])
            self.assertEqual(data["supersededTaskId"], "mt-prev-0")
            self.assertEqual(mock_enq.call_args.kwargs.get("delivery_mode"), "steer")

            mock_enq.return_value = {
                "already_running": True,
                "queue_size": 2,
                "delivery_mode": "queue",
                "superseded_task_id": None,
            }
            res_q = await self.client.post(
                "/api/orchestrator/dispatch",
                json={"action": "send", "target": "room-target-1", "message": "끝나면 테스트 돌려", "mode": "auto"},
            )
            self.assertEqual(res_q.status, 200)
            data_q = await res_q.json()
            self.assertEqual(data_q["status"], "queued")
            self.assertEqual(data_q["deliveryMode"], "queue")
            self.assertFalse(data_q["steered"])


class TestSessionCtlSendModes(unittest.TestCase):
    """session-ctl send 의 --steer / --queue / --mode 플래그 파싱 및 페이로드 검증."""

    def test_send_cli_flags_and_payload(self):
        with patch.object(session_ctl, "_api_request") as mock_api:
            mock_api.return_value = {
                "ok": True,
                "status": "steered",
                "roomId": "room-1",
                "title": "타겟방",
                "deliveryMode": "steer",
                "steered": True,
            }
            parser = session_ctl.build_parser()
            args = parser.parse_args(["send", "room-1", "대신 이걸로 바꿔", "--steer"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = session_ctl.cmd_send(args)
            self.assertEqual(rc, 0)
            payload = mock_api.call_args[1]["payload"]
            self.assertEqual(payload["mode"], "steer")
            self.assertIn("방향 전환(steer)", buf.getvalue())

            args_q = parser.parse_args(["send", "room-1", "끝나면 이어서 해", "--queue"])
            self.assertTrue(args_q.queue)
            mock_api.return_value = {"ok": True, "status": "queued", "roomId": "room-1", "title": "타겟방"}
            with redirect_stdout(io.StringIO()):
                rc_q = session_ctl.cmd_send(args_q)
            self.assertEqual(rc_q, 0)
            self.assertEqual(mock_api.call_args[1]["payload"]["mode"], "queue")


class TestSupersededTaskLedgerIntegration(unittest.TestCase):
    """master_tasks / interrupt_active_run_for_steer 의 superseded 상태 영속화 통합 검증."""

    def test_update_task_superseded_preserves_status_and_marks_aborted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks_file = os.path.join(tmp, "master_tasks.json")
            with patch("bot.master.master_tasks.MASTER_TASKS_FILE", tasks_file):
                rec = master_tasks.create_task(
                    room_id="room-sup-1",
                    instruction="초기 작업",
                    title="초기 방",
                    origin="dispatch",
                    task_id="mt-sup-1",
                )
                self.assertEqual(rec["status"], "queued")

                updated = master_tasks.update_task(
                    "mt-sup-1",
                    status="superseded",
                    user_confirmed=True,
                    reviewed=True,
                    error="후속 지시(steer)로 방향 전환됨",
                )
                self.assertIsNotNone(updated)
                self.assertEqual(updated["status"], "superseded")
                self.assertFalse(updated["user_cancelled"])
                self.assertTrue(updated["user_confirmed"])
                self.assertTrue(updated["reviewed"])
                self.assertTrue(master_tasks.is_task_aborted(updated))
                self.assertEqual(master_tasks.unreported_async_tasks(now=9999999999.0, max_age=9999999999.0, min_age=0.0), [])

    def test_interrupt_active_run_for_steer_real_master_tasks(self):
        room_id = "room-sup-steer-1"
        with tempfile.TemporaryDirectory() as tmp:
            tasks_file = os.path.join(tmp, "master_tasks.json")
            db_file = os.path.join(tmp, "chat.db")
            with patch("bot.master.master_tasks.MASTER_TASKS_FILE", tasks_file), \
                 patch("bot.core.chat_db.CHAT_DB_FILE", db_file), \
                 patch.object(room_queue, "kill_job"):
                master_tasks.create_task(
                    room_id=room_id,
                    instruction="기존 작업",
                    title="기존 방",
                    origin="dispatch",
                    task_id="mt-sup-2",
                )
                runtime_state._room_live_snapshots[room_id] = {"taskId": "mt-sup-2"}
                runtime_state._active_agent_pids[room_id] = 88888
                # watch_task 가 없을 때는 _steered_rooms 가 잔류하지 않아야 한다
                runtime_state._active_watch_tasks.pop(room_id, None)
                runtime_state._steered_rooms.discard(room_id)

                tid = room_queue.interrupt_active_run_for_steer(room_id)
                self.assertEqual(tid, "mt-sup-2")
                self.assertNotIn(room_id, runtime_state._steered_rooms)

                saved = master_tasks.get_task("mt-sup-2")
                self.assertIsNotNone(saved)
                self.assertEqual(saved["status"], "superseded")


if __name__ == "__main__":
    unittest.main()
