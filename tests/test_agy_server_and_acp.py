"""agy server(--server) 연동·폴백 및 AGYACPEngine(agy acp) 드라이버 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.engine.agent_engine as agent_engine
import bot.engine.engine_drivers as engine_drivers
from bot.engine.agy_acp import ACPClient, ACPTransportError, AGYACPEngine, run_acp_turn


class TestAgyServerAttachment(unittest.TestCase):
    def setUp(self) -> None:
        engine_drivers.invalidate_agy_server_cache()

    def tearDown(self) -> None:
        engine_drivers.invalidate_agy_server_cache()

    def test_auto_mode_attaches_server_only_when_running(self):
        with patch.dict(os.environ, {"AGY_SERVER_MODE": "auto"}):
            with patch.object(engine_drivers, "is_agy_server_running", return_value=True):
                inv = engine_drivers.AGYEngine().build_cmd(
                    "hello", None, workdir=os.getcwd(), model="gemini-4-hydrogen",
                    effort="medium", extra_args=None, slash_commands=False, sandbox=False,
                )
                self.assertIn("--server", inv["cmd"])

            with patch.object(engine_drivers, "is_agy_server_running", return_value=False):
                inv2 = engine_drivers.AGYEngine().build_cmd(
                    "hello", None, workdir=os.getcwd(), model="gemini-4-hydrogen",
                    effort="medium", extra_args=None, slash_commands=False, sandbox=False,
                )
                self.assertNotIn("--server", inv2["cmd"])

    def test_off_mode_and_no_server_flag_disable_server_attachment(self):
        with patch.dict(os.environ, {"AGY_SERVER_MODE": "off"}):
            inv = engine_drivers.AGYEngine().build_cmd(
                "hello", None, workdir=os.getcwd(), model="gemini-4-hydrogen",
                effort="medium", extra_args=None, slash_commands=False, sandbox=False,
            )
            self.assertNotIn("--server", inv["cmd"])

        with patch.dict(os.environ, {"AGY_SERVER_MODE": "always"}):
            inv_no = engine_drivers.AGYEngine().build_cmd(
                "hello", None, workdir=os.getcwd(), model="gemini-4-hydrogen",
                effort="medium", extra_args=["--no-server"], slash_commands=False, sandbox=False,
            )
            self.assertNotIn("--server", inv_no["cmd"])
            self.assertIn("--no-server", inv_no["cmd"])


class _FakeAsyncReader:
    def __init__(self) -> None:
        self._q: asyncio.Queue[bytes] = asyncio.Queue()

    def push_json(self, obj: dict) -> None:
        self._q.put_nowait((json.dumps(obj) + "\n").encode("utf-8"))

    def push_eof(self) -> None:
        self._q.put_nowait(b"")

    async def readline(self) -> bytes:
        return await self._q.get()

    async def __aiter__(self):
        while True:
            line = await self.readline()
            if not line:
                break
            yield line


class _FakeAsyncWriter:
    def __init__(self, on_write) -> None:
        self._on_write = on_write
        self._buf = b""

    def write(self, data: bytes) -> None:
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if line.strip():
                self._on_write(json.loads(line.decode("utf-8")))

    async def drain(self) -> None:
        return None


class TestAGYACPEngineAndFallback(unittest.IsolatedAsyncioTestCase):
    def test_acp_engine_build_cmd_and_feature_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp"}):
                eng = engine_drivers.get_engine_instance()
                self.assertIsInstance(eng, AGYACPEngine)
                inv = eng.build_cmd(
                    "질문", "sess-prev", workdir=tmpdir, model="gemini-4-hydrogen",
                    effort="low", extra_args=None, slash_commands=False, sandbox=False,
                )
                self.assertEqual(inv["cmd"][1:5], ["acp", "--stdio", "--process-per-session", "--dangerously-skip-permissions"])
                self.assertEqual(inv["acp_params"]["session_id"], "sess-prev")
                self.assertEqual(inv["acp_params"]["model"], "gemini-4-hydrogen")
                self.assertEqual(inv["acp_params"]["effort"], "low")

            # spawn_agent(detach/reattach)는 AGY_ENGINE_MODE=acp여도 CLI 계약을 유지
            with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp", "AGY_SERVER_MODE": "off"}):
                cli_inv = agent_engine._build_invocation(
                    "질문", None, workdir=tmpdir, model="gemini-4-hydrogen", force_cli=True
                )
                self.assertIn("-p", cli_inv["cmd"])
                self.assertNotIn("acp", cli_inv["cmd"])

    async def test_acp_client_streams_chunks_progress_and_usage(self):
        reader = _FakeAsyncReader()
        err_reader = _FakeAsyncReader()
        err_reader.push_eof()
        sent_methods: list[str] = []

        def _on_req(msg: dict) -> None:
            method = msg["method"]
            req_id = msg["id"]
            sent_methods.append(method)
            if method == "initialize":
                reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
            elif method == "session/load":
                reader.push_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "not found"}})
            elif method == "session/new":
                reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "acp-sess-1"}})
            elif method == "session/set_config_option":
                reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/prompt":
                reader.push_json({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "분석 중"}}},
                })
                reader.push_json({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"update": {"sessionUpdate": "tool_call", "title": "read_file", "status": "done"}},
                })
                reader.push_json({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "최종 "}}},
                })
                reader.push_json({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "응답입니다."}}},
                })
                reader.push_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "stopReason": "end_turn",
                        "_meta": {"antigravity": {"turnUsage": {"cost": 0.0012}}},
                    },
                })

        fake_proc = MagicMock()
        fake_proc.stdin = _FakeAsyncWriter(_on_req)
        fake_proc.stdout = reader
        fake_proc.stderr = err_reader
        fake_proc.returncode = None
        fake_proc.terminate = MagicMock(side_effect=lambda: setattr(fake_proc, "returncode", 0))
        fake_proc.kill = MagicMock()
        fake_proc.wait = AsyncMock(return_value=0)

        progress_updates: list[str] = []

        async def _on_prog(txt: str) -> None:
            progress_updates.append(txt)

        inv = AGYACPEngine().build_cmd(
            "테스트", "old-sess", workdir=os.getcwd(), model="gemini-4-hydrogen",
            effort="medium", extra_args=None, slash_commands=False, sandbox=False,
        )
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)):
            res = await run_acp_turn(inv, timeout=10, on_progress=_on_prog)

        self.assertEqual(sent_methods, ["initialize", "session/load", "session/new", "session/set_config_option", "session/set_config_option", "session/prompt"])
        self.assertEqual(res["session_id"], "acp-sess-1")
        self.assertEqual(res["result"], "최종 응답입니다.")
        self.assertEqual(res["cost"], 0.0012)
        self.assertTrue(any("read_file" in p for p in progress_updates))

    async def test_run_agent_falls_back_from_acp_and_server_errors(self):
        with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp", "AGY_SERVER_MODE": "always"}):
            with patch("bot.engine.agy_acp.run_acp_turn", AsyncMock(side_effect=ACPTransportError("acp down"))):
                # 첫 CLI 호출(--server 포함)은 shared server 미연결 오류, 두 번째(--server 제거)는 성공
                call_cmds: list[list[str]] = []

                async def _fake_subproc(*cmd, **kwargs):
                    call_cmds.append(list(cmd))
                    proc = MagicMock()
                    proc.stderr = _FakeAsyncReader()
                    proc.stdout = _FakeAsyncReader()
                    if "--server" in cmd:
                        proc.returncode = 1
                        proc.stderr._q.put_nowait(b"no shared server is running\n")
                    else:
                        proc.returncode = 0
                        proc.stdout._q.put_nowait(
                            (json.dumps({"type": "result", "result": "폴백 성공", "session_id": "s-fb"}) + "\n").encode("utf-8")
                        )
                    proc.stderr.push_eof()
                    proc.stdout.push_eof()
                    proc.wait = AsyncMock(return_value=proc.returncode)
                    return proc

                with patch("asyncio.create_subprocess_exec", side_effect=_fake_subproc):
                    out = await agent_engine.run_agent(
                        "안녕", None, workdir=os.getcwd(), model="gemini-4-hydrogen"
                    )

                self.assertEqual(len(call_cmds), 2)
                self.assertIn("--server", call_cmds[0])
                self.assertNotIn("--server", call_cmds[1])
                self.assertEqual(out["result"], "폴백 성공")
                self.assertEqual(out["session_id"], "s-fb")


if __name__ == "__main__":
    unittest.main()
