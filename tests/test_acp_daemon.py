"""상주 ACP 사이드카 데몬(acp_daemon) · stream-json 변환 · 멀티플렉싱 · 취소/재부착 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.engine.agent_engine as agent_engine
from bot.engine.acp_daemon import (
    ACPDaemonServer,
    ACPJobProcess,
    _resolve_worker_pool_key,
    cancel_acp_job_sync,
    get_acp_daemon_status_sync,
    get_acp_job_status_sync,
    is_acp_job_handle,
    run_acp_daemon_turn,
    start_acp_job_sync,
)
from bot.engine.agy_acp import ACPStreamJsonWriter, normalize_acp_usage
from bot.engine.stream_parser import _parse_stream
from bot.web.stream_watch import extract_stream_events_from_line


class _FakeAsyncReader:
    def __init__(self) -> None:
        self._q: asyncio.Queue[bytes] = asyncio.Queue()

    def push_json(self, obj: dict) -> None:
        self._q.put_nowait((json.dumps(obj) + "\n").encode("utf-8"))

    def push_eof(self) -> None:
        self._q.put_nowait(b"")

    async def readline(self) -> bytes:
        return await self._q.get()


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


def _make_fake_acp_proc(*, slow_prompt: bool = False):
    reader = _FakeAsyncReader()
    err_reader = _FakeAsyncReader()
    err_reader.push_eof()
    state = {"session_seq": 0, "config_calls": [], "cancelled": [], "pending_prompts": {}}

    def _on_msg(msg: dict) -> None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            state["session_seq"] += 1
            sid = f"acp-s-{state['session_seq']}"
            reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid}})
        elif method == "session/resume":
            reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": params["sessionId"]}})
        elif method == "session/close":
            reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_config_option":
            state["config_calls"].append((params.get("sessionId"), params.get("configId"), params.get("value")))
            reader.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/cancel":
            sid = params.get("sessionId")
            state["cancelled"].append(sid)
            pending_id = state["pending_prompts"].pop(sid, None)
            if pending_id is not None:
                reader.push_json({"jsonrpc": "2.0", "id": pending_id, "result": {"stopReason": "cancelled"}})
        elif method == "session/prompt":
            sid = params["sessionId"]
            prompt_text = params["prompt"][0]["text"]
            if slow_prompt:
                state["pending_prompts"][sid] = req_id
                reader.push_json({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "부분응답"}},
                    },
                })
                return
            reader.push_json({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "생각중"}},
                },
            })
            reader.push_json({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc-1",
                        "name": "read_file",
                        "args": {"Path": "/tmp/a.md"},
                        "status": "in_progress",
                    },
                },
            })
            reader.push_json({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "tc-1",
                        "name": "read_file",
                        "status": "completed",
                        "rawOutput": "file-body",
                    },
                },
            })
            reader.push_json({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": f"응답:{prompt_text}"}},
                },
            })
            reader.push_json({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "stopReason": "end_turn",
                    "usage": {
                        "inputTokens": 1000,
                        "outputTokens": 50,
                        "cachedReadTokens": 400,
                        "thoughtTokens": 20,
                        "totalTokens": 1470,
                    },
                },
            })

    proc = MagicMock()
    proc.pid = 42424
    proc.stdin = _FakeAsyncWriter(_on_msg)
    proc.stdout = reader
    proc.stderr = err_reader
    proc.returncode = None
    proc.terminate = MagicMock(side_effect=lambda: setattr(proc, "returncode", 0))
    proc.kill = MagicMock(side_effect=lambda: setattr(proc, "returncode", -9))
    proc.wait = AsyncMock(return_value=0)
    return proc, state


class TestACPPoolAndStreamAdapter(unittest.TestCase):
    def test_worker_pool_key_isolation(self):
        key, sb, am, env = _resolve_worker_pool_key({"sandbox": True, "is_agent_mode": False})
        self.assertEqual((key, sb, am, env), ("sandbox", True, False, {}))

        key2, sb2, am2, env2 = _resolve_worker_pool_key({
            "sandbox": False,
            "is_agent_mode": True,
            "extra_env": {
                "OSHYUN_ORCHESTRATOR_API_URL": "https://127.0.0.1:58392",
                "OSHYUN_ORCHESTRATOR_TOKEN": "tok",
                "OSHYUN_AGENT_ROOM_ID": "__core__",
            },
        })
        self.assertEqual(key2, "agent:__core__")
        self.assertFalse(sb2)
        self.assertTrue(am2)
        self.assertEqual(env2["OSHYUN_AGENT_ROOM_ID"], "__core__")

        # 동적 하위 워커(오케스트레이터 API 없음)는 공용 unsandboxed 풀을 멀티플렉싱 공유
        key3, sb3, _, _ = _resolve_worker_pool_key({
            "sandbox": False,
            "is_agent_mode": False,
            "extra_env": {"OSHYUN_AGENT_ROOM_ID": "room-sub-1"},
        })
        self.assertEqual((key3, sb3), ("unsandboxed", False))

    def test_stream_json_writer_roundtrip_with_parser_and_stream_watch(self):
        with tempfile.TemporaryDirectory() as td:
            out_file = os.path.join(td, "job.jsonl")
            w = ACPStreamJsonWriter(out_file, model="gemini-helium")
            w.open()
            w.emit_init("sess-42", model="gemini-helium")
            w.handle_update({"sessionUpdate": "agent_thought_chunk", "content": {"text": "먼저 "}})
            w.handle_update({"sessionUpdate": "agent_thought_chunk", "content": {"text": "확인"}})
            w.handle_update({
                "sessionUpdate": "tool_call",
                "toolCallId": "c1",
                "name": "read_file",
                "args": {"Path": "/vault/note.md"},
                "status": "in_progress",
            })
            w.handle_update({
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "name": "read_file",
                "status": "completed",
                "rawOutput": "노트 본문",
            })
            w.handle_update({"sessionUpdate": "agent_message_chunk", "content": {"text": "완료!"}})
            w.emit_result(
                text="완료!",
                usage={"inputTokens": 500, "outputTokens": 20, "cachedReadTokens": 100, "totalTokens": 620},
            )
            w.close()

            with open(out_file, encoding="utf-8") as f:
                raw = f.read()

            parsed = _parse_stream(raw, fallback_model="gemini-helium")
            self.assertEqual(parsed["session_id"], "sess-42")
            self.assertEqual(parsed["result"], "완료!")
            self.assertEqual(parsed["model"], "gemini-helium")
            self.assertEqual(parsed["usage"]["input_tokens"], 500)
            self.assertGreater(parsed["cost"], 0.0)

            events = []
            for line in raw.splitlines():
                events.extend(extract_stream_events_from_line(line))
            kinds = [e["kind"] for e in events]
            self.assertIn("thinking", kinds)
            self.assertIn("tool_call", kinds)
            self.assertEqual(events[-1]["kind"], "tool_call")

    def test_normalize_acp_usage_and_handle_detection(self):
        norm = normalize_acp_usage({"inputTokens": 10, "outputTokens": 5, "thoughtTokens": 3, "cachedReadTokens": 20})
        self.assertEqual(norm["input_tokens"], 10)
        self.assertEqual(norm["thinking_tokens"], 3)
        self.assertEqual(norm["cache_read_tokens"], 20)
        self.assertTrue(is_acp_job_handle(-1_000_001))
        self.assertFalse(is_acp_job_handle(12345))
        self.assertFalse(is_acp_job_handle(-1))


class TestACPDaemonEndToEnd(unittest.IsolatedAsyncioTestCase):
    async def test_daemon_persistent_worker_reuse_streaming_and_watch_agent(self):
        with tempfile.TemporaryDirectory() as td:
            sock = os.path.join(td, "acp.sock")
            proc, state = _make_fake_acp_proc()
            server = ACPDaemonServer(socket_path=sock, prewarm=False)
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as mock_spawn:
                await server.start()
                try:
                    # 1. status 확인
                    st = await asyncio.to_thread(get_acp_daemon_status_sync, socket_path=sock)
                    self.assertTrue(st and st["ok"])

                    # 2. 첫 번째 비동기 job (spawn_agent + watch_agent 호환)
                    out1 = os.path.join(td, "j1.jsonl")
                    err1 = os.path.join(td, "j1.err")
                    h1 = await asyncio.to_thread(
                        start_acp_job_sync,
                        {
                            "prompt": "첫번째",
                            "session_id": None,
                            "cwd": td,
                            "model": "gemini-helium",
                            "effort": "medium",
                            "sandbox": True,
                            "is_agent_mode": False,
                            "out_file": out1,
                            "err_file": err1,
                        },
                        socket_path=sock,
                    )
                    self.assertTrue(is_acp_job_handle(h1))
                    job_proc = ACPJobProcess(h1, socket_path=sock)
                    res1 = await agent_engine.watch_agent(
                        out1,
                        pid=job_proc.pid,
                        start_ts=0.0,
                        err_file=err1,
                        proc=job_proc,
                    )
                    self.assertEqual(res1["result"], "응답:첫번째")
                    self.assertEqual(res1["session_id"], "acp-s-1")

                    # 3. 동일 세션 2번째 턴 — 같은 상주 워커 재사용 & set_config_option 캐시 히트(추가 호출 0회!)
                    cfg_before = len(state["config_calls"])
                    res2 = await run_acp_daemon_turn(
                        {
                            "prompt": "두번째",
                            "session_id": "acp-s-1",
                            "cwd": td,
                            "model": "gemini-helium",
                            "effort": "medium",
                            "sandbox": True,
                            "is_agent_mode": False,
                        },
                        socket_path=sock,
                    )
                    self.assertEqual(res2["result"], "응답:두번째")
                    self.assertEqual(mock_spawn.await_count, 1)  # 프로세스 1개만 재사용!
                    self.assertEqual(len(state["config_calls"]), cfg_before)  # 모델/effort 캐시 히트!
                finally:
                    await server.stop()

    async def test_daemon_cancel_job_sends_session_cancel_and_keeps_worker(self):
        with tempfile.TemporaryDirectory() as td:
            sock = os.path.join(td, "acp.sock")
            proc, state = _make_fake_acp_proc(slow_prompt=True)
            server = ACPDaemonServer(socket_path=sock, prewarm=False)
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
                await server.start()
                try:
                    out1 = os.path.join(td, "cancel.jsonl")
                    h1 = await asyncio.to_thread(
                        start_acp_job_sync,
                        {
                            "prompt": "긴작업",
                            "session_id": None,
                            "cwd": td,
                            "model": "gemini-helium",
                            "sandbox": True,
                            "is_agent_mode": False,
                            "out_file": out1,
                        },
                        socket_path=sock,
                    )
                    # 세션이 열리고 prompt가 진입할 시간 대기
                    for _ in range(30):
                        if state["pending_prompts"]:
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(state["pending_prompts"])

                    ok = await asyncio.to_thread(cancel_acp_job_sync, h1, socket_path=sock)
                    self.assertTrue(ok)
                    for _ in range(30):
                        alive, _ = await asyncio.to_thread(get_acp_job_status_sync, h1, socket_path=sock)
                        if not alive:
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(state["cancelled"], ["acp-s-1"])
                    # 상주 워커 프로세스는 죽지 않고 그대로 살아있어야 함!
                    self.assertIsNone(proc.returncode)
                finally:
                    await server.stop()


if __name__ == "__main__":
    unittest.main()
