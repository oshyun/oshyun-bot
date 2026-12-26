"""acp_daemon — 초고성능 상주 AGY ACP 사이드카 데몬 & 경량 UDS 클라이언트.

`web` 서버와 독립된 프로세스(`python -m bot.engine.acp_daemon`)로 실행되며,
보안 프로필별 상주 `agy acp --stdio` 워커 풀을 유지하고 프리워밍한다.

핵심 이점:
- 콜드 스타트 0ms: 워커가 내부 언어 서버를 상시 유지하므로 신규 세션 ~12ms, 기존 세션 재개 ~6ms.
- 멀티플렉싱 병렬 실행: 단일 워커에서 다수 세션을 동시 실행(Fan-out 병렬 발주 즉시 발사).
- 웹 서버 재시작 무중단(detach/reattach): `web`이 재시작돼도 데몬이 `data/jobs/<id>.jsonl`에
  AGY 네이티브 `stream-json` 형식으로 끝까지 기록하며, 재기동된 `web`이 그대로 이어서 수신한다.
- 음수 가상 Job Handle(`pid <= -1_000_000`)을 통해 기존 `spawn_agent`/`detached_pid_alive`/`kill_job`
  계약을 100% 하위 호환으로 연결한다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from bot.core.bot_logger import CappedFileHandler
from bot.core.paths import (
    ACP_DAEMON_LOG_FILE,
    DEFAULT_SSL_CERT_FILE,
    LOGS_DIR,
    ROOT_DIR,
    STATE_DIR,
    WORKDIR,
    get_acp_socket_path,
)
from bot.engine.agy_acp import (
    ACPClient,
    ACPStreamJsonWriter,
    ACPTransportError,
    build_clean_acp_env,
)
from bot.engine.usage_pricing import _resolve_agy_bin

logger = logging.getLogger("oshyun-bot.acp_daemon")

_HANDLE_BASE = 1_000_000
_DEFAULT_MAX_WORKERS = 6
_DEFAULT_WORKER_IDLE_TTL = 1800.0
_CORE_WORKER_KEYS = frozenset({"sandbox", "unsandboxed", "agent:__core__"})
_JOB_RETENTION_SECONDS = 600.0


def is_acp_job_handle(pid: int | None) -> bool:
    """음수 가상 ACP Job 핸들인지 판별한다."""
    if pid is None:
        return False
    try:
        return int(pid) <= -_HANDLE_BASE
    except (TypeError, ValueError):
        return False


def is_acp_daemon_enabled() -> bool:
    """상주 ACP 사이드카 연동 활성화 여부를 반환한다 (기본 활성)."""
    for key in ("AGENT__ACP_DAEMON_ENABLED", "AGY_ACP_DAEMON_ENABLED"):
        raw = os.getenv(key)
        if raw is not None and raw.strip():
            return raw.strip().lower() not in ("0", "false", "no", "off")
    return True


def _resolve_worker_pool_key(spec: dict[str, Any]) -> tuple[str, bool, bool, dict[str, str]]:
    """요청 스펙으로부터 (pool_key, use_sandbox, is_agent_mode, worker_env)를 결정한다."""
    use_sandbox = bool(spec.get("sandbox", False))
    is_agent_mode = bool(spec.get("is_agent_mode", False))
    extra_env = dict(spec.get("extra_env") or {})

    if use_sandbox and not is_agent_mode:
        return "sandbox", True, False, {}

    # 오케스트레이터 API 토큰/URL이 주입된 고정/커스텀 에이전트는 OSHYUN_AGENT_ROOM_ID 단위 격리
    has_orch_api = bool(extra_env.get("OSHYUN_ORCHESTRATOR_API_URL"))
    room_env_id = str(extra_env.get("OSHYUN_AGENT_ROOM_ID") or "").strip()
    if has_orch_api and room_env_id:
        worker_env = {
            k: str(v)
            for k, v in extra_env.items()
            if k in ("OSHYUN_ORCHESTRATOR_API_URL", "OSHYUN_ORCHESTRATOR_TOKEN", "OSHYUN_AGENT_ROOM_ID")
        }
        return f"agent:{room_env_id}", False, True, worker_env

    # 일반 비샌드박스 하위 워커(Fan-out 등)는 단일 공용 상주 워커를 멀티플렉싱 공유
    return "unsandboxed", False, is_agent_mode, {}


@dataclass
class _WorkerSlot:
    pool_key: str
    use_sandbox: bool
    is_agent_mode: bool
    worker_env: dict[str, str]
    client: ACPClient | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_jobs: int = 0
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    warmed: bool = False
    needs_restart: bool = False


@dataclass
class _JobRecord:
    handle_id: int
    pool_key: str
    out_file: str
    err_file: str | None
    session_id: str | None = None
    active_prompt_session_id: str | None = None
    status: str = "running"  # running | done | cancelled | error
    returncode: int | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    task: asyncio.Task[None] | None = None
    cancel_requested: bool = False


class ACPDaemonServer:
    """Unix Domain Socket 위에서 상주 `agy acp` 워커 풀과 비동기/동기 턴을 관리하는 서버."""

    def __init__(
        self,
        socket_path: str | None = None,
        *,
        max_workers: int | None = None,
        idle_ttl: float | None = None,
        prewarm: bool = True,
    ) -> None:
        self.socket_path = socket_path or get_acp_socket_path()
        self.max_workers = max(2, int(max_workers or os.getenv("AGY_ACP_MAX_WORKERS", str(_DEFAULT_MAX_WORKERS))))
        self.idle_ttl = float(idle_ttl or os.getenv("AGY_ACP_IDLE_TTL", str(_DEFAULT_WORKER_IDLE_TTL)))
        self.prewarm = prewarm
        self._started_at = time.time()
        # 데몬 재시작 시에도 기존 web_jobs.json 의 핸들과 충돌하지 않도록 타임스탬프 기반 오프셋 시드
        seed_offset = int(time.time()) % 500_000
        self._next_handle = -(_HANDLE_BASE + seed_offset * 1000)
        self._workers: dict[str, _WorkerSlot] = {}
        self._pool_lock = asyncio.Lock()
        self._jobs: dict[int, _JobRecord] = {}
        self._total_turns = 0
        self._server: asyncio.AbstractServer | None = None
        self._maintenance_task: asyncio.Task[None] | None = None
        self._prewarm_task: asyncio.Task[None] | None = None
        self._bg_close_tasks: set[asyncio.Task[None]] = set()
        self._shutting_down = False

    def _schedule_client_close(self, client: ACPClient) -> None:
        task = asyncio.create_task(client.close())
        self._bg_close_tasks.add(task)
        task.add_done_callback(self._bg_close_tasks.discard)

    def _alloc_handle(self) -> int:
        self._next_handle -= 1
        return self._next_handle

    async def _spawn_worker_client(self, slot: _WorkerSlot) -> ACPClient:
        agy_cmd = _resolve_agy_bin()
        cmd = [
            agy_cmd,
            "acp",
            "--stdio",
            "--dangerously-skip-permissions",
            "--log-file",
            os.path.join(LOGS_DIR, f"agy-acp-{slot.pool_key.replace(':', '_')}.log"),
        ]
        if slot.use_sandbox:
            cmd.append("--sandbox")

        env = build_clean_acp_env(is_agent_mode=slot.is_agent_mode, extra_env=slot.worker_env)
        cwd = ROOT_DIR if os.path.isdir(ROOT_DIR) else os.getcwd()
        os.makedirs(LOGS_DIR, exist_ok=True)
        t0 = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        client = ACPClient(proc)
        client.start()
        try:
            await client.initialize()
        except Exception:
            await client.close()
            raise
        logger.info(
            "[acp_daemon] 상주 워커 기동 완료: pool=%s (pid=%s, sandbox=%s, %.2fs)",
            slot.pool_key,
            proc.pid,
            slot.use_sandbox,
            time.monotonic() - t0,
        )
        return client

    async def _get_or_create_worker(
        self,
        pool_key: str,
        *,
        use_sandbox: bool,
        is_agent_mode: bool,
        worker_env: dict[str, str],
    ) -> tuple[_WorkerSlot, ACPClient]:
        async with self._pool_lock:
            slot = self._workers.get(pool_key)
            if slot is None:
                await self._evict_if_needed_locked()
                slot = _WorkerSlot(
                    pool_key=pool_key,
                    use_sandbox=use_sandbox,
                    is_agent_mode=is_agent_mode,
                    worker_env=worker_env,
                )
                self._workers[pool_key] = slot
            elif worker_env and slot.worker_env != worker_env:
                # 토큰 등 핵심 env가 바뀐 경우 새 env 반영 및 재기동 표시
                slot.worker_env = dict(worker_env)
                slot.needs_restart = True

        async with slot.lock:
            if slot.needs_restart and slot.active_jobs == 0 and slot.client is not None:
                try:
                    await slot.client.close()
                except Exception:
                    pass
                slot.client = None
                slot.needs_restart = False
            if slot.client is None or not slot.client.is_alive:
                if slot.client is not None:
                    try:
                        await slot.client.close()
                    except Exception:
                        pass
                slot.client = await self._spawn_worker_client(slot)
                slot.warmed = False
                slot.needs_restart = False
            slot.last_used_at = time.time()
            return slot, slot.client

    async def _evict_if_needed_locked(self) -> None:
        if len(self._workers) < self.max_workers:
            return
        candidates = [
            s for k, s in self._workers.items()
            if k not in _CORE_WORKER_KEYS and s.active_jobs == 0
        ]
        if not candidates:
            return
        candidates.sort(key=lambda s: s.last_used_at)
        victim = candidates[0]
        self._workers.pop(victim.pool_key, None)
        if victim.client is not None:
            self._schedule_client_close(victim.client)
        logger.info("[acp_daemon] LRU 상주 워커 정리: pool=%s", victim.pool_key)

    async def _prewarm_core_workers(self) -> None:
        """기동 직후 핵심 워커(`sandbox`, `agent:__core__`)의 내부 언어 서버를 1회 부팅한다."""
        await asyncio.sleep(0.2)
        if self._shutting_down:
            return
        web_port = os.getenv("WEB_PORT", os.getenv("WEB__PORT", "58392"))
        web_token = os.getenv("WEB_TOKEN", os.getenv("WEB__TOKEN", ""))
        ssl_enabled = os.getenv("WEB_SSL_ENABLED", "").lower() not in ("0", "false", "no") and os.path.exists(DEFAULT_SSL_CERT_FILE)
        proto = "https" if ssl_enabled else "http"
        core_env = {
            "OSHYUN_ORCHESTRATOR_API_URL": f"{proto}://127.0.0.1:{web_port}",
            "OSHYUN_ORCHESTRATOR_TOKEN": web_token,
            "OSHYUN_AGENT_ROOM_ID": "__core__",
        }
        targets = [
            ("agent:__core__", False, True, core_env, ROOT_DIR),
            ("sandbox", True, False, {}, WORKDIR if os.path.isdir(WORKDIR) else ROOT_DIR),
        ]
        for pool_key, use_sandbox, is_agent_mode, env_map, warm_cwd in targets:
            if self._shutting_down:
                return
            try:
                t0 = time.monotonic()
                slot, client = await self._get_or_create_worker(
                    pool_key,
                    use_sandbox=use_sandbox,
                    is_agent_mode=is_agent_mode,
                    worker_env=env_map,
                )
                # 내부 LS를 1회 부팅시키기 위한 더미 세션 생성→즉시 종료 (이후 모든 세션 ~12ms!)
                sid = await client.open_session(cwd=warm_cwd, session_id=None, additional_directories=[])
                await client.close_session(sid)
                slot.warmed = True
                logger.info(
                    "[acp_daemon] 워커 프리워밍 완료: pool=%s (%.2fs)",
                    pool_key,
                    time.monotonic() - t0,
                )
            except Exception as exc:
                logger.warning("[acp_daemon] 워커 프리워밍 실패(%s): %s", pool_key, exc)

    async def _maintenance_loop(self) -> None:
        while not self._shutting_down:
            await asyncio.sleep(30.0)
            now = time.time()
            # 완료된 오래된 job 레코드 정리
            stale_handles = [
                h for h, rec in list(self._jobs.items())
                if rec.status != "running" and rec.finished_at and (now - rec.finished_at) > _JOB_RETENTION_SECONDS
            ]
            for h in stale_handles:
                self._jobs.pop(h, None)

            # 비핵심 유휴 워커 정리
            async with self._pool_lock:
                for key, slot in list(self._workers.items()):
                    if key in _CORE_WORKER_KEYS or slot.active_jobs > 0:
                        continue
                    if (now - slot.last_used_at) > self.idle_ttl:
                        self._workers.pop(key, None)
                        if slot.client is not None:
                            self._schedule_client_close(slot.client)
                        logger.info("[acp_daemon] 유휴 워커 종료: pool=%s", key)

    def _resolve_safe_cwd(self, spec: dict[str, Any]) -> str:
        cwd = str(spec.get("cwd") or spec.get("workdir") or WORKDIR or ROOT_DIR)
        if not os.path.isdir(cwd):
            return ROOT_DIR if os.path.isdir(ROOT_DIR) else os.getcwd()
        return cwd

    async def _run_job_task(self, rec: _JobRecord, spec: dict[str, Any]) -> None:
        pool_key, use_sandbox, is_agent_mode, worker_env = _resolve_worker_pool_key(spec)
        writer = ACPStreamJsonWriter(rec.out_file, model=spec.get("model"))
        writer.open()
        slot: _WorkerSlot | None = None
        try:
            slot, client = await self._get_or_create_worker(
                pool_key,
                use_sandbox=use_sandbox,
                is_agent_mode=is_agent_mode,
                worker_env=worker_env,
            )
            slot.active_jobs += 1
            slot.last_used_at = time.time()

            cwd = self._resolve_safe_cwd(spec)
            req_sid = spec.get("session_id") or None
            add_dirs = list(spec.get("additional_directories") or [])
            model = spec.get("model") or None
            effort = spec.get("effort") or None
            prompt = str(spec.get("prompt") or "")
            timeout = int(spec.get("timeout") or 0)

            sid = await client.open_session(
                cwd=cwd,
                session_id=req_sid,
                additional_directories=add_dirs,
            )
            slot.warmed = True
            rec.session_id = sid
            writer.emit_init(sid, model=model)

            if rec.cancel_requested:
                rec.status = "cancelled"
                rec.returncode = -15
                writer.emit_result(text=writer.accumulated_text, status="ERROR", error="사용자에 의해 취소되었습니다.")
                return

            sess_lock = client.get_session_lock(sid)
            async with sess_lock:
                if rec.cancel_requested:
                    rec.status = "cancelled"
                    rec.returncode = -15
                    writer.emit_result(text=writer.accumulated_text, status="ERROR", error="사용자에 의해 취소되었습니다.")
                    return
                await client.configure_session(sid, model=model, effort=effort)
                if rec.cancel_requested:
                    rec.status = "cancelled"
                    rec.returncode = -15
                    writer.emit_result(text=writer.accumulated_text, status="ERROR", error="사용자에 의해 취소되었습니다.")
                    return
                rec.active_prompt_session_id = sid
                try:
                    res = await client.prompt_turn(
                        sid,
                        prompt,
                        stream_writer=writer,
                        model=model,
                        timeout=timeout,
                    )
                finally:
                    rec.active_prompt_session_id = None

            self._total_turns += 1
            stop_reason = str(res.get("stop_reason") or "")
            if rec.cancel_requested or stop_reason == "cancelled":
                rec.status = "cancelled"
                rec.returncode = -15
                writer.emit_result(
                    text=writer.accumulated_text or str(res.get("result") or ""),
                    usage=res.get("usage"),
                    status="ERROR",
                    error="사용자에 의해 취소되었습니다.",
                )
            else:
                rec.status = "done"
                rec.returncode = 0
                writer.emit_result(
                    text=str(res.get("result") or writer.accumulated_text or ""),
                    usage=res.get("usage"),
                    status="OK",
                )
        except asyncio.CancelledError:
            if self._shutting_down:
                rec.status = "interrupted"
                rec.returncode = -15
                writer.emit_result(
                    text=writer.accumulated_text,
                    status="ERROR",
                    error="ACP 데몬 재시작으로 작업이 중단되었습니다.",
                )
            else:
                rec.status = "cancelled"
                rec.returncode = -15
                writer.emit_result(
                    text=writer.accumulated_text,
                    status="ERROR",
                    error="작업이 취소되었습니다.",
                )
            raise
        except Exception as exc:
            logger.error("[acp_daemon] job(%s) 실행 오류: %s", rec.handle_id, exc)
            rec.status = "error"
            rec.returncode = 1
            if rec.err_file:
                try:
                    os.makedirs(os.path.dirname(os.path.abspath(rec.err_file)), exist_ok=True)
                    with open(rec.err_file, "a", encoding="utf-8") as ef:
                        ef.write(f"ACP daemon error: {exc}\n")
                except OSError:
                    pass
            writer.emit_result(text=writer.accumulated_text, status="ERROR", error=str(exc))
        finally:
            if slot is not None:
                slot.active_jobs = max(0, slot.active_jobs - 1)
                slot.last_used_at = time.time()
                if slot.active_jobs == 0 and slot.needs_restart and slot.client is not None:
                    old_client = slot.client
                    slot.client = None
                    slot.needs_restart = False
                    asyncio.create_task(old_client.close())
            rec.finished_at = time.time()
            writer.close()

    async def _handle_run_turn(self, spec: dict[str, Any]) -> dict[str, Any]:
        pool_key, use_sandbox, is_agent_mode, worker_env = _resolve_worker_pool_key(spec)
        slot, client = await self._get_or_create_worker(
            pool_key,
            use_sandbox=use_sandbox,
            is_agent_mode=is_agent_mode,
            worker_env=worker_env,
        )
        slot.active_jobs += 1
        try:
            cwd = self._resolve_safe_cwd(spec)
            sid = await client.open_session(
                cwd=cwd,
                session_id=spec.get("session_id") or None,
                additional_directories=list(spec.get("additional_directories") or []),
            )
            slot.warmed = True
            sess_lock = client.get_session_lock(sid)
            async with sess_lock:
                await client.configure_session(
                    sid,
                    model=spec.get("model") or None,
                    effort=spec.get("effort") or None,
                )
                out = await client.prompt_turn(
                    sid,
                    str(spec.get("prompt") or ""),
                    model=spec.get("model") or None,
                    timeout=int(spec.get("timeout") or 0),
                )
            self._total_turns += 1
            return {"ok": True, "output": out}
        except asyncio.TimeoutError:
            timeout = int(spec.get("timeout") or 0)
            return {
                "ok": True,
                "output": {
                    "result": f"⏱ 시간 초과({timeout}s)로 중단했습니다.",
                    "session_id": spec.get("session_id"),
                    "cost": None,
                    "model": None,
                },
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            slot.active_jobs = max(0, slot.active_jobs - 1)
            slot.last_used_at = time.time()

    async def handle_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        action = str(req.get("action") or "")
        if action == "ping":
            return {"ok": True, "pid": os.getpid()}
        if action == "status":
            workers_info = {
                k: {
                    "alive": bool(s.client and s.client.is_alive),
                    "pid": s.client.proc.pid if (s.client and s.client.is_alive) else None,
                    "warmed": s.warmed,
                    "active_jobs": s.active_jobs,
                    "sessions": len(s.client._open_sessions) if s.client else 0,
                }
                for k, s in self._workers.items()
            }
            active_jobs = sum(1 for r in self._jobs.values() if r.status == "running")
            return {
                "ok": True,
                "pid": os.getpid(),
                "uptime_seconds": round(time.time() - self._started_at, 1),
                "worker_count": len(self._workers),
                "active_jobs": active_jobs,
                "total_turns": self._total_turns,
                "workers": workers_info,
            }
        if action == "start_job":
            spec = req.get("spec") or {}
            out_file = str(spec.get("out_file") or "")
            if not out_file:
                return {"ok": False, "error": "out_file is required"}
            pool_key, _, _, _ = _resolve_worker_pool_key(spec)
            handle_id = self._alloc_handle()
            rec = _JobRecord(
                handle_id=handle_id,
                pool_key=pool_key,
                out_file=out_file,
                err_file=spec.get("err_file") or None,
                session_id=spec.get("session_id") or None,
            )
            self._jobs[handle_id] = rec
            rec.task = asyncio.create_task(self._run_job_task(rec, spec))
            return {"ok": True, "handle_id": handle_id, "pool_key": pool_key}
        if action == "job_status":
            try:
                handle_id = int(req.get("handle_id"))
            except (TypeError, ValueError):
                return {"ok": True, "alive": False, "returncode": 0}
            rec = self._jobs.get(handle_id)
            if rec is None:
                return {"ok": True, "alive": False, "returncode": 0}
            return {
                "ok": True,
                "alive": rec.status == "running",
                "status": rec.status,
                "returncode": rec.returncode,
                "session_id": rec.session_id,
            }
        if action == "job_cancel":
            try:
                handle_id = int(req.get("handle_id"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid handle_id"}
            rec = self._jobs.get(handle_id)
            if rec is None:
                return {"ok": True, "cancelled": False}
            rec.cancel_requested = True
            slot = self._workers.get(rec.pool_key)
            active_sid = rec.active_prompt_session_id
            if slot is not None and slot.client is not None and slot.client.is_alive and active_sid:
                await slot.client.cancel_session(active_sid)
            elif rec.task is not None and not rec.task.done():
                rec.task.cancel()
            return {"ok": True, "cancelled": True}
        if action == "run_turn":
            spec = req.get("spec") or {}
            return await self._handle_run_turn(spec)
        return {"ok": False, "error": f"unknown action: {action}"}

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8", "replace"))
            resp = await self.handle_rpc(req if isinstance(req, dict) else {})
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            try:
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def start(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.socket_path)), exist_ok=True)
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass
        self._server = await asyncio.start_unix_server(
            self._handle_connection,
            path=self.socket_path,
            limit=16 * 1024 * 1024,
        )
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError:
            pass
        self._maintenance_task = asyncio.create_task(self._maintenance_loop())
        if self.prewarm:
            self._prewarm_task = asyncio.create_task(self._prewarm_core_workers())
        logger.info("[acp_daemon] 상주 ACP 사이드카 기동 완료 (pid=%d, socket=%s)", os.getpid(), self.socket_path)

    async def stop(self) -> None:
        self._shutting_down = True
        for task in (self._maintenance_task, self._prewarm_task):
            if task is not None and not task.done():
                task.cancel()
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
        for rec in list(self._jobs.values()):
            if rec.task is not None and not rec.task.done():
                rec.task.cancel()
        for slot in list(self._workers.values()):
            if slot.client is not None:
                try:
                    await slot.client.close()
                except Exception:
                    pass
        self._workers.clear()
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass
        logger.info("[acp_daemon] 상주 ACP 사이드카 정상 종료")


# ─── 경량 UDS 클라이언트 (web 서버 / agent_engine 용) ──────────────────────────

def _uds_request_sync(
    payload: dict[str, Any],
    *,
    socket_path: str | None = None,
    timeout: float = 3.0,
) -> dict[str, Any]:
    sock_path = socket_path or get_acp_socket_path()
    if not os.path.exists(sock_path):
        raise ACPTransportError(f"ACP 데몬 소켓이 없습니다: {sock_path}")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            buf = s.recv(65536)
            if not buf:
                break
            chunks.append(buf)
            if b"\n" in buf:
                break
        raw = b"".join(chunks).split(b"\n", 1)[0]
        if not raw:
            raise ACPTransportError("ACP 데몬으로부터 빈 응답을 받았습니다.")
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise ACPTransportError("ACP 데몬 응답 형식이 올바르지 않습니다.")
        return data
    except ACPTransportError:
        raise
    except Exception as exc:
        raise ACPTransportError(f"ACP 데몬 통신 실패: {exc}") from exc
    finally:
        try:
            s.close()
        except Exception:
            pass


async def _uds_request_async(
    payload: dict[str, Any],
    *,
    socket_path: str | None = None,
    timeout: float = 0.0,
) -> dict[str, Any]:
    sock_path = socket_path or get_acp_socket_path()
    if not os.path.exists(sock_path):
        raise ACPTransportError(f"ACP 데몬 소켓이 없습니다: {sock_path}")
    try:
        conn_coro = asyncio.open_unix_connection(sock_path, limit=16 * 1024 * 1024)
        reader, writer = await asyncio.wait_for(conn_coro, timeout=3.0)
    except Exception as exc:
        raise ACPTransportError(f"ACP 데몬 연결 실패: {exc}") from exc
    try:
        writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await writer.drain()
        read_coro = reader.readline()
        raw = await (asyncio.wait_for(read_coro, timeout=timeout) if timeout and timeout > 0 else read_coro)
        if not raw:
            raise ACPTransportError("ACP 데몬으로부터 빈 응답을 받았습니다.")
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise ACPTransportError("ACP 데몬 응답 형식이 올바르지 않습니다.")
        return data
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


def get_acp_daemon_status_sync(*, socket_path: str | None = None, timeout: float = 1.0) -> dict[str, Any] | None:
    """ACP 데몬이 실행 중이면 상태 dict 를, 아니면 None 을 반환한다."""
    try:
        resp = _uds_request_sync({"action": "status"}, socket_path=socket_path, timeout=timeout)
        return resp if resp.get("ok") else None
    except Exception:
        return None


def start_acp_job_sync(
    spec: dict[str, Any],
    *,
    socket_path: str | None = None,
    timeout: float = 3.0,
) -> int:
    """ACP 데몬에 백그라운드 턴을 즉시 발주하고 음수 handle_id 를 반환한다."""
    resp = _uds_request_sync({"action": "start_job", "spec": spec}, socket_path=socket_path, timeout=timeout)
    if not resp.get("ok") or resp.get("handle_id") is None:
        raise ACPTransportError(str(resp.get("error") or "start_job 실패"))
    return int(resp["handle_id"])


def get_acp_job_status_sync(handle_id: int, *, socket_path: str | None = None) -> tuple[bool | None, int | None]:
    """가상 ACP Job 핸들의 (alive, returncode) 를 반환한다. UDS 일시 오류/타임아웃 시 (None, None) 반환."""
    try:
        resp = _uds_request_sync({"action": "job_status", "handle_id": int(handle_id)}, socket_path=socket_path, timeout=1.0)
        if not resp.get("ok"):
            return False, 0
        return bool(resp.get("alive")), resp.get("returncode")
    except Exception:
        return None, None


def cancel_acp_job_sync(handle_id: int, *, socket_path: str | None = None) -> bool:
    """가상 ACP Job 핸들의 턴을 즉시 취소한다(`session/cancel`)."""
    try:
        resp = _uds_request_sync({"action": "job_cancel", "handle_id": int(handle_id)}, socket_path=socket_path, timeout=2.0)
        return bool(resp.get("ok"))
    except Exception:
        return False


async def run_acp_daemon_turn(
    spec: dict[str, Any],
    *,
    socket_path: str | None = None,
    timeout: int = 0,
) -> dict[str, Any]:
    """동기식 `run_agent` 요청을 상주 ACP 데몬에서 초고속 실행한다."""
    rpc_timeout = float(timeout) + 15.0 if timeout and timeout > 0 else 0.0
    resp = await _uds_request_async(
        {"action": "run_turn", "spec": {**spec, "timeout": timeout}},
        socket_path=socket_path,
        timeout=rpc_timeout,
    )
    if not resp.get("ok"):
        raise ACPTransportError(str(resp.get("error") or "run_turn 실패"))
    output = resp.get("output")
    if not isinstance(output, dict):
        raise ACPTransportError("ACP 데몬 run_turn 응답에 output 이 없습니다.")
    return output


class ACPJobProcess:
    """`spawn_agent` 호출자가 기대하는 `subprocess.Popen` 호환 경량 프록시 객체."""

    _MAX_CONSECUTIVE_UNKNOWNS: int = 3

    def __init__(self, handle_id: int, *, socket_path: str | None = None) -> None:
        self.pid: int = int(handle_id)
        self._socket_path = socket_path
        self.returncode: int | None = None
        self._consecutive_unknowns: int = 0

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        alive, rc = get_acp_job_status_sync(self.pid, socket_path=self._socket_path)
        if alive is None and rc is None:
            self._consecutive_unknowns += 1
            if self._consecutive_unknowns >= self._MAX_CONSECUTIVE_UNKNOWNS:
                self.returncode = -1
                return self.returncode
            return None
        self._consecutive_unknowns = 0
        if alive is False or rc is not None:
            self.returncode = 0 if rc is None else int(rc)
        return self.returncode

    def terminate(self) -> None:
        cancel_acp_job_sync(self.pid, socket_path=self._socket_path)

    def kill(self) -> None:
        cancel_acp_job_sync(self.pid, socket_path=self._socket_path)

    def wait(self, timeout: float | None = None) -> int:
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while True:
            rc = self.poll()
            if rc is not None:
                return rc
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"ACPJobProcess({self.pid}) 대기 시간 초과")
            time.sleep(0.05)


# ─── 데몬 실행 진입점 ──────────────────────────────────────────────────────────

async def _serve_forever() -> None:
    os.makedirs(LOGS_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    handler = CappedFileHandler(ACP_DAEMON_LOG_FILE)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)
    logger.setLevel(logging.INFO)

    server = ACPDaemonServer()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await server.start()
    try:
        await stop_event.wait()
    finally:
        await server.stop()


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        st = get_acp_daemon_status_sync()
        if st:
            print(json.dumps(st, ensure_ascii=False))
            sys.exit(0)
        sys.exit(1)
    asyncio.run(_serve_forever())


if __name__ == "__main__":
    main()
