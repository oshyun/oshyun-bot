"""agy_acp — Antigravity ACP(Agent Client Protocol) JSON-RPC 드라이버 및 비동기 클라이언트."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Callable, Awaitable

from bot.core.bot_logger import logger
from bot.core.paths import LOGS_DIR as _LOGS_DIR
from bot.engine.engine_drivers import AGYEngine, get_instruction_dir
from bot.engine.engine_sandbox import SANDBOX_ENABLED
from bot.engine.usage_pricing import _resolve_agy_bin

ProgressCb = Callable[[str], Awaitable[None]]


class ACPTransportError(RuntimeError):
    """ACP 프로세스 기동, 초기화 또는 세션 수립 단계에서 발생한 전송 계층 오류."""


def _collect_acp_dirs_and_prompt(
    *,
    workdir: str,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
) -> tuple[list[str], str]:
    """ACP 세션에 마운트할 추가 디렉토리 목록과 시스템 지침 요약 경로를 수집한다."""
    common_dir = get_instruction_dir("common")
    mode_name = (
        "orchestrator"
        if orchestrator
        else (
            "expert_vault"
            if expert_vault
            else ("expert_coding" if expert_coding else "web")
        )
    )
    mode_dir = get_instruction_dir(mode_name)
    target_agent_id = agent_id or (
        "__core__"
        if orchestrator
        else ("__expert_vault__" if expert_vault else ("__expert_coding__" if expert_coding else None))
    )
    if target_agent_id:
        try:
            import bot.core.agent_configs as agent_configs
            rt_dir = agent_configs.get_runtime_instruction_dir(target_agent_id)
            if rt_dir and os.path.isdir(rt_dir):
                mode_dir = rt_dir
        except Exception:
            pass

    mounted: list[str] = []
    seen: set[str] = set()
    real_workdir = os.path.realpath(workdir) if workdir else ""

    def _add(path_val: str | None) -> None:
        if not path_val:
            return
        rp = os.path.realpath(os.path.expanduser(path_val))
        if os.path.isdir(rp) and rp != real_workdir and rp not in seen:
            seen.add(rp)
            mounted.append(rp)

    _add(common_dir)
    _add(mode_dir)
    if add_dirs:
        for d in add_dirs:
            if isinstance(d, str) and d.strip():
                _add(d.strip())
    elif workdir and not orchestrator:
        _add(workdir)

    return mounted, mode_dir


class AGYACPEngine(AGYEngine):
    """`agy acp --stdio --process-per-session` 기반 구조화 JSON-RPC 엔진 드라이버."""

    name = "agy-acp"
    label = "AGY ACP"

    def build_cmd(
        self,
        prompt: str,
        session_id: str | None,
        *,
        workdir: str,
        model: str,
        effort: str | None,
        extra_args: list[str] | None,
        slash_commands: bool,
        sandbox: bool | None,
        orchestrator: bool = False,
        expert_vault: bool = False,
        expert_coding: bool = False,
        web: bool = False,
        extra_env: dict[str, str] | None = None,
        agent_id: str | None = None,
        add_dirs: list[str] | None = None,
    ) -> dict[str, Any]:
        agy_cmd = _resolve_agy_bin()
        is_agent_mode = bool(orchestrator or expert_vault or expert_coding or agent_id)
        mounted_dirs, mode_dir = _collect_acp_dirs_and_prompt(
            workdir=workdir,
            orchestrator=orchestrator,
            expert_vault=expert_vault,
            expert_coding=expert_coding,
            agent_id=agent_id,
            add_dirs=add_dirs,
        )

        cmd = [
            agy_cmd,
            "acp",
            "--stdio",
            "--process-per-session",
            "--dangerously-skip-permissions",
        ]
        acp_log = os.path.join(_LOGS_DIR, "agy-acp.log")
        cmd += ["--log-file", acp_log]

        for d in mounted_dirs:
            cmd += ["--add-dir", d]

        use_sandbox = SANDBOX_ENABLED if sandbox is None else sandbox
        if use_sandbox and not is_agent_mode:
            cmd += ["--sandbox"]
        if extra_args:
            cmd += extra_args

        resolved_model, valid_effort = self.resolve_model_and_effort(model, effort)

        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        for k in (
            "ANTIGRAVITY_AGENT",
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            "ANTIGRAVITY_PROJECT_ID",
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_TRAJECTORY_ID",
        ):
            env.pop(k, None)
        if extra_env:
            env.update(extra_env)

        effective_workdir = workdir or (mode_dir if orchestrator else get_instruction_dir("common"))
        return {
            "cmd": cmd,
            "env": env,
            "workdir": effective_workdir,
            "acp_params": {
                "prompt": prompt,
                "session_id": session_id,
                "cwd": os.path.realpath(effective_workdir) if os.path.isdir(effective_workdir) else os.getcwd(),
                "model": resolved_model,
                "effort": valid_effort,
                "additional_directories": mounted_dirs,
            },
        }


def _extract_chunk_text(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return content["text"]
        parts = content.get("parts")
        if isinstance(parts, list):
            return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    if isinstance(update.get("text"), str):
        return update["text"]
    if isinstance(update.get("delta"), str):
        return update["delta"]
    return ""


class ACPClient:
    """단일 ACP stdio 서브프로세스와의 비동기 JSON-RPC 2.0 통신을 관리한다."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._reader_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._reader_task is None:
            self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        try:
            while True:
                raw = await self.proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                if msg_id is not None and msg_id in self._pending:
                    fut = self._pending.pop(msg_id)
                    if not fut.done():
                        fut.set_result(msg)
                else:
                    await self._notifications.put(msg)
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ACPTransportError("ACP stdout 스트림이 조기 종료되었습니다."))
            self._pending.clear()
            await self._notifications.put({"_eof": True})

    async def request(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        if self.proc.stdin is None:
            raise ACPTransportError("ACP stdin 파이프가 없습니다.")
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
        self.proc.stdin.write(payload.encode("utf-8"))
        await self.proc.stdin.drain()
        resp = await (asyncio.wait_for(fut, timeout=timeout) if timeout > 0 else fut)
        if "error" in resp and resp["error"] is not None:
            err = resp["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise ACPTransportError(f"ACP {method} 오류: {msg}")
        res = resp.get("result")
        return res if isinstance(res, dict) else {}

    async def initialize(self) -> dict[str, Any]:
        return await self.request(
            "initialize",
            {"protocolVersion": 1, "clientCapabilities": {}},
            timeout=15.0,
        )

    async def open_session(
        self,
        *,
        cwd: str,
        session_id: str | None = None,
        additional_directories: list[str] | None = None,
    ) -> str:
        if session_id:
            try:
                load_params: dict[str, Any] = {
                    "sessionId": session_id,
                    "cwd": cwd,
                    "mcpServers": [],
                }
                if additional_directories:
                    load_params["additionalDirectories"] = list(additional_directories)
                res = await self.request("session/load", load_params, timeout=20.0)
                return str(res.get("sessionId") or session_id)
            except Exception as exc:
                logger.debug("[agy_acp] session/load(%s) 실패, 신규 세션 생성으로 폴백: %s", session_id, exc)

        new_params: dict[str, Any] = {"cwd": cwd, "mcpServers": []}
        if additional_directories:
            new_params["additionalDirectories"] = list(additional_directories)
        res = await self.request("session/new", new_params, timeout=20.0)
        new_sid = str(res.get("sessionId") or "").strip()
        if not new_sid:
            raise ACPTransportError("ACP session/new 응답에 sessionId가 없습니다.")
        return new_sid

    async def configure_session(
        self,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        for config_id, value in (("model", model), ("thought_level", effort)):
            if not value:
                continue
            try:
                await self.request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": config_id, "value": value},
                    timeout=10.0,
                )
            except Exception as exc:
                logger.debug("[agy_acp] %s 설정 생략(%s): %s", config_id, value, exc)

    async def prompt_turn(
        self,
        session_id: str,
        prompt_text: str,
        *,
        on_progress: ProgressCb | None = None,
        timeout: int = 0,
    ) -> dict[str, Any]:
        req_coro = self.request(
            "session/prompt",
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": prompt_text}],
            },
            timeout=float(timeout) if timeout and timeout > 0 else 0.0,
        )
        req_task = asyncio.create_task(req_coro)
        text_chunks: list[str] = []
        feed_lines: list[str] = []

        try:
            while not req_task.done():
                notif_task = asyncio.create_task(self._notifications.get())
                done_set, _ = await asyncio.wait(
                    {req_task, notif_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if notif_task in done_set:
                    notif = notif_task.result()
                    if notif.get("_eof"):
                        break
                    await self._handle_notification(notif, text_chunks, feed_lines, on_progress)
                else:
                    notif_task.cancel()

            while not self._notifications.empty():
                notif = self._notifications.get_nowait()
                if notif.get("_eof"):
                    break
                await self._handle_notification(notif, text_chunks, feed_lines, on_progress)

            res = await req_task
        except Exception:
            if not req_task.done():
                req_task.cancel()
            raise

        final_text = "".join(text_chunks).strip()
        if not final_text and isinstance(res.get("text"), str):
            final_text = res["text"].strip()
        meta_usage = ((res.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
        cost = None
        if isinstance(meta_usage, dict) and meta_usage.get("cost") is not None:
            cost = meta_usage.get("cost")
        return {
            "result": final_text or "(결과 없음)",
            "session_id": session_id,
            "cost": cost,
            "model": res.get("model"),
            "stop_reason": res.get("stopReason"),
        }

    async def _handle_notification(
        self,
        notif: dict[str, Any],
        text_chunks: list[str],
        feed_lines: list[str],
        on_progress: ProgressCb | None,
    ) -> None:
        if notif.get("method") != "session/update":
            return
        params = notif.get("params") or {}
        update = params.get("update") if isinstance(params.get("update"), dict) else params
        kind = str(update.get("sessionUpdate") or update.get("type") or "")
        if kind == "agent_message_chunk":
            chunk = _extract_chunk_text(update)
            if chunk:
                text_chunks.append(chunk)
        elif kind == "agent_thought_chunk":
            chunk = _extract_chunk_text(update).strip()
            if chunk and on_progress is not None:
                feed_lines.append(f"💭 {chunk[:120]}")
                await on_progress("\n".join(feed_lines[-20:]))
        elif kind in ("tool_call", "tool_call_update"):
            title = str(update.get("title") or update.get("name") or update.get("tool") or "도구 실행")
            status = str(update.get("status") or "")
            if on_progress is not None:
                feed_lines.append(f"🔧 {title} ({status})" if status else f"🔧 {title}")
                await on_progress("\n".join(feed_lines[-20:]))

    async def close(self) -> None:
        if self._reader_task is not None and not self._reader_task.done():
            self._reader_task.cancel()
        if self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()


async def run_acp_turn(
    invocation: dict[str, Any],
    *,
    timeout: int = 0,
    on_progress: ProgressCb | None = None,
) -> dict[str, Any]:
    """`AGYACPEngine.build_cmd()` 결과로 ACP 턴을 1회 실행하고 결과 dict 를 반환한다."""
    acp_params = invocation.get("acp_params") or {}
    proc = await asyncio.create_subprocess_exec(
        *invocation["cmd"],
        cwd=invocation["workdir"],
        env=invocation["env"],
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024,
    )
    client = ACPClient(proc)
    client.start()
    try:
        await client.initialize()
        sid = await client.open_session(
            cwd=str(acp_params.get("cwd") or invocation["workdir"]),
            session_id=acp_params.get("session_id"),
            additional_directories=acp_params.get("additional_directories"),
        )
        await client.configure_session(
            sid,
            model=acp_params.get("model"),
            effort=acp_params.get("effort"),
        )
        out = await client.prompt_turn(
            sid,
            str(acp_params.get("prompt") or ""),
            on_progress=on_progress,
            timeout=timeout,
        )
        if not out.get("model"):
            out["model"] = acp_params.get("model")
        return out
    finally:
        await client.close()
