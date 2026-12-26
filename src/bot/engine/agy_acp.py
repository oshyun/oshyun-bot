"""agy_acp — Antigravity ACP(Agent Client Protocol) 멀티플렉싱 클라이언트 및 stream-json 어댑터.

단일 상주 `agy acp --stdio` 프로세스 위에서 다수의 세션을 병렬 멀티플렉싱 실행하며,
세션 재개(`session/resume` ~6ms)·신규 생성(`session/new` ~12ms)·설정 캐싱·즉시 취소(`session/cancel`)를 지원한다.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Awaitable, Callable

from bot.core.bot_logger import logger
from bot.core.paths import LOGS_DIR as _LOGS_DIR, ROOT_DIR as _ROOT_DIR
from bot.engine.engine_drivers import AGYEngine, get_instruction_dir
from bot.engine.engine_sandbox import SANDBOX_ENABLED
from bot.engine.usage_pricing import _calc_cost, _resolve_agy_bin

ProgressCb = Callable[[str], Awaitable[None]]


class ACPTransportError(RuntimeError):
    """ACP 프로세스 기동, 초기화 또는 세션 수립 단계에서 발생한 전송 계층 오류."""


def normalize_acp_usage(raw_usage: dict[str, Any] | None) -> dict[str, int]:
    """ACP `usage`/`turnUsage` 딕셔너리를 봇 표준 snake_case 토큰 사전으로 정규화한다."""
    if not isinstance(raw_usage, dict):
        return {}
    in_tok = int(raw_usage.get("inputTokens") or raw_usage.get("input_tokens") or 0)
    out_tok = int(raw_usage.get("outputTokens") or raw_usage.get("output_tokens") or 0)
    thought_tok = int(
        raw_usage.get("thoughtTokens")
        or raw_usage.get("thinkingTokens")
        or raw_usage.get("thinking_tokens")
        or 0
    )
    cache_read = int(
        raw_usage.get("cachedReadTokens")
        or raw_usage.get("cacheReadInputTokens")
        or raw_usage.get("cache_read_tokens")
        or 0
    )
    cache_write = int(
        raw_usage.get("cachedWriteTokens")
        or raw_usage.get("cacheCreationInputTokens")
        or raw_usage.get("cache_write_tokens")
        or 0
    )
    total_tok = int(
        raw_usage.get("totalTokens")
        or raw_usage.get("total_tokens")
        or (in_tok + out_tok + cache_read + cache_write)
    )
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "thinking_tokens": thought_tok,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": total_tok,
    }


def _collect_acp_dirs_and_prompt(
    *,
    workdir: str,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
) -> tuple[list[str], str]:
    """ACP 세션에 마운트할 추가 디렉토리 목록과 모드 지침 경로를 수집한다."""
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
    is_agent_mode = bool(orchestrator or expert_vault or expert_coding or agent_id)

    def _add(path_val: str | None) -> None:
        if not path_val:
            return
        rp = os.path.realpath(os.path.expanduser(path_val))
        if os.path.isdir(rp) and rp != real_workdir and rp not in seen:
            seen.add(rp)
            mounted.append(rp)

    _add(common_dir)
    _add(mode_dir)
    if add_dirs is not None:
        for d in add_dirs:
            if isinstance(d, str) and d.strip():
                _add(d.strip())
    else:
        if workdir and not orchestrator:
            _add(workdir)
        if is_agent_mode:
            _add(os.path.join(_ROOT_DIR, "scripts"))

    return mounted, mode_dir


def build_clean_acp_env(
    *,
    is_agent_mode: bool = False,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """AGY ACP 프로세스에 전달할 오염 없는 환경변수 사전을 구성한다."""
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
    if is_agent_mode:
        scripts_dir = os.path.join(_ROOT_DIR, "scripts")
        env["PATH"] = f"{scripts_dir}:{env.get('PATH', '')}"
    if extra_env:
        env.update(extra_env)
    return env


class AGYACPEngine(AGYEngine):
    """`agy acp --stdio` 기반 구조화 JSON-RPC 엔진 드라이버."""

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
            "--dangerously-skip-permissions",
        ]
        acp_log = os.path.join(_LOGS_DIR, "agy-acp.log")
        cmd += ["--log-file", acp_log]

        use_sandbox = SANDBOX_ENABLED if sandbox is None else sandbox
        if use_sandbox and not is_agent_mode:
            cmd += ["--sandbox"]
        if extra_args:
            cmd += extra_args

        resolved_model, valid_effort = self.resolve_model_and_effort(model, effort)
        env = build_clean_acp_env(is_agent_mode=is_agent_mode, extra_env=extra_env)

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
                "sandbox": bool(use_sandbox and not is_agent_mode),
                "is_agent_mode": is_agent_mode,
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


def _extract_tool_output_text(update: dict[str, Any]) -> str:
    """`tool_call_update` 알림에서 도구 실행 결과 미리보기 텍스트를 추출한다."""
    for key in ("rawOutput", "output", "result"):
        val = update.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            for sub in ("text", "output", "content", "stdout"):
                sv = val.get(sub)
                if isinstance(sv, str) and sv.strip():
                    return sv.strip()
    content = update.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            inner = item.get("content")
            if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                parts.append(inner["text"])
            elif isinstance(item.get("text"), str):
                parts.append(item["text"])
        if parts:
            return "\n".join(parts).strip()
    return ""


class ACPStreamJsonWriter:
    """ACP `session/update` 이벤트를 기존 AGY `stream-json` 파일 포맷으로 실시간 기록한다.

    웹 서버(`watch_agent`, `stream_watch`, `stream_parser`)와 100% 호환되는 JSONL 라인을
    `out_file`에 즉시 flush 하여 실시간 thinking·도구·텍스트 스트리밍과 재부착을 그대로 유지한다.
    """

    def __init__(self, out_file: str, *, model: str | None = None) -> None:
        self.out_file = out_file
        self.model = model or ""
        self.session_id: str | None = None
        self._fp: Any = None
        self._step_counter = 0
        self._thought_chunks: list[str] = []
        self._text_chunks: list[str] = []
        self._active_tools: dict[str, dict[str, Any]] = {}
        self._latest_usage: dict[str, int] = {}
        self._closed = False

    def open(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.out_file)), exist_ok=True)
        self._fp = open(self.out_file, "a", encoding="utf-8", buffering=1)

    def _emit(self, obj: dict[str, Any]) -> None:
        if self._fp is None or self._closed:
            return
        try:
            self._fp.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self._fp.flush()
        except Exception as exc:
            logger.warning("[agy_acp] stream-json 기록 실패(%s): %s", self.out_file, exc)

    def emit_init(self, session_id: str, model: str | None = None) -> None:
        self.session_id = session_id
        if model:
            self.model = model
        self._emit({
            "event": "init",
            "conversation_id": session_id,
            "init": {"model": self.model},
        })

    def handle_update(self, update: dict[str, Any]) -> None:
        kind = str(update.get("sessionUpdate") or update.get("type") or "")
        if kind == "agent_message_chunk":
            chunk = _extract_chunk_text(update)
            if chunk:
                self._thought_chunks.clear()
                self._text_chunks.append(chunk)
                self._emit({
                    "event": "step_update",
                    "step_update": {
                        "step_type": "agent_response",
                        "state": "ACTIVE",
                        "conversation_id": self.session_id,
                        "text_delta": chunk,
                    },
                })
        elif kind == "agent_thought_chunk":
            chunk = _extract_chunk_text(update)
            if chunk:
                self._thought_chunks.append(chunk)
                self._emit({
                    "event": "step_update",
                    "step_update": {
                        "step_type": "thought",
                        "state": "ACTIVE",
                        "conversation_id": self.session_id,
                        "text": "".join(self._thought_chunks).strip(),
                    },
                })
        elif kind in ("tool_call", "tool_call_update"):
            self._thought_chunks.clear()
            call_id = str(update.get("toolCallId") or update.get("id") or f"call-{self._step_counter}")
            status = str(update.get("status") or "").lower()
            tool_name = str(update.get("name") or update.get("title") or update.get("tool") or "tool")
            params = update.get("args") or update.get("rawInput") or {}
            if not isinstance(params, dict):
                params = {}

            info = self._active_tools.get(call_id)
            if info is None:
                self._step_counter += 1
                info = {
                    "step_index": self._step_counter,
                    "tool_name": tool_name,
                    "started_at": time.monotonic(),
                    "finished": False,
                }
                self._active_tools[call_id] = info
                self._emit({
                    "event": "step_update",
                    "step_update": {
                        "step_type": "tool",
                        "state": "ACTIVE",
                        "step_index": info["step_index"],
                        "conversation_id": self.session_id,
                        "tool_name": tool_name,
                        "tool_info": {"parameters": params},
                    },
                })
            if status in ("completed", "done", "failed", "error", "cancelled") and not info.get("finished"):
                info["finished"] = True
                dur = round(max(0.0, time.monotonic() - float(info["started_at"])), 3)
                out_text = _extract_tool_output_text(update)
                self._emit({
                    "event": "step_update",
                    "step_update": {
                        "step_type": "tool",
                        "state": "ERROR" if status in ("failed", "error", "cancelled") else "DONE",
                        "step_index": info["step_index"],
                        "conversation_id": self.session_id,
                        "tool_name": info["tool_name"],
                        "duration_seconds": dur,
                        "tool_info": {"output": out_text} if out_text else {},
                    },
                })
        elif kind == "usage_update":
            turn_usage = ((update.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
            if isinstance(turn_usage, dict):
                self._latest_usage = normalize_acp_usage(turn_usage)

    def emit_result(
        self,
        *,
        text: str | None = None,
        usage: dict[str, Any] | None = None,
        status: str = "OK",
        error: str | None = None,
    ) -> None:
        final_text = text if text is not None else "".join(self._text_chunks).strip()
        norm_usage = normalize_acp_usage(usage) if usage else dict(self._latest_usage)
        res_payload: dict[str, Any] = {
            "conversation_id": self.session_id,
            "status": status,
            "response": final_text,
            "usage": norm_usage,
        }
        if error:
            res_payload["error"] = error
        if status == "ERROR":
            self._emit({
                "event": "step_update",
                "step_update": {
                    "step_type": "error_message",
                    "state": "ERROR",
                    "conversation_id": self.session_id,
                    "text": error or final_text or "실행 오류",
                },
            })
            res_payload["turn_error"] = True
        self._emit({"event": "result", "result": res_payload})

    @property
    def accumulated_text(self) -> str:
        return "".join(self._text_chunks).strip()

    @property
    def latest_usage(self) -> dict[str, int]:
        return dict(self._latest_usage)

    def close(self) -> None:
        if self._fp is not None and not self._closed:
            self._closed = True
            try:
                self._fp.close()
            except Exception:
                pass


class ACPClient:
    """단일 ACP stdio 서브프로세스와의 멀티플렉싱 비동기 JSON-RPC 2.0 클라이언트.

    하나의 상주 `agy acp --stdio` 프로세스 위에서 여러 `sessionId`의 턴을 동시에 병렬 실행할 수 있다.
    """

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._session_queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._fallback_notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._eof = False
        # 상주 세션 메타 캐시: sid -> {"cwd": str, "add_dirs": tuple, "model": str|None, "effort": str|None, "last_used": float}
        self._open_sessions: dict[str, dict[str, Any]] = {}
        # 세션 락은 캐시 퇴출 시에도 유실되지 않도록 별도 맵으로 관리
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._last_used_at = time.monotonic()

    @property
    def is_alive(self) -> bool:
        return not self._closed and not self._eof and self.proc.returncode is None

    def start(self) -> None:
        if self._reader_task is None:
            self._reader_task = asyncio.create_task(self._read_loop())
        if self._stderr_task is None and self.proc.stderr is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        try:
            while True:
                line = await self.proc.stderr.readline()
                if not line:
                    break
        except Exception:
            pass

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
                    params = msg.get("params")
                    sid = params.get("sessionId") if isinstance(params, dict) else None
                    if sid and sid in self._session_queues:
                        await self._session_queues[sid].put(msg)
                    elif len(self._session_queues) == 1 and not sid:
                        only_q = next(iter(self._session_queues.values()))
                        await only_q.put(msg)
                    else:
                        await self._fallback_notifications.put(msg)
        finally:
            self._eof = True
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ACPTransportError("ACP stdout 스트림이 조기 종료되었습니다."))
            self._pending.clear()
            for q in list(self._session_queues.values()):
                await q.put({"_eof": True})
            await self._fallback_notifications.put({"_eof": True})

    async def request(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        if self.proc.stdin is None or not self.is_alive:
            raise ACPTransportError("ACP 프로세스가 종료되었거나 stdin 파이프가 없습니다.")
        self._last_used_at = time.monotonic()
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        payload = (json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n").encode("utf-8")
        try:
            async with self._write_lock:
                self.proc.stdin.write(payload)
                await self.proc.stdin.drain()
        except Exception as exc:
            self._pending.pop(req_id, None)
            raise ACPTransportError(f"ACP {method} 전송 실패: {exc}") from exc
        try:
            resp = await (asyncio.wait_for(fut, timeout=timeout) if timeout > 0 else fut)
        except Exception:
            self._pending.pop(req_id, None)
            raise
        if "error" in resp and resp["error"] is not None:
            err = resp["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise ACPTransportError(f"ACP {method} 오류: {msg}")
        res = resp.get("result")
        return res if isinstance(res, dict) else {}

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        if self.proc.stdin is None or not self.is_alive:
            return
        payload = (json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n").encode("utf-8")
        async with self._write_lock:
            self.proc.stdin.write(payload)
            await self.proc.stdin.drain()

    async def initialize(self) -> dict[str, Any]:
        return await self.request(
            "initialize",
            {"protocolVersion": 1, "clientCapabilities": {}},
            timeout=15.0,
        )

    def get_session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    async def open_session(
        self,
        *,
        cwd: str,
        session_id: str | None = None,
        additional_directories: list[str] | None = None,
    ) -> str:
        """세션을 재사용(0ms)·재개(`session/resume` ~6ms)·신규 생성(`session/new` ~12ms) 순으로 확보한다."""
        add_tuple = tuple(additional_directories or ())
        if session_id:
            sess_lock = self.get_session_lock(session_id)
            async with sess_lock:
                cached = self._open_sessions.get(session_id)
                if cached and cached.get("opened") and cached.get("cwd") == cwd and cached.get("add_dirs") == add_tuple:
                    now_mono = time.monotonic()
                    self._last_used_at = now_mono
                    cached["last_used"] = now_mono
                    return session_id
                if cached and cached.get("opened"):
                    try:
                        await self.request("session/close", {"sessionId": session_id}, timeout=5.0)
                    except Exception:
                        pass
                    cached["opened"] = False

                resume_params: dict[str, Any] = {
                    "sessionId": session_id,
                    "cwd": cwd,
                    "mcpServers": [],
                }
                if add_tuple:
                    resume_params["additionalDirectories"] = list(add_tuple)
                for method in ("session/resume", "session/load"):
                    try:
                        res = await self.request(method, resume_params, timeout=20.0)
                        resolved_sid = str(res.get("sessionId") or session_id)
                        now_mono = time.monotonic()
                        self._last_used_at = now_mono
                        self._open_sessions[resolved_sid] = {
                            "opened": True,
                            "cwd": cwd,
                            "add_dirs": add_tuple,
                            "model": None,
                            "effort": None,
                            "last_used": now_mono,
                        }
                        self._trim_open_sessions(keep_sid=resolved_sid)
                        return resolved_sid
                    except Exception as exc:
                        logger.debug("[agy_acp] %s(%s) 실패: %s", method, session_id, exc)

        new_params: dict[str, Any] = {"cwd": cwd, "mcpServers": []}
        if add_tuple:
            new_params["additionalDirectories"] = list(add_tuple)
        res = await self.request("session/new", new_params, timeout=30.0)
        new_sid = str(res.get("sessionId") or "").strip()
        if not new_sid:
            raise ACPTransportError("ACP session/new 응답에 sessionId가 없습니다.")
        self._open_sessions[new_sid] = {
            "opened": True,
            "cwd": cwd,
            "add_dirs": add_tuple,
            "model": None,
            "effort": None,
            "last_used": time.monotonic(),
        }
        self._trim_open_sessions(keep_sid=new_sid)
        return new_sid

    def _trim_open_sessions(self, *, keep_sid: str, max_sessions: int = 50) -> None:
        if len(self._open_sessions) <= max_sessions:
            return
        victims = [
            (float(m.get("last_used") or 0.0), sid)
            for sid, m in self._open_sessions.items()
            if sid != keep_sid
            and sid not in self._session_queues
            and not (self._session_locks.get(sid) and self._session_locks[sid].locked())
        ]
        victims.sort()
        for _, old_sid in victims[: max(0, len(self._open_sessions) - max_sessions)]:
            self._open_sessions.pop(old_sid, None)

    async def configure_session(
        self,
        session_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        meta = self._open_sessions.setdefault(session_id, {})
        for config_id, cache_key, value in (
            ("model", "model", model),
            ("thought_level", "effort", effort),
        ):
            if not value or meta.get(cache_key) == value:
                continue
            try:
                await self.request(
                    "session/set_config_option",
                    {"sessionId": session_id, "configId": config_id, "value": value},
                    timeout=10.0,
                )
                meta[cache_key] = value
            except Exception as exc:
                logger.debug("[agy_acp] %s 설정 생략(%s): %s", config_id, value, exc)

    async def cancel_session(self, session_id: str) -> None:
        """실행 중인 세션의 현재 턴을 즉시 취소한다(`session/cancel`)."""
        try:
            await self.notify("session/cancel", {"sessionId": session_id})
        except Exception as exc:
            logger.debug("[agy_acp] session/cancel(%s) 전송 실패: %s", session_id, exc)

    async def close_session(self, session_id: str) -> None:
        self._open_sessions.pop(session_id, None)
        try:
            await self.request("session/close", {"sessionId": session_id}, timeout=5.0)
        except Exception:
            pass

    async def prompt_turn(
        self,
        session_id: str,
        prompt_text: str,
        *,
        on_progress: ProgressCb | None = None,
        stream_writer: ACPStreamJsonWriter | None = None,
        model: str | None = None,
        timeout: int = 0,
    ) -> dict[str, Any]:
        sess_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._session_queues[session_id] = sess_queue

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
        latest_usage: dict[str, int] = {}

        async def _dispatch_notif(notif: dict[str, Any]) -> None:
            if notif.get("method") != "session/update":
                return
            params = notif.get("params") or {}
            update = params.get("update") if isinstance(params.get("update"), dict) else params
            if stream_writer is not None:
                stream_writer.handle_update(update)
            await self._handle_notification(update, text_chunks, feed_lines, latest_usage, on_progress)

        try:
            while not req_task.done():
                notif_task = asyncio.create_task(sess_queue.get())
                done_set, _ = await asyncio.wait(
                    {req_task, notif_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if notif_task in done_set:
                    notif = notif_task.result()
                    if notif.get("_eof"):
                        break
                    await _dispatch_notif(notif)
                else:
                    notif_task.cancel()

            while not sess_queue.empty():
                notif = sess_queue.get_nowait()
                if notif.get("_eof"):
                    break
                await _dispatch_notif(notif)

            res = await req_task
        except asyncio.TimeoutError:
            await self.cancel_session(session_id)
            if not req_task.done():
                req_task.cancel()
            raise
        except Exception:
            if not req_task.done():
                req_task.cancel()
            raise
        finally:
            self._session_queues.pop(session_id, None)

        final_text = "".join(text_chunks).strip()
        if not final_text and isinstance(res.get("text"), str):
            final_text = res["text"].strip()

        raw_usage = (
            res.get("usage")
            or ((res.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
        )
        norm_usage = normalize_acp_usage(raw_usage) if isinstance(raw_usage, dict) else latest_usage
        actual_model = res.get("model") or model
        cost = None
        if isinstance(raw_usage, dict) and raw_usage.get("cost") is not None:
            cost = raw_usage.get("cost")
        elif isinstance(((res.get("_meta") or {}).get("antigravity") or {}).get("turnUsage"), dict):
            tu = res["_meta"]["antigravity"]["turnUsage"]
            if tu.get("cost") is not None:
                cost = tu.get("cost")
        if cost is None and actual_model and norm_usage:
            cost = _calc_cost(actual_model, norm_usage)

        return {
            "result": final_text or "(결과 없음)",
            "session_id": session_id,
            "cost": cost,
            "model": actual_model,
            "usage": norm_usage,
            "stop_reason": res.get("stopReason"),
        }

    async def _handle_notification(
        self,
        update: dict[str, Any],
        text_chunks: list[str],
        feed_lines: list[str],
        latest_usage: dict[str, int],
        on_progress: ProgressCb | None,
    ) -> None:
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
        elif kind == "usage_update":
            tu = ((update.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
            if isinstance(tu, dict):
                latest_usage.clear()
                latest_usage.update(normalize_acp_usage(tu))

    async def close(self) -> None:
        self._closed = True
        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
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
    """`AGYACPEngine.build_cmd()` 결과로 단일 원샷 ACP 턴을 실행한다(데몬 미사용 폴백용)."""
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
            model=acp_params.get("model"),
            timeout=timeout,
        )
        if not out.get("model"):
            out["model"] = acp_params.get("model")
        return out
    finally:
        await client.close()
