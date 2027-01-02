"""tests/test_zombie_reaper.py — 고아 세션 능동 회수(Zombie Session Reaper) 및 시작 시 복구 검증 테스트."""

from __future__ import annotations

import asyncio
import os
import time
import unittest
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import bot.core.chat_db as chat_db
import bot.web.execution as web_execution
import bot.web.runtime_state as runtime_state


class TestZombieSessionReaper(unittest.IsolatedAsyncioTestCase):
    """비정상 종료 프로세스 및 타임아웃 고아 세션 회수 검증."""

    def setUp(self) -> None:
        # 테스트 전 실행 레지스트리 상태 초기화
        web_execution._room_live_snapshots.clear()
        web_execution._active_agent_pids.clear()
        web_execution._active_watch_tasks.clear()
        web_execution._room_live_feeds.clear()
        self._load_patcher = patch("bot.web.execution._load_web_jobs", return_value={})
        self._load_patcher.start()

    def tearDown(self) -> None:
        self._load_patcher.stop()
        web_execution._room_live_snapshots.clear()
        web_execution._active_agent_pids.clear()
        web_execution._active_watch_tasks.clear()
        web_execution._room_live_feeds.clear()

    async def test_reap_dead_pid_session(self) -> None:
        """실제 프로세스가 사망(존재하지 않는 PID)한 세션을 능동 감지하여 회수하는지 검증."""
        fake_room_id = "test-room-dead-pid"
        fake_pid = 99999999

        mock_db = MagicMock()
        mock_db.get_messages.return_value = [{"id": 42, "role": "assistant", "text": ""}]

        web_execution._room_live_snapshots[fake_room_id] = {
            "roomId": fake_room_id,
            "asstMsgId": 42,
            "pid": fake_pid,
            "startTimestamp": time.time() - 60.0,
            "startedAt": int((time.time() - 60.0) * 1000),
            "feed": "실행 중…",
            "streamText": "부분 응답 내용",
        }
        web_execution._active_agent_pids[fake_room_id] = fake_pid

        with patch("bot.web.execution._get_mod_attr") as mock_attr:
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                if name == "detached_pid_alive":
                    return lambda p: False
                if name == "kill_job":
                    return MagicMock()
                return fallback
            mock_attr.side_effect = side_effect

            with patch("bot.web.execution.detached_pid_alive", return_value=False):
                reaped = await web_execution.reap_zombie_sessions(max_inactive_seconds=900, max_elapsed_seconds=1800)

        self.assertIn(fake_room_id, reaped)
        self.assertNotIn(fake_room_id, web_execution._room_live_snapshots)
        self.assertNotIn(fake_room_id, web_execution._active_agent_pids)

        mock_db.update_message.assert_called_once()
        args, kwargs = mock_db.update_message.call_args
        self.assertEqual(args[0], 42)
        updated_text = kwargs.get("text", "")
        self.assertIn("부분 응답 내용", updated_text)
        self.assertIn("⚠️ 비정상 종료 감지 및 자동 회수되었습니다", updated_text)

    async def test_reap_inactive_timeout_session(self) -> None:
        """PID는 살아있으나 15분 이상 아무런 파일/로그 갱신이 없는 세션을 무응답 고아로 판정하여 회수."""
        fake_room_id = "test-room-inactive"
        fake_pid = 12345
        now = time.time()
        start_ts = now - 1000.0  # 1000초 전 시작

        mock_db = MagicMock()

        web_execution._room_live_snapshots[fake_room_id] = {
            "roomId": fake_room_id,
            "asstMsgId": 99,
            "pid": fake_pid,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
            "feed": "도구 실행 중…",
            "streamText": "",
        }
        web_execution._active_agent_pids[fake_room_id] = fake_pid

        mock_kill = MagicMock()
        with patch("bot.web.execution._get_mod_attr") as mock_attr:
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                if name == "detached_pid_alive":
                    return lambda p: True
                if name == "kill_job":
                    return mock_kill
                return fallback
            mock_attr.side_effect = side_effect

            with patch("bot.web.execution.detached_pid_alive", return_value=True):
                # 900초 이상 비활동 세션 회수
                reaped = await web_execution.reap_zombie_sessions(max_inactive_seconds=900, max_elapsed_seconds=3600)

        self.assertIn(fake_room_id, reaped)
        self.assertNotIn(fake_room_id, web_execution._room_live_snapshots)
        mock_kill.assert_called_once_with(fake_pid)

        mock_db.update_message.assert_called_once()
        _, kwargs = mock_db.update_message.call_args
        self.assertIn("15분 무응답 타임아웃", kwargs.get("text", ""))

    async def test_reap_max_elapsed_timeout_session(self) -> None:
        """총 실행 시간이 30분(1800초)을 초과한 세션을 최대 실행 시간 초과로 회수."""
        fake_room_id = "test-room-max-elapsed"
        fake_pid = 54321
        now = time.time()
        start_ts = now - 2000.0  # 2000초 경과

        mock_db = MagicMock()

        web_execution._room_live_snapshots[fake_room_id] = {
            "roomId": fake_room_id,
            "asstMsgId": 77,
            "pid": fake_pid,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
            "feed": "실행 중…",
        }
        web_execution._active_agent_pids[fake_room_id] = fake_pid

        with patch("bot.web.execution._get_mod_attr") as mock_attr:
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                if name == "detached_pid_alive":
                    return lambda p: True
                return fallback
            mock_attr.side_effect = side_effect

            with patch("bot.web.execution.detached_pid_alive", return_value=True):
                reaped = await web_execution.reap_zombie_sessions(max_inactive_seconds=3600, max_elapsed_seconds=1800)

        self.assertIn(fake_room_id, reaped)
        self.assertNotIn(fake_room_id, web_execution._room_live_snapshots)

        mock_db.update_message.assert_called_once()
        _, kwargs = mock_db.update_message.call_args
        self.assertIn("최대 실행 시간 초과", kwargs.get("text", ""))

    async def test_recover_startup_placeholders(self) -> None:
        """서버 기동 시 web_jobs에 없지만 DB에 빈 플레이스홀더로 남아있던 고아 메시지가 일괄 복구되는지 검증."""
        mock_db = MagicMock()
        mock_db.cleanup_stale_slot_messages.return_value = 0
        mock_db.get_rooms.return_value = [
            {"id": "room-orphan-1"},
            {"id": "room-normal-2"},
        ]
        # room-orphan-1: 마지막 메시지가 빈 어시스턴트 메시지
        # room-normal-2: 이미 정상 텍스트가 있는 메시지
        _msgs_fn = lambda rid, limit=5: (
            [{"id": 101, "role": "assistant", "text": ""}] if rid == "room-orphan-1"
            else [{"id": 102, "role": "assistant", "text": "정상 응답입니다."}]
        )
        mock_db.get_messages.side_effect = _msgs_fn
        mock_db.get_recent_messages.side_effect = _msgs_fn

        with patch("bot.web.execution._get_mod_attr") as mock_attr:
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                return fallback
            mock_attr.side_effect = side_effect

            fixed = await web_execution._recover_startup_placeholders()

        self.assertEqual(fixed, 1)
        mock_db.update_message.assert_called_once_with(
            101,
            text="⚠️ 서버 재시작으로 답변이 중단되었습니다.",
            created_at=ANY,
            update_preview=True,
        )
        self.assertIsInstance(mock_db.update_message.call_args.kwargs["created_at"], float)

    async def test_reap_user_aborted_zombie_preserves_cancel_notice_without_error_broadcast(self) -> None:
        """사용자가 취소한 세션이 회수될 때는 비정상 종료 오류 문구/에러 토스트 대신 취소 상태를 유지한다."""
        fake_room_id = "test-room-user-aborted"
        fake_pid = 77777777
        mock_db = MagicMock()
        mock_broadcast = AsyncMock()
        mock_notify = AsyncMock()
        mock_update_task = MagicMock()

        web_execution._room_live_snapshots[fake_room_id] = {
            "jobId": "job-user-aborted",
            "roomId": fake_room_id,
            "asstMsgId": 55,
            "taskId": "mt-aborted-z1",
            "pid": fake_pid,
            "startTimestamp": time.time() - 30.0,
            "startedAt": int((time.time() - 30.0) * 1000),
            "feed": "취소 처리 중…",
            "streamText": "",
        }
        web_execution._active_agent_pids[fake_room_id] = fake_pid
        runtime_state.mark_job_cancelled("job-user-aborted", "user_cancel", room_key=fake_room_id)

        with patch("bot.web.execution._get_mod_attr") as mock_attr, \
             patch("bot.web.execution.detached_pid_alive", return_value=False), \
             patch("bot.master.master_tasks.get_task", return_value={"id": "mt-aborted-z1", "status": "running"}), \
             patch("bot.master.master_tasks.update_task", mock_update_task), \
             patch("bot.web.execution._notify_master_agent", mock_notify):
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                if name == "broadcast_ws_json":
                    return mock_broadcast
                return fallback
            mock_attr.side_effect = side_effect

            reaped = await web_execution.reap_zombie_sessions()

        self.assertIn(fake_room_id, reaped)
        mock_db.update_message.assert_called_once()
        updated_text = mock_db.update_message.call_args.kwargs.get("text", "")
        self.assertEqual(updated_text, "🛑 사용자에 의해 실행이 중단되었습니다.")
        self.assertNotIn("비정상 종료 감지", updated_text)

        mock_update_task.assert_called_once()
        self.assertEqual(mock_update_task.call_args.kwargs.get("status"), "cancelled")
        mock_notify.assert_not_awaited()

        broadcast_types = [c.args[0].get("type") for c in mock_broadcast.await_args_list]
        self.assertNotIn("error", broadcast_types)
        self.assertIn("active_runs", broadcast_types)

    async def test_reap_inactive_timeout_formats_custom_minutes(self) -> None:
        """사용자 정의 무응답 한계 시간이 하드코딩('15분')이 아닌 실제 분 단위로 표시된다."""
        fake_room_id = "test-room-custom-timeout"
        fake_pid = 24680
        now = time.time()
        start_ts = now - 400.0  # 400초 비활동

        mock_db = MagicMock()
        mock_kill = MagicMock()
        web_execution._room_live_snapshots[fake_room_id] = {
            "roomId": fake_room_id,
            "asstMsgId": 88,
            "pid": fake_pid,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
            "feed": "실행 중…",
            "streamText": "",
        }
        web_execution._active_agent_pids[fake_room_id] = fake_pid

        with patch("bot.web.execution._get_mod_attr") as mock_attr, \
             patch("bot.web.execution.detached_pid_alive", return_value=True):
            def side_effect(name, fallback):
                if name == "chat_db":
                    return mock_db
                if name == "kill_job":
                    return mock_kill
                return fallback
            mock_attr.side_effect = side_effect

            reaped = await web_execution.reap_zombie_sessions(
                max_inactive_seconds=300,
                max_elapsed_seconds=3600,
            )

        self.assertIn(fake_room_id, reaped)
        mock_kill.assert_called_once_with(fake_pid)
        _, kwargs = mock_db.update_message.call_args
        self.assertIn("5분 무응답 타임아웃", kwargs.get("text", ""))

    async def test_live_activity_signals_prevent_false_inactive_reap(self) -> None:
        """out_file/transcript가 조용해도 snap.lastActivityTime·err_file·task.lastActivityAt이 최신이면 오탐 회수하지 않는다."""
        import tempfile

        now = time.time()
        start_ts = now - 1200.0  # 20분 전 시작 (> 900s 무응답 한계)

        # 1) snap["lastActivityTime"] 최신 -> 유지
        room_snap = "test-room-snap-act"
        web_execution._room_live_snapshots[room_snap] = {
            "roomId": room_snap,
            "pid": 11111,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
            "lastActivityTime": now - 30.0,
        }
        web_execution._active_agent_pids[room_snap] = 11111

        # 2) task_rec["lastActivityAt"] 최신 -> 유지
        room_task = "test-room-task-act"
        web_execution._room_live_snapshots[room_task] = {
            "roomId": room_task,
            "taskId": "mt-live-act",
            "pid": 22222,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
        }
        web_execution._active_agent_pids[room_task] = 22222

        # 3) err_file mtime 최신 -> 유지
        room_err = "test-room-err-act"
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            err_path = tf.name
        try:
            os.utime(err_path, (now - 10.0, now - 10.0))
            web_execution._room_live_snapshots[room_err] = {
                "roomId": room_err,
                "pid": 33333,
                "startTimestamp": start_ts,
                "startedAt": int(start_ts * 1000),
            }
            web_execution._active_agent_pids[room_err] = 33333
            with patch(
                "bot.web.execution._load_web_jobs",
                return_value={"job-err": {"room_id": room_err, "err_file": err_path, "started_at": start_ts}},
            ), patch("bot.web.execution.detached_pid_alive", return_value=True), patch(
                "bot.master.master_tasks.get_task",
                side_effect=lambda tid: {"id": tid, "lastActivityAt": now - 20.0} if tid == "mt-live-act" else None,
            ):
                reaped = await web_execution.reap_zombie_sessions(
                    max_inactive_seconds=900,
                    max_elapsed_seconds=1800,
                    max_active_elapsed_seconds=3600,
                )
        finally:
            try:
                os.unlink(err_path)
            except OSError:
                pass

        self.assertEqual(reaped, [])
        self.assertIn(room_snap, web_execution._room_live_snapshots)
        self.assertIn(room_task, web_execution._room_live_snapshots)
        self.assertIn(room_err, web_execution._room_live_snapshots)

    async def test_active_elapsed_grace_and_hard_cap(self) -> None:
        """활성 진행 중인 장기 작업은 30m(1800s)를 유예받고 60m(3600s) 하드 캡에서는 회수된다."""
        now = time.time()
        mock_db = MagicMock()
        mock_kill = MagicMock()

        # 2000s 경과 + 20s 전 활동 -> 유예 (미회수)
        room_grace = "test-room-active-grace"
        web_execution._room_live_snapshots[room_grace] = {
            "roomId": room_grace,
            "asstMsgId": 201,
            "pid": 44444,
            "startTimestamp": now - 2000.0,
            "startedAt": int((now - 2000.0) * 1000),
            "lastActivityTime": now - 20.0,
        }
        web_execution._active_agent_pids[room_grace] = 44444

        # 3700s 경과 + 10s 전 활동 -> 하드 캡 초과 (회수)
        room_cap = "test-room-active-hard-cap"
        web_execution._room_live_snapshots[room_cap] = {
            "roomId": room_cap,
            "asstMsgId": 202,
            "pid": 55555,
            "startTimestamp": now - 3700.0,
            "startedAt": int((now - 3700.0) * 1000),
            "lastActivityTime": now - 10.0,
        }
        web_execution._active_agent_pids[room_cap] = 55555

        # 2000s 경과 + 300s 전 활동 (> 180s 활성 창) -> 즉시 회수
        room_stale = "test-room-stale-past-elapsed"
        web_execution._room_live_snapshots[room_stale] = {
            "roomId": room_stale,
            "asstMsgId": 203,
            "pid": 66666,
            "startTimestamp": now - 2000.0,
            "startedAt": int((now - 2000.0) * 1000),
            "lastActivityTime": now - 300.0,
        }
        web_execution._active_agent_pids[room_stale] = 66666

        with patch("bot.web.execution._get_mod_attr") as mock_attr, \
             patch("bot.web.execution.detached_pid_alive", return_value=True):
            mock_attr.side_effect = lambda name, fb: mock_db if name == "chat_db" else (mock_kill if name == "kill_job" else fb)
            reaped = await web_execution.reap_zombie_sessions(
                max_inactive_seconds=900,
                max_elapsed_seconds=1800,
                max_active_elapsed_seconds=3600,
                active_progress_window_seconds=180,
            )

        self.assertNotIn(room_grace, reaped)
        self.assertIn(room_grace, web_execution._room_live_snapshots)
        self.assertIn(room_cap, reaped)
        self.assertIn(room_stale, reaped)

        texts_by_msg = {c.args[0]: c.kwargs.get("text", "") for c in mock_db.update_message.call_args_list}
        self.assertIn("활성 최대 실행 시간 초과", texts_by_msg[202])
        self.assertIn("최대 실행 시간 초과", texts_by_msg[203])

    async def test_stream_len_and_step_count_growth_prevent_false_inactive_reap(self) -> None:
        """lastActivityTime 없이도 실제 streamText 길이 또는 steps 개수가 증가하면 오탐 회수하지 않는다."""
        from bot.web import job_recovery

        room_id = "test-room-state-growth"
        now = time.time()
        start_ts = now - 800.0
        web_execution._room_live_snapshots[room_id] = {
            "roomId": room_id,
            "pid": 88888,
            "startTimestamp": start_ts,
            "startedAt": int(start_ts * 1000),
            "streamText": "a",
            "steps": [],
        }
        web_execution._active_agent_pids[room_id] = 88888

        with patch("bot.web.execution.detached_pid_alive", return_value=True):
            # 1차 체크: 아직 800s (< 900s) — 기준 상태 저장
            reaped1 = await web_execution.reap_zombie_sessions(max_inactive_seconds=900, max_elapsed_seconds=1800)
            self.assertEqual(reaped1, [])

            # 이후 시간이 200s 흘러 총 1000s(> 900s)가 됐지만, streamText가 성장함 -> 활성으로 유지!
            web_execution._room_live_snapshots[room_id]["streamText"] = "abcdef"
            tr = job_recovery._zombie_mono_tracker[room_id]
            with patch("bot.web.job_recovery.time.time", return_value=now + 200.0), \
                 patch("bot.web.job_recovery.time.monotonic", return_value=tr["last_act_mono"] + 1000.0):
                reaped2 = await web_execution.reap_zombie_sessions(max_inactive_seconds=900, max_elapsed_seconds=1800)
            self.assertEqual(reaped2, [])
            self.assertIn(room_id, web_execution._room_live_snapshots)


if __name__ == "__main__":
    unittest.main()
