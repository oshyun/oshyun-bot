"""Audit #49 백엔드 턴/큐/DB/복구/WS 결함 수정 검증 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.core.chat_db_messages as chat_db_messages
import bot.core.chat_db_rooms as chat_db_rooms
import bot.core.chat_db_schema as chat_db_schema
import bot.web.container_turn as container_turn
import bot.web.job_recovery as job_recovery
import bot.web.room_queue as room_queue
import bot.web.rooms_lifecycle as rooms_lifecycle
import bot.web.rooms_queries as rooms_queries
import bot.web.rooms_storage as rooms_storage
import bot.web.runtime_state as runtime_state
import bot.web.stream_watch as stream_watch
import bot.web.turn_execution as turn_execution


class TestAuditFixBackendCore(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "chat.db")
        chat_db.init_db(self.db_path)

    def tearDown(self) -> None:
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_live_feeds.clear()
        runtime_state._user_cancelled_rooms.clear()
        runtime_state._steered_rooms.clear()
        runtime_state._cancelled_jobs.clear()
        runtime_state._connected_websockets.clear()
        runtime_state._prune_stale_ws_writers()
        job_recovery._zombie_mono_tracker.clear()
        self._tmpdir.cleanup()

    # 1. cleanup_duplicate_rooms 반복 메시지 보존 + upsert_container init_db 미호출
    def test_01_cleanup_duplicate_rooms_preserves_repeated_messages_and_upsert_skips_init_db(self) -> None:
        chat_db.get_or_create_room("room-repeat", title="반복 테스트", db_path=self.db_path)
        chat_db.add_message("room-repeat", "user", "응", db_path=self.db_path)
        chat_db.add_message("room-repeat", "assistant", "알겠습니다", db_path=self.db_path)
        chat_db.add_message("room-repeat", "user", "응", db_path=self.db_path)
        chat_db.add_message("room-repeat", "user", "확인", db_path=self.db_path)
        chat_db.add_message("room-repeat", "user", "확인", db_path=self.db_path)

        chat_db_schema.cleanup_duplicate_rooms(db_path=self.db_path)
        msgs = chat_db.get_messages("room-repeat", db_path=self.db_path)
        self.assertEqual([m["text"] for m in msgs], ["응", "알겠습니다", "응", "확인", "확인"])

        with patch.object(chat_db_messages, "init_db") as mock_init:
            chat_db.upsert_container("grp-1", "turn", "room-repeat", "주제1", db_path=self.db_path)
            mock_init.assert_not_called()

    # 2. get_recent_messages 및 _recover_startup_placeholders 최신 N건 조회
    async def test_02_recent_messages_and_startup_placeholder_recovery(self) -> None:
        chat_db.get_or_create_room("room-many", title="많은 메시지", db_path=self.db_path)
        for i in range(1, 9):
            chat_db.add_message("room-many", "user", f"질문 {i}", db_path=self.db_path)
            chat_db.add_message("room-many", "assistant", f"답변 {i}", db_path=self.db_path)
        placeholder_id = chat_db.add_message("room-many", "assistant", "", db_path=self.db_path)

        recent = chat_db.get_recent_messages("room-many", limit=3, db_path=self.db_path)
        self.assertEqual(len(recent), 3)
        self.assertEqual(recent[-1]["id"], placeholder_id)

        import inspect
        class _DbProxy:
            def __getattr__(self, name: str):
                fn = getattr(chat_db, name)
                if callable(fn):
                    sig = inspect.signature(fn)
                    if "db_path" in sig.parameters:
                        def _wrapped(*args, **kwargs):
                            kwargs.setdefault("db_path", self.db_path)
                            return fn(*args, **kwargs)
                        return _wrapped
                return fn
        proxy = _DbProxy()
        proxy.db_path = self.db_path

        with patch.object(job_recovery, "_get_mod_attr", side_effect=lambda k, d=None: proxy if k == "chat_db" else d):
            fixed = await job_recovery._recover_startup_placeholders()

        self.assertGreaterEqual(fixed, 1)
        recovered = chat_db.get_message(placeholder_id, db_path=self.db_path)
        self.assertIn("서버 재시작", recovered["text"])

    # 3. job_id 스코프 취소/steer 플래그 & idle 취소 시 stale 플래그 미잔류 & stream_watch steer 처리
    async def test_03_job_scoped_cancel_and_steer_flags(self) -> None:
        # 활성 watch_task가 없을 때 cancel_active_run이 stale room 플래그를 남기지 않아야 함
        room_queue.cancel_active_run("room-idle")
        self.assertNotIn("room-idle", runtime_state._user_cancelled_rooms)
        self.assertFalse(runtime_state.is_job_user_cancelled("job-new", room_key="room-idle"))

        # 활성 watch_task가 있으면 해당 job_id에만 user_cancel 기록
        fut = asyncio.get_running_loop().create_future()
        dummy_task = asyncio.create_task(asyncio.sleep(10))
        runtime_state._active_watch_tasks["room-live"] = dummy_task
        runtime_state._room_live_snapshots["room-live"] = {"jobId": "job-old", "roomId": "room-live"}
        room_queue.cancel_active_run("room-live")
        self.assertTrue(runtime_state.is_job_user_cancelled("job-old", room_key="room-live"))
        self.assertFalse(runtime_state.is_job_user_cancelled("job-next", room_key="room-live"))
        self.assertEqual(runtime_state.consume_job_cancel_reason("job-old", room_key="room-live"), "user_cancel")
        try:
            await dummy_task
        except asyncio.CancelledError:
            pass
        self.assertFalse(fut.done())

        # _watch_and_finish_web_job에서 steer 중단 시 finalize_cancelled_watch_turn(is_steer_interrupt=True) 호출
        runtime_state.mark_job_cancelled("job-steer-1", "steer", room_key="room-reattach")
        finalize_mock = AsyncMock()
        remove_job_mock = MagicMock()
        async def _raise_cancel(*args, **kwargs):
            raise asyncio.CancelledError()

        with (
            patch.object(stream_watch, "_get_mod_attr", side_effect=lambda k, d=None: _raise_cancel if k == "watch_agent" else d),
            patch.object(stream_watch, "finalize_cancelled_watch_turn", finalize_mock),
            patch.object(stream_watch, "_remove_web_job", remove_job_mock),
            patch.object(stream_watch, "_run_stream_tail_loop", AsyncMock()),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await stream_watch._watch_and_finish_web_job(
                    "job-steer-1",
                    {"room_id": "room-reattach", "msg_id": 1, "out_file": "", "err_file": "", "pid": 999999},
                    [],
                )
        finalize_mock.assert_awaited_once()
        self.assertTrue(finalize_mock.call_args.kwargs["is_steer_interrupt"])
        self.assertIs(finalize_mock.call_args.kwargs["remove_job_fn"], remove_job_mock)
        self.assertIsNone(runtime_state.consume_job_cancel_reason("job-steer-1", room_key="room-reattach"))

    # 4. clear_room_live_runtime job_id 가드
    def test_04_clear_room_live_runtime_job_id_guard(self) -> None:
        runtime_state._room_live_snapshots["room-g"] = {"jobId": "job-2", "roomId": "room-g"}
        runtime_state._room_live_feeds["room-g"] = "새 턴 진행 중"
        runtime_state._active_agent_pids["room-g"] = 2222

        # 이전 job-1의 정리 호출이 새 job-2 스냅샷을 지우면 안 됨
        runtime_state.clear_room_live_runtime("room-g", job_id="job-1", pid=1111)
        self.assertIn("room-g", runtime_state._room_live_snapshots)
        self.assertEqual(runtime_state._room_live_snapshots["room-g"]["jobId"], "job-2")
        self.assertEqual(runtime_state._active_agent_pids.get("room-g"), 2222)

        # 일치하는 job-2의 정리 호출은 정상 제거
        runtime_state.clear_room_live_runtime("room-g", job_id="job-2", pid=2222)
        self.assertNotIn("room-g", runtime_state._room_live_snapshots)
        self.assertNotIn("room-g", runtime_state._active_agent_pids)

    # 5. _retry_turn 중 _active_watch_tasks 유지, web_jobs.json 갱신, 새 tail_task 가동
    async def test_05_retry_turn_keeps_watch_task_updates_web_jobs_and_runs_tail(self) -> None:
        observed: dict[str, object] = {}
        spawn_calls = 0

        class _FakeProc:
            def __init__(self, pid: int) -> None:
                self.pid = pid

        def _fake_spawn(prompt, sid, **kwargs):
            nonlocal spawn_calls
            spawn_calls += 1
            return _FakeProc(1000 + spawn_calls)

        watch_calls = 0
        async def _fake_watch(out_file, **kwargs):
            nonlocal watch_calls
            watch_calls += 1
            await asyncio.sleep(0)
            if watch_calls == 1:
                return {"result": "", "session_id": "sid-1", "interrupted": False}
            observed["retry_watch_task_present"] = "room-retry" in runtime_state._active_watch_tasks
            observed["retry_pid"] = runtime_state._active_agent_pids.get("room-retry")
            observed["retry_out_file"] = out_file
            return {"result": "재시도 성공 응답", "session_id": "sid-1", "interrupted": False}

        saved_jobs: list[dict] = []
        tail_files: list[str] = []

        async def _fake_tail(**kwargs):
            tail_files.append(kwargs["out_file_path"])
            await kwargs["tail_stop_event"].wait()

        chat_db.get_or_create_room("room-retry", title="재시도", db_path=self.db_path)

        import inspect
        class _DbProxy:
            def __getattr__(self, name: str):
                fn = getattr(chat_db, name)
                if callable(fn):
                    sig = inspect.signature(fn)
                    if "db_path" in sig.parameters:
                        def _wrapped(*args, **kwargs):
                            kwargs.setdefault("db_path", self.db_path)
                            return fn(*args, **kwargs)
                        return _wrapped
                return fn
        proxy = _DbProxy()
        proxy.db_path = self.db_path

        def _mod_attr(name: str, default=None):
            return {
                "chat_db": proxy,
                "spawn_agent": _fake_spawn,
                "watch_agent": _fake_watch,
                "broadcast_ws_json": AsyncMock(),
                "vault_log": MagicMock(),
            }.get(name, default)

        with (
            patch.object(turn_execution, "_get_mod_attr", side_effect=_mod_attr),
            patch.object(turn_execution, "_save_web_job", side_effect=lambda jid, rec: saved_jobs.append(dict(rec))),
            patch.object(turn_execution, "_remove_web_job"),
            patch.object(turn_execution, "_run_stream_tail_loop", side_effect=_fake_tail),
            patch.object(turn_execution, "_finalize_orchestrator_completion", AsyncMock()),
            patch.object(turn_execution, "schedule_agy_quota_refresh_debounced"),
        ):
            task = asyncio.create_task(
                turn_execution.execute_chat_turn(
                    room_id="room-retry",
                    user_text="안녕",
                    is_voice_mode=False,
                    client_session_id="sid-1",
                    is_new_session=False,
                    channel="web",
                )
            )
            runtime_state._active_watch_tasks["room-retry"] = task
            res = await task

        self.assertTrue(res["ok"])
        self.assertEqual(res["reply"], "재시도 성공 응답")
        self.assertTrue(observed.get("retry_watch_task_present"))
        self.assertEqual(observed.get("retry_pid"), 1002)
        self.assertGreaterEqual(len(saved_jobs), 2)
        self.assertEqual(saved_jobs[-1]["pid"], 1002)
        self.assertEqual(saved_jobs[-1]["out_file"], observed.get("retry_out_file"))
        self.assertGreaterEqual(len(tail_files), 2)

    # 6. _recover_single_web_job dead-PID & reap_zombie_sessions DB status 갱신
    async def test_06_recovery_and_zombie_reap_update_room_status(self) -> None:
        chat_db.get_or_create_room("room-dead", title="죽은 잡", db_path=self.db_path)
        chat_db.update_room_status("room-dead", "running", active_job_id="job-dead", db_path=self.db_path)
        msg_id = chat_db.add_message("room-dead", "assistant", "", db_path=self.db_path)

        import inspect
        class _DbProxy:
            def __getattr__(self, name: str):
                fn = getattr(chat_db, name)
                if callable(fn):
                    sig = inspect.signature(fn)
                    if "db_path" in sig.parameters:
                        def _wrapped(*args, **kwargs):
                            kwargs.setdefault("db_path", self.db_path)
                            return fn(*args, **kwargs)
                        return _wrapped
                return fn
        proxy = _DbProxy()
        proxy.db_path = self.db_path

        out_file = os.path.join(self._tmpdir.name, "dead.jsonl")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("")

        async def _fake_watch(*args, **kwargs):
            return {"result": "정상 복구 응답", "session_id": "sid-1", "interrupted": False}

        with (
            patch.object(job_recovery, "_get_mod_attr", side_effect=lambda k, d=None: proxy if k == "chat_db" else (_fake_watch if k == "watch_agent" else d)),
            patch.object(job_recovery, "detached_pid_alive", return_value=False),
            patch.object(job_recovery, "_remove_web_job"),
            patch.object(job_recovery, "_remove_job_files"),
            patch.object(job_recovery, "_sync_child_followup_to_parent", AsyncMock()),
        ):
            await job_recovery._recover_single_web_job(
                "job-dead",
                {"room_id": "room-dead", "msg_id": msg_id, "out_file": out_file, "err_file": "", "pid": 999999, "started_at": time.time() - 5},
            )

        room_after = chat_db.get_room("room-dead", db_path=self.db_path)
        self.assertEqual(room_after["status"], "completed")
        self.assertIsNone(room_after["activeJobId"])

        # reap_zombie_sessions도 running -> failed 갱신
        chat_db.get_or_create_room("room-zombie", title="좀비", db_path=self.db_path)
        chat_db.update_room_status("room-zombie", "running", active_job_id="job-z", db_path=self.db_path)
        z_msg_id = chat_db.add_message("room-zombie", "assistant", "", db_path=self.db_path)
        runtime_state._room_live_snapshots["room-zombie"] = {
            "jobId": "job-z",
            "roomId": "room-zombie",
            "pid": 888888,
            "asstMsgId": z_msg_id,
            "startTimestamp": time.time() - 10,
        }
        with (
            patch.object(job_recovery, "_get_mod_attr", side_effect=lambda k, d=None: proxy if k == "chat_db" else (AsyncMock() if k == "broadcast_ws_json" else d)),
            patch.object(job_recovery, "_load_web_jobs", return_value={}),
            patch.object(job_recovery, "detached_pid_alive", return_value=False),
        ):
            reaped = await job_recovery.reap_zombie_sessions()

        self.assertIn("room-zombie", reaped)
        z_room = chat_db.get_room("room-zombie", db_path=self.db_path)
        self.assertEqual(z_room["status"], "failed")
        self.assertIsNone(z_room["activeJobId"])

    # 8. rooms_lifecycle 공통 삭제 함수 + __expert_general__ / __custom_*__ 세션 리셋
    async def test_08_delete_rooms_and_sessions_resets_general_and_custom_orchestrators(self) -> None:
        clear_mock = MagicMock()
        broadcast_mock = AsyncMock()
        del_files_mock = MagicMock(return_value={"deleted": True})
        with (
            patch.object(rooms_lifecycle, "_is_orchestrator_room_id", side_effect=lambda rid: rid in ("__expert_general__", "__custom_fin__")),
            patch("bot.web.orchestrator_state._resolve_agent_reset_meta", side_effect=lambda rid: (f"{rid.strip('_')}_", rid, rid)),
            patch.object(rooms_lifecycle, "_get_mod_attr", side_effect=lambda k, d=None: d),
        ):
            await rooms_lifecycle.delete_rooms_and_sessions(
                target_room_ids=["__expert_general__", "__custom_fin__"],
                source_label="WebSocket",
                clear_session_fn=clear_mock,
                delete_session_files_fn=del_files_mock,
                broadcast_fn=broadcast_mock,
                vault_log_fn=MagicMock(),
            )
        called_ns = [c.kwargs.get("ns") for c in clear_mock.call_args_list]
        self.assertIn("expert_general_", called_ns)
        self.assertIn("custom_fin_", called_ns)

    # 9. broadcast_ws_json per-socket 직렬 큐: 느린 소켓이 빠른 소켓 seq 순서를 막거나 역전하지 않음
    async def test_09_broadcast_ws_json_per_socket_queue_preserves_seq_and_nonblocking(self) -> None:
        fast_received: list[int] = []
        slow_received: list[int] = []
        slow_gate = asyncio.Event()

        class _FastWS:
            closed = False
            async def send_str(self, s: str) -> None:
                fast_received.append(json.loads(s)["seq"])

        class _SlowWS:
            closed = False
            async def send_str(self, s: str) -> None:
                await slow_gate.wait()
                slow_received.append(json.loads(s)["seq"])

        fast_ws = _FastWS()
        slow_ws = _SlowWS()
        runtime_state._connected_websockets.add(fast_ws)
        runtime_state._connected_websockets.add(slow_ws)

        await runtime_state.broadcast_ws_json({"type": "ev", "seq": 101})
        await runtime_state.broadcast_ws_json({"type": "ev", "seq": 102})
        await runtime_state.broadcast_ws_json({"type": "ev", "seq": 103})

        # 느린 소켓이 막혀 있어도 빠른 소켓은 즉시 순서대로 수신
        self.assertEqual(fast_received, [101, 102, 103])
        self.assertEqual(slow_received, [])

        # 느린 소켓 해제 시 FIFO 순서대로 수신
        slow_gate.set()
        await asyncio.sleep(0.02)
        self.assertEqual(slow_received, [101, 102, 103])
        runtime_state.unregister_websocket(fast_ws)
        runtime_state.unregister_websocket(slow_ws)

    # 10. cleanup_stale_slot_messages max_age_sec=0.0 기동 즉시 정리
    def test_10_cleanup_stale_slot_messages_zero_cutoff(self) -> None:
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-child-fresh", title="하위", db_path=self.db_path)
        slot_id = chat_db.add_message(
            "__core__",
            "assistant",
            "",
            channel="thread_bypass",
            steps=[{"kind": "subagent_bypass", "roomId": "room-child-fresh", "title": "작업"}],
            created_at=time.time(),
            db_path=self.db_path,
        )
        # 기본 30초 컷오프에서는 방금 만든 슬롯은 유지
        self.assertEqual(chat_db.cleanup_stale_slot_messages(set(), db_path=self.db_path), 0)
        self.assertIsNotNone(chat_db.get_message(slot_id, db_path=self.db_path))

        # 기동 복구(max_age_sec=0.0)에서는 active_room_ids에 없는 고아 슬롯 즉시 정리
        self.assertEqual(chat_db.cleanup_stale_slot_messages(set(), db_path=self.db_path, max_age_sec=0.0), 1)
        self.assertIsNone(chat_db.get_message(slot_id, db_path=self.db_path))

    # 11. schedule_turn_container_classification optimistic_group_id=None 시 후속 턴 메시지 병합 금지
    async def test_11_container_turn_does_not_sweep_subsequent_turn_messages(self) -> None:
        chat_db.get_or_create_room("room-ct", title="컨테이너", db_path=self.db_path)
        u1 = chat_db.add_message("room-ct", "user", "턴1 질문", db_path=self.db_path)
        a1 = chat_db.add_message("room-ct", "assistant", "턴1 답변", db_path=self.db_path)
        u2 = chat_db.add_message("room-ct", "user", "턴2 새 질문", db_path=self.db_path)
        a2 = chat_db.add_message("room-ct", "assistant", "턴2 새 답변", db_path=self.db_path)

        import inspect
        class _DbProxy:
            def __getattr__(self, name: str):
                fn = getattr(chat_db, name)
                if callable(fn):
                    sig = inspect.signature(fn)
                    if "db_path" in sig.parameters:
                        def _wrapped(*args, **kwargs):
                            kwargs.setdefault("db_path", self.db_path)
                            return fn(*args, **kwargs)
                        return _wrapped
                return fn
        proxy = _DbProxy()
        proxy.db_path = self.db_path

        turn_group_state: dict = {"group_id": None}
        room_group_ids_map: dict = {}
        live_snapshots_map: dict = {}

        with patch.object(container_turn, "classify_turn_container_sync", return_value={
            "action": "new",
            "targetGroupId": None,
            "confidence": 0.9,
            "reason": "new topic",
            "suggestedTitle": "턴1",
            "source": "ai",
        }):
            container_turn.schedule_turn_container_classification(
                room_key="room-ct",
                user_text="턴1 질문",
                optimistic_group_id=None,
                was_merged_into_latest=False,
                user_msg_id=u1,
                asst_msg_id=a1,
                job_id="job-ct-1",
                turn_group_state=turn_group_state,
                chat_db_mod=proxy,
                broadcast_fn=AsyncMock(),
                room_group_ids_map=room_group_ids_map,
                live_snapshots_map=live_snapshots_map,
            )
            await asyncio.sleep(0.05)

        m_u1 = chat_db.get_message(u1, db_path=self.db_path)
        m_a1 = chat_db.get_message(a1, db_path=self.db_path)
        m_u2 = chat_db.get_message(u2, db_path=self.db_path)
        m_a2 = chat_db.get_message(a2, db_path=self.db_path)
        self.assertIsNotNone(m_u1["groupId"])
        self.assertEqual(m_u1["groupId"], m_a1["groupId"])
        self.assertIsNone(m_u2["groupId"])
        self.assertIsNone(m_a2["groupId"])

    # 12. update_room bool 반환 -> assign_container("room_topic", ...) 정확한 건수 반환
    def test_12_update_room_returns_bool_and_assign_container_counts_accurately(self) -> None:
        chat_db.get_or_create_room("room-t1", title="방1", db_path=self.db_path)
        chat_db.get_or_create_room("room-t2", title="방2", db_path=self.db_path)
        self.assertTrue(chat_db.update_room("room-t1", title="방1-수정", db_path=self.db_path))
        self.assertFalse(chat_db.update_room("room-nonexistent", title="없음", db_path=self.db_path))

        cnt = chat_db.assign_container(
            "room_topic",
            ["room-t1", "room-t2", "room-nonexistent"],
            "topic-abc",
            owner_id="__core__",
            title="토픽 A",
            db_path=self.db_path,
        )
        self.assertEqual(cnt, 2)

    # 13. _serialize_live_run_entry groupId 노출
    def test_13_serialize_live_run_entry_exposes_group_id(self) -> None:
        runtime_state._room_live_snapshots["room-grp"] = {
            "roomId": "room-grp",
            "jobId": "job-grp",
            "groupId": "grp-live-123",
            "userText": "안녕",
            "startTimestamp": time.time(),
        }
        entry = runtime_state._serialize_live_run_entry("room-grp")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["groupId"], "grp-live-123")

    # 14. _update_room_metadata channel 전달 보존
    def test_14_update_room_metadata_preserves_channel(self) -> None:
        chat_db.get_or_create_room("room-tg", title="텔레그램", channel="telegram", db_path=self.db_path)

        import inspect
        class _DbProxy:
            def __getattr__(self, name: str):
                fn = getattr(chat_db, name)
                if callable(fn):
                    sig = inspect.signature(fn)
                    if "db_path" in sig.parameters:
                        def _wrapped(*args, **kwargs):
                            kwargs.setdefault("db_path", self.db_path)
                            return fn(*args, **kwargs)
                        return _wrapped
                return fn
        proxy = _DbProxy()
        proxy.db_path = self.db_path

        with (
            patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda k, d=None: proxy if k == "chat_db" else d),
            patch.object(rooms_storage, "_load_hidden_rooms", return_value=set()),
        ):
            rooms_storage._update_room_metadata("room-tg", preview="새 메시지", channel="telegram")

        room_rec = chat_db.get_room("room-tg", db_path=self.db_path)
        self.assertEqual(room_rec["lastChannel"], "telegram")

    # 15. AGENTS.md A2UI 일괄 실행 버튼 규칙 존재 확인
    def test_15_agents_md_contains_a2ui_batch_apply_rule(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        for rel in ("src/bot/instructions/common/AGENTS.md", "src/bot/instructions/web/AGENTS.md"):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("[전부 다 수정]", content)

    # 16. AGENTS.md 불만·교정 피드백 재발 방지 규칙 존재 확인
    def test_16_agents_md_contains_feedback_prevention_rule(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        for rel in (
            "src/bot/instructions/common/AGENTS.md",
            "src/bot/instructions/orchestrator/AGENTS.md",
            "src/bot/instructions/expert_vault/AGENTS.md",
        ):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("재발 방지", content)
            self.assertIn("교정 피드백", content)


if __name__ == "__main__":
    unittest.main()
