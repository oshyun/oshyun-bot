"""마스터 Fan-out/Fan-in 병렬 수집 레이어 및 /api/orchestrator/fanout 단위 테스트."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import make_mocked_request

import bot.master.master_tasks as master_tasks
from bot.web import agent_reporting, fanout_coordinator, orchestrator_dispatch


def _load_session_ctl():
    sc_path = Path(__file__).resolve().parents[1] / "scripts" / "session-ctl"
    loader = SourceFileLoader("session_ctl_mod", str(sc_path))
    spec = importlib.util.spec_from_loader("session_ctl_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestFanoutBatchLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tasks_file = os.path.join(self.tmpdir.name, "master_tasks.json")
        self.env_patch = patch.dict(os.environ, {"MASTER_TASKS_FILE": self.tasks_file})
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmpdir.cleanup()

    async def test_non_aggregate_batch_collects_without_master_wakeup(self):
        t1 = master_tasks.create_task(
            room_id="r-1", instruction="조사1", title="조사1",
            task_id="mt-b1", batch_id="batch-1", aggregate=False,
            origin_room_id="__core__", parent_agent_id="__core__",
        )
        t2 = master_tasks.create_task(
            room_id="r-2", instruction="조사2", title="조사2",
            task_id="mt-b2", batch_id="batch-1", aggregate=False,
            origin_room_id="__core__", parent_agent_id="__core__",
        )
        self.assertEqual(t1["batchId"], "batch-1")
        self.assertEqual(t2["groupId"], "batch-1")

        mock_bcast = AsyncMock()
        mock_enqueue = AsyncMock()

        with patch.object(fanout_coordinator, "broadcast_ws_json", mock_bcast), \
             patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue):
            snap1 = await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-1", task_id="mt-b1", room_id="r-1",
                room_title="조사1", status="done", is_success=True,
                result_text="| 항목 | 값 |\n|---|---|\n| A | 1 |",
            )
            self.assertFalse(snap1["allDone"])
            snap2 = await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-1", task_id="mt-b2", room_id="r-2",
                room_title="조사2", status="done", is_success=True,
                result_text="완료 보고 2",
            )
            self.assertTrue(snap2["allDone"])

        self.assertEqual(mock_bcast.await_count, 2)
        last_ev = mock_bcast.await_args_list[-1].args[0]
        self.assertEqual(last_ev["type"], "fanout_progress")
        self.assertTrue(last_ev["allDone"])
        mock_enqueue.assert_not_awaited()

    async def test_aggregate_batch_wakes_master_once_when_all_done(self):
        master_tasks.create_task(
            room_id="r-1", instruction="분석1", title="성능 분석",
            task_id="mt-a1", batch_id="batch-agg", aggregate=True,
            aggregate_prompt="두 결과를 비교표로 종합하세요.",
            origin_room_id="__core__", parent_agent_id="__core__",
        )
        master_tasks.create_task(
            room_id="r-2", instruction="분석2", title="보안 분석",
            task_id="mt-a2", batch_id="batch-agg", aggregate=True,
            origin_room_id="__core__", parent_agent_id="__core__",
        )

        mock_bcast = AsyncMock()
        mock_enqueue = AsyncMock()

        with patch.object(fanout_coordinator, "broadcast_ws_json", mock_bcast), \
             patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue):
            await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-agg", task_id="mt-a1", room_id="r-1",
                room_title="성능 분석", status="done", is_success=True,
                result_text="응답시간 42ms",
            )
            mock_enqueue.assert_not_awaited()

            await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-agg", task_id="mt-a2", room_id="r-2",
                room_title="보안 분석", status="done", is_success=True,
                result_text="취약점 0건",
            )
            # 중복 호출되어도 Wake-up은 단 1회만 실행
            await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-agg", task_id="mt-a2", room_id="r-2",
                room_title="보안 분석", status="done", is_success=True,
                result_text="취약점 0건",
            )

        mock_enqueue.assert_awaited_once()
        kw = mock_enqueue.await_args.kwargs
        self.assertEqual(kw["room_id"], "__core__")
        self.assertEqual(kw["channel"], "task_report")
        self.assertEqual(kw["task_id"], "batch-agg")
        self.assertIn("성능 분석", kw["user_text"])
        self.assertIn("응답시간 42ms", kw["user_text"])
        self.assertIn("두 결과를 비교표로 종합하세요.", kw["user_text"])


class TestHandleOrchestratorFanout(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tasks_file = os.path.join(self.tmpdir.name, "master_tasks.json")
        self.env_patch = patch.dict(os.environ, {"MASTER_TASKS_FILE": self.tasks_file})
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmpdir.cleanup()

    async def test_fanout_endpoint_dispatches_parallel_tasks_and_registers_batch(self):
        mock_db = MagicMock()
        msg_seq = iter(range(101, 200))
        mock_db.add_message.side_effect = lambda **kwargs: next(msg_seq)
        mock_bcast = AsyncMock()
        mock_enqueue = AsyncMock(return_value={"already_running": False, "queue_size": 0, "delivery_mode": "immediate"})

        body = json.dumps({
            "batchId": "batch-test-1",
            "parentAgentId": "__core__",
            "originRoomId": "__core__",
            "aggregate": True,
            "aggregatePrompt": "종합 보고하세요",
            "tasks": [
                {"title": "작업 A", "prompt": "볼트 확인", "parentAgentId": "__expert_vault__"},
                {"title": "작업 B", "prompt": "코드 확인", "parentAgentId": "__expert_coding__"},
            ],
        }).encode("utf-8")

        req = make_mocked_request("POST", "/api/orchestrator/fanout", headers={"Content-Type": "application/json"})
        req._payload = body
        req.json = AsyncMock(return_value=json.loads(body.decode("utf-8")))

        with patch.object(orchestrator_dispatch, "chat_db", mock_db), \
             patch("bot.web.runtime_state.broadcast_ws_json", mock_bcast), \
             patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue), \
             patch("bot.web.rooms._append_room_message", return_value=1), \
             patch("bot.web.rooms._update_room_metadata"), \
             patch("bot.web.container_classifier.schedule_room_container_classification"), \
             patch("bot.web.orchestrator_similarity._find_similar_orchestrator_room", return_value=(None, 0.0)), \
             patch("bot.web.orchestrator_similarity._collect_orchestrator_candidate_rooms", return_value=[]):
            resp = await orchestrator_dispatch.handle_orchestrator_fanout(req)

        self.assertEqual(resp.status, 200)
        data = json.loads(resp.text)
        self.assertTrue(data["ok"])
        self.assertEqual(data["batchId"], "batch-test-1")
        self.assertEqual(data["groupId"], "batch-test-1")
        self.assertTrue(data["aggregateOnComplete"])
        self.assertEqual(data["count"], 2)
        self.assertEqual(mock_enqueue.await_count, 2)

        batch = master_tasks.get_batch("batch-test-1")
        self.assertIsNotNone(batch)
        self.assertEqual(len(batch["taskIds"]), 2)
        self.assertTrue(batch["aggregateOnComplete"])


class TestSessionCtlFanoutCLI(unittest.TestCase):
    def test_fanout_subcommand_posts_expected_payload(self):
        sc = _load_session_ctl()
        captured = {}

        def _fake_api(method, path, payload=None, timeout=30):
            captured["method"] = method
            captured["path"] = path
            captured["payload"] = payload
            return {
                "ok": True,
                "batchId": "batch-cli",
                "count": 2,
                "aggregateOnComplete": True,
                "tasks": [{"title": "A", "roomId": "r1", "taskId": "mt-1"}],
            }

        args = types.SimpleNamespace(
            tasks_json=json.dumps([{"title": "A", "prompt": "p1"}, {"title": "B", "prompt": "p2"}]),
            batch_id="batch-cli",
            group_id="grp-cli",
            parent="__core__",
            origin="__core__",
            aggregate=True,
            aggregate_prompt="요약",
            json=False,
        )
        with patch.object(sc, "_api_request", side_effect=_fake_api):
            rc = sc.cmd_fanout(args)

        self.assertEqual(rc, 0)
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["path"], "/api/orchestrator/fanout")
        self.assertEqual(captured["payload"]["batchId"], "batch-cli")
        self.assertEqual(captured["payload"]["groupId"], "grp-cli")
        self.assertTrue(captured["payload"]["aggregate"])
        self.assertEqual(len(captured["payload"]["tasks"]), 2)


if __name__ == "__main__":
    unittest.main()
