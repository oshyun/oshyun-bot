"""agent_defaults — 에이전트 기본 내장 정의·상수·정규화 및 경로/순환 검증 유틸."""

from __future__ import annotations

import copy
import os
import re
import threading
import time
import uuid
from typing import Any

from bot.core.paths import CODEDIR, INSTRUCTIONS_DIR, ROOT_DIR, RUNTIME_INSTRUCTIONS_DIR, WORKDIR

CORE_ORCHESTRATOR_ROOM_ID = "__core__"
EXPERT_GENERAL_ROOM_ID = "__expert_general__"
EXPERT_VAULT_ROOM_ID = "__expert_vault__"
EXPERT_CODING_ROOM_ID = "__expert_coding__"
BUILTIN_AGENT_IDS: tuple[str, ...] = (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
)

DELEGATION_MODES: tuple[str, ...] = ("pure_orchestrator", "hybrid", "direct")
CONFIG_SCHEMA_VERSION = 2

_LEGACY_MODEL_ALIASES: dict[str, str] = {
    "gemini-3.8-flash": "gemini-helium",
    "gemini-3.7-flash": "gemini-helium",
    "gemini-3.6-flash": "gemini-helium",
    "gemini-4-argon": "gemini-helium",
    "gemini-4-hydrogen": "gemini-helium",
    "gemini-pro-orchestrator-g1-pro": "gemini-pro-orchestrator-argon",
    "claude-sonnet-4-6": "claude-sonnet-5-5",
    "claude-opus-4-6-thinking": "claude-opus-5-5",
    "gpt-oss-120b": "gemini-4-carbon",
}

_STALE_PROMPT_MARKERS: tuple[str, ...] = (
    "12/31까지 Flash 50% 할인",
    "gemini-3.8-flash",
    "gemini-4-argon",
    "gemini-4-hydrogen",
    "obsid.net 공유 링크와 함께",
    "obsid.net` 공유 링크",
    "채팅 보고 시에는 위키링크",
    "세컨브레인 하위 워커 동작 규칙",
    "마스터 직속 하위 세션 동작 규칙",
    "참고하거나 수정한 볼트 노트는",
    "주입 메모리",
)

_BUILTIN_REPO_MODE_MAP: dict[str, str] = {
    CORE_ORCHESTRATOR_ROOM_ID: "orchestrator",
    EXPERT_VAULT_ROOM_ID: "expert_vault",
    EXPERT_CODING_ROOM_ID: "expert_coding",
}

_lock = threading.Lock()


def _read_repo_instruction(mode: str) -> str:
    """리포지토리 기본 instructions/<mode>/AGENTS.md 파일 내용을 읽는다."""
    path = os.path.join(INSTRUCTIONS_DIR, mode, "AGENTS.md")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


def _ensure_empty_orchestrator_workdir() -> str:
    """순수 위임 오케스트레이터(__core__, __expert_coding__)가 리포/지침 AGENTS.md를 이중 로드하지 않도록 빈 cwd를 반환한다."""
    empty_dir = os.path.join(RUNTIME_INSTRUCTIONS_DIR, "_empty_cwd")
    try:
        os.makedirs(empty_dir, exist_ok=True)
    except OSError:
        return WORKDIR
    return empty_dir


def _builtin_defaults() -> dict[str, dict[str, Any]]:
    """기본 내장 에이전트(__core__, __expert_vault__, __expert_coding__)의 초기 기본 설정을 반환한다."""
    vault_dir = WORKDIR
    code_dir = CODEDIR or WORKDIR
    scripts_dir = os.path.join(ROOT_DIR, "scripts")
    orch_cwd = _ensure_empty_orchestrator_workdir()
    return {
        CORE_ORCHESTRATOR_ROOM_ID: {
            "id": CORE_ORCHESTRATOR_ROOM_ID,
            "name": "마스터",
            "title": "마스터 에이전트",
            "emoji": "",
            "color": "#3b82f6",
            "parentAgentId": None,
            "memoryScope": "master",
            "sessionNamespace": "core_",
            "roleDescription": "모든 하위 에이전트 및 채팅방(AGY 세션)을 총괄 조율하고 완료 보고를 브리핑하는 최상위 마스터 에이전트",
            "workdir": orch_cwd,
            "addDirs": [scripts_dir] if os.path.isdir(scripts_dir) else [],
            "model": None,
            "effort": "low",
            "childModel": None,
            "childEffort": "medium",
            "systemPrompt": _read_repo_instruction("orchestrator"),
            "childPromptTemplate": (
                "[마스터 직속 규칙] 사용자가 명시 요청('참고문서'/'출처'/'링크'/'파일명')하기 전에는 "
                "`참고:`, `[[위키링크]]`, `obsid.net`, `file://`, 수정 파일 목록 출력 절대 금지(기본 숨김). "
                "결론만 컴팩트 A2UI 우선 출력. 볼트는 `_bot/컨텍스트.md` 우선(웹 검색 최소화)."
            ),
            "injectChildTemplate": False,
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 0,
        },
        EXPERT_VAULT_ROOM_ID: {
            "id": EXPERT_VAULT_ROOM_ID,
            "name": "세컨브레인",
            "title": "세컨브레인 에이전트",
            "emoji": "",
            "color": "#d97706",
            "parentAgentId": CORE_ORCHESTRATOR_ROOM_ID,
            "memoryScope": "second_brain",
            "sessionNamespace": "vault_",
            "roleDescription": "Obsidian 볼트 지식 탐색 및 5대 도메인(건강, 할일, 식재료, 금융, 차량) 동기화 전담 전문가 에이전트",
            "workdir": vault_dir,
            "addDirs": [],
            "model": None,
            "effort": "medium",
            "childModel": None,
            "childEffort": "medium",
            "systemPrompt": _read_repo_instruction("expert_vault"),
            "childPromptTemplate": (
                "[세컨브레인 워커] `_bot/컨텍스트.md` 우선 조회·5대 도메인 연동 동기화·볼트 `.md` 표 위키링크 `\\|` 이스케이프. "
                "채팅 응답에서는 사용자가 명시 요청('참고문서'/'출처'/'링크'/'파일명')하기 전에는 "
                "`참고:`, `[[위키링크]]`, `obsid.net`, `file://`, 수정 파일 목록 출력 절대 금지(기본 숨김). "
                "결론·핵심 수치만 컴팩트 A2UI 우선 출력."
            ),
            "injectChildTemplate": True,
            "delegationMode": "hybrid",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 1,
        },
        EXPERT_CODING_ROOM_ID: {
            "id": EXPERT_CODING_ROOM_ID,
            "name": "봇개발",
            "title": "봇개발 에이전트",
            "emoji": "",
            "color": "#3b82f6",
            "parentAgentId": CORE_ORCHESTRATOR_ROOM_ID,
            "memoryScope": "bot_dev",
            "sessionNamespace": "coding_",
            "roleDescription": "oshyun-bot 소스코드 개발·수정·테스트·배포를 하위 코딩 세션에 위임 총괄하는 봇개발 전문가 오케스트레이터",
            "workdir": orch_cwd,
            "addDirs": [p for p in (code_dir, scripts_dir) if p and os.path.isdir(p)],
            "model": None,
            "effort": "medium",
            "childModel": None,
            "childEffort": "medium",
            "systemPrompt": _read_repo_instruction("expert_coding"),
            "childPromptTemplate": (
                "[봇개발 워커] 고유 워크트리·테스트·`/simplify`·merge·재시작·push 필수. "
                "`android/` 변경 시(steer 포함) `./scripts/publish_apk.sh`·`./scripts/check_ota_sync.sh` 필수. "
                "명시 요청 전에는 참고·파일링크·출처 목록 출력 금지(기본 숨김), 결과만 컴팩트 A2UI 보고."
            ),
            "injectChildTemplate": True,
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 2,
        },
    }


def _sanitize_agent_id(raw_id: str | None, name: str = "") -> str:
    """커스텀 에이전트 ID를 정규화한다. 사용자가 직접 ID를 입력하면 그대로 보존한다."""
    clean = str(raw_id or "").strip()
    if clean in BUILTIN_AGENT_IDS:
        return clean
    if clean:
        safe = re.sub(r"[^a-zA-Z0-9_\-]", "", clean)
        if safe:
            return safe[:48]
    slug = re.sub(r"[^a-zA-Z0-9_\-]", "", name).strip("_-").lower() if name else ""
    if not slug:
        slug = uuid.uuid4().hex[:8]
    return f"__custom_{slug[:32]}__"


def _resolve_workdir_path(raw_workdir: str | None, fallback: str | None = None) -> str:
    """상대 경로(볼트 기준 하위 폴더 등) 또는 `~` 경로를 절대 경로로 해석한다."""
    w = str(raw_workdir or "").strip()
    if not w:
        return fallback or WORKDIR
    expanded = os.path.expanduser(w)
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(WORKDIR, expanded))


def _has_parent_cycle(
    agent_id: str,
    proposed_parent: str | None,
    all_agents_raw: dict[str, Any] | None = None,
) -> bool:
    """parentAgentId 체인 상에서 순환(A -> B -> A)이 발생하는지 검사한다."""
    if not proposed_parent or proposed_parent == CORE_ORCHESTRATOR_ROOM_ID:
        return False
    if proposed_parent == agent_id:
        return True
    if not all_agents_raw or not isinstance(all_agents_raw, dict):
        return False

    visited = {agent_id, proposed_parent}
    cur = proposed_parent
    depth = 0
    while cur and cur != CORE_ORCHESTRATOR_ROOM_ID and depth < 30:
        depth += 1
        parent_rec = all_agents_raw.get(cur)
        if not isinstance(parent_rec, dict):
            break
        p = parent_rec.get("parentAgentId")
        if not p or p == CORE_ORCHESTRATOR_ROOM_ID:
            break
        p_str = str(p).strip()
        if p_str in visited:
            return True
        visited.add(p_str)
        cur = p_str
    return False


def _normalize_model_field(raw: dict[str, Any], key: str, base: dict[str, Any]) -> str | None:
    raw_val = raw.get(key) if key in raw else base.get(key)
    val = str(raw_val).strip() if (raw_val and str(raw_val).strip()) else None
    if not val:
        return None
    mapped = _LEGACY_MODEL_ALIASES.get(val, _LEGACY_MODEL_ALIASES.get(val.lower(), val))
    if "hydrogen" in mapped.lower():
        return "gemini-helium"
    return mapped


def _normalize_add_dirs_field(raw: dict[str, Any], base: dict[str, Any]) -> list[str]:
    raw_add_dirs = raw.get("addDirs") if "addDirs" in raw else raw.get("add_dirs")
    if raw_add_dirs is not None:
        if isinstance(raw_add_dirs, str):
            parsed_dirs = [d.strip() for d in raw_add_dirs.splitlines() if d.strip() and not d.strip().startswith("#")]
        elif isinstance(raw_add_dirs, (list, tuple)):
            parsed_dirs = [str(d).strip() for d in raw_add_dirs if str(d).strip() and not str(d).strip().startswith("#")]
        else:
            parsed_dirs = list(base.get("addDirs", []))
    else:
        parsed_dirs = list(base.get("addDirs", []))

    normalized_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for d in parsed_dirs:
        norm = os.path.abspath(os.path.expanduser(d)) if d else ""
        if norm and norm not in seen_dirs:
            seen_dirs.add(norm)
            normalized_dirs.append(norm)
    return normalized_dirs


def _normalize_agent_record(
    agent_id: str,
    raw: dict[str, Any],
    defaults_map: dict[str, dict[str, Any]],
    order_fallback: int = 10,
    all_agents_raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """단일 에이전트 설정 레코드를 정규화한다."""
    is_builtin = agent_id in defaults_map
    base = copy.deepcopy(defaults_map[agent_id]) if is_builtin else {
        "id": agent_id,
        "name": "전문 에이전트",
        "title": "전문 에이전트",
        "emoji": "",
        "color": "#10b981",
        "parentAgentId": CORE_ORCHESTRATOR_ROOM_ID,
        "memoryScope": f"expert_{agent_id.strip('_')}",
        "sessionNamespace": f"{agent_id.strip('_')}_",
        "roleDescription": "사용자 정의 전문 에이전트",
        "workdir": WORKDIR,
        "addDirs": [],
        "model": None,
        "effort": "medium",
        "childModel": None,
        "childEffort": "medium",
        "systemPrompt": "",
        "childPromptTemplate": "",
        "injectChildTemplate": True,
        "delegationMode": "pure_orchestrator",
        "canSpawnChildren": True,
        "isBuiltin": False,
        "order": order_fallback,
    }

    name = str(raw.get("name") if raw.get("name") is not None else base["name"]).strip() or base["name"]
    title = str(raw.get("title") if raw.get("title") is not None else "").strip()
    if not title:
        title = base["title"] if is_builtin else (name if name.endswith("에이전트") else f"{name} 에이전트")

    emoji = str(raw.get("emoji") if raw.get("emoji") is not None else base["emoji"]).strip() or base["emoji"]
    color = str(raw.get("color") if raw.get("color") is not None else base["color"]).strip() or base["color"]

    if agent_id == CORE_ORCHESTRATOR_ROOM_ID:
        parent_id = None
    else:
        raw_parent = raw.get("parentAgentId")
        parent_id = str(raw_parent).strip() if raw_parent else (base.get("parentAgentId") or CORE_ORCHESTRATOR_ROOM_ID)
        if parent_id == agent_id or _has_parent_cycle(agent_id, parent_id, all_agents_raw):
            parent_id = CORE_ORCHESTRATOR_ROOM_ID

    role_desc = str(
        raw.get("roleDescription") if raw.get("roleDescription") is not None else base["roleDescription"]
    ).strip()

    raw_workdir = raw.get("workdir")
    workdir = _resolve_workdir_path(raw_workdir, fallback=base["workdir"]) if raw_workdir else base["workdir"]

    model = _normalize_model_field(raw, "model", base)
    raw_effort = raw.get("effort") if "effort" in raw else base.get("effort")
    effort = str(raw_effort).strip() if (raw_effort and str(raw_effort).strip()) else (base.get("effort") or "medium")

    child_model = _normalize_model_field(raw, "childModel", base)
    raw_child_effort = raw.get("childEffort") if "childEffort" in raw else base.get("childEffort")
    child_effort = str(raw_child_effort).strip() if (raw_child_effort and str(raw_child_effort).strip()) else (base.get("childEffort") or effort)

    sys_prompt = (
        str(raw["systemPrompt"]).strip()
        if "systemPrompt" in raw and raw["systemPrompt"] is not None
        else base["systemPrompt"]
    )
    if is_builtin and not sys_prompt:
        sys_prompt = base["systemPrompt"]

    child_tpl = (
        str(raw["childPromptTemplate"]).strip()
        if "childPromptTemplate" in raw and raw["childPromptTemplate"] is not None
        else base["childPromptTemplate"]
    )
    inject_tpl = (
        bool(raw["injectChildTemplate"])
        if "injectChildTemplate" in raw and raw["injectChildTemplate"] is not None
        else bool(base.get("injectChildTemplate", True))
    )

    raw_del_mode = str(raw.get("delegationMode") or "").strip().lower()
    delegation_mode = raw_del_mode if raw_del_mode in DELEGATION_MODES else str(base.get("delegationMode") or "pure_orchestrator")

    if "canSpawnChildren" in raw and raw["canSpawnChildren"] is not None:
        can_spawn = bool(raw["canSpawnChildren"])
    elif raw_del_mode in DELEGATION_MODES:
        can_spawn = delegation_mode != "direct"
    else:
        can_spawn = bool(base.get("canSpawnChildren", True))
    if delegation_mode == "pure_orchestrator":
        can_spawn = True
    elif not can_spawn and delegation_mode == "hybrid":
        delegation_mode = "direct"

    normalized_dirs = _normalize_add_dirs_field(raw, base)

    try:
        order_val = int(raw.get("order") if raw.get("order") is not None else base["order"])
    except (TypeError, ValueError):
        order_val = order_fallback

    if not is_builtin and not raw_workdir:
        if name in ("화장품", "스킨케어", "코스메틱", "cosmetics") or "cosmetic" in agent_id.lower() or "skincare" in agent_id.lower():
            cosm_dir = os.path.join(WORKDIR, "개인", "스킨케어")
            if os.path.isdir(cosm_dir):
                workdir = cosm_dir

    return {
        "id": agent_id,
        "name": name[:40],
        "title": title[:60],
        "emoji": emoji[:8],
        "color": color[:24],
        "parentAgentId": parent_id,
        "memoryScope": base["memoryScope"],
        "sessionNamespace": base["sessionNamespace"],
        "roleDescription": role_desc[:300],
        "workdir": workdir,
        "addDirs": normalized_dirs,
        "model": model,
        "effort": effort,
        "childModel": child_model,
        "childEffort": child_effort,
        "systemPrompt": sys_prompt,
        "childPromptTemplate": child_tpl,
        "injectChildTemplate": inject_tpl,
        "delegationMode": delegation_mode,
        "canSpawnChildren": can_spawn,
        "isBuiltin": is_builtin,
        "builtin": is_builtin,
        "order": order_val,
        "updatedAt": float(raw.get("updatedAt") or time.time()),
    }


def sanitize_add_dirs(dirs: list[str] | None) -> list[str]:
    """존재하는 유효한 디렉토리 경로만 반환한다 (중복 제거)."""
    if not dirs:
        return []
    valid: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        if not d or not isinstance(d, str):
            continue
        try:
            norm = os.path.abspath(os.path.expanduser(d.strip()))
            if os.path.isdir(norm) and norm not in seen:
                seen.add(norm)
                valid.append(norm)
        except Exception:
            continue
    return valid


def _needs_stale_prompt_refresh(text: str | None) -> bool:
    if not text:
        return False
    return any(marker in text for marker in _STALE_PROMPT_MARKERS)
