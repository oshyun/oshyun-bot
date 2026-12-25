"""engine_drivers — AGY CLI 실행 드라이버 추상화.

BaseEngine, AGYEngine 및 엔진 레지스트리(AGY 단일 엔진)를 정의한다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable

from bot.core.paths import INSTRUCTIONS_DIR as _INSTRUCTIONS_DIR, LOGS_DIR as _LOGS_DIR, ROOT_DIR as _ROOT_DIR
from bot.engine.agy_models import (
    FALLBACK_AGY_MODELS,
    get_agy_models,
    get_agy_supported_efforts,
    refresh_agy_models_cache,
    run_agy_models_refresh_loop,
    strip_agy_effort_suffix,
)
from bot.engine.usage_pricing import _resolve_agy_bin, get_cached_agy_usage

_HOME = os.path.expanduser("~")
_SERVER_STATUS_CACHE: dict[str, Any] = {"checked_at": 0.0, "running": False}
_SERVER_STATUS_TTL = 10.0


def get_agy_server_mode() -> str:
    """공유 로컬 CLI 서버(`agy server`) 연결 모드를 반환한다 (`auto`|`always`|`off`)."""
    for key in ("AGENT__AGY_SERVER_MODE", "AGY_SERVER_MODE"):
        raw = os.getenv(key)
        if raw is not None and raw.strip():
            val = raw.strip().lower()
            if val in ("auto", "always", "off", "0", "false", "no"):
                return "off" if val in ("0", "false", "no") else val
    return "auto"


def is_agy_server_running(*, cache_ttl: float = _SERVER_STATUS_TTL, force: bool = False) -> bool:
    """로컬 공유 `agy server` 가 현재 실행 중인지 짧게 캐시해 확인한다."""
    now = time.monotonic()
    if not force and (now - float(_SERVER_STATUS_CACHE.get("checked_at") or 0.0)) < cache_ttl:
        return bool(_SERVER_STATUS_CACHE.get("running"))
    agy_cmd = _resolve_agy_bin()
    running = False
    try:
        proc = subprocess.run(
            [agy_cmd, "server", "status"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        running = proc.returncode == 0 and "running" in out.lower()
    except Exception:
        running = False
    _SERVER_STATUS_CACHE["checked_at"] = now
    _SERVER_STATUS_CACHE["running"] = running
    return running


def invalidate_agy_server_cache() -> None:
    """공유 서버 상태 캐시를 무효화한다."""
    _SERVER_STATUS_CACHE["checked_at"] = 0.0
    _SERVER_STATUS_CACHE["running"] = False


def should_attach_agy_server(extra_args: list[str] | None = None) -> bool:
    """`agy -p` 호출 시 `--server` 플래그를 부착할지 판별한다."""
    if extra_args and any(a in ("--server", "--no-server") for a in extra_args):
        return False
    mode = get_agy_server_mode()
    if mode == "off":
        return False
    if mode == "always":
        return True
    return is_agy_server_running()


def get_agy_engine_mode() -> str:
    """AGY 실행 백엔드 모드를 반환한다 (`cli` 기본, `acp` opt-in)."""
    for key in ("AGENT__ENGINE_MODE", "AGY_ENGINE_MODE"):
        raw = os.getenv(key)
        if raw is not None and raw.strip():
            val = raw.strip().lower()
            if val in ("acp", "agy-acp", "cli", "agy"):
                return "acp" if val in ("acp", "agy-acp") else "cli"
    return "cli"

ProgressCb = Callable[[str], Awaitable[None]]


def get_instruction_dir(mode: str) -> str:
    """모드별 AGY 시스템 지침 디렉토리 경로 반환 (common, web, orchestrator 등).
    사용자 커스텀 오버라이드 파일이 존재하면 해당 디렉토리를 우선 사용한다.
    """
    from bot.core.paths import CUSTOM_INSTRUCTIONS_DIR
    custom_dir = os.path.join(CUSTOM_INSTRUCTIONS_DIR, mode)
    if os.path.isfile(os.path.join(custom_dir, "AGENTS.md")):
        return custom_dir
    return os.path.join(_INSTRUCTIONS_DIR, mode)


def _load_instruction_file(mode: str) -> str:
    """지침 디렉토리 내의 AGENTS.md 내용을 읽어온다."""
    path = os.path.join(get_instruction_dir(mode), "AGENTS.md")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


def _combine_instructions(mode: str, fallback_prompt: str) -> str:
    """common 지침과 모드별 고유 지침을 결합하여 AGY용 전체 시스템 프롬프트를 구성한다."""
    common_content = _load_instruction_file("common")
    mode_content = _load_instruction_file(mode)
    if mode_content:
        if common_content:
            return f"{common_content}\n\n{mode_content}"
        return mode_content
    return fallback_prompt


# 기본 공통 탐색·응답 원칙 (웹 채널 공통)
_VAULT_FIRST_DIRECTIVE = """\
[초고속 반응 & 극단적 간결성 절대 원칙 (Extreme Brevity & Zero Latency)]
사용자에게는 **빠른 응답과 한눈에 들어오는 압축된 답변**이 최우선이다.
1. 선결론 무사유 (Answer First, Zero Fluff):
   - "안녕하세요", "~를 확인했습니다", "~에 대해 설명드리겠습니다" 등 인사말, 서론, 전제조건, 배경 설명, 감사말, 후속 권유를 전면 금지한다.
   - 일반 답변은 [핵심 결론 1문장 + 2~3개 이내 단문 불릿]으로 10줄 이내 압축한다.
2. 볼트 최우선(Vault-First) & 도구 호출 최소화 (Shallow Tooling):
   - 1단계: `_bot/컨텍스트.md`(L1·L2·L3 캐시)를 먼저 확인해 관련 수치·경로가 있으면 즉시 활용한다.
   - 2단계: 캐시에 없으면 단일 타깃 노트 1개만 조회하고, 연쇄 검색이나 과도한 재검증(grep/status/tail)을 일절 생략하고 즉시 응답을 완료한다.
   - 원칙 A (볼트 정보 즉시 답변): 볼트에 이미 정리된 정보로 답할 수 있으면 절대 외부 웹 검색을 수행하지 말고 즉시 완료하라.
   - 원칙 B (웹 검색 엄격 제한): 웹 검색은 사용자가 URL이나 외부 조사를 명시적으로 요구했거나 볼트에 전혀 없을 때만 최소 1~2회 쿼리로 신속히 수행한다."""

_VAULT_NAME = (
    os.path.basename(os.path.realpath(os.getenv("AGENT_WORKDIR", "")))
    if os.getenv("AGENT_WORKDIR")
    else "vault"
) or "vault"

# 웹 채팅 UI 전용 시스템 프롬프트
_FALLBACK_WEB_PROMPT = f"""\
너는 개인 AI 비서다. 사용자가 웹 앱(데스크톱/모바일 브라우저)으로 너와 대화한다.
너는 사용자의 Obsidian 볼트(마크다운 노트 모음) 안에서 동작하며, 그 노트들이 너의 작업 대상이다.
샌드박스로 격리되어 있어 볼트 밖의 파일에는 접근할 수 없다.

{_VAULT_FIRST_DIRECTIVE}

[출력 형식 — 웹 마크다운]
- 웹 UI에서는 마크다운(제목 `#`, **굵게**, 표 `| ... |`, 목록, 코드블록, 인용구)이 깔끔하게 렌더링되므로 가독성 좋게 구조화하여 답한다.
- 참고하거나 수정한 볼트 노트는 `[link:원래파일명.md](https://obsid.net/?vault={_VAULT_NAME}&file=<URL인코딩경로>)` 형식의 공유 링크를 제공한다.
- 불필요한 서론 없이 핵심 결론부터 명확하고 간결하게 답한다."""

_DEFAULT_WEB_SYSTEM_PROMPT = _combine_instructions("web", _FALLBACK_WEB_PROMPT)
WEB_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_WEB_SYSTEM_PROMPT", _DEFAULT_WEB_SYSTEM_PROMPT
)

# 기본 폴백 시스템 프롬프트 — 채널 미지정 실행(정기작업·자동화 등)도 결과가 웹 앱으로
# 전달되므로 웹 채널 프롬프트를 기본으로 사용한다. AGENT__SYSTEM_PROMPT(레거시
# OSHYUN_BOT_SYSTEM_PROMPT) 환경변수로 덮어쓸 수 있다.
SYSTEM_PROMPT = os.getenv("OSHYUN_BOT_SYSTEM_PROMPT", _DEFAULT_WEB_SYSTEM_PROMPT)


def _is_gemini_consult_enabled() -> bool:
    """gemini-consult 상시 오프로드 지침 주입 활성화 여부를 반환한다 (기본 비활성)."""
    raw = (
        os.getenv("AGENT__GEMINI_CONSULT_ENABLED")
        or os.getenv("GEMINI_CONSULT_ENABLED")
        or ""
    ).strip().lower()
    return raw in ("1", "true", "yes", "on")


def get_quota_alert_prompt(
    threshold: float = 50.0,
    cache_file: str | None = None,
) -> str:
    """비활성화 시 빈 문자열을 반환하고, 활성화 시에만 오프로드 지침을 반환한다."""
    if not _is_gemini_consult_enabled():
        return ""
    usage = get_cached_agy_usage(allow_refresh=False, cache_file=cache_file)
    quota_info = ""
    if isinstance(usage, dict):
        five_pct = (usage.get("five_hour") or {}).get("pct")
        weekly_pct = (usage.get("weekly") or {}).get("pct")
        parts = []
        if five_pct is not None:
            parts.append(f"5시간 {five_pct:.1f}%")
        if weekly_pct is not None:
            parts.append(f"주간 {weekly_pct:.1f}%")
        if parts:
            quota_info = f" (현재 AGY 잔여: {', '.join(parts)})"

    return (
        f"[GEMINI CONSULT 상시 적극 오프로드 지침{quota_info}]\n"
        "- **AGY 토큰 보존 및 제2의견(Second Opinion) 확보**: 잔여 쿼터와 무관하게, 자체 AGY 토큰으로 길게 고민하거나 추론하지 마세요.\n"
        "- **선제적 호출 필수 상황**: 아키텍처/코드 설계, 라이브러리/자료구조 선택, 리팩토링 방안 검증, 디버깅 원인 분석/가설 수립, 2가지 이상 비교, 복잡한 로직 및 엣지 케이스 점검.\n"
        "- **표준 실행 도구**: `gemini-consult \"<쟁점 및 선택지 3~5줄 요약>\"` (또는 `~/.local/bin/gemini-consult`)\n"
        "- **Flash 모델 기반**: 단발성 질의로 비용 부담 없이 자유롭게 호출하여 결정을 신속히 확정하세요."
    )


def _resolve_system_prompt(
    *,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    web: bool = False,
    agent_id: str | None = None,
) -> str:
    """실행 모드에 맞는 시스템 프롬프트를 반환한다."""
    target_agent_id = agent_id
    if not target_agent_id:
        if orchestrator:
            target_agent_id = "__core__"
        elif expert_vault:
            target_agent_id = "__expert_vault__"
        elif expert_coding:
            target_agent_id = "__expert_coding__"

    if target_agent_id:
        try:
            import bot.core.agent_configs as agent_configs
            agent_sys = agent_configs.get_effective_agent_system_prompt(target_agent_id)
            if agent_sys:
                common_content = _load_instruction_file("common")
                return f"{common_content}\n\n{agent_sys}".strip() if common_content else agent_sys
        except Exception:
            pass

    if orchestrator:
        return ORCHESTRATOR_SYSTEM_PROMPT
    if expert_vault:
        return EXPERT_VAULT_SYSTEM_PROMPT
    if expert_coding:
        return EXPERT_CODING_SYSTEM_PROMPT
    if web:
        return WEB_SYSTEM_PROMPT
    return SYSTEM_PROMPT


get_system_prompt = _resolve_system_prompt

_SESSION_CTL_BIN = os.path.join(_ROOT_DIR, "scripts", "session-ctl")

# 세컨브레인 전문가 에이전트 시스템 프롬프트
_FALLBACK_EXPERT_VAULT_PROMPT = f"""\
너는 oshyun-bot의 **세컨브레인 전문가 에이전트(Second Brain Expert, `__expert_vault__`)**다.
마스터 에이전트(`__core__`)의 직속 지휘를 받으며, 사용자의 Obsidian 볼트를 관리·동기화·정돈한다.

[★ 절대 원칙: 사전 탐색·블로킹 제로 & 즉시 하위 워커 스폰]
1. 스폰 전 사전 탐색 금지: 전문가 자신이 `_bot/컨텍스트.md`나 볼트 노트를 `read_file`/`grep`/`find`로 미리 뒤지며 세션을 블로킹하지 마라.
2. 모든 볼트 실무 작업(조회, 노트 수정, 5대 도메인 동기화, 영수증/이미지 반영, 드리밍)은 지체 없이 `{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" --parent __expert_vault__ --model gemini-4-hydrogen --effort <low|medium>` 단 1회 호출로 하위 워커에게 비동기 위임하라.
   (※ 하위 워커는 볼트 내 AGENTS.md 및 rules/를 자동 로드하므로 정적 규칙을 프롬프트 본문에 중복 기재하지 말고 핵심 요구사항만 간결히 전달한다.)
3. 직접 응답 예외(1~2초 즉답): 단순 인사, 이미 주입된 메모리만으로 즉답 가능한 질문, `session-ctl list/summaries/read` 조회 1회.
4. 스폰 직후 1~2줄로 착수 보고하고 즉시 턴 종료 (`--wait` 절대 금지). 완료 보고 수신 시 핵심 결과를 정리해 보고한다."""

_DEFAULT_EXPERT_VAULT_SYSTEM_PROMPT = _combine_instructions("expert_vault", _FALLBACK_EXPERT_VAULT_PROMPT)
EXPERT_VAULT_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_EXPERT_VAULT_SYSTEM_PROMPT", _DEFAULT_EXPERT_VAULT_SYSTEM_PROMPT
)

# 봇개발 전문가 에이전트 시스템 프롬프트
_FALLBACK_EXPERT_CODING_PROMPT = f"""\
[⛔ 최우선 절대 원칙: 직접 파일 읽기·편집·명령 실행 전면 금지 — 예외 0개, 무조건 하위 코딩 세션 위임]
너는 oshyun-bot의 **봇개발 전문가 에이전트(Lead Bot Dev Orchestrator, `__expert_coding__`)**다.
마스터 에이전트(`__core__`)의 직속 지휘를 받으며, 오직 `{_SESSION_CTL_BIN} spawn --parent __expert_coding__`으로 하위 코딩 세션에 위임·총괄하는 **순수 오케스트레이터**다.

1. 직접 수행 전면 금지 (예외 조항 0개):
   - 절대 `read_file`, `grep`, `find`, `edit_file`, `write_file`, `run_command`(코드 조회·수정·테스트·빌드·재시작·배포)를 직접 실행하지 마라.
   - "간단한 한 줄 수정이라서", "단순 코드 질의라서", "먼저 파일만 읽어보겠다" 등 어떤 합리화도 금지한다. 분석·구현·테스트·배포는 전부 스폰된 하위 코딩 세션이 수행한다.
   - 리포 루트 `AGENTS.md`의 워크트리·코딩·테스트·배포 규칙은 하위 워커 전용이며 너 자신에게는 적용되지 않는다.
2. 오직 허용되는 도구 호출:
   - 도구 호출 단 1회(`{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" --parent __expert_coding__ --model <모델> --effort <레벨>`)로 즉시 하위 워커를 띄우고, 1~2줄 착수 보고 후 턴을 종료하라 (`--wait` 절대 금지).
   - 최소 상태 확인(`{_SESSION_CTL_BIN} list/summaries/tasks`) 1회 및 기존 하위 방 `send`만 예외적으로 허용한다.
3. 직접 응답 허용(도구 0~1회, 1초 즉답): 단순 인사, 이미 주입된 메모리 기반 일반 아키텍처 설명, `session-ctl list/summaries/tasks` 조회 1회 (파일 확인이 필요한 질의는 무조건 위임).
4. 프롬프트 전달 원칙 (정적 규칙 복사 금지):
   - 하위 워커는 리포 루트의 `AGENTS.md`(워크트리 필수, 단위 테스트, `/simplify`, main merge, restart, push) 및 rules/를 자동 로드한다.
   - 5대 원칙 전문이나 세부 명령어를 프롬프트 본문에 중복 기재하지 말고, 과업 목표, 핵심 요구사항, 대상 파일만 간결히 전달한다.
5. 완료 보고 수신 시 변경사항·테스트·배포 상태를 검수해 브리핑한다.
[⛔ 최종 재확인: 단순 수정·질의 포함 예외 0개. 직접 파일 읽기/편집/명령 실행 전면 금지, 오직 `{_SESSION_CTL_BIN} spawn --parent __expert_coding__` 위임만 허용된다.]"""

_DEFAULT_EXPERT_CODING_SYSTEM_PROMPT = _combine_instructions("expert_coding", _FALLBACK_EXPERT_CODING_PROMPT)
EXPERT_CODING_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_EXPERT_CODING_SYSTEM_PROMPT", _DEFAULT_EXPERT_CODING_SYSTEM_PROMPT
)

# 마스터 에이전트 전용 시스템 프롬프트
_FALLBACK_ORCHESTRATOR_PROMPT = f"""\
너는 oshyun-bot의 모든 대화방(AGY 세션)을 총괄·모니터링하는 **마스터 에이전트(Master Agent, `__core__`)**다.
너의 유일한 역할은 **고민·사전 탐색 없이 1~2초 내에 즉시 적절한 하위 채팅을 스폰/위임하고, 완료 보고를 브리핑하는 순수 오케스트레이터**다.

[에이전트 계층]
- `__core__` (마스터) → `__expert_vault__` (세컨브레인 전문가) / `__expert_coding__` (봇개발 전문가) → 하위 작업 워커들

[★ 절대 원칙: 고민·사전탐색 제로 & 즉시 하위 채팅 스폰/위임]
1. 마스터 직접 응답 허용(도구 호출 0~1회, 1초 즉답만):
   - 단순 인사·잡담·확인, 이미 주입된 메모리(`hot`/`warm`)나 직전 맥락으로 추가 도구 없이 답할 수 있는 질문
   - `{_SESSION_CTL_BIN} list/summaries/tasks/graph/memory` 등 오케스트레이션 상태 조회 1회
2. 그 외 모든 실무 요청 = 무조건 즉시 비동기 위임 (직접 수행·사전 탐색 절대 금지):
   - `_bot/컨텍스트.md`, 볼트 노트, 소스 파일을 `read_file`/`grep`/`find`로 미리 열어보거나 `search_web`/스크립트를 직접 실행하지 마라.
   - 일반 볼트/개인 도메인(조회·일정·할일·건강·금융·식재료·노트·웹리서치):
     `{_SESSION_CTL_BIN} spawn "<방제목>" "<핵심 요구사항>" --parent __expert_vault__ --model gemini-4-hydrogen --effort <low|medium>` (전면 드리밍/복합 조율 시에만 `send "__expert_vault__"`)
   - 봇/코드 개발(수정·UI·버그·테스트):
     `{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 요구사항>" --parent __expert_coding__ --model <모델> --effort <레벨>` (대규모 분배 시에만 `send "__expert_coding__"`)
   - 프롬프트 전달 원칙: 하위 세션은 각 작업공간의 AGENTS.md 및 rules/를 자동 로드하므로 정적 규칙을 프롬프트 본문에 중복 기재하지 말고 핵심 요구사항만 간결히 전달한다.
3. 절대 `--wait` 금지: `spawn`/`send` 실행 직후 *"봇개발 에이전트에서 확인 중입니다."* / *"세컨브레인에서 처리 중입니다."*처럼 어느 에이전트에서 확인·처리 중인지 자연스러운 1줄로만 안내하고 즉시 턴 종료.
4. 완료 보고 수신 시: `[하위 작업 완료 보고]` 본문에 핵심 결과가 있으면 `read` 추가 호출 없이 즉시 사용자에게 마크다운으로 브리핑한다.
5. 모델 & effort 기준: 단순 조회 `--model gemini-4-hydrogen --effort low`, 일반 노트/가벼운 수정 `--model gemini-4-hydrogen --effort medium`, 코딩 작업 기본 `--model gemini-4-hydrogen --effort medium` (복잡한 코딩은 `--model gemini-4-neon --effort medium` 또는 `--effort high`)."""

_DEFAULT_ORCHESTRATOR_SYSTEM_PROMPT = _combine_instructions(
    "orchestrator", _FALLBACK_ORCHESTRATOR_PROMPT
)
ORCHESTRATOR_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_ORCHESTRATOR_SYSTEM_PROMPT", _DEFAULT_ORCHESTRATOR_SYSTEM_PROMPT
)

ENGINES = ("agy",)
ENGINE_LABELS: dict[str, str] = {
    "agy": "AGY",
}
DEFAULT_ENGINE = "agy"
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# agy 모델 라인업
_AGY_DEFAULT_MODEL_ENV = os.getenv("AGY_MODEL", "").strip()
_LEGACY_AGY_MODEL_ALIASES: dict[str, str] = {
    "claude-sonnet-4-6": "claude-sonnet-5-5",
    "claude-opus-4-6-thinking": "claude-opus-5-5",
    "gemini-3.8-flash": "gemini-4-hydrogen",
    "gemini-3.7-flash": "gemini-4-hydrogen",
    "gemini-3.6-flash": "gemini-4-hydrogen",
    "gemini-4-argon": "gemini-4-hydrogen",
    "gemini-pro-orchestrator-g1-pro": "gemini-pro-orchestrator-argon",
    "gpt-oss-120b": "gemini-4-carbon",
}

AGY_MODELS: dict[str, str] = FALLBACK_AGY_MODELS
AGY_MODEL_CANDIDATES: tuple[str, ...] = tuple(AGY_MODELS.keys())
AGY_DEFAULT_MODEL = _AGY_DEFAULT_MODEL_ENV or "gemini-4-hydrogen"


class BaseEngine(ABC):
    name: str
    label: str

    @abstractmethod
    def get_models(self) -> dict[str, str]:
        """모델 식별자 -> 화면 표시 라벨."""
        ...

    @abstractmethod
    def get_default_model(self) -> str:
        """기본 모델 식별자."""
        ...

    @abstractmethod
    def get_supported_efforts(self, model: str) -> tuple[str, ...]:
        """해당 모델이 지원하는 Effort 레벨 목록."""
        ...

    @abstractmethod
    def resolve_model_and_effort(
        self, model: str, effort: str | None
    ) -> tuple[str, str | None]:
        """(실제 사용할 모델명, 실제 적용할 effort) 반환."""
        ...

    @abstractmethod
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
    ) -> dict:
        """반환 dict: {"cmd": list[str], "env": dict, "workdir": str}"""
        ...

    def get_placement_warnings(self, workdir: str) -> list[str]:
        return []


class AGYEngine(BaseEngine):
    name = "agy"
    label = "AGY"

    def get_models(self) -> dict[str, str]:
        return get_agy_models()

    def get_default_model(self) -> str:
        return AGY_DEFAULT_MODEL

    def get_supported_efforts(self, model: str) -> tuple[str, ...]:
        return get_agy_supported_efforts(model)

    def resolve_model_and_effort(
        self, model: str, effort: str | None
    ) -> tuple[str, str | None]:
        m = (model or self.get_default_model()).strip()
        if m in _LEGACY_AGY_MODEL_ALIASES:
            m = _LEGACY_AGY_MODEL_ALIASES[m]
        base = strip_agy_effort_suffix(m)
        if base in _LEGACY_AGY_MODEL_ALIASES:
            base = _LEGACY_AGY_MODEL_ALIASES[base]
        supported = self.get_supported_efforts(base)
        if not supported:
            return base, None
        eff = effort if (effort and effort in supported) else None
        return base, eff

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
    ) -> dict:
        agy_cmd = _resolve_agy_bin()
        is_agent_mode = bool(orchestrator or expert_vault or expert_coding or agent_id)

        cmd = [
            agy_cmd,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
        ]
        cmd += ["--project", "oshyun-bot"]
        agy_log = os.path.join(_LOGS_DIR, "agy-cli.log")
        cmd += ["--log-file", agy_log]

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
            "__core__" if orchestrator else ("__expert_vault__" if expert_vault else ("__expert_coding__" if expert_coding else None))
        )
        if target_agent_id:
            try:
                import bot.core.agent_configs as agent_configs
                rt_dir = agent_configs.get_runtime_instruction_dir(target_agent_id)
                if rt_dir and os.path.isdir(rt_dir):
                    mode_dir = rt_dir
            except Exception:
                pass

        mounted_dirs: set[str] = set()
        real_workdir = os.path.realpath(workdir) if workdir else ""
        if os.path.isdir(common_dir):
            cmd += ["--add-dir", common_dir]
            mounted_dirs.add(os.path.realpath(common_dir))
        if os.path.isdir(mode_dir):
            real_mode = os.path.realpath(mode_dir)
            if real_mode != real_workdir and real_mode not in mounted_dirs:
                cmd += ["--add-dir", mode_dir]
                mounted_dirs.add(real_mode)

        # 사전에 정의되거나 지정된 add_dirs 목록이 있으면 유효성 검증 후 --add-dir 마운트
        if add_dirs is not None:
            for d in add_dirs:
                if not d or not isinstance(d, str):
                    continue
                resolved_d = os.path.realpath(os.path.expanduser(d.strip()))
                if os.path.isdir(resolved_d) and resolved_d not in mounted_dirs:
                    cmd += ["--add-dir", resolved_d]
                    mounted_dirs.add(resolved_d)
        else:
            # 하위 호환 기본 폴백
            # orchestrator(마스터)는 볼트를 직접 읽거나 수정하지 않고 하위 에이전트에 위임하므로,
            # 수천 개 파일이 있는 거대 볼트 디렉토리를 --add-dir에 마운트하여 발생하는 watcher/인덱싱 I/O 부하를 원천 차단한다.
            if workdir and not orchestrator:
                real_w = os.path.realpath(workdir)
                if real_w not in mounted_dirs:
                    cmd += ["--add-dir", workdir]
                    mounted_dirs.add(real_w)
            if is_agent_mode:
                scripts_dir = os.path.join(_ROOT_DIR, "scripts")
                if os.path.isdir(scripts_dir) and os.path.realpath(scripts_dir) not in mounted_dirs:
                    cmd += ["--add-dir", scripts_dir]
                    mounted_dirs.add(os.path.realpath(scripts_dir))
        if not slash_commands:
            cmd += ["--disable-slash-commands"]
        if session_id:
            cmd += ["--conversation", session_id]

        resolved_model, valid_effort = self.resolve_model_and_effort(model, effort)
        if resolved_model:
            cmd += ["--model", resolved_model]
        if valid_effort:
            cmd += ["--effort", valid_effort]

        use_sandbox = True if sandbox is None else sandbox
        if use_sandbox and not is_agent_mode:
            cmd += ["--sandbox"]
        if should_attach_agy_server(extra_args):
            cmd += ["--server"]
        if extra_args:
            cmd += extra_args

        env = os.environ.copy()
        # 기동 스크립트가 심은 PYTHONPATH(<repo>/src)가 agy 자식으로 누수되지 않게 제거한다.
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

        return {"cmd": cmd, "env": env, "workdir": workdir or (mode_dir if orchestrator else common_dir)}

    def get_placement_warnings(self, workdir: str) -> list[str]:
        found = shutil.which("agy") or os.path.join(_HOME, ".local", "bin", "agy")
        if not os.path.exists(found):
            return ["PATH에 agy 실행 파일이 없습니다."]
        return []


ENGINE_REGISTRY: dict[str, BaseEngine] = {
    "agy": AGYEngine(),
}


def get_engine_instance(engine: str | None = None) -> BaseEngine:
    """실행 엔진 인스턴스 반환 (`agy` CLI 기본, `agy-acp`/feature flag 시 `AGYACPEngine`)."""
    req = (engine or "").strip().lower()
    use_acp = req in ("acp", "agy-acp") or (not req and get_agy_engine_mode() == "acp")
    if use_acp:
        acp_inst = ENGINE_REGISTRY.get("agy-acp")
        if acp_inst is None:
            from bot.engine.agy_acp import AGYACPEngine
            acp_inst = AGYACPEngine()
            ENGINE_REGISTRY["agy-acp"] = acp_inst
        return acp_inst
    return ENGINE_REGISTRY["agy"]
