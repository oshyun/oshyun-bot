"""engine_sandbox — macOS Seatbelt sandbox-exec 격리 프로파일 및 환경 구성.

AGY 실행 시 파일시스템 접근을 작업공간(workdir) 및 AGY 홈 디렉토리로 제한한다.
"""

from __future__ import annotations

import os
import sys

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

