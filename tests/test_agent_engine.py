"""agent_engine 핵심 실행·감시·타임아웃·프로세스 회수 및 예외 격리 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.engine.agent_engine as agent_engine
from bot.core.paths import ROOT_DIR, WORKDIR
from bot.engine.acp_daemon import ACPJobProcess
from bot.engine.agy_acp import ACPTransportError


class _FakeAsyncReader:
    """`__aiter__` 만 구현한 경량 비동기 스트림 모의 객체."""

    def __init__(self, lines: list[bytes] | None = None, *, error: BaseException | None = None) -> None:
        self._lines = list(lines or [])
        self._error = error

    async def __aiter__(self):
        for raw in self._lines:
            yield raw
        if self._error is not None:
            raise self._error


class TestWorkdirAndHelpers(unittest.TestCase):
    def test_resolve_safe_workdir_rejects_empty_and_whitespace(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(agent_engine._resolve_safe_workdir(td), os.path.realpath(td))

        expected_default = os.path.realpath(WORKDIR if os.path.isdir(WORKDIR) else ROOT_DIR)
        expected_coding = os.path.realpath(ROOT_DIR if os.path.isdir(ROOT_DIR) else WORKDIR)

        for bad in ("", "   ", None, "/nonexistent/agent-engine-test-dir"):
            self.assertEqual(agent_engine._resolve_safe_workdir(bad), expected_default)
            self.assertEqual(
                agent_engine._resolve_safe_workdir(bad, expert_coding=True),
                expected_coding,
            )

    def test_ensure_parent_dirs_handles_bare_and_nested_paths(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "nested_out", "job.jsonl")
            err_path = os.path.join(td, "nested_err", "sub", "job.err")
            # 디렉토리가 없는 상대 파일명도 FileNotFoundError 없이 통과해야 함
            agent_engine._ensure_parent_dirs("bare_job.jsonl", None, "", out_path, err_path)
            self.assertTrue(os.path.isdir(os.path.dirname(out_path)))
            self.assertTrue(os.path.isdir(os.path.dirname(err_path)))

    def test_error_detectors(self):
        self.assertTrue(agent_engine.is_session_stale_error("ERROR: Trajectory NOT Found in store"))
        self.assertTrue(agent_engine.is_session_stale_error("session_not_found"))
        self.assertFalse(agent_engine.is_session_stale_error("정상 완료"))
        self.assertFalse(agent_engine.is_session_stale_error(None))

        self.assertTrue(agent_engine.is_quota_exhausted_error("Individual Quota Reached"))
        self.assertTrue(agent_engine.is_quota_exhausted_error("RESOURCE_EXHAUSTED"))
        self.assertFalse(agent_engine.is_quota_exhausted_error("ok"))
        self.assertFalse(agent_engine.is_quota_exhausted_error(""))

    def test_inject_quota_alert_rules(self):
        fake_eng = MagicMock()
        fake_eng.name = "agy"
        with patch("bot.engine.agent_engine.get_engine_instance", return_value=fake_eng), \
             patch("bot.engine.agent_engine.get_quota_alert_prompt", return_value="[QUOTA ALERT] 주의"):
            self.assertEqual(
                agent_engine._inject_quota_alert_for_agy("질문"),
                "[QUOTA ALERT] 주의\n\n질문",
            )
            # 오케스트레이터·슬래시·이미 주입된 프롬프트·빈 문자열은 건너뜀
            self.assertEqual(agent_engine._inject_quota_alert_for_agy("질문", orchestrator=True), "질문")
            self.assertEqual(agent_engine._inject_quota_alert_for_agy("/help"), "/help")
            self.assertEqual(agent_engine._inject_quota_alert_for_agy("질문", slash_commands=True), "질문")
            self.assertEqual(agent_engine._inject_quota_alert_for_agy("  [QUOTA ALERT] x"), "  [QUOTA ALERT] x")
            self.assertEqual(agent_engine._inject_quota_alert_for_agy(""), "")


class TestPidLifecycleAndKillJob(unittest.TestCase):
    def test_detached_pid_alive_handles_invalid_acp_and_posix(self):
        self.assertFalse(agent_engine.detached_pid_alive(None))
        self.assertFalse(agent_engine.detached_pid_alive(0))
        self.assertFalse(agent_engine.detached_pid_alive("bad"))  # type: ignore[arg-type]
        self.assertFalse(agent_engine.detached_pid_alive(-5))

        with patch("bot.engine.acp_daemon.get_acp_job_status_sync", return_value=(True, None)):
            self.assertTrue(agent_engine.detached_pid_alive(-1_000_001))
        # rc 가 이미 설정된 경우 종료로 간주
        with patch("bot.engine.acp_daemon.get_acp_job_status_sync", return_value=(True, 0)):
            self.assertFalse(agent_engine.detached_pid_alive(-1_000_001))
        with patch("bot.engine.acp_daemon.get_acp_job_status_sync", side_effect=RuntimeError("uds down")):
            self.assertFalse(agent_engine.detached_pid_alive(-1_000_001))

        with patch("os.getpgid", return_value=12345):
            self.assertTrue(agent_engine.detached_pid_alive(12345))
        with patch("os.getpgid", return_value=99999):
            self.assertFalse(agent_engine.detached_pid_alive(12345))
        with patch("os.getpgid", side_effect=ProcessLookupError):
            self.assertFalse(agent_engine.detached_pid_alive(12345))

    def test_kill_job_isolates_acp_cancel_failure_and_kills_posix_pgid(self):
        # 잘못된 PID 는 예외 없이 무시
        agent_engine.kill_job(None)
        agent_engine.kill_job(0)
        agent_engine.kill_job(-42)
        agent_engine.kill_job("not-an-int")  # type: ignore[arg-type]

        with patch("bot.engine.acp_daemon.cancel_acp_job_sync", side_effect=RuntimeError("boom")) as mock_cancel:
            agent_engine.kill_job(-1_000_007)
            mock_cancel.assert_called_once_with(-1_000_007)

        with patch("os.getpgid", return_value=55555), \
             patch("os.killpg") as mock_killpg, \
             patch("os.kill") as mock_kill:
            agent_engine.kill_job(55555)
            mock_killpg.assert_called_once_with(55555, signal.SIGKILL)
            mock_kill.assert_called_once_with(55555, signal.SIGKILL)


class TestSpawnAgent(unittest.TestCase):
    def test_spawn_agent_prefers_acp_daemon_and_falls_back_to_cli(self):
        with tempfile.TemporaryDirectory() as td:
            sock = os.path.join(td, "acp.sock")
            with open(sock, "w", encoding="utf-8") as f:
                f.write("")
            out_file = os.path.join(td, "out_dir", "job.jsonl")
            err_file = os.path.join(td, "err_dir", "job.err")

            with patch("bot.core.paths.get_acp_socket_path", return_value=sock), \
                 patch("bot.engine.acp_daemon.is_acp_daemon_enabled", return_value=True), \
                 patch("bot.engine.agent_engine._build_acp_daemon_spec", return_value={"prompt": "hi"}), \
                 patch("bot.engine.acp_daemon.start_acp_job_sync", return_value=-1_000_010):
                proc = agent_engine.spawn_agent(
                    "hi", None, workdir=td, out_file=out_file, err_file=err_file
                )
                self.assertIsInstance(proc, ACPJobProcess)
                self.assertEqual(proc.pid, -1_000_010)
                self.assertTrue(os.path.isdir(os.path.dirname(out_file)))
                self.assertTrue(os.path.isdir(os.path.dirname(err_file)))

            # 데몬 발주 실패 시 CLI Popen 으로 안전 폴백
            fake_popen = MagicMock()
            fake_popen.pid = 77777
            with patch("bot.core.paths.get_acp_socket_path", return_value=sock), \
                 patch("bot.engine.acp_daemon.is_acp_daemon_enabled", return_value=True), \
                 patch("bot.engine.agent_engine._build_acp_daemon_spec", return_value={"prompt": "hi"}), \
                 patch("bot.engine.acp_daemon.start_acp_job_sync", side_effect=RuntimeError("daemon fail")), \
                 patch("bot.engine.agent_engine._build_invocation", return_value={"cmd": ["echo"], "workdir": td, "env": {}}), \
                 patch("subprocess.Popen", return_value=fake_popen) as mock_popen:
                proc2 = agent_engine.spawn_agent(
                    "hi", None, workdir=td, out_file=out_file, err_file=err_file
                )
                self.assertIs(proc2, fake_popen)
                self.assertTrue(mock_popen.call_args.kwargs["start_new_session"])

    def test_spawn_agent_bypasses_daemon_for_slash_commands_and_handles_bare_filenames(self):
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as td:
            os.chdir(td)
            try:
                fake_popen = MagicMock()
                fake_popen.pid = 88888
                with patch("bot.engine.acp_daemon.is_acp_daemon_enabled", return_value=True), \
                     patch("bot.engine.acp_daemon.start_acp_job_sync") as mock_daemon_start, \
                     patch("bot.engine.agent_engine._build_invocation", return_value={"cmd": ["echo"], "workdir": td, "env": {}}), \
                     patch("subprocess.Popen", return_value=fake_popen):
                    proc = agent_engine.spawn_agent(
                        "/compact",
                        None,
                        workdir=td,
                        out_file="bare.jsonl",
                        err_file="bare.err",
                        slash_commands=True,
                    )
                    self.assertIs(proc, fake_popen)
                    mock_daemon_start.assert_not_called()
                    self.assertTrue(os.path.exists(os.path.join(td, "bare.jsonl")))
                    self.assertTrue(os.path.exists(os.path.join(td, "bare.err")))
            finally:
                os.chdir(orig_cwd)


class TestWatchAgentHardening(unittest.IsolatedAsyncioTestCase):
    async def test_watch_agent_ignores_non_dict_json_and_isolates_progress_errors(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "out.jsonl")
            lines = [
                "not-json-noise",
                "123",
                '"plain-string"',
                "[1, 2, 3]",
                "null",
                json.dumps({"type": "assistant", "message": None}),
                json.dumps({"event": "step_update", "step_update": None}),
                json.dumps({
                    "type": "assistant",
                    "message": {"content": [{"type": "thinking", "thinking": "중간 진행"}]},
                }),
                json.dumps({"type": "result", "result": "최종 성공", "session_id": "sid-ok"}),
            ]
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            proc = MagicMock()
            proc.poll.return_value = 0

            progress_calls = 0

            async def _failing_progress(_feed: str) -> None:
                nonlocal progress_calls
                progress_calls += 1
                raise RuntimeError("ws broken")

            completed: list[dict] = []

            result = await agent_engine.watch_agent(
                out_file,
                pid=99991,
                start_ts=time.time(),
                on_progress=_failing_progress,
                on_complete=lambda r: completed.append(r),
                proc=proc,
            )

            self.assertEqual(progress_calls, 1)
            self.assertFalse(result["interrupted"])
            self.assertEqual(result["result"], "최종 성공")
            self.assertEqual(result["session_id"], "sid-ok")
            self.assertEqual(len(completed), 1)

    async def test_watch_agent_flushes_trailing_line_without_newline(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "no_newline.jsonl")
            with open(out_file, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "result", "result": "개행없는결과", "session_id": "sid-nn"}))

            proc = MagicMock()
            proc.poll.return_value = 0

            res = await agent_engine.watch_agent(out_file, pid=99992, start_ts=0.0, proc=proc)
            self.assertFalse(res["interrupted"])
            self.assertEqual(res["result"], "개행없는결과")
            self.assertEqual(res["session_id"], "sid-nn")

    async def test_watch_agent_zero_start_ts_does_not_false_timeout_and_preserves_session_id_on_real_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "timeout.jsonl")
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("")

            # start_ts=0.0 + timeout=10 인데 즉시 완료되면 오탐 타임아웃이 발생하지 않아야 함
            with open(out_file, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "result", "result": "정상", "session_id": "sid-fast"}) + "\n")
            proc_done = MagicMock()
            proc_done.poll.return_value = 0
            fast_res = await agent_engine.watch_agent(
                out_file,
                pid=99993,
                start_ts=0.0,
                timeout=10,
                proc=proc_done,
                session_id="sid-fast",
            )
            self.assertEqual(fast_res["result"], "정상")

            # 실제 시간 초과(start_ts 가 timeout 보다 과거) + ACP unknown 상태여도 타임아웃·kill_job 보장
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("")
            with patch("bot.engine.acp_daemon.get_acp_job_status_sync", return_value=(None, None)), \
                 patch("bot.engine.agent_engine.kill_job") as mock_kill:
                completed: list[dict] = []
                res = await agent_engine.watch_agent(
                    out_file,
                    pid=-1_000_055,
                    start_ts=time.time() - 5.0,
                    timeout=1,
                    on_complete=lambda r: completed.append(r),
                    session_id="sid-keep",
                )
            mock_kill.assert_called_once_with(-1_000_055)
            self.assertIn("시간 초과(1s)", res["result"])
            self.assertEqual(res["session_id"], "sid-keep")
            self.assertFalse(res["interrupted"])
            self.assertEqual(len(completed), 1)

    async def test_watch_agent_interrupted_empty_preserves_session_id_and_filters_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "empty.jsonl")
            err_file = os.path.join(td, "err.log")
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("")
            with open(err_file, "w", encoding="utf-8") as f:
                f.write("WARNING: logging before google.Init\nfatal: auth expired\n")

            proc = MagicMock()
            proc.poll.return_value = 1

            res = await agent_engine.watch_agent(
                out_file,
                pid=99994,
                start_ts=time.time(),
                err_file=err_file,
                proc=proc,
                session_id="sid-prev",
            )
            self.assertTrue(res["interrupted"])
            self.assertEqual(res["session_id"], "sid-prev")
            self.assertIn("fatal: auth expired", res["result"])
            self.assertNotIn("google.Init", res["result"])

    async def test_watch_agent_handles_poll_exception_without_crash(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "poll_err.jsonl")
            with open(out_file, "w", encoding="utf-8") as f:
                f.write("")
            proc = MagicMock()
            proc.poll.side_effect = OSError("poll broken")

            with patch.object(agent_engine, "_POLL_INTERVAL", 0.005):
                res = await agent_engine.watch_agent(
                    out_file,
                    pid=99995,
                    start_ts=time.time(),
                    proc=proc,
                    session_id="sid-err",
                )
            self.assertTrue(res["interrupted"])
            self.assertEqual(res["session_id"], "sid-err")


class TestRunCliInvocationAndRunAgent(unittest.IsolatedAsyncioTestCase):
    async def test_run_agent_daemon_timeout_does_not_fallback_or_double_execute(self):
        with tempfile.TemporaryDirectory() as td:
            sock = os.path.join(td, "acp.sock")
            with open(sock, "w", encoding="utf-8") as f:
                f.write("")

            with patch("bot.core.paths.get_acp_socket_path", return_value=sock), \
                 patch("bot.engine.acp_daemon.is_acp_daemon_enabled", return_value=True), \
                 patch("bot.engine.agent_engine._build_acp_daemon_spec", return_value={"prompt": "작업"}), \
                 patch("bot.engine.acp_daemon.run_acp_daemon_turn", AsyncMock(side_effect=asyncio.TimeoutError)), \
                 patch("bot.engine.agent_engine._build_invocation") as mock_build_inv, \
                 patch("bot.engine.agent_engine._run_cli_invocation", new_callable=AsyncMock) as mock_cli:
                res = await agent_engine.run_agent(
                    "작업",
                    "sid-timeout",
                    workdir=td,
                    model="gemini-helium",
                    timeout=12,
                )

            self.assertIn("시간 초과(12s)", res["result"])
            self.assertEqual(res["session_id"], "sid-timeout")
            mock_build_inv.assert_not_called()
            mock_cli.assert_not_awaited()

    async def test_run_agent_acp_no_fallback_flag_returns_error(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp", "AGY_ACP_DAEMON_ENABLED": "0", "AGY_ACP_FALLBACK_CLI": "0"}), \
                 patch("bot.engine.agy_acp.run_acp_turn", AsyncMock(side_effect=ACPTransportError("socket closed"))), \
                 patch("bot.engine.agent_engine._run_cli_invocation", new_callable=AsyncMock) as mock_cli:
                res = await agent_engine.run_agent("안녕", "sid-acp", workdir=td, model="gemini-helium")

            self.assertIn("ACP 실행 오류", res["result"])
            self.assertIn("socket closed", res["result"])
            self.assertEqual(res["session_id"], "sid-acp")
            mock_cli.assert_not_awaited()

    async def test_run_cli_invocation_handles_large_single_line_over_stream_limit(self):
        # 기본 64KB StreamReader 한계를 훨씬 넘는 200KB 단일 JSON 라인도 LimitOverrunError 없이 처리
        big_text = "가" * 70000
        payload = (json.dumps({"type": "result", "result": big_text, "session_id": "sid-big"}, ensure_ascii=False) + "\n").encode("utf-8")
        self.assertGreater(len(payload), 150_000)

        stdout_reader = asyncio.StreamReader(limit=4096)
        stdout_reader.feed_data(payload)
        stdout_reader.feed_eof()
        stderr_reader = asyncio.StreamReader(limit=4096)
        stderr_reader.feed_eof()

        fake_proc = MagicMock()
        fake_proc.pid = 0
        fake_proc.stdout = stdout_reader
        fake_proc.stderr = stderr_reader
        fake_proc.returncode = 0
        fake_proc.wait = AsyncMock(return_value=0)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)) as mock_exec:
            res = await agent_engine._run_cli_invocation(
                {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                session_id="sid-init",
            )

        self.assertTrue(mock_exec.await_args.kwargs["start_new_session"])
        self.assertEqual(res["result"], big_text)
        self.assertEqual(res["session_id"], "sid-big")

    async def test_run_cli_invocation_emits_progress_and_cleans_up_on_timeout_and_error(self):
        # 1. 진행 콜백 정상 전달 및 콜백 예외 격리
        progress_seen: list[str] = []

        async def _progress(txt: str) -> None:
            progress_seen.append(txt)
            raise RuntimeError("ignore me")

        lines = [
            (json.dumps({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "진행중"}]}}) + "\n").encode("utf-8"),
            (json.dumps({"type": "result", "result": "완료", "session_id": "sid-p"}) + "\n").encode("utf-8"),
        ]
        proc_ok = MagicMock()
        proc_ok.pid = 0
        proc_ok.stdout = _FakeAsyncReader(lines)
        proc_ok.stderr = _FakeAsyncReader()
        proc_ok.returncode = 0
        proc_ok.wait = AsyncMock(return_value=0)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_ok)):
            res = await agent_engine._run_cli_invocation(
                {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                session_id="sid-p",
                on_progress=_progress,
            )
        self.assertEqual(res["result"], "완료")
        self.assertEqual(len(progress_seen), 1)
        self.assertIn("진행중", progress_seen[0])

        # 2. 예기치 못한 stdout 읽기 예외 시 프로세스 강제 종료 및 wait 보장
        proc_boom = MagicMock()
        proc_boom.pid = 0
        proc_boom.stdout = _FakeAsyncReader(error=RuntimeError("pipe exploded"))
        proc_boom.stderr = _FakeAsyncReader()
        proc_boom.kill = MagicMock()
        proc_boom.wait = AsyncMock(return_value=-9)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_boom)):
            with self.assertRaises(RuntimeError):
                await agent_engine._run_cli_invocation(
                    {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                    session_id="sid-boom",
                )
        proc_boom.kill.assert_called_once()
        proc_boom.wait.assert_awaited()

        # 3. 비정상 종료 코드(rc != 0) 시 stderr 필터링 후 오류 반환
        proc_rc = MagicMock()
        proc_rc.pid = 0
        proc_rc.stdout = _FakeAsyncReader()
        proc_rc.stderr = _FakeAsyncReader([b"logging before google.Init\nreal failure\n"])
        proc_rc.returncode = 2
        proc_rc.wait = AsyncMock(return_value=2)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_rc)):
            res_rc = await agent_engine._run_cli_invocation(
                {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                session_id="sid-rc",
            )
        self.assertIn("exit 2", res_rc["result"])
        self.assertIn("real failure", res_rc["result"])
        self.assertNotIn("google.Init", res_rc["result"])

    async def test_run_cli_invocation_timeout_and_cancel_cleanup(self):
        class _BlockingReader:
            def __init__(self) -> None:
                self.cancelled = False

            async def __aiter__(self):
                try:
                    await asyncio.sleep(10)
                    yield b""
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise

        # 1. TimeoutError 시 프로세스 강제 종료 + stderr 태스크 취소·정리
        stderr_reader = _BlockingReader()
        proc_to = MagicMock()
        proc_to.pid = 0
        proc_to.stdout = _BlockingReader()
        proc_to.stderr = stderr_reader
        proc_to.kill = MagicMock()
        proc_to.wait = AsyncMock(return_value=-9)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_to)):
            res_to = await agent_engine._run_cli_invocation(
                {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                session_id="sid-to",
                timeout=0.05,  # type: ignore[arg-type]
            )
        self.assertIn("시간 초과", res_to["result"])
        self.assertEqual(res_to["session_id"], "sid-to")
        proc_to.kill.assert_called_once()
        proc_to.wait.assert_awaited_once()
        self.assertTrue(stderr_reader.cancelled)

        # 2. 외부 CancelledError 시 프로세스 강제 종료 + stderr 태스크 정리 후 재전파
        stderr_reader2 = _BlockingReader()
        proc_cancel = MagicMock()
        proc_cancel.pid = 0
        proc_cancel.stdout = _BlockingReader()
        proc_cancel.stderr = stderr_reader2
        proc_cancel.kill = MagicMock()
        proc_cancel.wait = AsyncMock(return_value=-9)

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc_cancel)):
            task = asyncio.create_task(
                agent_engine._run_cli_invocation(
                    {"cmd": ["agy", "-p"], "workdir": os.getcwd(), "env": {}},
                    session_id="sid-cancel",
                )
            )
            await asyncio.sleep(0.02)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        proc_cancel.kill.assert_called_once()
        proc_cancel.wait.assert_awaited_once()
        self.assertTrue(stderr_reader2.cancelled)

    async def test_terminate_async_proc_never_kills_self_pid(self):
        fake_proc = MagicMock()
        fake_proc.pid = os.getpid()
        fake_proc.kill = MagicMock()
        fake_proc.wait = AsyncMock(return_value=0)

        with patch("os.killpg") as mock_killpg:
            await agent_engine._terminate_async_proc(fake_proc)
        mock_killpg.assert_not_called()
        fake_proc.kill.assert_called_once()
        fake_proc.wait.assert_awaited_once()

    async def test_progress_emitter_emits_first_event_even_with_low_monotonic_and_throttles(self):
        seen: list[str] = []
        emitter = agent_engine._ProgressFeedEmitter(lambda txt: seen.append(txt))
        ev = {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "단계"}]}}

        # 시스템 부팅 직후처럼 monotonic < _PROGRESS_EMIT_INTERVAL 이어도 첫 이벤트는 즉시 발행
        with patch("bot.engine.agent_engine.time.monotonic", side_effect=[0.05, 0.5, 2.0]):
            await emitter.handle_event(ev)
            await emitter.handle_event(ev)
            await emitter.handle_event(ev)

        self.assertEqual(len(seen), 2)

    async def test_extract_agy_transcript_skips_non_dict_json_lines(self):
        from bot.engine.stream_parser import extract_agy_transcript_final_response

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "conv-1", ".system_generated", "logs")
            os.makedirs(log_dir, exist_ok=True)
            tpath = os.path.join(log_dir, "transcript.jsonl")
            with open(tpath, "w", encoding="utf-8") as f:
                f.write("123\n")
                f.write('["noise"]\n')
                f.write(json.dumps({"type": "USER_INPUT", "content": "질문"}) + "\n")
                f.write("null\n")
                f.write(json.dumps({"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "복구된 답변"}) + "\n")

            with patch("bot.core.paths.AGY_BRAIN_DIR", td):
                self.assertEqual(extract_agy_transcript_final_response("conv-1"), "복구된 답변")


if __name__ == "__main__":
    unittest.main()
