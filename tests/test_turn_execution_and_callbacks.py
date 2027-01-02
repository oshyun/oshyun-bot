"""턴 실행 자동 재시도·콜백 롤백·바이패스 보고 엣지케이스 단위 및 회귀 테스트."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.orchestrator_api as orchestrator_api
import bot.web.orchestrator_events_api as orchestrator_events_api
import bot.web.orchestrator_state as orchestrator_state
import bot.web.runtime_state as runtime_state
import bot.web.turn_execution as turn_execution


def _make_db_proxy(db_path: str):
    class _DbProxy:
        def __getattr__(self, name: str):
            fn = getattr(chat_db, name)
            if callable(fn):
                sig = inspect.signature(fn)
                if "db_path" in sig.parameters:
                    def _wrapped(*args, **kwargs):
                        kwargs.setdefault("db_path", db_path)
                        return fn(*args, **kwargs)
                    return _wrapped
            return fn

    proxy = _DbProxy()
    proxy.db_path = db_path
    return proxy


class TestTurnExecutionRetriesAndLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "chat.db")
        chat_db.init_db(self.db_path)
        self.proxy = _make_db_proxy(self.db_path)

    def tearDown(self) -> None:
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_live_feeds.clear()
        runtime_state._room_session_ids.clear()
        runtime_state._user_cancelled_rooms.clear()
        runtime_state._steered_rooms.clear()
        runtime_state._cancelled_jobs.clear()
        self._tmpdir.cleanup()

    async def test_empty_response_retry_updates_elapsed_seconds_and_syncs_new_session(self) -> None:
        """빈 응답 자동 재시도 후 elapsedSeconds에 재시도 시간이 반영되고 신규 session_id도 전역 동기화된다."""
        chat_db.get_or_create_room("room-empty", title="빈응답재시도", db_path=self.db_path)
        spawn_n = 0

        def _fake_spawn(prompt, sid, **kwargs):
            nonlocal spawn_n
            spawn_n += 1
            return MagicMock(pid=3000 + spawn_n)

        watch_n = 0
        clock = {"now": 1000.0}

        async def _fake_watch(out_file, **kwargs):
            nonlocal watch_n
            watch_n += 1
            if watch_n == 1:
                clock["now"] = 1003.0
                return {"result": "", "session_id": "sid-initial", "interrupted": False}
            clock["now"] = 1018.0
            return {"result": "재시도 복구 응답", "session_id": "sid-retried", "interrupted": False}

        set_session_mock = MagicMock(_mock_name="set_session")
        update_activity_mock = MagicMock()
        set_workdir_mock = MagicMock(_mock_name="set_session_workdir")
        broadcast_mock = AsyncMock()

        def _mod_attr(name: str, default=None):
            return {
                "chat_db": self.proxy,
                "spawn_agent": _fake_spawn,
                "watch_agent": _fake_watch,
                "broadcast_ws_json": broadcast_mock,
                "vault_log": MagicMock(),
                "get_session": lambda ns="": "sid-initial",
                "set_session": set_session_mock,
                "update_last_activity": update_activity_mock,
                "set_session_workdir": set_workdir_mock,
            }.get(name, default)

        with (
            patch.object(turn_execution, "JOBS_DIR", self._tmpdir.name),
            patch.object(turn_execution, "_get_mod_attr", side_effect=_mod_attr),
            patch.object(turn_execution, "_save_web_job"),
            patch.object(turn_execution, "_remove_web_job"),
            patch.object(turn_execution, "_run_stream_tail_loop", AsyncMock()),
            patch.object(turn_execution, "_finalize_orchestrator_completion", AsyncMock()),
            patch.object(turn_execution, "schedule_agy_quota_refresh_debounced"),
            patch.object(turn_execution.time, "time", side_effect=lambda: clock["now"]),
        ):
            res = await turn_execution.execute_chat_turn(
                room_id="room-empty",
                user_text="질문",
                is_voice_mode=False,
                client_session_id="sid-initial",
                channel="web",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["reply"], "재시도 복구 응답")
        self.assertEqual(res["sessionId"], "sid-retried")
        # 초기 3초가 아니라 재시도 완료 시각(1018 - 1000 = 18초)이 반영되어야 함
        self.assertEqual(res["elapsedSeconds"], 18)
        self.assertEqual(runtime_state._room_session_ids.get("room-empty"), "sid-retried")
        set_session_mock.assert_any_call("sid-retried", ns="")
        self.assertGreaterEqual(update_activity_mock.call_count, 2)
        self.assertGreaterEqual(set_workdir_mock.call_count, 2)

    async def test_quota_fallback_retry_updates_live_snapshot_model_and_task_feed(self) -> None:
        """쿼터 소진 모델 전환 재시도 시 live_snapshot.model, _room_live_feeds, master_tasks 피드가 갱신된다."""
        chat_db.get_or_create_room("room-quota", title="쿼터폴백", db_path=self.db_path)
        chat_db.update_room("room-quota", model="gemini-4-neon", db_path=self.db_path)

        observed_snapshot_model: list[str | None] = []
        observed_live_feed: list[str | None] = []
        spawn_models: list[str | None] = []

        def _fake_spawn(prompt, sid, **kwargs):
            spawn_models.append(kwargs.get("model"))
            return MagicMock(pid=4000 + len(spawn_models))

        watch_n = 0

        async def _fake_watch(out_file, **kwargs):
            nonlocal watch_n
            watch_n += 1
            if watch_n == 1:
                return {"result": "429 quota exceeded", "session_id": "sid-q1"}
            observed_snapshot_model.append((runtime_state._room_live_snapshots.get("room-quota") or {}).get("model"))
            observed_live_feed.append(runtime_state._room_live_feeds.get("room-quota"))
            return {"result": "기본 모델 전환 성공", "session_id": "sid-q1"}

        broadcast_mock = AsyncMock()
        set_model_mock = MagicMock()
        update_task_mock = MagicMock()

        def _mod_attr(name: str, default=None):
            return {
                "chat_db": self.proxy,
                "spawn_agent": _fake_spawn,
                "watch_agent": _fake_watch,
                "broadcast_ws_json": broadcast_mock,
                "vault_log": MagicMock(),
                "get_engine": lambda: "agy",
                "get_model": lambda: "gemini-4-neon",
                "set_model": set_model_mock,
                "is_quota_exhausted_error": lambda txt: "quota exceeded" in (txt or ""),
            }.get(name, default)

        with (
            patch.object(turn_execution, "JOBS_DIR", self._tmpdir.name),
            patch.object(turn_execution, "_get_mod_attr", side_effect=_mod_attr),
            patch.object(turn_execution, "_save_web_job"),
            patch.object(turn_execution, "_remove_web_job"),
            patch.object(turn_execution, "_run_stream_tail_loop", AsyncMock()),
            patch.object(turn_execution, "_finalize_orchestrator_completion", AsyncMock()),
            patch.object(turn_execution, "schedule_agy_quota_refresh_debounced"),
            patch.object(turn_execution.master_tasks, "update_task", update_task_mock),
        ):
            res = await turn_execution.execute_chat_turn(
                room_id="room-quota",
                user_text="작업해줘",
                is_voice_mode=False,
                model="gemini-4-neon",
                task_id="mt-quota-1",
                channel="web",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["reply"], "기본 모델 전환 성공")
        self.assertEqual(spawn_models, ["gemini-4-neon", turn_execution.AGY_DEFAULT_MODEL])
        self.assertEqual(observed_snapshot_model, [turn_execution.AGY_DEFAULT_MODEL])
        self.assertTrue(observed_live_feed and observed_live_feed[0])
        set_model_mock.assert_called_once_with(turn_execution.AGY_DEFAULT_MODEL)
        # master_tasks.update_task 가 재시도 피드와 stepCount=0 으로 호출되었는지 검증
        retry_task_calls = [
            c for c in update_task_mock.call_args_list
            if c.args == ("mt-quota-1",) and c.kwargs.get("stepCount") == 0
        ]
        self.assertEqual(len(retry_task_calls), 1)
        progress_with_tid = [
            c.args[0] for c in broadcast_mock.call_args_list
            if isinstance(c.args[0], dict) and c.args[0].get("type") == "progress" and c.args[0].get("taskId") == "mt-quota-1"
        ]
        self.assertGreaterEqual(len(progress_with_tid), 1)

    async def test_spawn_failure_records_error_and_invokes_on_complete(self) -> None:
        """spawn_agent 기동 실패 시 DB·WS·on_complete 실패 훅이 일관되게 호출된다."""
        chat_db.get_or_create_room("room-fail", title="스폰실패", db_path=self.db_path)
        broadcast_mock = AsyncMock()
        on_complete_events: list[dict] = []

        def _mod_attr(name: str, default=None):
            return {
                "chat_db": self.proxy,
                "spawn_agent": MagicMock(side_effect=RuntimeError("binary missing")),
                "broadcast_ws_json": broadcast_mock,
                "vault_log": MagicMock(),
            }.get(name, default)

        with (
            patch.object(turn_execution, "JOBS_DIR", self._tmpdir.name),
            patch.object(turn_execution, "_get_mod_attr", side_effect=_mod_attr),
            patch.object(turn_execution, "_save_web_job"),
            patch.object(turn_execution, "_remove_web_job") as remove_job_mock,
        ):
            res = await turn_execution.execute_chat_turn(
                room_id="room-fail",
                user_text="실행",
                is_voice_mode=False,
                on_complete=lambda ev: on_complete_events.append(ev),
            )

        self.assertFalse(res["ok"])
        self.assertIn("binary missing", res["error"])
        remove_job_mock.assert_called_once()
        self.assertEqual(len(on_complete_events), 1)
        self.assertFalse(on_complete_events[0]["ok"])
        self.assertEqual(on_complete_events[0]["status"], "failed")
        err_events = [
            c.args[0] for c in broadcast_mock.call_args_list
            if isinstance(c.args[0], dict) and c.args[0].get("type") == "error"
        ]
        self.assertEqual(len(err_events), 1)
        msgs = chat_db.get_messages("room-fail", db_path=self.db_path)
        self.assertIn("에이전트 기동 실패", msgs[-1]["text"])

    async def test_stale_session_triggers_clear_and_fresh_session_retry(self) -> None:
        """세션 만료 오류 응답 시 clear_session 후 session_id=None으로 자동 재시도한다."""
        chat_db.get_or_create_room("room-stale", title="세션만료", db_path=self.db_path)
        spawn_sids: list[str | None] = []

        def _fake_spawn(prompt, sid, **kwargs):
            spawn_sids.append(sid)
            return MagicMock(pid=5000 + len(spawn_sids))

        watch_n = 0

        async def _fake_watch(out_file, **kwargs):
            nonlocal watch_n
            watch_n += 1
            if watch_n == 1:
                return {"result": "conversation not found", "session_id": "sid-old"}
            return {"result": "새 세션 연결 성공", "session_id": "sid-fresh"}

        clear_mock = MagicMock(_mock_name="clear_session")

        def _mod_attr(name: str, default=None):
            return {
                "chat_db": self.proxy,
                "spawn_agent": _fake_spawn,
                "watch_agent": _fake_watch,
                "broadcast_ws_json": AsyncMock(),
                "vault_log": MagicMock(),
                "clear_session": clear_mock,
            }.get(name, default)

        with (
            patch.object(turn_execution, "JOBS_DIR", self._tmpdir.name),
            patch.object(turn_execution, "_get_mod_attr", side_effect=_mod_attr),
            patch.object(turn_execution, "_save_web_job"),
            patch.object(turn_execution, "_remove_web_job"),
            patch.object(turn_execution, "_run_stream_tail_loop", AsyncMock()),
            patch.object(turn_execution, "_finalize_orchestrator_completion", AsyncMock()),
            patch.object(turn_execution, "schedule_agy_quota_refresh_debounced"),
            patch.object(turn_execution, "is_session_stale_error", side_effect=lambda t: "conversation not found" in (t or "")),
        ):
            res = await turn_execution.execute_chat_turn(
                room_id="room-stale",
                user_text="이어서 진행",
                is_voice_mode=False,
                client_session_id="sid-old",
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["reply"], "새 세션 연결 성공")
        self.assertEqual(res["sessionId"], "sid-fresh")
        self.assertEqual(spawn_sids, ["sid-old", None])
        clear_mock.assert_called_once()


class TestOrchestratorEventsCallbackAndReporting(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._tasks_file = os.path.join(self._tmp.name, "master_tasks.json")
        self._state_file = os.path.join(self._tmp.name, "master_state.json")
        self._p1 = patch.object(master_tasks, "MASTER_TASKS_FILE", self._tasks_file)
        self._p2 = patch.object(orchestrator_state, "MASTER_STATE_FILE", self._state_file)
        self._p1.start()
        self._p2.start()
        orchestrator_events_api._seen_task_event_keys.clear()

    def tearDown(self) -> None:
        orchestrator_events_api._seen_task_event_keys.clear()
        self._p1.stop()
        self._p2.stop()
        self._tmp.cleanup()

    async def test_task_events_callback_rolls_back_idempotency_and_claim_on_enqueue_failure(self) -> None:
        """enqueue_room_turn 일시 실패 시 멱등 키와 claim_report를 모두 롤백해 재시도가 정상 수락된다."""
        req = MagicMock()
        req.json = AsyncMock(return_value={
            "task_id": "wrap-rollback-1",
            "event_type": "COMPLETED",
            "attempt": 1,
            "verdict": "PASS",
            "summary": "작업 완료 요약",
        })
        enqueue_fail = AsyncMock(side_effect=RuntimeError("queue unavailable"))
        bcast_mock = AsyncMock()
        with (
            patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
                "enqueue_room_turn": enqueue_fail,
                "broadcast_ws_json": bcast_mock,
            }.get(name, default)),
            patch.object(orchestrator_events_api.master_memory, "add_memory"),
        ):
            with self.assertRaises(RuntimeError):
                await orchestrator_events_api.handle_task_events_callback(req)

        # 실패 직후 멱등 키가 해제되었는지 검증
        self.assertNotIn(("wrap-rollback-1", "COMPLETED", 1), orchestrator_events_api._seen_task_event_keys)

        # 동일 요청 재전송 시 duplicate로 차단되지 않고 정상 처리되어야 함
        enqueue_ok = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        with (
            patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
                "enqueue_room_turn": enqueue_ok,
                "broadcast_ws_json": bcast_mock,
            }.get(name, default)),
            patch.object(orchestrator_events_api.master_memory, "add_memory"),
        ):
            resp = await orchestrator_events_api.handle_task_events_callback(req)
        body = json.loads(resp.text)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "started")
        enqueue_ok.assert_awaited_once()

    async def test_task_events_callback_interim_and_validation(self) -> None:
        """필수 필드 누락 400 검증 및 INTERIM_REPORT_AND_RETRY 개입 불필요 시 enqueue 생략을 검증한다."""
        bad_req = MagicMock()
        bad_req.json = AsyncMock(return_value={"task_id": "", "event_type": ""})
        bad_resp = await orchestrator_events_api.handle_task_events_callback(bad_req)
        self.assertEqual(bad_resp.status, 400)

        interim_req = MagicMock()
        interim_req.json = AsyncMock(return_value={
            "task_id": "wrap-interim-1",
            "event_type": "INTERIM_REPORT_AND_RETRY",
            "attempt": 1,
            "verdict": "RETRY",
            "summary": "보강 시도 중",
            "requires_master_intervention": False,
        })
        enqueue_mock = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        bcast_mock = AsyncMock()
        with (
            patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
                "enqueue_room_turn": enqueue_mock,
                "broadcast_ws_json": bcast_mock,
            }.get(name, default)),
            patch.object(orchestrator_events_api.master_memory, "add_memory"),
        ):
            resp = await orchestrator_events_api.handle_task_events_callback(interim_req)
        body = json.loads(resp.text)
        self.assertEqual(body["status"], "recorded")
        enqueue_mock.assert_not_awaited()
        rec = master_tasks.get_task("wrap-interim-1")
        self.assertEqual(rec["status"], "running")
        self.assertIn("Attempt #2", rec["feed"])

    async def test_orchestrator_notify_rolls_back_claim_on_enqueue_failure(self) -> None:
        """handle_orchestrator_notify에서 enqueue 실패 시 claim_report를 해제해 재보고를 허용한다."""
        master_tasks.create_task(room_id="room-n1", instruction="작업", title="알림테스트", task_id="mt-n1")
        req = MagicMock()
        req.json = AsyncMock(return_value={
            "message": "작업 완료 보고",
            "taskId": "mt-n1",
            "roomId": "room-n1",
            "channel": "task_report",
        })
        with patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
            "enqueue_room_turn": AsyncMock(side_effect=RuntimeError("boom")),
            "broadcast_ws_json": AsyncMock(),
        }.get(name, default)):
            with self.assertRaises(RuntimeError):
                await orchestrator_events_api.handle_orchestrator_notify(req)

        # claim_report 가 롤백되어 다시 선점할 수 있어야 함
        self.assertTrue(master_tasks.claim_report("mt-n1"))

    def test_resolve_bypass_target_context_strips_raw_parent_whitespace(self) -> None:
        """방 레코드의 parentAgentId 앞뒤 공백이 있어도 agent_configs 조회가 정상 매칭된다."""
        fake_db = MagicMock()
        fake_db.get_room.return_value = {
            "id": "room-ws-parent",
            "title": "공백 테스트",
            "parentAgentId": "  __expert_coding__  ",
        }
        with patch.object(
            agent_reporting.agent_configs,
            "get_agent_config",
            side_effect=lambda aid: {"name": "봇개발 커스텀"} if aid == "__expert_coding__" else None,
        ):
            ctx = agent_reporting._resolve_bypass_target_context("room-ws-parent", None, {}, fake_db)
        self.assertEqual(ctx["target_parent_id"], "__expert_coding__")
        self.assertEqual(ctx["parent_label"], "봇개발 커스텀")
        self.assertEqual(ctx["subagent_name"], "봇개발 커스텀")


if __name__ == "__main__":
    unittest.main()
