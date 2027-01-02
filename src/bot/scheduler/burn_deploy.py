"""burn_deploy — 워크트리 커밋·병합·OTA·원격 푸시·안전 지연 재시작 및 완료 리포트 모듈."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from typing import Any

from bot.core.paths import ROOT_DIR
from bot.engine.agent_engine import format_token_usage, get_agy_usage_data
from bot.scheduler.burn_quota import _extract_weekly_pct, _sync_quota_cache_file
from bot.scheduler.burn_state import _append_burn_history, _now_iso, _set_active_burn_job

logger = logging.getLogger("oshyun-bot.burn_runner")

DEFAULT_EXEC_TIMEOUT = 300.0
_SELF_RESTART_DELAY_SEC = 1.5
_SELF_RESTART_TARGETS = frozenset({"web", "all"})
_DETACHED_RESTART_HELPER = (
    "import subprocess, sys, time; "
    "delay = float(sys.argv[1]); "
    "cmd = sys.argv[2:]; "
    "time.sleep(delay) if delay > 0 else None; "
    "subprocess.run(cmd, check=False)"
)


def _detect_restart_target(changed_files: list[str]) -> str | None:
    """변경된 파일 목록을 분석해 필요한 서비스 재시작 대상을 결정한다."""
    if not changed_files:
        return None
    if any(
        f.endswith(("acp_daemon.py", "agy_acp.py")) or "/acp_daemon.py" in f or "/agy_acp.py" in f
        for f in changed_files
    ):
        return "all"
    needs_cal = any("calendar_sync" in f or "gcal" in f for f in changed_files)
    needs_web = any(
        f.startswith("src/bot/") and not f.startswith("src/bot/google/")
        for f in changed_files
    )
    if needs_web:
        return "web"
    if needs_cal:
        return "cal"
    return None


async def _run_exec(
    cmd: list[str],
    *,
    cwd: str | None = None,
    timeout: float | None = DEFAULT_EXEC_TIMEOUT,
) -> tuple[int, str, str]:
    """서브프로세스를 인자 리스트(shell=False)와 타임아웃 보호 하에 비동기 실행한다."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if timeout is not None and timeout > 0:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        else:
            out, err = await proc.communicate()
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await proc.wait()
        except Exception:
            pass
        return 124, "", f"명령 시간 초과 ({timeout}s): {' '.join(cmd[:4])}"
    return (
        int(proc.returncode or 0),
        out.decode("utf-8", "replace").strip(),
        err.decode("utf-8", "replace").strip(),
    )


def _spawn_detached_restart(
    cmd: list[str],
    *,
    repo_root: str = ROOT_DIR,
    delay_sec: float = _SELF_RESTART_DELAY_SEC,
) -> bool:
    """현재 웹 프로세스가 종료(SIGTERM)돼도 중단되지 않도록 독립 세션으로 재시작 스크립트를 기동한다."""
    try:
        subprocess.Popen(
            [sys.executable, "-c", _DETACHED_RESTART_HELPER, str(max(0.0, float(delay_sec))), *cmd],
            cwd=repo_root if os.path.isdir(repo_root) else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception as exc:
        logger.warning("[burn_runner] 분리 서비스 재시작 기동 실패 (%s): %s", cmd, exc)
        return False


async def _trigger_service_restart(
    restart_target: str,
    *,
    repo_root: str = ROOT_DIR,
    detached: bool = False,
) -> bool:
    """대상 서비스의 restart.sh 를 실행한다(자기 종료 대상은 detached=True 로 안전 지연 기동)."""
    restart_script = os.path.join(repo_root, "scripts", "restart.sh")
    if not os.path.exists(restart_script):
        return False
    cmd = [restart_script] if restart_target == "all" else [restart_script, restart_target]
    if detached:
        return _spawn_detached_restart(cmd, repo_root=repo_root)
    rc_rst, _, err_rst = await _run_exec(cmd, cwd=repo_root)
    if rc_rst == 0:
        return True
    logger.warning("[burn_runner] 서비스 재시작(%s) 실패: %s", restart_target, err_rst)
    return False


async def _finalize_and_deploy_repo_worktree(
    *,
    title: str,
    branch_name: str,
    wt_path: str,
    repo_root: str = ROOT_DIR,
    defer_restart: bool = False,
) -> dict[str, Any]:
    """완료된 워크트리 변경을 main에 병합, 워크트리 제거, origin/main 푸시 및 서비스 재시작/OTA 배포까지 완결한다.

    defer_restart=True 이면 상태·이력·리포트 저장 및 락 해제 이후 재시작할 수 있도록
    info["restart_target"] 만 기록하고 restart.sh 실행을 호출자에게 위임한다.
    """
    info: dict[str, Any] = {
        "merged": False,
        "pushed": False,
        "restarted": None,
        "restart_target": None,
        "ota_published": False,
        "worktree_removed": False,
        "changed_files": [],
        "error": None,
    }

    rc_cnt, cnt_out, _ = await _run_exec(["git", "-C", wt_path, "rev-list", "--count", "main..HEAD"])
    ahead = int(cnt_out) if rc_cnt == 0 and cnt_out.isdigit() else 0
    if ahead == 0:
        # 변경 커밋이 없으면 빈 워크트리/브랜치만 정리
        rc_rm, _, _ = await _run_exec(["git", "-C", repo_root, "worktree", "remove", "--force", wt_path])
        await _run_exec(["git", "-C", repo_root, "branch", "-D", branch_name])
        info["worktree_removed"] = rc_rm == 0
        return info

    _, files_out, _ = await _run_exec(["git", "-C", wt_path, "diff", "--name-only", "main..HEAD"])
    changed_files = [ln.strip() for ln in files_out.splitlines() if ln.strip()]
    info["changed_files"] = changed_files

    # android/ 변경 시 OTA APK 자동 빌드·동기화 검증 및 버전 커밋
    if any(f.startswith("android/") for f in changed_files):
        pub_script = os.path.join(wt_path, "scripts", "publish_apk.sh")
        chk_script = os.path.join(wt_path, "scripts", "check_ota_sync.sh")
        if os.path.exists(pub_script):
            rc_pub, _, err_pub = await _run_exec(
                [pub_script, "--bump", "patch", "--notes", f"auto-burn: {title}"],
                cwd=wt_path,
            )
            if rc_pub != 0:
                info["error"] = f"OTA APK 배포 실패: {err_pub[:200]}"
                return info
            if os.path.exists(chk_script):
                rc_chk, _, err_chk = await _run_exec([chk_script], cwd=wt_path)
                if rc_chk != 0:
                    info["error"] = f"OTA 정합성 검증 실패: {err_chk[:200]}"
                    return info
            _, st_out, _ = await _run_exec(["git", "-C", wt_path, "status", "--porcelain", "android/version.properties"])
            if st_out:
                await _run_exec(["git", "-C", wt_path, "add", "android/version.properties"])
                await _run_exec(["git", "-C", wt_path, "commit", "-m", f"chore(android): auto-burn OTA 버전 반영 ({title})"])
            info["ota_published"] = True

    # main 병합 (충돌 시 main 보호를 위해 즉시 merge --abort)
    rc_merge, _, err_merge = await _run_exec(["git", "-C", repo_root, "merge", "--no-edit", branch_name])
    if rc_merge != 0:
        await _run_exec(["git", "-C", repo_root, "merge", "--abort"])
        info["error"] = f"main 병합 충돌/실패: {err_merge[:200]}"
        return info
    info["merged"] = True

    # 워크트리 및 머지된 브랜치 정리
    rc_rm, _, _ = await _run_exec(["git", "-C", repo_root, "worktree", "remove", "--force", wt_path])
    await _run_exec(["git", "-C", repo_root, "branch", "-d", branch_name])
    info["worktree_removed"] = rc_rm == 0

    # 원격 푸시
    rc_push, _, err_push = await _run_exec(["git", "-C", repo_root, "push", "origin", "main"])
    if rc_push != 0:
        info["error"] = f"git push origin main 실패: {err_push[:200]}"
        return info
    info["pushed"] = True

    # 필요한 서비스 재시작 (defer_restart=True 이면 호출자가 상태 저장/락 해제 후 실행)
    restart_target = _detect_restart_target(changed_files)
    info["restart_target"] = restart_target
    if restart_target and not defer_restart:
        if await _trigger_service_restart(restart_target, repo_root=repo_root, detached=False):
            info["restarted"] = restart_target
    return info


async def _commit_pending_worktree_changes(wt_path: str, title: str) -> None:
    """에이전트가 미커밋 변경을 남긴 경우 워크트리에 자동 커밋한다."""
    _, s_out, _ = await _run_exec(["git", "-C", wt_path, "status", "--porcelain"])
    if not s_out:
        return
    rc_add, _, add_err = await _run_exec(["git", "-C", wt_path, "add", "-A"])
    if rc_add != 0:
        logger.warning("[burn_runner] git add 실패 (rc=%s): %s", rc_add, add_err)
        return
    rc_commit, _, commit_err = await _run_exec(["git", "-C", wt_path, "commit", "-m", f"feat(auto-burn): {title}"])
    if rc_commit != 0:
        logger.warning("[burn_runner] git commit 실패 (rc=%s): %s", rc_commit, commit_err)


def _format_burn_report(
    *,
    title: str,
    session_id: str,
    token_str: str,
    cost: float | None,
    initial_weekly_pct: int | None,
    final_weekly_pct: int | None,
    workdir_type: str,
    branch_name: str | None,
    commit_hash: str,
    deploy_info: dict[str, Any] | None,
    effective_wt_path: str | None,
    diff_summary: str,
    agent_output: str,
    failed: bool,
) -> str:
    """토큰 버닝 완료/실패 웹 채팅 보고서를 생성한다."""
    header_line = (
        f"❌ **[토큰 버닝 실패] {title}**\n"
        if failed
        else f"✅ **[토큰 버닝 완료] {title}**\n"
    )
    report_lines = [
        header_line,
        f"• **세션 ID**: `{session_id}`",
        f"• 🪙 **사용한 토큰량**: **{token_str}**",
    ]
    if cost:
        report_lines.append(f"• 💰 **추정 비용**: ${cost:.4f}")
    if initial_weekly_pct is not None and final_weekly_pct is not None:
        delta = initial_weekly_pct - final_weekly_pct
        delta_str = f"(-{delta}%p 소진)" if delta > 0 else "(소진량 미미)"
        report_lines.append(f"• 📊 **주간 쿼터 변화**: {initial_weekly_pct}% → **{final_weekly_pct}%** {delta_str}")
    elif final_weekly_pct is not None:
        report_lines.append(f"• 📊 **주간 쿼터 잔여**: **{final_weekly_pct}%**")

    if workdir_type == "repo":
        report_lines.append(f"• **브랜치/커밋**: `{branch_name}` (`{commit_hash}`)")
        if deploy_info:
            deploy_parts: list[str] = []
            if deploy_info.get("merged"):
                deploy_parts.append("main 병합 완료")
            if deploy_info.get("pushed"):
                deploy_parts.append("origin/main 푸시 완료")
            if deploy_info.get("ota_published"):
                deploy_parts.append("Android OTA 배포 완료")
            if deploy_info.get("restarted"):
                deploy_parts.append(f"서비스 재시작({deploy_info['restarted']})")
            if deploy_info.get("error"):
                deploy_parts.append(f"⚠️ {deploy_info['error']}")
            elif not deploy_info.get("merged") and deploy_info.get("worktree_removed"):
                deploy_parts.append("변경 커밋 없음 · 워크트리 정리")
            if deploy_parts:
                report_lines.append(f"• 🚀 **배포 상태**: {' · '.join(deploy_parts)}")
        if effective_wt_path:
            report_lines.append(f"• **워크트리 경로**: `{effective_wt_path}`")
        if diff_summary:
            report_lines.append(f"• **변경 통계**:\n```\n{diff_summary}\n```")
    else:
        report_lines.append("• **볼트 작업 실패**\n" if failed else "• **볼트 작업 완료**\n")

    report_lines.append(f"**[에이전트 요약 보고]**\n{agent_output[:1500]}")
    return "\n".join(report_lines)


async def _finish_burn_task(
    task: dict[str, Any],
    *,
    bot,
    chat_id: int,
    send_to_chat,
    agent_output: str,
    workdir_type: str,
    branch_name: str | None,
    wt_path: str | None,
    token_usage: dict[str, Any] | None = None,
    cost: float | None = None,
    initial_weekly_pct: int | None = None,
    vault_log=None,
    session_id_override: str | None = None,
    failed: bool = False,
    defer_self_restart: bool = False,
) -> dict[str, Any]:
    """버닝 작업 완료 후 Git 커밋/diff/병합·푸시, 상태 저장·리포트 발송 및 안전 지연 재시작을 수행한다."""
    task_id = task["id"]
    title = task.get("title", task_id)
    session_id = session_id_override or task.get("session_id", "")
    diff_summary = ""
    commit_hash = ""

    # 완료 시점 쿼터 잔여율 조회 및 캐시 파일 동기화
    final_usage_data, _ = await get_agy_usage_data()
    _sync_quota_cache_file(final_usage_data)
    final_weekly_pct = _extract_weekly_pct(final_usage_data)

    wt_exists = bool(wt_path and os.path.exists(wt_path))
    effective_wt_path = wt_path if wt_exists else None
    deploy_info: dict[str, Any] | None = None
    pending_restart: str | None = None

    # 1. repo 작업인 경우 커밋, diff 확인 후 main 병합·푸시까지 수행 (자기 프로세스 재시작은 상태/리포트 후로 지연)
    if workdir_type == "repo" and wt_exists and wt_path:
        if not failed:
            await _commit_pending_worktree_changes(wt_path, title)

        rc_diff, diff_summary, _ = await _run_exec(["git", "-C", wt_path, "diff", "--stat", "main..HEAD"])
        if rc_diff != 0:
            _, diff_summary, _ = await _run_exec(["git", "-C", wt_path, "diff", "--stat", "origin/main"])
        _, commit_hash, _ = await _run_exec(["git", "-C", wt_path, "rev-parse", "--short", "HEAD"])

        if not failed and branch_name:
            deploy_info = await _finalize_and_deploy_repo_worktree(
                title=title,
                branch_name=branch_name,
                wt_path=wt_path,
                defer_restart=True,
            )
            if deploy_info.get("worktree_removed"):
                effective_wt_path = None
            if deploy_info.get("error"):
                logger.warning("[burn_runner] 자동 머지/배포 오류: %s", deploy_info["error"])
            else:
                r_target = deploy_info.get("restart_target")
                if r_target in _SELF_RESTART_TARGETS:
                    if os.path.exists(os.path.join(ROOT_DIR, "scripts", "restart.sh")):
                        pending_restart = str(r_target)
                        deploy_info["restarted"] = pending_restart
                elif r_target:
                    if await _trigger_service_restart(str(r_target), repo_root=ROOT_DIR, detached=False):
                        deploy_info["restarted"] = str(r_target)

    # 2. 토큰 사용량 포맷팅
    token_str = format_token_usage(token_usage)

    # 3. 상태 및 이력 갱신 (자기 프로세스 재시작 전에 반드시 영속화 완료)
    final_status = "failed" if failed else "completed"
    deploy_tag = ""
    if deploy_info:
        if deploy_info.get("merged") and deploy_info.get("pushed"):
            deploy_tag = " [main 병합·푸시 완료]"
        elif deploy_info.get("error"):
            deploy_tag = f" [배포 보류: {deploy_info['error'][:80]}]"
        elif not deploy_info.get("merged") and deploy_info.get("worktree_removed"):
            deploy_tag = " [변경 커밋 없음]"
    summary_text = (
        f"실패 - {agent_output[:160]}"
        if failed
        else f"브랜치 {branch_name} ({commit_hash}){deploy_tag} - {token_str}"
    )
    _set_active_burn_job(None)
    _append_burn_history({
        "id": task_id,
        "title": title,
        "status": final_status,
        "session_id": session_id,
        "branch_name": branch_name,
        "wt_path": effective_wt_path,
        "finished_at": _now_iso(),
        "summary": summary_text,
        "token_usage": token_usage,
        "cost": cost,
        "deploy": deploy_info,
    })

    # 4. 결과 리포트 전송 (재시작 전에 발송 완료 보장)
    final_report = _format_burn_report(
        title=title,
        session_id=session_id,
        token_str=token_str,
        cost=cost,
        initial_weekly_pct=initial_weekly_pct,
        final_weekly_pct=final_weekly_pct,
        workdir_type=workdir_type,
        branch_name=branch_name,
        commit_hash=commit_hash,
        deploy_info=deploy_info,
        effective_wt_path=effective_wt_path,
        diff_summary=diff_summary,
        agent_output=agent_output,
        failed=failed,
    )

    await send_to_chat(bot, chat_id, final_report)
    if vault_log:
        log_icon = "❌ 토큰버닝 실패" if failed else "✅ 토큰버닝 완료"
        vault_log(log_icon, f"{title} ({token_str}, 커밋: {commit_hash or final_status})")

    # 5. 호출자(execute_burn_task 등)가 락 해제를 담당하지 않는 경로(복구 워처 등)는 여기서 분리 재시작 기동
    if pending_restart and not defer_self_restart:
        await _trigger_service_restart(pending_restart, repo_root=ROOT_DIR, detached=True)

    return {
        "status": final_status,
        "task_id": task_id,
        "session_id": session_id,
        "branch_name": branch_name,
        "wt_path": effective_wt_path,
        "deploy": deploy_info,
        "pending_restart": pending_restart,
        "token_usage": token_usage,
        "token_summary": token_str,
        "summary": summary_text,
    }
