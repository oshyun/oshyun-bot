"""test_ws_and_runtime_state.py — WebSocket 핸들러·SSE·실시간 런타임 상태 안전성 회귀 테스트."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import WSMsgType

from bot.web import runtime_state, ws as web_ws


class _FakeWsMsg:
    def __init__(self, payload: Any, *, msg_type: WSMsgType = WSMsgType.TEXT):
        self.type = msg_type
        self.data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)


class _FakeWebSocket:
    def __init__(self, messages: list[Any]):
        self._msgs = [
            m if isinstance(m, _FakeWsMsg) else _FakeWsMsg(m)
            for m in messages
        ]
        self.closed = False
        self.close_code = 1000
        self.sent: list[dict[str, Any]] = []
        self.close_calls: list[tuple[Any, Any]] = []

    async def prepare(self, request: Any) -> None:
        return None

    async def send_str(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
        self.close_calls.append((code, message))
        self.closed = True
        self.close_code = code

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._msgs:
            raise StopAsyncIteration
        return self._msgs.pop(0)


class TestWsCancelQueuedHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.room_id = "room-ws-cancel-test"
        self._cleanup_room()

    def tearDown(self) -> None:
        self._cleanup_room()

    def _cleanup_room(self) -> None:
        runtime_state._room_queues.pop(self.room_id, None)
        runtime_state._room_live_snapshots.pop(self.room_id, None)
        runtime_state._active_agent_pids.pop(self.room_id, None)
        runtime_state._active_watch_tasks.pop(self.room_id, None)
        runtime_state._user_cancelled_rooms.discard(self.room_id)

    async def test_cancel_queued_by_user_msg_id_string_matches_int_item(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        fut1 = asyncio.get_running_loop().create_future()
        fut2 = asyncio.get_running_loop().create_future()
        q.put_nowait({"user_msg_id": 42, "client_msg_id": "c-42", "user_text": "첫 질문", "result_future": fut1})
        q.put_nowait({"user_msg_id": 43, "client_msg_id": "c-43", "user_text": "둘째 질문", "result_future": fut2})
        runtime_state._room_queues[self.room_id] = q

        bcast = AsyncMock()
        cancel_run = MagicMock()
        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "userMsgId": "42"},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )

        self.assertTrue(fut1.done())
        self.assertFalse(fut2.done())
        self.assertEqual(q.qsize(), 1)
        remaining = q.get_nowait()
        self.assertEqual(remaining["user_msg_id"], 43)
        cancel_run.assert_not_called()
        payload = bcast.await_args.args[0]
        self.assertEqual(payload["removedCount"], 1)
        self.assertEqual(payload["cancelledClientMsgIds"], ["c-42"])

    async def test_cancel_queued_explicit_user_id_already_active_does_not_pop_unrelated_queued_item(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        fut_next = asyncio.get_running_loop().create_future()
        q.put_nowait({
            "user_msg_id": 200,
            "client_msg_id": "c-200",
            "user_text": "뒤에 대기 중인 질문",
            "result_future": fut_next,
        })
        runtime_state._room_queues[self.room_id] = q
        runtime_state._room_live_snapshots[self.room_id] = {
            "roomId": self.room_id,
            "jobId": "job-100",
            "userMsgId": 100,
            "userText": "막 실행 시작된 질문",
        }

        bcast = AsyncMock()
        cancel_run = MagicMock()
        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "userMsgId": "100"},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )

        # 무관한 후속 대기 항목(userMsgId=200)은 보존되어야 한다
        self.assertFalse(fut_next.done())
        self.assertEqual(q.qsize(), 1)
        # 이미 실행 단계로 넘어간 userMsgId=100 의 활성 실행이 폴백 취소되어야 한다
        cancel_run.assert_called_once_with(self.room_id)
        events = [call.args[0] for call in bcast.await_args_list]
        self.assertEqual([e["type"] for e in events], ["cancelled", "queued_cancelled"])
        self.assertEqual(events[0]["jobId"], "job-100")
        self.assertEqual(events[1]["removedCount"], 0)
        self.assertEqual(events[1]["queueSize"], 1)
        self.assertTrue(events[1]["fallbackActiveCancelled"])

    async def test_cancel_queued_explicit_text_already_active_does_not_pop_other_item(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        fut_other = asyncio.get_running_loop().create_future()
        q.put_nowait({"user_text": "다른 대기 질문", "result_future": fut_other})
        runtime_state._room_queues[self.room_id] = q
        runtime_state._room_live_snapshots[self.room_id] = {
            "roomId": self.room_id,
            "jobId": "job-text-1",
            "userText": "  실행 중 질문  ",
        }

        bcast = AsyncMock()
        cancel_run = MagicMock()
        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "text": "실행 중 질문"},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )

        self.assertFalse(fut_other.done())
        self.assertEqual(q.qsize(), 1)
        cancel_run.assert_called_once_with(self.room_id)
        self.assertTrue(bcast.await_args_list[-1].args[0]["fallbackActiveCancelled"])

    async def test_cancel_queued_rejects_bool_and_negative_queue_index(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        q.put_nowait({"user_text": "항목 0"})
        q.put_nowait({"user_text": "항목 1"})
        runtime_state._room_queues[self.room_id] = q

        bcast = AsyncMock()
        cancel_run = MagicMock()
        # queueIndex=True 는 정수로 오인되어 인덱스 1 을 지우면 안 되며, 타깃 미지정 폴백으로만 동작해야 한다
        # text/clientMsgId 없이 queueIndex=-1 도 무효 인덱스로 정규화된다
        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "text": "존재하지 않는 질문", "queueIndex": True},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )
        self.assertEqual(q.qsize(), 2)
        cancel_run.assert_not_called()

        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "queueIndex": -1, "userMsgId": True},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )
        # 모든 타깃이 무효(None)이므로 기존 무타깃 꼬리 팝 폴백 동작
        self.assertEqual(q.qsize(), 1)
        self.assertEqual(q.get_nowait()["user_text"], "항목 0")

    async def test_cancel_queued_clear_all_on_idle_room_does_not_emit_phantom_cancel(self) -> None:
        runtime_state._room_queues[self.room_id] = asyncio.Queue()
        bcast = AsyncMock()
        cancel_run = MagicMock()

        await web_ws._handle_ws_cancel_queued(
            {"type": "cancel_queued", "roomId": self.room_id, "clearAll": True},
            cancel_run_fn=cancel_run,
            broadcast_fn=bcast,
        )

        cancel_run.assert_not_called()
        bcast.assert_awaited_once()
        payload = bcast.await_args.args[0]
        self.assertEqual(payload["type"], "queued_cancelled")
        self.assertEqual(payload["removedCount"], 0)
        self.assertFalse(payload["fallbackActiveCancelled"])

    async def test_cancel_queued_slot_cleanup_error_does_not_abort_cancellation(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        fut = asyncio.get_running_loop().create_future()
        q.put_nowait({
            "client_msg_id": "c-slot-err",
            "task_id": "mt-slot-err",
            "user_text": "슬롯 정리 실패 테스트",
            "result_future": fut,
        })
        runtime_state._room_queues[self.room_id] = q
        bcast = AsyncMock()

        with patch("bot.web.agent_reporting.cancel_slot_message_for_task", side_effect=RuntimeError("db boom")):
            await web_ws._handle_ws_cancel_queued(
                {"type": "cancel_queued", "roomId": self.room_id, "clientMsgId": "c-slot-err"},
                cancel_run_fn=MagicMock(),
                broadcast_fn=bcast,
            )

        self.assertTrue(fut.done())
        self.assertEqual(q.qsize(), 0)
        self.assertEqual(bcast.await_args.args[0]["removedCount"], 1)


class TestWsNewSessionAndDeleteHardening(unittest.IsolatedAsyncioTestCase):
    async def test_new_session_invalid_memory_mode_preserves_target_orchestrator_room(self) -> None:
        calls: list[dict[str, Any]] = []

        async def fake_reset(*, target_room_id: str = "__core__", memory_mode: str = "keep", clear_done_tasks: bool = False):
            calls.append({
                "target_room_id": target_room_id,
                "memory_mode": memory_mode,
                "clear_done_tasks": clear_done_tasks,
            })
            if memory_mode not in ("cascade", "clear", "keep"):
                raise ValueError(f"invalid mode: {memory_mode}")

        with patch("bot.web.runtime_state._get_mod_attr", side_effect=lambda name, default=None: fake_reset if name == "reset_core_orchestrator_state" else default):
            await web_ws._handle_ws_new_session(
                {
                    "type": "new_session",
                    "roomId": "__expert_coding__",
                    "memoryMode": "bogus_mode",
                    "clearDoneTasks": True,
                },
                cancel_run_fn=MagicMock(),
                clear_session_fn=MagicMock(),
                get_session_fn=MagicMock(),
                broadcast_fn=AsyncMock(),
                build_status_fn=None,
                vault_log_fn=MagicMock(),
            )

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["target_room_id"], "__expert_coding__")
        self.assertEqual(calls[0]["memory_mode"], "bogus_mode")
        # ValueError 폴백 시에도 __core__ 로 바뀌지 않고 __expert_coding__ 을 유지해야 한다
        self.assertEqual(calls[1]["target_room_id"], "__expert_coding__")
        self.assertEqual(calls[1]["memory_mode"], "cascade")
        self.assertTrue(calls[1]["clear_done_tasks"])

    async def test_new_session_legacy_reset_signature_fallback_on_type_error(self) -> None:
        calls: list[dict[str, Any]] = []

        async def legacy_reset(*, memory_mode: str = "keep", clear_done_tasks: bool = False):
            calls.append({"memory_mode": memory_mode, "clear_done_tasks": clear_done_tasks})
            if memory_mode not in ("cascade", "clear", "keep"):
                raise ValueError("bad mode")

        with patch("bot.web.runtime_state._get_mod_attr", side_effect=lambda name, default=None: legacy_reset if name == "reset_core_orchestrator_state" else default):
            await web_ws._handle_ws_new_session(
                {"type": "reset", "roomId": "__core__", "memoryMode": "invalid"},
                cancel_run_fn=MagicMock(),
                clear_session_fn=MagicMock(),
                get_session_fn=MagicMock(),
                broadcast_fn=AsyncMock(),
                build_status_fn=None,
                vault_log_fn=MagicMock(),
            )

        self.assertEqual(
            calls,
            [
                {"memory_mode": "invalid", "clear_done_tasks": False},
                {"memory_mode": "cascade", "clear_done_tasks": False},
            ],
        )

    async def test_delete_message_rejects_boolean_message_id(self) -> None:
        sent: list[dict[str, Any]] = []

        async def send_safe(msg: dict[str, Any]) -> None:
            sent.append(msg)

        with patch("bot.web.rooms.delete_room_messages_and_context", new_callable=AsyncMock) as mock_del:
            await web_ws._handle_ws_delete_message(
                {"type": "delete_message", "roomId": "room-1", "messageId": True},
                send_json_safe=send_safe,
            )

        mock_del.assert_not_awaited()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["type"], "error")
        self.assertIn("messageId", sent[0]["message"])


class TestWsChatDedupAndIsolationHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._orig_last = dict(runtime_state._last_chat_requests)
        runtime_state._last_chat_requests.clear()
        runtime_state._active_watch_tasks.pop("__core__", None)
        runtime_state._room_queues.pop("__core__", None)

    def tearDown(self) -> None:
        runtime_state._last_chat_requests.clear()
        runtime_state._last_chat_requests.update(self._orig_last)
        t = runtime_state._active_watch_tasks.pop("__core__", None)
        if t is not None and not t.done():
            t.cancel()
        runtime_state._room_queues.pop("__core__", None)

    async def test_routed_subrooms_same_text_not_falsely_deduplicated(self) -> None:
        busy_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks["__core__"] = busy_task
        enqueue_mock = AsyncMock()
        sent: list[dict[str, Any]] = []

        async def send_safe(msg: dict[str, Any]) -> None:
            sent.append(msg)

        try:
            with patch("bot.core.chat_db.get_room", side_effect=lambda rid: {"id": rid, "title": f"방-{rid}"}):
                await web_ws._handle_ws_chat(
                    {"type": "chat", "roomId": "room-sub-A", "text": "진행해줘"},
                    send_json_safe=send_safe,
                    enqueue_turn_fn=enqueue_mock,
                )
                await web_ws._handle_ws_chat(
                    {"type": "chat", "roomId": "room-sub-B", "text": "진행해줘"},
                    send_json_safe=send_safe,
                    enqueue_turn_fn=enqueue_mock,
                )
                # 같은 방(room-sub-B)에서 동일 텍스트 즉시 재전송은 중복 차단되어야 한다
                await web_ws._handle_ws_chat(
                    {"type": "chat", "roomId": "room-sub-B", "text": "진행해줘"},
                    send_json_safe=send_safe,
                    enqueue_turn_fn=enqueue_mock,
                )
        finally:
            busy_task.cancel()
            try:
                await busy_task
            except asyncio.CancelledError:
                pass

        self.assertEqual(enqueue_mock.await_count, 2)
        self.assertEqual(enqueue_mock.await_args_list[0].kwargs["reply_to_child_room_id"], "room-sub-A")
        self.assertEqual(enqueue_mock.await_args_list[1].kwargs["reply_to_child_room_id"], "room-sub-B")

    async def test_enqueue_failure_does_not_poison_dedup_cache(self) -> None:
        busy_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks["__core__"] = busy_task
        enqueue_mock = AsyncMock(side_effect=[RuntimeError("transient error"), None])
        sent: list[dict[str, Any]] = []

        async def send_safe(msg: dict[str, Any]) -> None:
            sent.append(msg)

        try:
            await web_ws._handle_ws_chat(
                {"type": "chat", "roomId": "__core__", "text": "다시 시도할 질문"},
                send_json_safe=send_safe,
                enqueue_turn_fn=enqueue_mock,
            )
            await web_ws._handle_ws_chat(
                {"type": "chat", "roomId": "__core__", "text": "다시 시도할 질문"},
                send_json_safe=send_safe,
                enqueue_turn_fn=enqueue_mock,
            )
        finally:
            busy_task.cancel()
            try:
                await busy_task
            except asyncio.CancelledError:
                pass

        self.assertEqual(enqueue_mock.await_count, 2)
        self.assertTrue(any(m.get("type") == "error" for m in sent))

    async def test_legacy_wallclock_two_tuple_does_not_trigger_negative_elapsed_dedup(self) -> None:
        busy_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks["__core__"] = busy_task
        # time.time() 기반 레거시 2-튜플(> time.monotonic())이 들어가 있어도 음수 경과로 오차단되면 안 된다
        runtime_state._last_chat_requests["__core__"] = ("계속해", time.time() - 5.0)
        enqueue_mock = AsyncMock()
        try:
            await web_ws._handle_ws_chat(
                {"type": "chat", "roomId": "__core__", "text": "계속해"},
                send_json_safe=AsyncMock(),
                enqueue_turn_fn=enqueue_mock,
            )
        finally:
            busy_task.cancel()
            try:
                await busy_task
            except asyncio.CancelledError:
                pass
        enqueue_mock.assert_awaited_once()

    async def test_non_string_text_falls_back_to_prompt_and_ignores_invalid_payload(self) -> None:
        enqueue_mock = AsyncMock()
        await web_ws._handle_ws_chat(
            {"type": "chat", "roomId": "__core__", "text": {"unexpected": 1}, "prompt": "정상 프롬프트"},
            send_json_safe=AsyncMock(),
            enqueue_turn_fn=enqueue_mock,
        )
        enqueue_mock.assert_awaited_once()
        self.assertEqual(enqueue_mock.await_args.kwargs["user_text"], "정상 프롬프트")

        enqueue_mock.reset_mock()
        await web_ws._handle_ws_chat(
            {"type": "chat", "roomId": "__core__", "text": {"unexpected": 1}},
            send_json_safe=AsyncMock(),
            enqueue_turn_fn=enqueue_mock,
        )
        enqueue_mock.assert_not_awaited()

    async def test_handle_websocket_isolates_handler_exception_and_keeps_connection_alive(self) -> None:
        fake_ws = _FakeWebSocket([
            {"type": "delete_message", "roomId": "room-err", "messageId": 1},
            {"type": "ping"},
        ])
        mock_req = MagicMock()

        with (
            patch("aiohttp.web.WebSocketResponse", return_value=fake_ws),
            patch("bot.web.auth._get_client_ip", return_value="127.0.0.1"),
            patch("bot.web.runtime_state._get_mod_attr", side_effect=lambda name, default=None: default),
            patch("bot.web.rooms.delete_room_messages_and_context", side_effect=RuntimeError("unexpected db error")),
        ):
            await web_ws.handle_websocket(mock_req)

        types = [m.get("type") for m in fake_ws.sent]
        self.assertIn("error", types)
        self.assertIn("pong", types)


class TestSseHardening(unittest.IsolatedAsyncioTestCase):
    async def test_handle_stream_sse_sanitizes_event_name_and_ignores_bool_seq(self) -> None:
        chunks: list[str] = []

        class _FakeStreamResponse:
            def __init__(self, **kwargs: Any) -> None:
                self.kwargs = kwargs

            async def prepare(self, request: Any) -> None:
                return None

            async def write(self, data: bytes) -> None:
                chunks.append(data.decode("utf-8"))
                if len(chunks) >= 2:
                    raise ConnectionResetError("done")

            async def write_eof(self) -> None:
                return None

        req = MagicMock()
        req.match_info = {}
        req.query = {}

        orig_register = runtime_state.register_sse_subscriber

        def _register_and_preload(room_filter: Any = None, **kwargs: Any):
            entry = orig_register(room_filter, **kwargs)
            q, _ = entry
            q.put_nowait({"type": "stream_delta\r\ndata: injected", "roomId": "r1", "seq": True, "delta": "hi"})
            return entry

        with (
            patch("bot.web.ws.web.StreamResponse", _FakeStreamResponse),
            patch.object(runtime_state, "build_active_runs_payload", return_value=[]),
            patch.object(runtime_state, "register_sse_subscriber", side_effect=_register_and_preload),
        ):
            await web_ws.handle_stream_sse(req)

        self.assertGreaterEqual(len(chunks), 2)
        second_frame = chunks[1]
        self.assertNotIn("id: 1\n", second_frame)
        self.assertIn("event: stream_delta data: injected\n", second_frame)
        self.assertEqual(second_frame.count("\ndata: "), 1)


class TestRuntimeStateHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.room_id = "room-rt-hardening"
        self._cleanup()

    def tearDown(self) -> None:
        self._cleanup()

    def _cleanup(self) -> None:
        runtime_state._room_queues.pop(self.room_id, None)
        runtime_state._room_live_snapshots.pop(self.room_id, None)
        runtime_state._room_live_feeds.pop(self.room_id, None)
        runtime_state._active_agent_pids.pop(self.room_id, None)
        runtime_state._active_watch_tasks.pop(self.room_id, None)

    def test_serialize_live_run_entry_includes_attachment_only_queued_items_with_dense_pos(self) -> None:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        q.put_nowait({"user_text": "", "attached_files": ["/tmp/photo1.png"], "client_msg_id": "c-img-1"})
        q.put_nowait({"user_text": "   ", "attachments": [{"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}], "client_msg_id": "c-img-2"})
        q.put_nowait({"user_text": "텍스트 질문", "client_msg_id": "c-txt-3"})
        q.put_nowait({"user_text": "", "attached_files": []})  # 빈 항목은 무시
        runtime_state._room_queues[self.room_id] = q

        entry = runtime_state._serialize_live_run_entry(self.room_id)
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["queueCount"], 3)
        queued = entry["queuedMessages"]
        self.assertEqual([m["queuePos"] for m in queued], [1, 2, 3])
        self.assertEqual(queued[0]["text"], "[첨부 파일]")
        self.assertEqual(queued[1]["text"], "[첨부 파일 2개]")
        self.assertEqual(queued[2]["text"], "텍스트 질문")

    def test_serialize_live_run_entry_survives_malformed_timestamps(self) -> None:
        for bad_start, bad_ms in (
            ("not-a-float", "not-an-int"),
            (float("inf"), float("nan")),
        ):
            runtime_state._room_live_snapshots[self.room_id] = {
                "roomId": self.room_id,
                "jobId": "job-corrupt-ts",
                "startTimestamp": bad_start,
                "startedAt": bad_ms,
                "feed": "진행 중",
            }
            runs = runtime_state.build_active_runs_payload()
            matched = [r for r in runs if r["roomId"] == self.room_id]
            self.assertEqual(len(matched), 1)
            self.assertIsInstance(matched[0]["startedAt"], int)
            self.assertGreaterEqual(matched[0]["elapsedSeconds"], 0)

    def test_mark_job_cancelled_bounds_size_in_place(self) -> None:
        orig_dict_id = id(runtime_state._cancelled_jobs)
        snapshot = dict(runtime_state._cancelled_jobs)
        runtime_state._cancelled_jobs.clear()
        try:
            total = runtime_state._CANCELLED_JOBS_MAXSIZE + 25
            for i in range(total):
                runtime_state.mark_job_cancelled(f"job-bound-{i}", "user_cancel")
            self.assertEqual(id(runtime_state._cancelled_jobs), orig_dict_id)
            self.assertEqual(len(runtime_state._cancelled_jobs), runtime_state._CANCELLED_JOBS_MAXSIZE)
            self.assertNotIn("job-bound-0", runtime_state._cancelled_jobs)
            self.assertIn(f"job-bound-{total - 1}", runtime_state._cancelled_jobs)
        finally:
            runtime_state._cancelled_jobs.clear()
            runtime_state._cancelled_jobs.update(snapshot)

    async def test_broadcast_ws_json_closes_evicted_slow_client_on_queue_full(self) -> None:
        gate = asyncio.Event()

        class _SlowWs:
            def __init__(self) -> None:
                self.closed = False
                self.close_calls: list[tuple[int, bytes]] = []

            async def send_str(self, data: str) -> None:
                await gate.wait()

            async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
                self.close_calls.append((code, message))
                self.closed = True

        slow_ws = _SlowWs()
        runtime_state._connected_websockets.add(slow_ws)  # type: ignore[arg-type]
        try:
            with patch.object(runtime_state, "_WS_SEND_QUEUE_MAXSIZE", 1), patch("bot.web.push.schedule_push_for_ws_payload"):
                # 1건은 라이터가 꺼내 send_str에서 대기, 2건째는 큐(maxsize=1)에 적재, 3건째에서 QueueFull 퇴출
                await runtime_state.broadcast_ws_json({"type": "progress", "roomId": "r1", "n": 1})
                await runtime_state.broadcast_ws_json({"type": "progress", "roomId": "r1", "n": 2})
                await runtime_state.broadcast_ws_json({"type": "progress", "roomId": "r1", "n": 3})
                await asyncio.sleep(0.02)

            self.assertNotIn(slow_ws, runtime_state._connected_websockets)
            self.assertTrue(slow_ws.closed)
            self.assertEqual(slow_ws.close_calls, [(1013, b"slow consumer")])
        finally:
            gate.set()
            runtime_state.unregister_websocket(slow_ws)

    async def test_ws_writer_loop_closes_socket_on_send_failure(self) -> None:
        class _FailingWs:
            def __init__(self) -> None:
                self.closed = False
                self.close_calls: list[tuple[int, bytes]] = []

            async def send_str(self, data: str) -> None:
                raise ConnectionResetError("broken pipe")

            async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
                self.close_calls.append((code, message))
                self.closed = True

        bad_ws = _FailingWs()
        runtime_state._connected_websockets.add(bad_ws)  # type: ignore[arg-type]
        try:
            with patch("bot.web.push.schedule_push_for_ws_payload"):
                await runtime_state.broadcast_ws_json({"type": "progress", "roomId": "r1"})
                await asyncio.sleep(0.02)

            self.assertNotIn(bad_ws, runtime_state._connected_websockets)
            self.assertTrue(bad_ws.closed)
            self.assertEqual(bad_ws.close_calls, [(1011, b"send failed")])
        finally:
            runtime_state.unregister_websocket(bad_ws)

    def test_is_dev_task_room_nested_hierarchy_cycle_and_error_resilience(self) -> None:
        fake_db = MagicMock()
        fake_db.get_room.side_effect = lambda rid: {
            "room-leaf": {"parentAgentId": "agent-mid"},
            "room-cycle-a": {"parentAgentId": "room-cycle-b"},
            "room-cycle-b": {"parentAgentId": "room-cycle-a"},
        }.get(rid)
        fake_cfg = lambda aid: {"parentAgentId": runtime_state.EXPERT_CODING_ROOM_ID} if aid == "agent-mid" else None

        with (
            patch("bot.core.chat_db.get_room", side_effect=fake_db.get_room),
            patch("bot.core.agent_configs.get_agent_config", side_effect=fake_cfg),
        ):
            self.assertTrue(runtime_state.is_dev_task_room("room-leaf"))
            self.assertFalse(runtime_state.is_dev_task_room("room-cycle-a"))

        with (
            patch("bot.core.chat_db.get_room", side_effect=RuntimeError("db down")),
            patch("bot.core.agent_configs.get_agent_config", side_effect=RuntimeError("cfg down")),
        ):
            self.assertFalse(runtime_state.is_dev_task_room("room-err"))
            self.assertTrue(runtime_state.is_dev_task_room(runtime_state.EXPERT_CODING_ROOM_ID))


if __name__ == "__main__":
    unittest.main()
