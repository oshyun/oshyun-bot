"""burn_exec — 원자적 락 기반 버닝 과제 실행, 파이프라인 진입점 및 중단 작업 복구."""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
import time
from typing import Any

from bot.core.paths import JOBS_DIR, ROOT_DIR, WORKDIR
from bot.engine.agent_engine import (
    detached_pid_alive,
    get_agy_usage_data,
    get_engine,
    get_model,
    get_supported_efforts,
    spawn_agent,
    watch_agent,
)
from bot.scheduler.burn_deploy import (
    _finish_burn_task,
    _run_exec,
    _trigger_service_restart,
)
from bot.scheduler.burn_quota import (
    WEEKLY_SAFETY_FLOOR_PCT,
    _extract_quota_snapshot,
    _sync_quota_cache_file,
    compute_burn_profile,
    evaluate_burn_condition,
)
from bot.scheduler.burn_state import (
    DEFAULT_BURN_MODEL,
    DEFAULT_BURN_TIMEOUT,
    _append_burn_history,
    _get_burn_state,
    _now_iso,
    _save_burn_state,
    _set_active_burn_job,
    acquire_burn_lock,
    build_autonomous_burn_task,
    get_active_burn_job,
    get_burn_lock_status,
    is_burn_enabled,
    refresh_burn_lock,
    release_burn_lock,
)

logger = logging.getLogger("oshyun-bot.burn_runner")

_LOCK_HEARTBEAT_INTERVAL_SEC = 60.0


async def _lock_heartbeat_loop(owner: str, interval_sec: float = _LOCK_HEARTBEAT_INTERVAL_SEC) -> None:
    """장시간 버닝 실행 중 원자적 락 TTL 만료로 오인 회수되지 않도록 주기적으로 하트비트를 갱신한다."""
    sleep_sec = max(1.0, float(interval_sec))
    while True:
        await asyncio.sleep(sleep_sec)
        try:
            refresh_burn_lock(owner)
        except Exception as exc:
            logger.debug("[burn_lock] 하트비트 갱신 예외: %s", exc)


async def _stop_heartbeat_task(task: asyncio.Task[Any] | None) -> None:
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _is_agent_run_failed(run_res: Any, agent_output: str) -> bool:
    """에이전트 실행 결과와 출력 텍스트에서 실패·중단·시간초과 여부를 일관되게 판별한다."""
    if isinstance(run_res, dict) and (
        run_res.get("is_error")
        or run_res.get("interrupted")
        or (run_res.get("returncode") not in (None, 0))
        or bool(run_res.get("error"))
    ):
        return True
    return str(agent_output or "").startswith(("⚠️", "⏱", "실행 중 예외"))


def _build_wrapped_burn_prompt(
    *,
    prompt: str,
    profile: dict[str, Any],
    target_workdir: str,
    workdir_type: str,
    branch_name: str | None,
    initial_weekly_pct: int | None,
) -> str:
    """남은 토큰량 기반 난이도·범위 가드레일이 주입된 버닝 에이전트 프롬프트를 조립한다."""
    quota_note = (
        f"현재 주간 잔여 쿼터: {initial_weekly_pct}% (안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}%, 0% 고갈 금지)"
        if initial_weekly_pct is not None
        else f"안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}% 준수 (0% 고갈 금지)"
    )
    wrapped = (
        f"[토큰 버닝 자동 개선 지침 — 난이도·범위: {profile['label']} | 최대 {profile['max_tasks']}과제 · {profile['max_files']}파일]\n"
        f"당신은 프로젝트를 점검하고 개선하는 시니어 엔지니어링 에이전트입니다.\n"
        f"현재 작업 디렉토리: {target_workdir}\n"
        f"{quota_note}\n"
        f"[범위·난이도 가드레일] {profile['scope_directive']}\n"
    )
    if workdir_type == "repo":
        wrapped += (
            f"이 디렉토리는 안전하게 분리된 Git 워크트리(브랜치: {branch_name})입니다.\n"
            f"완료 후 반드시 단위 테스트(`PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests`) 통과를 확인하고 변경사항을 커밋하세요.\n"
            f"커밋된 결과는 러너가 자동으로 main 병합 → git push origin main → 서비스 재시작(android/ 변경 시 OTA 포함)까지 배포합니다.\n"
            f"절대 main 브랜치나 워크트리 외부를 직접 수정하지 마세요.\n\n"
        )
    return wrapped + f"[개선 목표]\n{prompt}\n\n[결과 보고]\n작업한 상세 내역과 변경된 파일 목록을 정리해 주세요."


async def execute_burn_task(
    task: dict[str, Any],
    *,
    bot,
    chat_id: int,
    send_to_chat,
    model: str | None = None,
    vault_log=None,
    timeout: int = DEFAULT_BURN_TIMEOUT,
    force: bool = False,
    lock_owner: str | None = None,
) -> dict[str, Any]:
    """선정된 개선 작업을 원자적 락 보호 하에 분리 세션(spawn_agent)으로 실행하고 결과를 보고한다."""
    task_id = task["id"]
    title = task.get("title", task_id)
    workdir_type = task.get("workdir_type", "repo")
    prompt = task.get("prompt", "").strip()

    effective_model = model or task.get("model") or DEFAULT_BURN_MODEL or get_model()
    timestamp_slug = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    session_id = f"burn-{task_id}-{timestamp_slug}"

    acquired_here = False
    active_lock_owner = lock_owner
    if not active_lock_owner:
        ok_lock, lock_meta = acquire_burn_lock(session_id=session_id)
        if not ok_lock:
            logger.info("[burn_lock] 이미 다른 버닝 프로세스가 락 보유 중 — 이중 실행 차단: %s", lock_meta)
            return {"status": "skipped", "reason": "burn_lock_held", "lock": lock_meta}
        acquired_here = True
        active_lock_owner = str(lock_meta["owner"])

    result: dict[str, Any] = {}
    heartbeat_task: asyncio.Task[Any] | None = (
        asyncio.create_task(_lock_heartbeat_loop(active_lock_owner))
        if active_lock_owner
        else None
    )
    try:
        result = await _execute_burn_task_locked(
            task,
            task_id=task_id,
            title=title,
            workdir_type=workdir_type,
            prompt=prompt,
            effective_model=effective_model,
            timestamp_slug=timestamp_slug,
            session_id=session_id,
            bot=bot,
            chat_id=chat_id,
            send_to_chat=send_to_chat,
            vault_log=vault_log,
            timeout=timeout,
            force=force,
        )
    finally:
        await _stop_heartbeat_task(heartbeat_task)
        if acquired_here and active_lock_owner:
            release_burn_lock(active_lock_owner)

    # 단독 실행 경로에서는 락 해제가 완전히 끝난 뒤 자기 프로세스 재시작을 분리 기동한다.
    pending_restart = result.get("pending_restart") if isinstance(result, dict) else None
    if acquired_here and pending_restart:
        await _trigger_service_restart(str(pending_restart), repo_root=ROOT_DIR, detached=True)
    return result


async def _execute_burn_task_locked(
    task: dict[str, Any],
    *,
    task_id: str,
    title: str,
    workdir_type: str,
    prompt: str,
    effective_model: str,
    timestamp_slug: str,
    session_id: str,
    bot,
    chat_id: int,
    send_to_chat,
    vault_log=None,
    timeout: int = DEFAULT_BURN_TIMEOUT,
    force: bool = False,
) -> dict[str, Any]:
    # 시작 전 주간/5시간 쿼터 잔여율 측정·캐시 동기화 및 작업 범위 자동 조절
    init_usage_data, _ = await get_agy_usage_data()
    _sync_quota_cache_file(init_usage_data)
    snap = _extract_quota_snapshot(init_usage_data)
    initial_weekly_pct = snap.get("weekly_pct")
    initial_5h_pct = snap.get("5h_pct")
    pct_per_hour = snap.get("pct_per_hour")

    # 0% 고갈 방지 안전 가드 (강제 실행이 아닐 때 안전 하한선 이하면 즉시 중단)
    if not force and initial_weekly_pct is not None and initial_weekly_pct <= WEEKLY_SAFETY_FLOOR_PCT:
        msg = (
            f"🛡️ **[토큰 버닝 안전 중단]** 주간 잔여 쿼터({initial_weekly_pct}%)가 "
            f"안전 하한선({WEEKLY_SAFETY_FLOOR_PCT}%) 이하라 0% 고갈 방지를 위해 실행을 중단했습니다."
        )
        await send_to_chat(bot, chat_id, msg)
        return {"status": "skipped", "reason": "weekly_safety_floor", "weekly_pct": initial_weekly_pct}

    cur_engine = get_engine()
    supported_efforts = get_supported_efforts(cur_engine, effective_model)
    profile = compute_burn_profile(
        initial_weekly_pct,
        five_h_pct=initial_5h_pct,
        pct_per_hour=pct_per_hour,
        supported_efforts=supported_efforts,
        default_timeout=timeout,
    )
    effective_effort = profile["effort"]
    effective_timeout = profile["timeout"]

    wt_path = None
    branch_name = None
    target_workdir = WORKDIR

    if workdir_type == "repo":
        branch_name = f"auto-burn-{task_id}-{timestamp_slug}"
        wt_path = os.path.abspath(os.path.join(ROOT_DIR, "..", f"oshyun-bot-wt-{branch_name}"))
        target_workdir = wt_path

        # 1. 격리 워크트리 생성
        logger.info("토큰 버닝 워크트리 생성: %s (branch: %s)", wt_path, branch_name)
        rc_add, _, err_msg = await _run_exec([
            "git", "-C", ROOT_DIR, "worktree", "add", "-b", branch_name, wt_path, "HEAD",
        ])
        if rc_add != 0:
            _set_active_burn_job(None)
            _append_burn_history({
                "id": task_id,
                "title": title,
                "status": "failed",
                "session_id": session_id,
                "branch_name": branch_name,
                "wt_path": None,
                "finished_at": _now_iso(),
                "summary": f"워크트리 생성 실패: {err_msg}",
            })
            await send_to_chat(
                bot,
                chat_id,
                f"⚠️ **[토큰 버닝 실패]** 워크트리 생성 중 오류가 발생했습니다:\n`{err_msg}`",
            )
            return {"status": "failed", "error": err_msg}

    # 2. 에이전트 프롬프트 구성 (남은 토큰량 기반 난이도·범위 안전 지침 주입)
    wrapped_prompt = _build_wrapped_burn_prompt(
        prompt=prompt,
        profile=profile,
        target_workdir=target_workdir,
        workdir_type=workdir_type,
        branch_name=branch_name,
        initial_weekly_pct=initial_weekly_pct,
    )

    # 3. 분리 세션(spawn_agent)으로 프로세스 분리 실행 및 영속화
    out_file = os.path.join(JOBS_DIR, f"{session_id}.jsonl")
    err_file = os.path.join(JOBS_DIR, f"{session_id}.err")

    proc = spawn_agent(
        wrapped_prompt,
        None,  # 새 독립 세션
        workdir=target_workdir,
        out_file=out_file,
        err_file=err_file,
        model=effective_model,
        effort=effective_effort,
        sandbox=(workdir_type != "repo"),
    )

    _set_active_burn_job({
        "id": task_id,
        "title": title,
        "prompt": prompt,
        "status": "running",
        "session_id": session_id,
        "pid": proc.pid,
        "out_file": out_file,
        "err_file": err_file,
        "branch_name": branch_name,
        "wt_path": wt_path,
        "workdir_type": workdir_type,
        "started_at": datetime.datetime.now().astimezone().isoformat(),
    })

    # 4. 사용자 알림: 버닝 작업 시작 (세션 ID 및 자동 강도 명시)
    quota_line = (
        f"• **잔여 쿼터**: 주간 {initial_weekly_pct}%"
        + (f" ({pct_per_hour:.2f}%/h)" if pct_per_hour is not None else "")
        + f" · 안전 하한 {WEEKLY_SAFETY_FLOOR_PCT}%\n"
        if initial_weekly_pct is not None
        else ""
    )
    start_msg = (
        f"🔥 **[토큰 버닝] 프로젝트 개선 작업 시작**\n\n"
        f"• **과제**: {title}\n"
        f"• **세션 ID**: `{session_id}` (PID: `{proc.pid}`)\n"
        f"• **작업공간**: `{'Git 워크트리 (' + (branch_name or '') + ')' if workdir_type == 'repo' else 'Obsidian 볼트'}`\n"
        f"{quota_line}"
        f"• **적용 모델/범위**: `{effective_model}` (에포트: **{effective_effort.upper()}** 고정) · **{profile['label']}** (최대 {profile['max_files']}파일)\n"
        f"• **제한 시간**: {effective_timeout // 60}분 ({effective_timeout}초)\n"
        f"• 백그라운드에서 개선을 수행합니다..."
    )
    await send_to_chat(bot, chat_id, start_msg)
    if vault_log:
        vault_log("🔥 토큰버닝 시작", f"{title} (세션: {session_id}, PID: {proc.pid}) [{profile['intensity']}/{effective_effort}]")

    # 5. watch_agent 로 출력 파일 tail 및 결과 도출
    run_res = None
    run_failed = False
    try:
        run_res = await watch_agent(
            out_file,
            pid=proc.pid,
            start_ts=time.time(),
            timeout=effective_timeout,
            err_file=err_file,
            proc=proc,
        )
        agent_output = run_res.get("result", "") if isinstance(run_res, dict) else ""
        run_failed = _is_agent_run_failed(run_res, agent_output)
    except Exception as exc:
        logger.exception("토큰 버닝 에이전트 실행 실패: %s", exc)
        agent_output = f"실행 중 예외 발생: {exc}"
        run_failed = True

    return await _finish_burn_task(
        task,
        bot=bot,
        chat_id=chat_id,
        send_to_chat=send_to_chat,
        agent_output=agent_output,
        workdir_type=workdir_type,
        branch_name=branch_name,
        wt_path=wt_path,
        token_usage=run_res.get("usage") if isinstance(run_res, dict) else None,
        cost=run_res.get("cost") if isinstance(run_res, dict) else None,
        initial_weekly_pct=initial_weekly_pct,
        vault_log=vault_log,
        session_id_override=session_id,
        failed=run_failed,
        defer_self_restart=True,
    )


async def run_auto_burn_pipeline(
    *,
    bot,
    chat_id: int,
    send_to_chat,
    force: bool = False,
    prompt: str | None = None,
    title: str | None = None,
    workdir_type: str = "repo",
    vault_log=None,
) -> bool:
    """토큰 버닝 파이프라인 전체를 검사하고 조건 충족 시 실측 기반 자율 개선 작업을 실행한다."""
    usage_data, _ = await get_agy_usage_data()
    should_burn, reason, meta = evaluate_burn_condition(usage_data, force=force)

    if not should_burn:
        logger.info("토큰 버닝 미발동: %s", reason)
        if force:
            await send_to_chat(bot, chat_id, f"ℹ️ 토큰 버닝을 시작할 수 없습니다: {reason}")
        return False

    task = build_autonomous_burn_task(prompt=prompt, title=title, workdir_type=workdir_type)

    # 최근 실행 시각 및 리셋 주기 기록
    if not force:
        state = _get_burn_state()
        if meta.get("reset_time"):
            state["last_burned_cycle"] = meta["reset_time"]
        state["last_run_at"] = datetime.datetime.now().astimezone().isoformat()
        _save_burn_state(state)

    asyncio.create_task(
        execute_burn_task(
            task,
            bot=bot,
            chat_id=chat_id,
            send_to_chat=send_to_chat,
            vault_log=vault_log,
            force=force,
        )
    )
    return True


def _parse_resume_start_ts(raw_started: Any) -> float:
    """복구 대상 작업의 started_at 값을 epoch 타임스탬프로 안전 파싱한다."""
    now_ts = time.time()
    if isinstance(raw_started, (int, float)) and float(raw_started) > 0:
        return min(now_ts, float(raw_started))
    if isinstance(raw_started, str) and raw_started.strip():
        try:
            parsed_dt = datetime.datetime.fromisoformat(raw_started.strip().replace("Z", "+00:00"))
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=datetime.timezone.utc)
            return min(now_ts, parsed_dt.timestamp())
        except Exception:
            pass
    return now_ts


async def recover_stuck_burn_tasks(
    *,
    bot,
    chat_id: int,
    send_to_chat,
    vault_log=None,
) -> int:
    """봇 재시작 시 burn_state.json 의 active_job(running)을 감지하여,
    1) 기존 세션 프로세스가 살아있으면 watch_agent 로 모니터링을 재개하고,
    2) 프로세스가 실행되고 있지 않으면 커밋 보존 완료 또는 자동 재트리거한다.
    """
    if not is_burn_enabled():
        return 0
    active_job = get_active_burn_job()
    if not active_job:
        return 0

    lock_status = get_burn_lock_status()
    if lock_status.get("locked"):
        logger.info(
            "[burn_runner] 활성 원자적 락 보유 프로세스(PID=%s, owner=%s)가 이미 실행 중 — 중복 복구 생략",
            lock_status.get("pid"),
            lock_status.get("owner"),
        )
        return 0

    t = dict(active_job)
    tid = t.get("id", "auto")
    title = t.get("title", tid)
    session_id = t.get("session_id", "미부여")
    pid = t.get("pid")
    out_file = t.get("out_file")
    err_file = t.get("err_file")
    wt_path = t.get("wt_path")
    branch_name = t.get("branch_name")
    workdir_type = t.get("workdir_type", "repo")

    logger.warning(
        "중단/미완료 토큰 버닝 작업 감지: [%s] %s (세션: %s, PID: %s)",
        tid, title, session_id, pid,
    )

    is_alive = detached_pid_alive(pid) if pid else False

    # 경우 1: 기존 세션으로 여전히 실행 중인 프로세스가 있는 경우 -> 원자적 락 획득 후 모니터링 재개
    if is_alive and out_file and os.path.exists(out_file):
        ok_lock, lock_meta = acquire_burn_lock(session_id=f"burn-recover-{session_id}")
        if not ok_lock:
            logger.info("[burn_runner] 복구 워처 락 경합으로 양보: %s", lock_meta)
            return 0
        recover_lock_owner = str(lock_meta["owner"])

        logger.info("기존 세션 프로세스 생존 확인 (PID: %s) — 모니터링 재개", pid)
        msg = (
            f"🏃 **[토큰 버닝 모니터링 재개]** 재시작 전 실행 중이던 작업이 백그라운드에서 계속 실행 중입니다.\n"
            f"• **과제**: {title}\n"
            f"• **세션 ID**: `{session_id}` (PID: `{pid}`)\n"
            f"• 완료 시 결과를 이어서 보고합니다."
        )
        try:
            await send_to_chat(bot, chat_id, msg)
        except Exception:
            release_burn_lock(recover_lock_owner)
            raise

        async def _resume_watcher(
            curr_task=t,
            curr_out_file=out_file,
            curr_pid=pid,
            curr_err_file=err_file,
            curr_workdir_type=workdir_type,
            curr_branch_name=branch_name,
            curr_wt_path=wt_path,
            curr_lock_owner=recover_lock_owner,
        ):
            run_res = None
            resume_start_ts = _parse_resume_start_ts(curr_task.get("started_at"))
            run_failed = False
            finish_res: dict[str, Any] = {}
            hb_task = asyncio.create_task(_lock_heartbeat_loop(curr_lock_owner))
            try:
                try:
                    run_res = await watch_agent(
                        curr_out_file,
                        pid=curr_pid,
                        start_ts=resume_start_ts,
                        timeout=DEFAULT_BURN_TIMEOUT,
                        err_file=curr_err_file,
                    )
                    agent_output = run_res.get("result", "") if isinstance(run_res, dict) else ""
                    run_failed = _is_agent_run_failed(run_res, agent_output)
                except Exception as exc:
                    agent_output = f"재개 감시 중 오류 발생: {exc}"
                    run_failed = True

                finish_res = await _finish_burn_task(
                    curr_task,
                    bot=bot,
                    chat_id=chat_id,
                    send_to_chat=send_to_chat,
                    agent_output=agent_output,
                    workdir_type=curr_workdir_type,
                    branch_name=curr_branch_name,
                    wt_path=curr_wt_path,
                    token_usage=run_res.get("usage") if isinstance(run_res, dict) else None,
                    cost=run_res.get("cost") if isinstance(run_res, dict) else None,
                    vault_log=vault_log,
                    failed=run_failed,
                    defer_self_restart=True,
                )
            finally:
                await _stop_heartbeat_task(hb_task)
                release_burn_lock(curr_lock_owner)

            pending_restart = finish_res.get("pending_restart") if isinstance(finish_res, dict) else None
            if pending_restart:
                await _trigger_service_restart(str(pending_restart), repo_root=ROOT_DIR, detached=True)

        asyncio.create_task(_resume_watcher())
        if vault_log:
            vault_log("🔄 버닝 복구/재개", f"{title} (세션: {session_id})")
        return 1

    # 경우 2: 기존 세션으로 실행되고 있는 게 없는 경우 -> 락 보호 하에 커밋 보존 완료 또는 자동 재트리거
    ok_lock, lock_meta = acquire_burn_lock(session_id=f"burn-recover-cleanup-{session_id}")
    if not ok_lock:
        logger.info("[burn_runner] 고아 작업 정리 락 경합으로 양보: %s", lock_meta)
        return 0
    cleanup_lock_owner = str(lock_meta["owner"])
    should_retrigger = False
    try:
        has_commit = False
        commit_hash = ""
        if wt_path and os.path.exists(wt_path):
            rc_log, commits, _ = await _run_exec(["git", "-C", wt_path, "log", "main..HEAD", "--oneline"])
            if rc_log != 0:
                _, commits, _ = await _run_exec(["git", "-C", wt_path, "log", "origin/main..HEAD", "--oneline"])
            if commits:
                has_commit = True
                commit_hash = commits.splitlines()[0]

        if has_commit and branch_name:
            summary = f"브랜치 {branch_name} ({commit_hash}) - 재시작 전 커밋 보존됨"
            _set_active_burn_job(None)
            _append_burn_history({
                "id": tid,
                "title": title,
                "status": "completed",
                "session_id": session_id,
                "branch_name": branch_name,
                "wt_path": wt_path if os.path.exists(wt_path) else None,
                "finished_at": _now_iso(),
                "summary": summary,
            })
            msg = (
                f"ℹ️ **[토큰 버닝 복구]** 재시작 전 커밋 완료된 작업이 발견되어 완료 처리되었습니다.\n"
                f"• **과제**: {title}\n"
                f"• **세션 ID**: `{session_id}`\n"
                f"• **보존 브랜치**: `{branch_name}` (`{commit_hash}`)"
            )
            await send_to_chat(bot, chat_id, msg)
        else:
            if wt_path and os.path.exists(wt_path):
                rc_rm, _, rm_err = await _run_exec(["git", "-C", ROOT_DIR, "worktree", "remove", "--force", wt_path])
                if rc_rm != 0:
                    logger.warning("[burn_runner] git worktree remove 실패 (rc=%s): %s", rc_rm, rm_err)
            if branch_name:
                rc_br, _, br_err = await _run_exec(["git", "-C", ROOT_DIR, "branch", "-D", branch_name])
                if rc_br != 0:
                    logger.warning("[burn_runner] git branch -D 실패 (rc=%s): %s", rc_br, br_err)

            _set_active_burn_job(None)
            msg = (
                f"🔄 **[토큰 버닝 자동 재트리거]** 기존 세션(`{session_id}`, PID: `{pid or 'N/A'}`)으로 실행 중인 프로세스가 없어, **작업을 자동으로 다시 시작(트리거)합니다.**\n"
                f"• **과제**: {title}"
            )
            await send_to_chat(bot, chat_id, msg)
            should_retrigger = True
    finally:
        release_burn_lock(cleanup_lock_owner)

    if should_retrigger:
        asyncio.create_task(
            run_auto_burn_pipeline(
                bot=bot,
                chat_id=chat_id,
                send_to_chat=send_to_chat,
                force=True,
                prompt=t.get("prompt"),
                title=title,
                workdir_type=workdir_type,
                vault_log=vault_log,
            )
        )

    if vault_log:
        vault_log("🔄 버닝 복구/재트리거", f"{title} (세션: {session_id})")

    return 1
