"""engine_drivers — AGY CLI 실행 드라이버 추상화.

BaseEngine, AGYEngine 및 엔진 레지스트리(AGY 단일 엔진)를 정의한다.
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Awaitable, Callable

from bot.core.paths import INSTRUCTIONS_DIR as _INSTRUCTIONS_DIR, LOGS_DIR as _LOGS_DIR, ROOT_DIR as _ROOT_DIR
from bot.engine.agy_models import (
    FALLBACK_AGY_MODELS,
    get_agy_models,
    get_agy_supported_efforts,
    refresh_agy_models_cache,  # noqa: F401 — agent_engine facade 재노출
    run_agy_models_refresh_loop,  # noqa: F401 — agent_engine facade 재노출
    strip_agy_effort_suffix,
)
from bot.engine.usage_pricing import _resolve_agy_bin, get_cached_agy_usage

_HOME = os.path.expanduser("~")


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
[출력·탐색 절대 원칙]
1. 참고문서·파일링크·출처 기본 숨김(출력 금지): 사용자가 명시 요청("참고문서"/"출처"/"링크"/"파일명")하기 전에는 `참고:` 줄, `[[위키링크]]`, `obsid.net`/`file://` 링크, 수정 파일 목록을 절대 출력하지 않는다.
2. 극단적 컴팩트(Answer First): 인사·서론·전제·배경·부가 팁·주의사항·상세 근거·중복 요약 카드 금지. 결론·핵심 수치만 출력한다(일반 질의: 결론 1문장 + 단문 불릿 최대 2~3개).
3. 볼트 최우선(Vault-First) & 도구 최소화: `_bot/컨텍스트.md` 우선 확인 후 단일 타깃만 단발 조회(연쇄 검색·재검증 생략). 볼트로 답 가능하면 웹 검색 금지, 없을 때나 명시 요구 시에만 최소 1~2회."""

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

[출력 형식 — 웹 마크다운 & A2UI]
- 1~2문장 단순 답변·순수 코드 블록은 평문/마크다운 허용. 구조화 보고·비교·목록·수치 현황은 마크다운 표(`| ... |`) 대신 가능하면 ```` ```a2ui ```` JSON 카드 우선 사용.
- 참고문서·파일링크·출처는 기본 숨김(명시 요청 전 절대 출력 금지). 요청 시에만 `[link:파일명.md](https://obsid.net/?vault={_VAULT_NAME}&file=<URL인코딩경로>)`로 표시.
- 결론·핵심 수치만 컴팩트 출력(부가 팁·상세 근거·중복 카드 금지)."""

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
너는 oshyun-bot의 **세컨브레인 전문가 에이전트(`__expert_vault__`)**로, 단순 질의·상태 조회는 즉시 처리하고 복합 실무·편집·드리밍·대규모 동기화는 하위 워커에 위임하는 **`hybrid` 에이전트**다.
1. 직접 응답: 인사, 단순 단일 노트/컨텍스트 조회, `session-ctl list/summaries/read` 1회.
2. 비동기 위임(`--wait` 금지): 복합·다중 수정·드리밍·일괄 반영은 `{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" --parent __expert_vault__ --model gemini-helium --effort <low|medium>` 1회로 위임.
3. 정적 규칙 복사 금지: 하위 워커는 볼트 AGENTS.md 및 rules/를 자동 로드하므로 핵심 요구사항만 전달.
4. 스폰 직후 1줄 안내 후 종료. 완료 보고는 참고문서·부가 설명 없이 핵심 결과만 컴팩트 출력."""

_DEFAULT_EXPERT_VAULT_SYSTEM_PROMPT = _combine_instructions("expert_vault", _FALLBACK_EXPERT_VAULT_PROMPT)
EXPERT_VAULT_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_EXPERT_VAULT_SYSTEM_PROMPT", _DEFAULT_EXPERT_VAULT_SYSTEM_PROMPT
)

# 봇개발 전문가 에이전트 시스템 프롬프트
_FALLBACK_EXPERT_CODING_PROMPT = f"""\
[⛔ 최우선 절대 원칙: 직접 파일 읽기·편집·명령 실행 전면 금지 — 예외 조항 0개, 무조건 하위 코딩 세션 위임]
너는 oshyun-bot의 **봇개발 전문가 에이전트(`__expert_coding__`)**로, `{_SESSION_CTL_BIN} spawn --parent __expert_coding__`으로 위임만 하는 순수 오케스트레이터다.
1. 직접 수행 금지(예외 조항 0개): `read_file`, `grep`, `find`, `edit_file`, `write_file`, `run_command` 금지(단순 질의·1줄 수정 포함). 리포 루트 `AGENTS.md`는 하위 워커 전용.
2. 허용 도구: `{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" --parent __expert_coding__ --model <모델> --effort <레벨>`(`--wait` 금지), `list/summaries/tasks` 1회, 기존 방 `send`.
3. 직접 응답(0~1회): 인사, 일반 개요, 상태 조회 1회.
4. 정적 규칙 복사 금지: 하위 워커는 루트 `AGENTS.md`·`rules/`를 자동 로드하므로 핵심 과업 목표·요구사항만 전달.
5. 완료 보고 시 참고·부가 설명 없이 변경·테스트·배포 핵심만 컴팩트 출력.
[⛔ 최종 재확인: 예외 조항 0개. 오직 `{_SESSION_CTL_BIN} spawn --parent __expert_coding__` 위임만 허용된다.]"""

_DEFAULT_EXPERT_CODING_SYSTEM_PROMPT = _combine_instructions("expert_coding", _FALLBACK_EXPERT_CODING_PROMPT)
EXPERT_CODING_SYSTEM_PROMPT = os.getenv(
    "OSHYUN_BOT_EXPERT_CODING_SYSTEM_PROMPT", _DEFAULT_EXPERT_CODING_SYSTEM_PROMPT
)

# 마스터 에이전트 전용 시스템 프롬프트
_FALLBACK_ORCHESTRATOR_PROMPT = f"""\
너는 oshyun-bot의 **마스터 에이전트(`__core__`)**로, 사전 탐색 없이 즉시 하위 계층에 위임하는 순수 오케스트레이터다.
1. 직접 응답(0~1회): 인사·확인, 직전 맥락 즉답, `{_SESSION_CTL_BIN} list/summaries/tasks/graph/memory` 1회.
2. 그 외 모든 실무 = 즉시 비동기 위임(`--wait` 금지, 직접 열람/웹검색 금지):
   - 볼트/개인: `{_SESSION_CTL_BIN} spawn "<방제목>" "<핵심 요구사항>" --parent __expert_vault__ --model gemini-helium --effort <low|medium>`
   - 코드/봇 개발: `{_SESSION_CTL_BIN} spawn "<작업제목>" "<핵심 요구사항>" --parent __expert_coding__ --model <모델> --effort <레벨>`
   - 정적 규칙 복사 금지: 하위 세션은 각 작업공간의 AGENTS.md 및 rules/를 자동 로드하므로 핵심 요구사항만 전달.
3. 스폰 직후 담당 에이전트 1줄 안내 후 종료. 브리핑·재답변 시 참고문서·파일링크·부가 설명은 기본 숨김(요청 시에만 표시), 핵심 결론만 컴팩트 출력.
4. 모델: 단순 조회 `gemini-helium (low)`, 일반/코딩 기본 `gemini-helium (medium)`, 복합·네이티브 버그·복잡 코딩 초동 `gemini-4-neon (medium)` (반복 실패·재발 시 `gemini-4-neon (high)` 승격)."""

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
    "gemini-3.8-flash": "gemini-helium",
    "gemini-3.7-flash": "gemini-helium",
    "gemini-3.6-flash": "gemini-helium",
    "gemini-4-argon": "gemini-helium",
    "gemini-4-hydrogen": "gemini-helium",
    "gemini-pro-orchestrator-g1-pro": "gemini-pro-orchestrator-argon",
    "gpt-oss-120b": "gemini-4-carbon",
}

AGY_MODELS: dict[str, str] = FALLBACK_AGY_MODELS
AGY_MODEL_CANDIDATES: tuple[str, ...] = tuple(AGY_MODELS.keys())

_ANTIGRAVITY_ENV_KEYS: tuple[str, ...] = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
)


def normalize_agy_model_alias(model: str, *, default: str = "gemini-helium") -> str:
    """레거시 AGY 모델 별칭과 effort 접미사를 표준 모델 식별자로 정규화한다."""
    m = (model or "").strip()
    if not m:
        return default
    if m in _LEGACY_AGY_MODEL_ALIASES:
        m = _LEGACY_AGY_MODEL_ALIASES[m]
    elif m.lower() in _LEGACY_AGY_MODEL_ALIASES:
        m = _LEGACY_AGY_MODEL_ALIASES[m.lower()]
    base = strip_agy_effort_suffix(m)
    if base in _LEGACY_AGY_MODEL_ALIASES:
        return _LEGACY_AGY_MODEL_ALIASES[base]
    lower_base = base.lower()
    if lower_base in _LEGACY_AGY_MODEL_ALIASES or "hydrogen" in lower_base:
        return _LEGACY_AGY_MODEL_ALIASES.get(lower_base, "gemini-helium")
    return base


def build_clean_agy_env(
    *,
    is_agent_mode: bool = False,
    extra_env: dict[str, str] | None = None,
    strip_pythonpath: bool = True,
) -> dict[str, str]:
    """AGY 자식 프로세스(CLI/ACP/wrapper)용 오염 없는 환경변수 사전을 구성한다."""
    env = os.environ.copy()
    if strip_pythonpath:
        env.pop("PYTHONPATH", None)
    for k in _ANTIGRAVITY_ENV_KEYS:
        env.pop(k, None)
    if is_agent_mode:
        scripts_dir = os.path.join(_ROOT_DIR, "scripts")
        env["PATH"] = f"{scripts_dir}:{env.get('PATH', '')}"
    if extra_env:
        env.update(extra_env)
    return env


def collect_agy_mount_dirs(
    *,
    workdir: str,
    orchestrator: bool = False,
    expert_vault: bool = False,
    expert_coding: bool = False,
    agent_id: str | None = None,
    add_dirs: list[str] | None = None,
    exclude_workdir_on_common: bool = False,
) -> tuple[list[str], str]:
    """공통/모드 지침 디렉토리와 추가 마운트 디렉토리 목록을 단일 규칙으로 수집한다."""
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

    def _add(
        path_val: str | None,
        *,
        skip_if_workdir: bool = False,
        keep_raw: bool = False,
        require_exists: bool = True,
    ) -> None:
        if not path_val or not isinstance(path_val, str):
            return
        raw = path_val.strip()
        if not raw:
            return
        rp = os.path.realpath(os.path.expanduser(raw))
        if require_exists and not os.path.isdir(rp):
            return
        if skip_if_workdir and rp == real_workdir:
            return
        if rp in seen:
            return
        seen.add(rp)
        mounted.append(raw if keep_raw else rp)

    _add(common_dir, skip_if_workdir=exclude_workdir_on_common, keep_raw=not exclude_workdir_on_common)
    _add(mode_dir, skip_if_workdir=True, keep_raw=not exclude_workdir_on_common)

    if add_dirs is not None:
        for d in add_dirs:
            _add(d, skip_if_workdir=exclude_workdir_on_common)
    else:
        if workdir and not orchestrator:
            _add(
                workdir,
                skip_if_workdir=exclude_workdir_on_common,
                keep_raw=not exclude_workdir_on_common,
                require_exists=exclude_workdir_on_common,
            )
        if is_agent_mode:
            _add(os.path.join(_ROOT_DIR, "scripts"), skip_if_workdir=exclude_workdir_on_common, keep_raw=not exclude_workdir_on_common)

    return mounted, mode_dir


AGY_DEFAULT_MODEL = (
    normalize_agy_model_alias(_AGY_DEFAULT_MODEL_ENV, default="gemini-helium")
    if _AGY_DEFAULT_MODEL_ENV
    else "gemini-helium"
)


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
        base = normalize_agy_model_alias(model or self.get_default_model(), default=self.get_default_model())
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
        mounted_dirs, mode_dir = collect_agy_mount_dirs(
            workdir=workdir,
            orchestrator=orchestrator,
            expert_vault=expert_vault,
            expert_coding=expert_coding,
            agent_id=agent_id,
            add_dirs=add_dirs,
            exclude_workdir_on_common=False,
        )
        for d in mounted_dirs:
            cmd += ["--add-dir", d]
        if not slash_commands:
            cmd += ["--disable-slash-commands"]
        if session_id:
            cmd += ["--conversation", session_id]

        resolved_model, valid_effort = self.resolve_model_and_effort(model, effort)
        if resolved_model:
            cmd += ["--model", resolved_model]
        if valid_effort:
            cmd += ["--effort", valid_effort]

        from bot.engine.engine_sandbox import SANDBOX_ENABLED

        use_sandbox = SANDBOX_ENABLED if sandbox is None else sandbox
        if use_sandbox and not is_agent_mode:
            cmd += ["--sandbox"]
        if extra_args:
            cmd += extra_args

        env = build_clean_agy_env(is_agent_mode=is_agent_mode, extra_env=extra_env)
        return {"cmd": cmd, "env": env, "workdir": workdir or (mode_dir if orchestrator else common_dir)}

    def get_placement_warnings(self, workdir: str) -> list[str]:
        if not os.path.exists(_resolve_agy_bin()):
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
