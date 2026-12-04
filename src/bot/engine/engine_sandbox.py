"""engine_sandbox — macOS Seatbelt sandbox-exec 격리 프로파일 및 환경 구성.

AGY 실행 시 파일시스템 접근을 작업공간(workdir) 및 AGY 홈 디렉토리로 제한한다.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from bot.core.paths import ATTACHED_FILES_DIR as _ATTACHED_FILES_DIR, JOBS_DIR as _JOBS_DIR

_HOME = os.path.expanduser("~")
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_PROFILE = os.path.join(_PKG_DIR, "sandbox.sb")

SANDBOX_ENABLED = (
    sys.platform == "darwin"
    and os.getenv("OSHYUN_BOT_SANDBOX", "1") != "0"
    and os.path.exists("/usr/bin/sandbox-exec")
    and os.path.exists(_PROFILE)
)


def _sandbox_prefix(workdir: str) -> list[str]:
    """sandbox-exec 인자 목록."""
    params = {
        "HOME": _HOME,
        "WORKDIR": workdir,
        "ATTACHED_FILES_DIR": _ATTACHED_FILES_DIR,
        "JOBS_DIR": _JOBS_DIR,
        "AGY_CLI_HOME": os.path.join(_HOME, ".gemini", "antigravity-cli"),
        "AGY_HOME": os.path.join(_HOME, ".gemini", "antigravity"),
        "GEMINI_DIR": os.path.join(_HOME, ".gemini"),
        "LOCAL_BIN": os.path.join(_HOME, ".local", "bin"),
        "AGENTS_DIR": os.path.join(_HOME, ".agents"),
        "CACHE_DIR": os.path.join(_HOME, ".cache"),
        "CONFIG_DIR": os.path.join(_HOME, ".config"),
        "LIB_KEYCHAINS": os.path.join(_HOME, "Library", "Keychains"),
        "LIB_PREFS": os.path.join(_HOME, "Library", "Preferences"),
    }
    return [
        "sandbox-exec",
        "-f",
        _PROFILE,
        *[item for k, v in params.items() for item in ("-D", f"{k}={v}")],
    ]


def _get_engine_instance_helper(engine: str | None = None) -> Any:
    mod = sys.modules.get("bot.engine.engine_drivers") or sys.modules.get("bot.engine.agent_engine")
    if mod and hasattr(mod, "get_engine_instance"):
        return mod.get_engine_instance(engine)
    from bot.engine.engine_drivers import get_engine_instance

    return get_engine_instance(engine)


def sandbox_placement_warnings(workdir: str) -> list[str]:
    """샌드박스 및 배치 경고 목록을 활성 엔진 인스턴스로부터 얻는다."""
    return _get_engine_instance_helper().get_placement_warnings(workdir)


def _resolve_agy_model_effort(model: str, effort: str | None) -> str:
    """agy 모델명에 effort 레벨을 반영한다(호환성 래퍼)."""
    engine = _get_engine_instance_helper("agy")
    resolved_model, _ = engine.resolve_model_and_effort(model, effort)
    return resolved_model
