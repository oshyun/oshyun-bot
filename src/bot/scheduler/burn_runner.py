"""burn_runner — 주간 잔여 쿼터 토큰 버닝 개선 실행기 통합 Facade.

실제 구현은 책임별 5개 모듈로 분리되어 있으며, 이 모듈은 기존
`import bot.scheduler.burn_runner` 및 테스트의 `patch.object(burn_runner, ...)`
하위호환을 보장하는 얇은 Facade 역할을 한다:
- `bot.scheduler.burn_state`: POSIX 원자적 락(획득·하트비트·해제), 영속 상태/이력, 자율 과제 생성
- `bot.scheduler.burn_quota`: 쿼터 그룹 SSOT 추출, 버닝 강도 프로필 산출, 실행 조건 판정, 캐시 동기화
- `bot.scheduler.burn_deploy`: 서브프로세스 타임아웃 실행, 워크트리 병합/OTA/푸시, 안전 지연 재시작, 리포트
- `bot.scheduler.burn_exec`: 원자적 락 실행 파이프라인, 프롬프트 조립, 재시작 중단 작업 복구
- `bot.scheduler.burn_drain`: 주간 하한선 도달까지 연속 실행하는 드레인 루프 및 예약 기동
"""

from __future__ import annotations

from bot.core.json_store import read_json, write_json_atomic  # noqa: F401
from bot.core.module_facade import install_facade
from bot.core.paths import BURN_LOCK_FILE, BURN_STATE_FILE, JOBS_DIR, ROOT_DIR, WORKDIR  # noqa: F401
from bot.engine.agent_engine import (  # noqa: F401
    detached_pid_alive,
    format_token_usage,
    get_agy_usage_data,
    get_engine,
    get_model,
    get_supported_efforts,
    spawn_agent,
    watch_agent,
)
from bot.scheduler.burn_deploy import (  # noqa: F401
    DEFAULT_EXEC_TIMEOUT,
    _SELF_RESTART_DELAY_SEC,
    _SELF_RESTART_TARGETS,
    _commit_pending_worktree_changes,
    _detect_restart_target,
    _finalize_and_deploy_repo_worktree,
    _finish_burn_task,
    _format_burn_report,
    _run_exec,
    _spawn_detached_restart,
    _trigger_service_restart,
)
from bot.scheduler.burn_drain import (  # noqa: F401
    DRAIN_5H_MIN_PCT,
    DRAIN_FLOOR_PCT,
    DRAIN_MAX_FAILURES,
    DRAIN_MAX_ITERATIONS,
    DRAIN_MAX_WAITS,
    DRAIN_MIN_FLOOR_PCT,
    DRAIN_MODEL_DEFAULT,
    DRAIN_WAIT_SEC,
    _mark_drain,
    is_drain_running,
    maybe_start_scheduled_drain,
    run_burn_drain,
    schedule_burn_drain,
    start_burn_drain,
)
from bot.scheduler.burn_exec import (  # noqa: F401
    _build_wrapped_burn_prompt,
    _execute_burn_task_locked,
    _is_agent_run_failed,
    _parse_resume_start_ts,
    execute_burn_task,
    recover_stuck_burn_tasks,
    run_auto_burn_pipeline,
)
from bot.scheduler.burn_quota import (  # noqa: F401
    DEFAULT_QUOTA_CACHE_FILE,
    FIVE_HOUR_SAFETY_FLOOR_PCT,
    MIN_WEEKLY_PCT_PER_HOUR,
    QUOTA_CACHE_TTL_SECONDS,
    WEEKLY_SAFETY_FLOOR_PCT,
    _INTENSITY_CONFIG,
    _extract_bucket_pct,
    _extract_quota_snapshot,
    _extract_weekly_pct,
    _find_group_buckets,
    _pick_top_effort,
    _select_target_quota_group,
    _sync_quota_cache_file,
    compute_burn_profile,
    evaluate_burn_condition,
)
from bot.scheduler.burn_state import (  # noqa: F401
    BURN_LOCK_MAX_TTL,
    DEFAULT_BURN_MODEL,
    DEFAULT_BURN_TIMEOUT,
    _CORRUPT_LOCK_GRACE_SEC,
    _FALSY,
    _append_burn_history,
    _get_burn_state,
    _is_lock_stale,
    _is_pid_alive,
    _read_lock_file,
    _reclaim_stale_lock_atomic,
    _save_burn_state,
    _set_active_burn_job,
    acquire_burn_lock,
    build_autonomous_burn_task,
    get_active_burn_job,
    get_burn_lock_status,
    is_burn_enabled,
    is_burn_running,
    logger,
    refresh_burn_lock,
    release_burn_lock,
)

_BURN_SUBMODULES = (
    "bot.scheduler.burn_state",
    "bot.scheduler.burn_quota",
    "bot.scheduler.burn_deploy",
    "bot.scheduler.burn_exec",
    "bot.scheduler.burn_drain",
)

install_facade(__name__, _BURN_SUBMODULES)
