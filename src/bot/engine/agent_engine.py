"""agent_engine — `agy` 호출 및 비동기 프로세스 스트리밍 엔진.

웹 앱 등에서 받은 프롬프트를 로컬 CLI로 실행하고 결과 텍스트와
session_id를 돌려준다. 비동기(subprocess)라 이벤트 루프를 막지 않는다.
하위 모듈(engine_sandbox, engine_drivers, engine_settings)을 조합하는 통합 파사드.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable
from typing import Any

from bot.engine.engine_drivers import AGY_DEFAULT_MODEL, AGY_MODEL_CANDIDATES, AGY_MODELS, DEFAULT_ENGINE, EFFORT_LEVELS, ENGINE_LABELS, ENGINE_REGISTRY, ENGINES, AGYEngine, BaseEngine, ProgressCb, _LEGACY_AGY_MODEL_ALIASES, get_engine_instance, get_instruction_dir, get_quota_alert_prompt, refresh_agy_models_cache, run_agy_models_refresh_loop
from bot.engine.engine_sandbox import SANDBOX_ENABLED, _sandbox_prefix
from bot.engine.engine_settings import _DEFAULTS, _load_settings, _save_settings, _settings, check_and_reset_if_idle, clear_session, delete_session_files, get_effort, get_engine, get_last_activity, get_model, get_model_candidates, get_model_labels, get_session, get_session_workdir, get_supported_efforts, set_effort, set_engine, set_model, set_session, set_session_workdir, update_last_activity
from bot.engine.stream_parser import _EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, _append_session_log, _clip, _event_feed_lines, _filter_stderr, _parse_stream, _tool_label
from bot.engine.usage_pricing import fmt_cost, format_token_usage, get_agy_usage_data, get_agy_usage_report, get_cached_agy_usage, refresh_agy_quota_cache, register_quota_update_listener, run_agy_quota_refresh_loop, schedule_agy_quota_refresh_debounced, unregister_quota_update_listener

logger = logging.getLogger("oshyun-bot.agent_engine")

_PROGRESS_EMIT_INTERVAL = 1.5
_POLL_INTERVAL = 0.05
_STREAM_READ_CHUNK_SIZE = 65536


def _resolve_safe_workdir(workdir: str | None, *, expert_coding: bool = False, warn: bool = False) -> str:
    """유효한 작업 디렉토리를 해석하고 비어 있거나 존재하지 않으면 ROOT_DIR/WORKDIR 로 안전 폴백한다."""
    cleaned = str(workdir or "").strip()
    resolved = os.path.realpath(cleaned) if cleaned else ""
    if resolved and os.path.isdir(resolved):
        return resolved
    from bot.core.paths import ROOT_DIR, WORKDIR
    if warn:
        logger.warning(
            "[agent_engine] 지정된 workdir 경로가 유효하지 않습니다: %s (안전 폴백 적용)",
            resolved or "(empty)",
        )
    fallback = ROOT_DIR if expert_coding else WORKDIR
    if not (fallback and os.path.isdir(fallback)):
        fallback = ROOT_DIR if os.path.isdir(ROOT_DIR) else WORKDIR
    if fallback and os.path.isdir(fallback):
        return os.path.realpath(fallback)
    return resolved


def _ensure_parent_dirs(*paths: str | None) -> None:
    """출력·오류 파일의 부모 디렉토리가 명시된 경우에만 안전하게 생성한다."""
    for path in paths:
        if not path:
            continue
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)


def _make_timeout_result(
    timeout: int,
    *,
    session_id: str | None = None,
    include_interrupted: bool = False,
) -> dict[str, Any]:
    """실행 시간 초과 시 반환할 표준 결과 딕셔너리를 조립한다."""
    res: dict[str, Any] = {
        "result": f"⏱ 시간 초과({timeout}s)로 중단했습니다.",
        "session_id": session_id,
        "cost": None,
        "model": None,
    }
    if include_interrupted:
        res["interrupted"] = False
    return res


def _read_filtered_stderr(err_file: str | None) -> str:
    """stderr 파일에서 무해한 로그를 제외한 오류 메시지를 읽는다."""
    if not err_file:
        return ""
    try:
        with open(err_file, encoding="utf-8", errors="replace") as err_handle:
            return _filter_stderr(err_handle.read().strip())
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.debug("[agent_engine] stderr 파일 읽기 실패 (%s): %s", err_file, exc)
        return ""


def _extract_feed_lines_safe(ev: dict[str, Any]) -> list[str]:
    """stream-json 이벤트에서 진행 피드 줄을 추출하되 비정상 스키마 예외를 격리한다."""
    try:
        return _event_feed_lines(ev)
    except Exception as exc:
        logger.debug("[agent_engine] stream-json 진행 피드 파싱 무시: %s", exc)
        return []


async def _emit_progress_safe(on_progress: ProgressCb | None, text: str) -> None:
    """진행 콜백 예외가 감시·실행 루프를 중단시키지 않도록 안전하게 호출한다."""
    if on_progress is None:
        return
    try:
        maybe_coro = on_progress(text)
        if inspect.isawaitable(maybe_coro):
            await maybe_coro
    except Exception as exc:
        logger.warning("[agent_engine] on_progress 콜백 실행 실패: %s", exc)


class _ProgressFeedEmitter:
    """stream-json 이벤트를 진행 피드로 누적하고 지정 주기로 안전하게 콜백을 호출한다."""

    def __init__(self, on_progress: ProgressCb | None) -> None:
        self._on_progress = on_progress
        self._feed: list[str] = []
        self._last_emit: float | None = None

    async def handle_event(self, ev: dict[str, Any]) -> None:
        if self._on_progress is None:
            return
        new_lines = _extract_feed_lines_safe(ev)
        if not new_lines:
            return
        self._feed.extend(new_lines)
        now = time.monotonic()
        if self._last_emit is None or (now - self._last_emit) >= _PROGRESS_EMIT_INTERVAL:
            self._last_emit = now
            await _emit_progress_safe(self._on_progress, "\n".join(self._feed[-30:]))


def _build_invocation(
    prompt: str,
    session_id: str | None,
    *,
    workdir: str,
    model: str,
    effort: str | None = None,
    extra_args: list[str] | None = None,
    slash_commands: bool = False,
    sandbox: bool | None = None,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    extra_env: dict[str, str] | None = None,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
    force_cli: bool = False,
) -> dict:
    """AGY 엔진 호출의 명령행·환경변수·정규화된 workdir 를 담은 dict 를 만든다."""
    workdir = _resolve_safe_workdir(workdir, expert_coding=expert_coding, warn=True)
    engine_inst = get_engine_instance("agy" if force_cli else None)
    effective_model = (model or get_model()).strip()
    effective_effort = effort if effort is not None else get_effort()
    return engine_inst.build_cmd(
        prompt,
        session_id,
        workdir=workdir,
        model=effective_model,
        effort=effective_effort,
        extra_args=extra_args,
        slash_commands=slash_commands,
        sandbox=sandbox,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        web=web,
        extra_env=extra_env,
        agent_id=agent_id,
        add_dirs=add_dirs,
    )


def is_session_stale_error(text: str | None) -> bool:
    """세션이 유실·만료되었거나 외부/타 프로세스 세션이어서 접근 불가능한 오류인지 판별."""
    if not text:
        return False
    lower = text.lower()
    patterns = (
        "trajectory not found",
        "failed to ensure trajectory loaded",
        "failed to send message: not_found",
        "not found in any store",
        "no conversation found",
        "conversation not found",
        "session_not_found",
        "not found locally",
    )
    return any(p in lower for p in patterns)


def is_quota_exhausted_error(text: str | None) -> bool:
    """모델 쿼터/사용량 소진 오류인지 판별한다."""
    if not text:
        return False
    lower = text.lower()
    patterns = (
        "individual quota reached",
        "quota reached",
        "quota exceeded",
        "resource_exhausted",
    )
    return any(p in lower for p in patterns)


def detached_pid_alive(pid: int | None) -> bool:
    """분리 실행 프로세스(또는 상주 ACP 가상 Job 핸들)가 살아 있는지 확인한다."""
    if pid is None:
        return False
    try:
        num_pid = int(pid)
    except (TypeError, ValueError):
        return False
    if num_pid == 0:
        return False
    from bot.engine.acp_daemon import get_acp_job_status_sync, is_acp_job_handle
    if is_acp_job_handle(num_pid):
        try:
            alive, rc = get_acp_job_status_sync(num_pid)
        except Exception as exc:
            logger.debug("[agent_engine] ACP job 상태 조회 실패(handle=%s): %s", num_pid, exc)
            return False
        return alive is True and rc is None
    if num_pid < 0:
        return False
    try:
        return os.getpgid(num_pid) == num_pid
    except (OSError, TypeError, ValueError):
        return False


def kill_job(pid: int | None) -> None:
    """분리 실행된 프로세스 그룹(또는 상주 ACP 가상 Job 핸들)을 강제 종료/취소한다."""
    if pid is None:
        return
    try:
        num_pid = int(pid)
    except (TypeError, ValueError):
        return
    if num_pid == 0:
        return
    from bot.engine.acp_daemon import cancel_acp_job_sync, is_acp_job_handle
    if is_acp_job_handle(num_pid):
        try:
            cancel_acp_job_sync(num_pid)
        except Exception as exc:
            logger.warning("[agent_engine] ACP job 취소 요청 실패(handle=%s): %s", num_pid, exc)
        return
    if num_pid < 0:
        return
    killed_pg = False
    try:
        pgid = os.getpgid(num_pid)
        os.killpg(pgid, signal.SIGKILL)
        killed_pg = True
    except (OSError, TypeError, ValueError):
        pass
    if not killed_pg:
        try:
            os.killpg(num_pid, signal.SIGKILL)
        except (OSError, TypeError, ValueError):
            pass
    try:
        os.kill(num_pid, signal.SIGKILL)
    except (OSError, TypeError, ValueError):
        pass


def _inject_quota_alert_for_agy(
    prompt: str,
    *,
    slash_commands: bool = False,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    agent_id: str | None = None,
) -> str:
    """AGY 엔진은 --append-system-prompt 가 없으므로 프롬프트 상단에 [GEMINI CONSULT] 지침을 주입한다."""
    if (
        orchestrator
        or slash_commands
        or not prompt
        or prompt.lstrip().startswith(("/", "[GEMINI CONSULT", "[QUOTA ALERT]"))
        or get_engine_instance().name != "agy"
    ):
        return prompt
    quota_alert = get_quota_alert_prompt()
    if not quota_alert:
        return prompt
    return f"{quota_alert}\n\n{prompt}"


def get_full_raw_prompt(
    prompt: str,
    *,
    slash_commands: bool = False,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    agent_id: str | None = None,
) -> str:
    """사용자 프롬프트 앞뒤로 주입되는 실시간 가변 메모리(HOT/WARM), 쿼터 알림, 컨텍스트 전체를 조립한 원문 반환.

    AGENTS.md가 네이티브 로드되므로 정적 시스템 프롬프트([시스템 프롬프트 (System Prompt)])는 전면 제외하고,
    오직 실시간 가변 메모리(HOT/WARM)와 쿼터 알림만 최소한으로 남기도록 반환한다.
    """
    return _inject_quota_alert_for_agy(
        prompt,
        slash_commands=slash_commands,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        agent_id=agent_id,
    )


def _build_acp_daemon_spec(
    effective_prompt: str,
    session_id: str | None,
    *,
    workdir: str,
    model: str = "",
    effort: str | None = None,
    slash_commands: bool = False,
    sandbox: bool | None = None,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    extra_env: dict[str, str] | None = None,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
    out_file: str | None = None,
    err_file: str | None = None,
) -> dict[str, Any]:
    """상주 ACP 사이드카 데몬에 전달할 정규화 요청 스펙을 조립한다."""
    from bot.engine.agy_acp import AGYACPEngine

    resolved_workdir = _resolve_safe_workdir(workdir, expert_coding=expert_coding)

    effective_model = (model or get_model()).strip()
    effective_effort = effort if effort is not None else get_effort()
    inv = AGYACPEngine().build_cmd(
        effective_prompt,
        session_id,
        workdir=resolved_workdir,
        model=effective_model,
        effort=effective_effort,
        extra_args=None,
        slash_commands=slash_commands,
        sandbox=sandbox,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        web=web,
        extra_env=extra_env,
        agent_id=agent_id,
        add_dirs=add_dirs,
    )
    spec = dict(inv.get("acp_params") or {})
    spec["workdir"] = inv.get("workdir") or resolved_workdir
    if extra_env:
        spec["extra_env"] = dict(extra_env)
    if out_file:
        spec["out_file"] = out_file
    if err_file:
        spec["err_file"] = err_file
    return spec


def spawn_agent(
    prompt: str,
    session_id: str | None,
    *,
    workdir: str,
    out_file: str,
    err_file: str,
    model: str = "",
    effort: str | None = None,
    extra_args: list[str] | None = None,
    slash_commands: bool = False,
    sandbox: bool | None = None,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    extra_env: dict[str, str] | None = None,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
) -> Any:
    """에이전트를 상주 ACP 사이드카(우선) 또는 분리 CLI 세션(폴백)으로 실행한다."""
    effective_prompt = _inject_quota_alert_for_agy(
        prompt,
        slash_commands=slash_commands,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        agent_id=agent_id,
    )
    _ensure_parent_dirs(out_file, err_file)

    # 초고성능 경로: 상주 ACP 사이드카 데몬 소켓이 살아 있고 일반 턴이면 즉시 발주
    from bot.core.paths import get_acp_socket_path
    from bot.engine.acp_daemon import (
        ACPJobProcess,
        is_acp_daemon_enabled,
        start_acp_job_sync,
    )
    if (
        is_acp_daemon_enabled()
        and not slash_commands
        and not extra_args
        and os.path.exists(get_acp_socket_path())
    ):
        try:
            spec = _build_acp_daemon_spec(
                effective_prompt,
                session_id,
                workdir=workdir,
                model=model,
                effort=effort,
                slash_commands=slash_commands,
                sandbox=sandbox,
                orchestrator=orchestrator,
                expert_vault=expert_vault,
                expert_coding=expert_coding,
                web=web,
                extra_env=extra_env,
                agent_id=agent_id,
                add_dirs=add_dirs,
                out_file=out_file,
                err_file=err_file,
            )
            handle_id = start_acp_job_sync(spec)
            return ACPJobProcess(handle_id)
        except Exception as exc:
            logger.warning("[agent_engine] 상주 ACP 사이드카 발주 실패 — CLI 모드로 폴백합니다: %s", exc)

    invocation = _build_invocation(
        effective_prompt,
        session_id,
        workdir=workdir,
        model=model,
        effort=effort,
        extra_args=extra_args,
        slash_commands=slash_commands,
        sandbox=sandbox,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        web=web,
        extra_env=extra_env,
        agent_id=agent_id,
        add_dirs=add_dirs,
        force_cli=True,
    )
    out_handle = open(out_file, "wb")
    err_handle = None
    try:
        err_handle = open(err_file, "wb")
        return subprocess.Popen(
            invocation["cmd"],
            cwd=invocation["workdir"],
            env=invocation["env"],
            stdin=subprocess.DEVNULL,
            stdout=out_handle,
            stderr=err_handle,
            start_new_session=True,
        )
    finally:
        out_handle.close()
        if err_handle is not None:
            err_handle.close()


async def _reap(proc: subprocess.Popen | None) -> None:
    """종료된 자식을 비차단으로 회수해 좀비를 막는다."""
    if proc is None:
        return
    for _ in range(20):
        try:
            if proc.poll() is not None:
                return
        except Exception as exc:
            logger.debug("[agent_engine] 프로세스 poll 회수 중 오류 무시: %s", exc)
            return
        await asyncio.sleep(0.1)


def _build_watch_result(
    out_lines: list[str],
    *,
    done: bool,
    timed_out: bool,
    timeout: int,
    err_file: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    """watch_agent 루프 종료 후 최종 결과(정상/타임아웃/중단)를 조립한다."""
    if timed_out:
        return _make_timeout_result(timeout, session_id=session_id, include_interrupted=True)

    out = "\n".join(out_lines)
    if not done:
        parsed = (
            _parse_stream(
                out, fallback_session_id=session_id, fallback_model=get_model
            )
            if out.strip()
            else None
        )
        if parsed and parsed.get("result") not in (
            None,
            "",
            _EMPTY_OUTPUT_TEXT,
            _NO_RESULT_TEXT,
        ):
            parsed["interrupted"] = True
            return parsed
        err = _read_filtered_stderr(err_file)
        msg = f"⚠️ {get_engine()} 오류:\n{err}" if err else "⚠️ 응답이 중단되었습니다."
        return {
            "result": msg,
            "session_id": (parsed or {}).get("session_id") or session_id,
            "cost": None,
            "model": None,
            "interrupted": True,
        }

    parsed = _parse_stream(
        out, fallback_session_id=session_id, fallback_model=get_model
    )
    parsed["interrupted"] = False
    return parsed


async def watch_agent(
    out_file: str,
    *,
    pid: int,
    start_ts: float,
    timeout: int = 0,
    on_progress: ProgressCb | None = None,
    on_complete: Callable[[dict[str, Any]], Any] | None = None,
    err_file: str | None = None,
    proc: subprocess.Popen | None = None,
    session_id: str | None = None,
) -> dict:
    """분리 실행된 에이전트의 출력 파일(out_file)을 tail 하며 진행 피드를 흘리고 결과를 파싱."""
    async def _emit_complete(result: dict[str, Any]) -> dict[str, Any]:
        if on_complete is not None:
            try:
                maybe_coro = on_complete(result)
                if inspect.isawaitable(maybe_coro):
                    await maybe_coro
            except Exception as exc:
                logger.warning("[agent_engine] on_complete 훅 실행 실패: %s", exc)
        return result

    out_lines: list[str] = []
    progress_emitter = _ProgressFeedEmitter(on_progress)
    buf = b""
    offset = 0
    done = False
    timed_out = False

    def _read_new() -> bytes:
        nonlocal offset
        try:
            with open(out_file, "rb") as file_handle:
                file_handle.seek(offset)
                chunk = file_handle.read()
        except FileNotFoundError:
            return b""
        except OSError as exc:
            logger.debug("[agent_engine] 출력 파일 읽기 오류 (%s): %s", out_file, exc)
            return b""
        offset += len(chunk)
        return chunk

    async def _consume(raw: bytes) -> None:
        nonlocal done
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            return
        out_lines.append(line)
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(ev, dict):
            return
        if ev.get("type") == "result" or ev.get("event") == "result":
            done = True
        await progress_emitter.handle_event(ev)

    from bot.engine.acp_daemon import get_acp_job_status_sync, is_acp_job_handle

    start_mono = time.monotonic()
    start_ts_val = float(start_ts) if start_ts else 0.0
    initial_elapsed = max(0.0, time.time() - start_ts_val) if start_ts_val > 0 else 0.0
    unknown_status_streak = 0
    max_unknown_streak = 3

    def _is_timed_out() -> bool:
        return bool(timeout and timeout > 0 and ((time.monotonic() - start_mono) + initial_elapsed) > timeout)

    def _alive_state() -> str:
        """'alive' | 'dead' | 'unknown' 상태를 반환한다."""
        if proc is not None:
            try:
                return "alive" if proc.poll() is None else "dead"
            except Exception as exc:
                logger.debug("[agent_engine] proc.poll 조회 실패: %s", exc)
                return "unknown"
        if is_acp_job_handle(pid):
            try:
                alive, rc = get_acp_job_status_sync(pid)
            except Exception as exc:
                logger.debug("[agent_engine] ACP 상태 조회 실패(handle=%s): %s", pid, exc)
                return "unknown"
            if alive is None and rc is None:
                return "unknown"
            return "alive" if (alive is True and rc is None) else "dead"
        return "alive" if detached_pid_alive(pid) else "dead"

    dead_confirmed = False
    while not done:
        chunk = _read_new()
        if chunk:
            dead_confirmed = False
            unknown_status_streak = 0
            buf += chunk
            parts = buf.split(b"\n")
            buf = parts.pop()
            for raw in parts:
                await _consume(raw)
                if done:
                    break
            continue
        state = _alive_state()
        if state == "dead":
            if dead_confirmed:
                break
            dead_confirmed = True
            await asyncio.sleep(0.1)
            continue
        if _is_timed_out():
            timed_out = True
            kill_job(pid)
            break
        if state == "unknown":
            unknown_status_streak += 1
            if unknown_status_streak >= max_unknown_streak:
                break
            await asyncio.sleep(_POLL_INTERVAL)
            continue
        unknown_status_streak = 0
        await asyncio.sleep(_POLL_INTERVAL)

    if not timed_out and not done and buf.strip():
        await _consume(buf)

    await _reap(proc)
    return await _emit_complete(
        _build_watch_result(
            out_lines,
            done=done,
            timed_out=timed_out,
            timeout=timeout,
            err_file=err_file,
            session_id=session_id,
        )
    )


async def _terminate_async_proc(proc: Any) -> None:
    """비동기 CLI 프로세스(및 독립 세션 프로세스 그룹)를 강제 종료하고 회수한다."""
    raw_pid = getattr(proc, "pid", None)
    if isinstance(raw_pid, int) and raw_pid > 0 and raw_pid != os.getpid():
        try:
            if os.getpgid(raw_pid) == raw_pid:
                os.killpg(raw_pid, signal.SIGKILL)
        except (OSError, TypeError, ValueError):
            pass
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass
    try:
        await proc.wait()
    except Exception as exc:
        logger.debug("[agent_engine] 종료 프로세스 wait 무시: %s", exc)


async def _cancel_and_drain_task(task: asyncio.Task[Any]) -> None:
    """보조 비동기 태스크를 취소하고 예외 없이 정리한다."""
    if not task.done():
        task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


async def _read_async_stream_bytes(stream: Any) -> bytes:
    """StreamReader 에서는 청크 단위 read 로 라인 길이 한계를 피하며 전체 바이트를 읽는다."""
    chunks: list[bytes] = []
    if isinstance(stream, asyncio.StreamReader):
        while True:
            chunk = await stream.read(_STREAM_READ_CHUNK_SIZE)
            if not chunk:
                break
            chunks.append(chunk)
    else:
        async for chunk in stream:
            chunks.append(chunk)
    return b"".join(chunks)


async def _read_async_stream_lines(
    stream: Any,
    *,
    on_line: Callable[[str], Any] | None = None,
) -> list[str]:
    """stdout 스트림을 줄 단위로 읽어 리스트로 수집한다(StreamReader 대용량 라인 안전 처리)."""
    lines: list[str] = []

    async def _handle_raw_line(raw: bytes) -> None:
        if not raw.strip():
            return
        text = raw.decode("utf-8", "replace")
        lines.append(text if text.endswith("\n") else text + "\n")
        if on_line is not None:
            maybe_coro = on_line(text.strip())
            if inspect.isawaitable(maybe_coro):
                await maybe_coro

    if isinstance(stream, asyncio.StreamReader):
        buf = b""
        while True:
            chunk = await stream.read(_STREAM_READ_CHUNK_SIZE)
            if not chunk:
                break
            buf += chunk
            parts = buf.split(b"\n")
            buf = parts.pop()
            for part in parts:
                await _handle_raw_line(part)
        if buf.strip():
            await _handle_raw_line(buf)
    else:
        async for raw in stream:
            await _handle_raw_line(raw)
    return lines


async def _run_cli_invocation(
    invocation: dict[str, Any],
    *,
    session_id: str | None,
    timeout: int = 0,
    on_progress: ProgressCb | None = None,
) -> dict[str, Any]:
    """CLI `agy -p` 인보케이션을 실행하고 stream-json 결과를 파싱한다."""
    proc = await asyncio.create_subprocess_exec(
        *invocation["cmd"],
        cwd=invocation["workdir"],
        env=invocation["env"],
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=16 * 1024 * 1024,
        start_new_session=True,
    )
    progress_emitter = _ProgressFeedEmitter(on_progress)

    async def _on_stdout_line(line: str) -> None:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return
        if isinstance(ev, dict):
            await progress_emitter.handle_event(ev)

    assert proc.stdout is not None
    assert proc.stderr is not None
    stderr_task = asyncio.create_task(_read_async_stream_bytes(proc.stderr))

    async def _collect_process_output() -> tuple[list[str], bytes]:
        lines = await _read_async_stream_lines(
            proc.stdout,
            on_line=_on_stdout_line if on_progress is not None else None,
        )
        await proc.wait()
        collected_err = await stderr_task
        return lines, collected_err

    try:
        if timeout and timeout > 0:
            out_lines, err_bytes = await asyncio.wait_for(_collect_process_output(), timeout=timeout)
        else:
            out_lines, err_bytes = await _collect_process_output()
    except asyncio.TimeoutError:
        await _terminate_async_proc(proc)
        await _cancel_and_drain_task(stderr_task)
        return _make_timeout_result(timeout, session_id=session_id)
    except BaseException:
        await _terminate_async_proc(proc)
        await _cancel_and_drain_task(stderr_task)
        raise

    rc = int(proc.returncode or 0)
    out = "".join(out_lines)
    err = err_bytes.decode("utf-8", "replace")

    if rc != 0:
        clean_err = _filter_stderr(err)
        msg = (clean_err or out).strip()
        return {
            "result": f"⚠️ {get_engine()} 실행 오류 (exit {rc}):\n{msg}",
            "session_id": session_id,
            "cost": None,
            "model": None,
        }

    return _parse_stream(out, fallback_session_id=session_id, fallback_model=get_model)


async def run_agent(
    prompt: str,
    session_id: str | None,
    *,
    workdir: str,
    model: str = "",
    effort: str | None = None,
    extra_args: list[str] | None = None,
    timeout: int = 0,
    slash_commands: bool = False,
    sandbox: bool | None = None,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
    on_progress: ProgressCb | None = None,
) -> dict:
    """엔진 1회 동기식 실행(상주 ACP 사이드카 우선 → ACP/CLI 안전 폴백)."""
    effective_prompt = _inject_quota_alert_for_agy(
        prompt,
        slash_commands=slash_commands,
        orchestrator=orchestrator,
        expert_vault=expert_vault,
        expert_coding=expert_coding,
        agent_id=agent_id,
    )

    from bot.core.paths import get_acp_socket_path
    from bot.engine.acp_daemon import is_acp_daemon_enabled, run_acp_daemon_turn
    if (
        is_acp_daemon_enabled()
        and not slash_commands
        and not extra_args
        and on_progress is None
        and os.path.exists(get_acp_socket_path())
    ):
        try:
            spec = _build_acp_daemon_spec(
                effective_prompt,
                session_id,
                workdir=workdir,
                model=model,
                effort=effort,
                slash_commands=slash_commands,
                sandbox=sandbox,
                orchestrator=orchestrator,
                expert_vault=expert_vault,
                expert_coding=expert_coding,
                web=web,
                agent_id=agent_id,
                add_dirs=add_dirs,
            )
            return await run_acp_daemon_turn(spec, timeout=timeout)
        except asyncio.TimeoutError:
            return _make_timeout_result(timeout, session_id=session_id)
        except Exception as daemon_err:
            logger.warning("[agent_engine] 상주 ACP 사이드카 실행 실패 — 기본 경로로 폴백합니다: %s", daemon_err)

    build_kwargs: dict[str, Any] = {
        "workdir": workdir,
        "model": model,
        "effort": effort,
        "extra_args": extra_args,
        "slash_commands": slash_commands,
        "sandbox": sandbox,
        "orchestrator": orchestrator,
        "expert_vault": expert_vault,
        "expert_coding": expert_coding,
        "web": web,
        "agent_id": agent_id,
        "add_dirs": add_dirs,
    }
    invocation = _build_invocation(effective_prompt, session_id, **build_kwargs)

    if "acp_params" in invocation:
        from bot.engine.agy_acp import ACPTransportError, run_acp_turn
        try:
            return await run_acp_turn(invocation, timeout=timeout, on_progress=on_progress)
        except asyncio.TimeoutError:
            return _make_timeout_result(timeout, session_id=session_id)
        except ACPTransportError as acp_err:
            if os.getenv("AGY_ACP_FALLBACK_CLI", "1").strip().lower() in ("0", "false", "no"):
                return {
                    "result": f"⚠️ {get_engine()} ACP 실행 오류:\n{acp_err}",
                    "session_id": session_id,
                    "cost": None,
                    "model": None,
                }
            logger.warning("[agent_engine] ACP 실행 실패 — CLI 모드로 안전 폴백합니다: %s", acp_err)
            invocation = _build_invocation(effective_prompt, session_id, **build_kwargs, force_cli=True)

    return await _run_cli_invocation(
        invocation,
        session_id=session_id,
        timeout=timeout,
        on_progress=on_progress,
    )
