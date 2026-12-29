"""AGY CLI(-p) 명령 구성 및 AGYACPEngine(agy acp) 드라이버 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.engine.agent_engine as agent_engine
import bot.engine.engine_drivers as engine_drivers
from bot.engine.agy_acp import ACPStreamJsonWriter, ACPTransportError, AGYACPEngine, run_acp_turn


class TestAgyCliBuildCmd(unittest.TestCase):
    def test_print_mode_never_attaches_interactive_only_server_flag(self):
        inv = engine_drivers.AGYEngine().build_cmd(
            "hello", None, workdir=os.getcwd(), model="gemini-4-hydrogen",
            effort="medium", extra_args=None, slash_commands=False, sandbox=False,
        )
        self.assertIn("-p", inv["cmd"])
        self.assertNotIn("--server", inv["cmd"])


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
                self.assertEqual(inv["cmd"][1:4], ["acp", "--stdio", "--dangerously-skip-permissions"])
                self.assertEqual(inv["acp_params"]["session_id"], "sess-prev")
                self.assertEqual(inv["acp_params"]["model"], "gemini-helium")
                self.assertEqual(inv["acp_params"]["effort"], "low")

            # spawn_agent(detach/reattach)는 AGY_ENGINE_MODE=acp여도 CLI 계약을 유지
            with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp"}):
                cli_inv = agent_engine._build_invocation(
                    "질문", None, workdir=tmpdir, model="gemini-4-hydrogen", force_cli=True
                )
                self.assertIn("-p", cli_inv["cmd"])
                self.assertNotIn("acp", cli_inv["cmd"])
                self.assertNotIn("--server", cli_inv["cmd"])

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
            elif method in ("session/resume", "session/load"):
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

        self.assertEqual(
            sent_methods,
            ["initialize", "session/resume", "session/load", "session/new", "session/set_config_option", "session/set_config_option", "session/prompt"],
        )
        self.assertEqual(res["session_id"], "acp-sess-1")
        self.assertEqual(res["result"], "최종 응답입니다.")
        self.assertEqual(res["cost"], 0.0012)
        self.assertTrue(any("read_file" in p for p in progress_updates))

    async def test_run_agent_falls_back_from_acp_error_to_cli(self):
        with patch.dict(os.environ, {"AGY_ENGINE_MODE": "acp", "AGY_ACP_DAEMON_ENABLED": "0"}):
            with patch("bot.engine.agy_acp.run_acp_turn", AsyncMock(side_effect=ACPTransportError("acp down"))):
                call_cmds: list[list[str]] = []

                async def _fake_subproc(*cmd, **kwargs):
                    call_cmds.append(list(cmd))
                    proc = MagicMock()
                    proc.stderr = _FakeAsyncReader()
                    proc.stdout = _FakeAsyncReader()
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

                self.assertEqual(len(call_cmds), 1)
                self.assertIn("-p", call_cmds[0])
                self.assertNotIn("--server", call_cmds[0])
                self.assertEqual(out["result"], "폴백 성공")
                self.assertEqual(out["session_id"], "s-fb")

    def test_acp_stream_writer_resets_intermediate_text_after_tool_and_preserves_before_final(self):
        """AcpStreamJsonWriter 는 도구/사고 이후 최종 답변이 시작되면 중간 문구를 제거하고, 미완료 시에는 보존한다."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, "out.jsonl")
            writer = ACPStreamJsonWriter(out_file, model="gemini-helium")
            writer.open()
            writer.emit_init("sess-seg")
            writer.handle_update({
                "sessionUpdate": "tool_call",
                "toolCallId": "tc-1",
                "name": "run_command",
                "status": "in_progress",
            })
            writer.handle_update({
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "단위 테스트 대기 중입니다."},
            })
            writer.handle_update({
                "sessionUpdate": "tool_call_update",
                "toolCallId": "tc-1",
                "status": "completed",
            })
            # 최종 답변이 오기 전에는 진행 문구가 보존됨(취소/실패 대비)
            self.assertEqual(writer.accumulated_text, "단위 테스트 대기 중입니다.")

            # 공백 청크만으로는 초기화되지 않고 실제 최종 답변 시작 시 교체됨
            writer.handle_update({
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "  \n"},
            })
            self.assertEqual(writer.accumulated_text, "단위 테스트 대기 중입니다.")

            writer.handle_update({
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "최종 "},
            })
            writer.handle_update({
                "sessionUpdate": "agent_message_chunk",
                "content": {"text": "답변입니다."},
            })
            writer.emit_result(status="OK")
            writer.close()

            with open(out_file, encoding="utf-8") as f:
                events = [json.loads(line) for line in f if line.strip()]
            result_ev = [ev for ev in events if ev.get("event") == "result"][-1]
            self.assertEqual(result_ev["result"]["response"], "최종 답변입니다.")


class TestAgentEngineWorkdirFallback(unittest.TestCase):
    def test_build_invocation_workdir_fallback(self):
        """존재하지 않는 workdir 로 호출 시 ROOT_DIR 또는 WORKDIR 로 자동 폴백되는지 검증."""
        from bot.core.paths import ROOT_DIR, WORKDIR
        import bot.engine.agent_engine as agent_engine

        fake_engine = MagicMock()
        fake_engine.build_cmd.return_value = {"cmd": ["echo"], "workdir": "dummy", "env": {}}

        with patch("bot.engine.agent_engine.get_engine_instance", return_value=fake_engine):
            agent_engine._build_invocation("test", None, workdir="/nonexistent/path/xyz", model="test-model")
            self.assertEqual(fake_engine.build_cmd.call_args[1]["workdir"], os.path.realpath(WORKDIR))

            fake_engine.reset_mock()
            agent_engine._build_invocation("test", None, workdir="/nonexistent/path/xyz", model="test-model", expert_coding=True)
            self.assertEqual(fake_engine.build_cmd.call_args[1]["workdir"], os.path.realpath(ROOT_DIR))


if __name__ == "__main__":
    unittest.main()
