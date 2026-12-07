"""agent_configs — 에이전트 레벨 설정(마스터/세컨브레인/봇개발 및 사용자 커스텀 에이전트) 영속화 및 하위 프롬프트 조립 모듈.

각 에이전트(오케스트레이터/전문가)의 메타데이터와 동작 정책을 `data/state/agent_configs.json`에 영속 관리한다:
1. 에이전트 정의:
   - `id`: 에이전트 룸 식별자 (`__core__`, `__expert_vault__`, `__expert_coding__`, `__custom_<slug>__`)
   - `name`: 표시 이름 (예: "마스터 오케스트레이터", "세컨브레인", "봇개발", "가계부 분석가")
   - `title`: 대화방 전체 제목 (예: "세컨브레인 에이전트")
   - `emoji`: 대표 아이콘/이모지 (예: "👑", "🧠", "💻", "💰")
   - `color`: 포인트 색상 HEX (예: "#3b82f6", "#d97706", "#10b981")
   - `parentAgentId`: 상위 소속 에이전트 ID (`None` 또는 `"__core__"` 등)
   - `roleDescription`: 에이전트 역할 및 목적 요약 설명
   - `workdir`: 에이전트 자신 및 하위 채팅의 기본 작업 디렉토리 (비어 있으면 기본 볼트/코드 경로)
   - `model` / `effort`: 에이전트 자신의 기본 AI 모델 및 추론 강도
   - `childModel` / `childEffort`: 하위 채팅 스폰 시 기본으로 사용할 AI 모델 및 추론 강도
   - `systemPrompt`: 에이전트 자신만의 별도 시스템 지침 (workdir/AGENTS.md 와 독립적으로 본체에 주입)
   - `childPromptTemplate`: 이 에이전트가 하위 세션을 스폰/지시할 때 하위 채팅에 자동 삽입되는 프롬프트 프리셋
   - `injectChildTemplate`: 하위 채팅 디스패치(`spawn`/`send`) 시 `childPromptTemplate` 자동 주입 여부 (기본 `True`)
   - `delegationMode`: 에이전트 위임 실행 모드 (`pure_orchestrator` | `hybrid` | `direct`)
   - `canSpawnChildren`: 하위 채팅 비동기 스폰 실행 능력 보유 여부 (`True` | `False`)
   - `isBuiltin`: 기본 제공 에이전트 여부 (`True`이면 삭제 불가, 기본값 복원 가능)
2. 하위 채팅 전달 프롬프트 조립 및 미리보기(Preview):
   - 실제로 하위 세션이 실행될 때 조합되는 시스템 지침(`common/AGENTS.md` + `web/AGENTS.md`),
     작업 디렉토리(`workdir`), 모델/Effort, 상위 에이전트 주입 프롬프트(`childPromptTemplate`),
     그리고 구체적 작업 지시(`message`)의 최종 결합 결과를 투명하게 조립·미리보기한다.
"""

from __future__ import annotations

import copy
import os
import re
import threading
import time
import uuid
from typing import Any

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import AGENT_CONFIGS_FILE, CODEDIR, CUSTOM_INSTRUCTIONS_DIR, INSTRUCTIONS_DIR, ROOT_DIR, RUNTIME_INSTRUCTIONS_DIR, WORKDIR

CORE_ORCHESTRATOR_ROOM_ID = "__core__"
EXPERT_GENERAL_ROOM_ID = "__expert_general__"
EXPERT_VAULT_ROOM_ID = "__expert_vault__"
EXPERT_CODING_ROOM_ID = "__expert_coding__"
BUILTIN_AGENT_IDS: tuple[str, ...] = (
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
)

DELEGATION_MODES: tuple[str, ...] = ("pure_orchestrator", "hybrid", "direct")
CONFIG_SCHEMA_VERSION = 2

_LEGACY_MODEL_ALIASES: dict[str, str] = {
    "gemini-3.8-flash": "gemini-4-hydrogen",
    "gemini-3.7-flash": "gemini-4-hydrogen",
    "gemini-3.6-flash": "gemini-4-hydrogen",
    "gemini-4-argon": "gemini-4-hydrogen",
    "gemini-pro-orchestrator-g1-pro": "gemini-pro-orchestrator-argon",
    "claude-sonnet-4-6": "claude-sonnet-5-5",
    "claude-opus-4-6-thinking": "claude-opus-5-5",
    "gpt-oss-120b": "gemini-4-carbon",
}

_STALE_PROMPT_MARKERS: tuple[str, ...] = (
    "12/31까지 Flash 50% 할인",
    "gemini-3.8-flash",
    "gemini-4-argon",
)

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


def _builtin_defaults() -> dict[str, dict[str, Any]]:
    """기본 내장 3대 에이전트(__core__, __expert_vault__, __expert_coding__)의 초기 기본 설정을 반환한다."""
    vault_dir = WORKDIR
    code_dir = CODEDIR or WORKDIR
    scripts_dir = os.path.join(ROOT_DIR, "scripts")
    orchestrator_dir = os.path.join(INSTRUCTIONS_DIR, "orchestrator")
    return {
        CORE_ORCHESTRATOR_ROOM_ID: {
            "id": CORE_ORCHESTRATOR_ROOM_ID,
            "name": "마스터 오케스트레이터",
            "title": "마스터 에이전트",
            "emoji": "👑",
            "color": "#3b82f6",
            "parentAgentId": None,
            "memoryScope": "master",
            "sessionNamespace": "core_",
            "roleDescription": "모든 하위 에이전트 및 채팅방(AGY 세션)을 총괄 조율하고 완료 보고를 브리핑하는 최상위 마스터 에이전트",
            "workdir": orchestrator_dir if os.path.isdir(orchestrator_dir) else vault_dir,
            "addDirs": [scripts_dir] if os.path.isdir(scripts_dir) else [],
            "model": None,
            "effort": "medium",
            "childModel": None,
            "childEffort": "low",
            "systemPrompt": _read_repo_instruction("orchestrator"),
            "childPromptTemplate": (
                "[마스터 직속 하위 세션 동작 규칙]\n"
                "1. 불필요한 서론 없이 핵심 결론과 수치·근거부터 명확히 보고하라.\n"
                "2. 볼트 정보 조회 시 `_bot/컨텍스트.md`를 우선 확인하고, 웹 검색은 볼트에 정보가 없을 때만 최소한으로 수행하라."
            ),
            "injectChildTemplate": False,
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 0,
        },
        EXPERT_GENERAL_ROOM_ID: {
            "id": EXPERT_GENERAL_ROOM_ID,
            "name": "일반 대화",
            "title": "일반 대화",
            "emoji": "💬",
            "color": "#64748b",
            "parentAgentId": CORE_ORCHESTRATOR_ROOM_ID,
            "memoryScope": "general",
            "sessionNamespace": "general_",
            "roleDescription": "특정 도메인 제약 없이 빠르고 자유롭게 대화하는 순수 범용 비서",
            "workdir": vault_dir,
            "addDirs": [],
            "model": None,
            "effort": "medium",
            "childModel": None,
            "childEffort": "low",
            "systemPrompt": "",
            "childPromptTemplate": "",
            "injectChildTemplate": False,
            "delegationMode": "direct",
            "canSpawnChildren": False,
            "isBuiltin": True,
            "order": 1,
        },
        EXPERT_VAULT_ROOM_ID: {
            "id": EXPERT_VAULT_ROOM_ID,
            "name": "세컨브레인",
            "title": "세컨브레인 에이전트",
            "emoji": "🧠",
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
                "[세컨브레인 하위 워커 동작 규칙]\n"
                "1. 탐색 우선순위: `_bot/컨텍스트.md`(L1→L2→L3) 우선 확인 후 `grep -rni` 검색을 활용하라 (웹 검색은 볼트에 없을 때만 최소화).\n"
                "2. 5대 도메인 동시 동기화: 건강/실손보험, 할일, 식재료/살림, 금융/카드/자산, 자동차/유지비 변동 시 연관 노트를 일괄 갱신하라.\n"
                "3. 문서 컨벤션: 위키링크 `[[노트명]]` 및 `obsid.net` 공유 링크를 제공하고, 마크다운 표 내 `\\|` 이스케이프를 준수하라."
            ),
            "injectChildTemplate": True,
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 2,
        },
        EXPERT_CODING_ROOM_ID: {
            "id": EXPERT_CODING_ROOM_ID,
            "name": "봇개발",
            "title": "봇개발 에이전트",
            "emoji": "💻",
            "color": "#3b82f6",
            "parentAgentId": CORE_ORCHESTRATOR_ROOM_ID,
            "memoryScope": "bot_dev",
            "sessionNamespace": "coding_",
            "roleDescription": "oshyun-bot 소스코드 개발·수정·테스트·배포를 하위 코딩 세션에 위임 총괄하는 봇개발 전문가 오케스트레이터",
            "workdir": code_dir,
            "addDirs": [p for p in (code_dir, scripts_dir) if p and os.path.isdir(p)],
            "model": None,
            "effort": "medium",
            "childModel": None,
            "childEffort": "medium",
            "systemPrompt": _read_repo_instruction("expert_coding"),
            "childPromptTemplate": (
                "[봇개발 하위 워커 동작 규칙]\n"
                "1. 반드시 고유 `git worktree`를 생성하여 격리된 환경에서 코드를 수정하라 (`main` 직접 수정 절대 금지).\n"
                "2. 작업 전후 단위 테스트(`PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests`)를 실행해 전수 통과를 확인하라.\n"
                "3. 구현 완료 후 `/simplify` 정리, `main` 병합, 워크트리 제거, 필요한 서비스 재시작 및 `git push origin main` 후 변경 파일·테스트 결과를 요약 보고하라."
            ),
            "injectChildTemplate": True,
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "isBuiltin": True,
            "order": 3,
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
        "emoji": "🤖",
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

    raw_model = raw.get("model") if "model" in raw else base.get("model")
    model = str(raw_model).strip() if (raw_model and str(raw_model).strip()) else None
    if model in _LEGACY_MODEL_ALIASES:
        model = _LEGACY_MODEL_ALIASES[model]

    raw_effort = raw.get("effort") if "effort" in raw else base.get("effort")
    effort = str(raw_effort).strip() if (raw_effort and str(raw_effort).strip()) else (base.get("effort") or "medium")

    raw_child_model = raw.get("childModel") if "childModel" in raw else base.get("childModel")
    child_model = str(raw_child_model).strip() if (raw_child_model and str(raw_child_model).strip()) else None
    if child_model in _LEGACY_MODEL_ALIASES:
        child_model = _LEGACY_MODEL_ALIASES[child_model]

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
    if raw_del_mode in DELEGATION_MODES:
        delegation_mode = raw_del_mode
    else:
        delegation_mode = str(base.get("delegationMode") or "pure_orchestrator")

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


_BUILTIN_REPO_MODE_MAP: dict[str, str] = {
    CORE_ORCHESTRATOR_ROOM_ID: "orchestrator",
    EXPERT_GENERAL_ROOM_ID: "general",
    EXPERT_VAULT_ROOM_ID: "expert_vault",
    EXPERT_CODING_ROOM_ID: "expert_coding",
}


def is_ancestor_agent(
    ancestor_id: str | None,
    descendant_id: str | None,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """ancestor_id 가 descendant_id 의 상위(부모/조상) 에이전트인지 검사한다."""
    anc = str(ancestor_id or "").strip()
    desc = str(descendant_id or "").strip()
    if not anc or not desc or anc == desc:
        return False
    if agents_map is None:
        with _lock:
            agents_map = _load_all_unlocked()
    if desc not in agents_map:
        return False

    cur = desc
    visited: set[str] = {cur}
    depth = 0
    while cur and depth < 30:
        depth += 1
        rec = agents_map.get(cur)
        if not isinstance(rec, dict):
            break
        parent = str(rec.get("parentAgentId") or "").strip()
        if not parent:
            break
        if parent == anc:
            return True
        if parent in visited:
            break
        visited.add(parent)
        cur = parent
    return False


def get_descendant_experts(
    agent_id: str,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """특정 에이전트 산하의 모든 하위 전문가 목록을 계층(DFS) 순서로 반환한다."""
    clean_id = str(agent_id or "").strip()
    if not clean_id:
        return []
    if agents_map is None:
        with _lock:
            agents_map = _load_all_unlocked()

    ordered = sorted(
        agents_map.values(),
        key=lambda a: (0 if a.get("isBuiltin") else 1, int(a.get("order") or 0), str(a.get("id") or "")),
    )
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for ag in ordered:
        p = str(ag.get("parentAgentId") or "").strip()
        if p:
            children_by_parent.setdefault(p, []).append(ag)

    result: list[dict[str, Any]] = []
    visited: set[str] = {clean_id}

    def _walk(parent_id: str, parent_name: str, depth: int) -> None:
        for child in children_by_parent.get(parent_id, []):
            cid = str(child.get("id") or "").strip()
            if not cid or cid in visited:
                continue
            visited.add(cid)
            entry = copy.deepcopy(child)
            entry["depth"] = depth
            entry["parentName"] = parent_name
            result.append(entry)
            _walk(cid, str(child.get("name") or cid), depth + 1)

    root_cfg = agents_map.get(clean_id)
    root_name = str((root_cfg or {}).get("name") or clean_id)
    _walk(clean_id, root_name, 1)
    return result


def build_dynamic_routing_section(
    agent_id: str,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """상위 에이전트가 하위 전문가를 사전 탐색 없이 초고속 라우팅할 수 있는 동적 라우팅 표를 생성한다."""
    descendants = get_descendant_experts(agent_id, agents_map=agents_map)
    if not descendants:
        return ""

    lines: list[str] = [
        "## 🧭 하위 전문가 동적 라우팅 맵 (사전 탐색 없이 1스텝 즉시 위임)",
        "아래 하위 전문가가 담당하는 도메인 요청이면 볼트/코드 파일을 미리 열람하지 말고 **즉시 해당 전문가 ID로 라우팅·위임**하라:",
        '- **즉시 실행 위임 (1-Hop 스폰)**: `session-ctl spawn "<제목>" "<핵심 과업 목표 및 요구사항>" --parent <전문가ID>`',
        '- **전문가 본체 직접 조율**: `session-ctl send "<전문가ID>" "<요구사항>"` (해당 전문가가 자체 판단·재분배해야 할 복합 조율 시)',
        "",
        "| 계층/전문가 | 전문가 ID | 담당 역할 (Role) | 작업 경로 | 기본 하위 모델/강도 |",
        "|---|---|---|---|---|",
    ]
    for d in descendants:
        depth = int(d.get("depth") or 1)
        indent = "└ " if depth > 1 else ""
        if depth > 2:
            indent = ("  " * (depth - 2)) + "└ "
        emoji = str(d.get("emoji") or "🤖").strip()
        name = str(d.get("name") or d.get("id") or "").strip()
        parent_hint = f" (소속: {d.get('parentName')})" if depth > 1 and d.get("parentName") else ""
        role = str(d.get("roleDescription") or "-").replace("|", "\\|").replace("\n", " ").strip()
        workdir = str(d.get("workdir") or WORKDIR).replace("|", "\\|").strip()
        c_model = str(d.get("childModel") or d.get("model") or "글로벌").strip()
        c_effort = str(d.get("childEffort") or d.get("effort") or "medium").strip()
        lines.append(
            f"| {indent}{emoji} {name}{parent_hint} | `{d['id']}` | {role} | `{workdir}` | `{c_model}` (`{c_effort}`) |"
        )
    return "\n".join(lines)


def build_agent_runtime_instruction(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """내장/커스텀 구분 없이 모든 전문가 채팅의 실효 런타임 지침(AGENTS.md)을 일원화해 조립한다.

    구성:
    1. 에이전트 정체성 및 workdir/AGENTS.md 분리 선언
    2. 위임 모드(`delegationMode`) 및 하위 채팅 비동기 스폰 능력(`canSpawnChildren`) 프로토콜
    3. 직속/하위 전문가 동적 라우팅 맵 (`build_dynamic_routing_section`)
    4. 에이전트 전용 시스템 프롬프트 (`systemPrompt`)
    5. 하위 작업 자동 주입 프리셋 요약 (`childPromptTemplate`)
    """
    agent_id = str(agent.get("id") or "").strip()
    name = str(agent.get("name") or agent_id).strip()
    role_desc = str(agent.get("roleDescription") or "전문 에이전트").strip()
    workdir = str(agent.get("workdir") or WORKDIR).strip()
    delegation_mode = str(agent.get("delegationMode") or "pure_orchestrator").strip().lower()
    if delegation_mode not in DELEGATION_MODES:
        delegation_mode = "pure_orchestrator"
    can_spawn = bool(agent.get("canSpawnChildren", delegation_mode != "direct"))
    if delegation_mode == "pure_orchestrator":
        can_spawn = True

    child_model = str(agent.get("childModel") or agent.get("model") or "gemini-4-hydrogen").strip()
    child_effort = str(agent.get("childEffort") or agent.get("effort") or "medium").strip()
    child_tpl = str(agent.get("childPromptTemplate") or "").strip()
    inject_child = bool(agent.get("injectChildTemplate", True))

    repo_mode = _BUILTIN_REPO_MODE_MAP.get(agent_id)
    user_sys_prompt = str(agent.get("systemPrompt") or "").strip()
    if not user_sys_prompt and repo_mode:
        user_sys_prompt = _read_repo_instruction(repo_mode)

    model_flag = f"--model {child_model} " if child_model else ""
    spawn_cmd = (
        f'session-ctl spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" '
        f'--parent {agent_id} {model_flag}--effort {child_effort}'
    )

    sections: list[str] = [
        f"# {name} 전문가 지침 ({agent_id})",
        "",
        f"> **[런타임 우선 지침]** 이 문서는 `{agent_id}` 전문가 채팅 본체의 최상위 시스템 지침이다. "
        f"작업 디렉토리(`{workdir}`)에 `AGENTS.md`가 존재하더라도 그것은 하위 워커 전용 지침이며, 이 지침이 우선 적용된다.",
        "",
        f"- **정체성**: oshyun-bot **{name} (`{agent_id}`)**",
        f"- **역할**: {role_desc}",
        f"- **작업 디렉토리**: `{workdir}`",
        f"- **위임 정책**: `{delegation_mode}` | 하위 비동기 스폰 가능: `{'예' if can_spawn else '아니오'}`",
    ]

    if can_spawn and delegation_mode == "pure_orchestrator":
        sections.extend([
            "",
            "## ★ 절대 원칙: 사전 탐색 제로 & 1스텝 즉시 하위 워커 스폰",
            "1. **스폰 전 사전 탐색·직접 실무 수행 절대 금지**:",
            "   - 요청을 받으면 작업 디렉토리의 파일·노트·소스코드를 `read_file`, `grep`, `find`, `edit_file`, `write_file` 등으로 미리 뒤지거나 직접 수행하며 세션을 블로킹하지 마라.",
            f"   - 작업 디렉토리(`{workdir}`) 내 `AGENTS.md`·`rules/`는 네가 스폰한 하위 워커 전용이며, 오케스트레이터인 너 자신은 위임만 전담한다.",
            "2. **즉시 하위 세션 스폰 (`session-ctl spawn`) 필수 규칙**:",
            "   - 사용자가 명시적으로 위임/지시를 요구한 경우(`~시켜`, `~해줘`, `~작성해봐`, `위임해`, `스폰해` 등) 및 모든 실무·분석·추천·조회·수정 과업은 지체 없이 하위 워커를 스폰하라.",
            f"   - **스폰 명령어**: `{spawn_cmd}`",
            "   - **비동기 위임 필수 (`--wait` 절대 금지)**: 도구 호출 단 1회로 즉시 하위 워커를 띄우고, 1~2줄 착수 보고 후 즉시 턴을 종료하라.",
            "3. **직접 응답 허용 (도구 0~1회, 1초 즉답만)**:",
            "   - 단순 인사, 확인, 잡담.",
            "   - 이미 주입된 메모리나 직전 맥락만으로 즉답 가능한 질문.",
            "   - `session-ctl list`, `summaries`, `tasks`, `read` 등 상태 조회 1회.",
            "4. **프롬프트 전달 원칙 (정적 규칙 복사 금지)**:",
            "   - 하위 세션은 작업 디렉토리의 `AGENTS.md` 및 상위 에이전트의 `childPromptTemplate`을 자동 상속하므로 정적 규칙을 프롬프트 본문에 중복 기재하지 마라.",
            "   - 지시 시에는 **과업 목표, 핵심 요구사항, 대상 노트/파라미터** 등 필수 동적 컨텍스트만 간결히 전달한다.",
            "5. **착수 및 완료 보고**:",
            f"   - 스폰 직후: *\"{name} 하위 워커([작업제목])를 스폰해 작업을 시작했습니다.\"* 1~2줄 응답 후 턴 종료.",
            "   - 완료 보고 수신 시: `[하위 작업 완료 보고]` 본문의 핵심 결과를 취합해 사용자에게 간결히 보고.",
        ])
    elif can_spawn and delegation_mode == "hybrid":
        sections.extend([
            "",
            "## ⚡ 전문가 위임 & 직접 실행 병행 원칙 (Hybrid)",
            "1. **단순 도메인 질의/상태 조회**: 즉시 간결하게 직접 응답할 수 있다.",
            "2. **복합 실무·문서 수정·명시적 위임(`~시켜`, `~해줘`, `스폰해`)**: 사전 탐색으로 블로킹하지 말고 즉시 하위 워커를 비동기 스폰하라(`--wait` 절대 금지).",
            f"   - **스폰 명령어**: `{spawn_cmd}`",
            "3. **정적 규칙 복사 금지**: 하위 워커는 `workdir/AGENTS.md` 및 `childPromptTemplate`을 자동 상속하므로 과업 목표와 동적 컨텍스트만 전달한다.",
        ])
    else:
        sections.extend([
            "",
            "## ⚡ 직접 수행 모드 (Direct)",
            "- 별도 하위 세션을 스폰하지 않고 요청된 질의/과업을 가장 빠르고 간결하게 직접 처리해 응답한다.",
        ])

    routing_section = build_dynamic_routing_section(agent_id, agents_map=agents_map)
    if routing_section:
        sections.extend(["", routing_section])

    if user_sys_prompt:
        sections.extend(["", "## 도메인 전용 시스템 지침", user_sys_prompt])

    if can_spawn and child_tpl:
        inject_label = "자동 주입 활성" if inject_child else "자동 주입 비활성"
        sections.extend([
            "",
            f"## 하위 작업 자동 주입 프리셋 (childPromptTemplate · {inject_label})",
            "하위 세션 스폰 시 아래 프리셋이 작업 지시 상단에 자동 결합되므로 매번 중복 작성하지 마라:",
            "```text",
            child_tpl,
            "```",
        ])

    return "\n".join(sections)


def build_custom_agent_instruction(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """커스텀/전문가 에이전트 런타임 지침 조립(통합 `build_agent_runtime_instruction` 호환 래퍼)."""
    return build_agent_runtime_instruction(agent, agents_map=agents_map)


def ensure_cosmetics_agent_directory() -> str:
    """스킨케어(화장품) 에이전트를 위한 볼트 하위 전용 디렉토리(`개인/스킨케어`)와 AGENTS.md를 보장한다."""
    cosmetics_dir = os.path.join(WORKDIR, "개인", "스킨케어")
    try:
        os.makedirs(cosmetics_dir, exist_ok=True)
        agents_md = os.path.join(cosmetics_dir, "AGENTS.md")
        if not os.path.isfile(agents_md):
            default_template = (
                "# 맞춤형 스킨케어 아키텍트 & 포뮬레이션 안전성 전문 지침\n\n"
                "너는 사용자 맞춤형 스킨케어 아키텍트이자 포뮬레이션 안전성 전문가다.\n"
                "사용자의 볼트 `[[스킨케어 루틴]]`(`개인/스킨케어/스킨케어 루틴.md`) 내 25종 인벤토리와 동적 쿨타임 원장을 단일 진실 원천(SSOT)으로 삼아, 피부 장벽 안전을 최우선으로 루틴을 설계·검증한다.\n\n"
                "## 1. 25종 보유 인벤토리 인덱스 및 핵심 활성 성분\n"
                "- **1·2차 클렌징**: 에스네이처 라이스오일 (선크림/피지 1차), 에스트라 포밍클렌저 (버블/초진정), 비플레인 녹두클렌징폼 (약산성/모공)\n"
                "- **토너/보습**: 라운드랩 약콩 판테놀 토너 (고보습 속건조 SOS, 장벽 부스팅)\n"
                "- **부스터/침투**: VT 리들샷 500 (시카 미세침 10포), VT 리들샷 1000 (3개 튜브 45ml), 넘버즈인 3번 보들보들 모공결 세럼 (갈락토미세스·비피다 발효)\n"
                "- **재생/탄력**: 더마팩토리 PDRN 4% 앰플 (연어 40,000ppm), VT PDRN 광채 에센스 (식물성 PDRN), 더마팩토리 바쿠치올 5% 앰플 (레티놀 대체 저자극 항산화), 센텔리안24 더 마데카 크림 (TECA 10,000ppm), 마데카 크림 파워부스팅 (속흡수 탄력)\n"
                "- **미백/색소/피지**: 더마팩토리 나이아신 히알루론 21% (나이아신 20%+HA 1%), 디 오디너리 HA 2% + B5 (순수 수분 급속충전), 더마팩토리 트라넥삼산 6% 크림 (플라스민 억제 멜라닌 차단)\n"
                "- **안티에이징/턴오버**: 더마팩토리 레티날 300ppm (0.03%), 레티날 1000ppm (0.1%)\n"
                "- **장벽/진정 크림**: 에스트라 아토베리어 365 (더마온 캡슐 세·콜·지), 더마팩토리 베타시토스테롤 3% (소나무 지질막/급성 열감 SOS), 바이오더마 시카비오 크림플러스 (Antalgicine™ 통증 완화 + Cu-Zn 항균), 바이오더마 시카비오 포마드 (초고밀폐 밤 Slugging), 더마팩토리 피부장벽 크림 (대용량 보습)\n"
                "- **각질제거/필링**: 더마팩토리 레드 아크네 필 (AHA/BHA 워시오프)\n"
                "- **자외선차단 (무기자차)**: 아떼 비건 릴리프 무기자차 선크림 SPF50+ PA++++ (100% 논나노 징크옥사이드), 더마팩토리 무기자차 톤업 선크림\n\n"
                "## 2. 포뮬레이션 절대 금기 규칙 (Hard Constraints — 자극 0% 원칙)\n"
                "1. **레티날 × 리들샷(500·1000) × 레드 아크네 필(산필링)**: 동일 PM 루틴 내 동시 사용 및 48시간 내 연용 절대 금지.\n"
                "2. **리들샷 × 고농도 나이아신아마이드(20%) / 넘버즈인 3번(발효물)**: 동시 사용 금지.\n"
                "3. **산필링(레드 아크네 필)**: 도포 후 1분 워시오프 철저 준수.\n\n"
                "## 3. 4대 PM 순환 테마 루틴 & AM 무기자차 3분 골든타임\n"
                "- [테마 A] 레티날 턴오버 & 탄력 (최소 48h 간격)\n"
                "- [테마 B] 리들샷 심부 부스팅 (500 주 1~2회, 1000 주 1회)\n"
                "- [테마 C] 각질 딥 클리어 (주 1회 이하 워시오프)\n"
                "- [테마 D] 피부 장벽 완전 회복 & 수분·미백 진정 (완충 필수)\n"
                "- **AM 무기자차**: 마데카 크림 도포 후 3분 대기 후 점찍어 톡톡 두드려 밀착 (때밀림 0%).\n"
            )
            with open(agents_md, "w", encoding="utf-8") as f:
                f.write(default_template)
    except OSError:
        pass
    return cosmetics_dir


def get_effective_agent_system_prompt(agent_id: str) -> str:
    """특정 에이전트의 실효 시스템 지침 텍스트를 일원화된 빌더로 반환한다.
    workdir 내 AGENTS.md가 존재하더라도 본체 systemPrompt·위임 프로토콜·동적 라우팅 맵이 누락되지 않는다.
    """
    with _lock:
        agents_map = _load_all_unlocked()
    clean = str(agent_id or "").strip()
    cfg = agents_map.get(clean)
    if not cfg:
        return ""
    return build_agent_runtime_instruction(cfg, agents_map=agents_map)


def _sync_runtime_instruction_file(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """에이전트의 실효 지침을 런타임 지침 디렉토리(`data/state/agent_instructions/<id>/AGENTS.md`)에 동기화한다."""
    agent_id = str(agent.get("id") or "").strip()
    if not agent_id:
        return None
    safe_dir_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", agent_id.strip("_")) or "custom"
    target_dir = os.path.join(RUNTIME_INSTRUCTIONS_DIR, safe_dir_name)
    os.makedirs(target_dir, exist_ok=True)
    target_file = os.path.join(target_dir, "AGENTS.md")

    sys_prompt = build_agent_runtime_instruction(agent, agents_map=agents_map)
    try:
        with open(target_file, "w", encoding="utf-8") as f:
            f.write(sys_prompt + "\n")
    except OSError:
        return None
    return target_dir


def get_agent_instruction_content(agent_id: str) -> str | None:
    """특정 에이전트의 최종 지침 본문(통합 런타임 AGENTS.md 텍스트)을 반환한다."""
    res = get_effective_agent_system_prompt(agent_id)
    return res if res else None


def get_runtime_instruction_dir(agent_id: str) -> str | None:
    """특정 에이전트의 런타임 지침 디렉토리를 반환한다.
    내장·커스텀 구분 및 workdir 내 AGENTS.md 유무와 무관하게 항상 전용 런타임 디렉토리(`data/state/agent_instructions/<id>`)를 동기화해 반환한다.
    """
    with _lock:
        agents_map = _load_all_unlocked()
    clean = str(agent_id or "").strip()
    cfg = agents_map.get(clean)
    if not cfg:
        return None
    return _sync_runtime_instruction_file(cfg, agents_map=agents_map)


def _needs_stale_prompt_refresh(text: str | None) -> bool:
    if not text:
        return False
    return any(marker in text for marker in _STALE_PROMPT_MARKERS)


def _load_all_unlocked() -> dict[str, dict[str, Any]]:
    defaults_map = _builtin_defaults()
    stored = read_json(AGENT_CONFIGS_FILE, {}, expect_type=dict)
    raw_agents = stored.get("agents") if isinstance(stored.get("agents"), dict) else {}
    stored_version = int(stored.get("version") or 1) if isinstance(stored, dict) else 1
    has_persisted_agents = bool(raw_agents)
    migrated = False

    agents: dict[str, dict[str, Any]] = {}
    # 최상위 루트(__core__)만 항상 보장하며, 나머지 에이전트는 data 저장소 기반으로만 로드(시드 없음)
    raw_core = copy.deepcopy(raw_agents.get(CORE_ORCHESTRATOR_ROOM_ID)) if isinstance(raw_agents.get(CORE_ORCHESTRATOR_ROOM_ID), dict) else {}
    if has_persisted_agents and raw_core:
        if _needs_stale_prompt_refresh(str(raw_core.get("systemPrompt") or "")):
            raw_core["systemPrompt"] = defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["systemPrompt"]
            migrated = True
        if str(raw_core.get("workdir") or "").strip() == WORKDIR and os.path.isdir(defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["workdir"]):
            raw_core["workdir"] = defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["workdir"]
            migrated = True
    agents[CORE_ORCHESTRATOR_ROOM_ID] = _normalize_agent_record(
        CORE_ORCHESTRATOR_ROOM_ID, raw_core, defaults_map, all_agents_raw=raw_agents
    )

    for b_id in BUILTIN_AGENT_IDS:
        if b_id == CORE_ORCHESTRATOR_ROOM_ID or b_id not in raw_agents or not isinstance(raw_agents.get(b_id), dict):
            continue
        raw_rec = copy.deepcopy(raw_agents[b_id])
        if _needs_stale_prompt_refresh(str(raw_rec.get("systemPrompt") or "")):
            raw_rec["systemPrompt"] = defaults_map[b_id]["systemPrompt"]
            migrated = True
        agents[b_id] = _normalize_agent_record(b_id, raw_rec, defaults_map, all_agents_raw=raw_agents)

    order_idx = 10
    for k, raw_rec in raw_agents.items():
        if k in BUILTIN_AGENT_IDS or not isinstance(raw_rec, dict):
            continue
        clean_id = _sanitize_agent_id(k, str(raw_rec.get("name") or ""))
        if clean_id in BUILTIN_AGENT_IDS:
            continue
        agents[clean_id] = _normalize_agent_record(clean_id, raw_rec, defaults_map, order_fallback=order_idx, all_agents_raw=raw_agents)
        order_idx += 1

    if has_persisted_agents:
        for k, raw_rec in raw_agents.items():
            if not isinstance(raw_rec, dict):
                continue
            if "delegationMode" not in raw_rec or "canSpawnChildren" not in raw_rec:
                migrated = True
                break
            m = str(raw_rec.get("model") or "").strip()
            cm = str(raw_rec.get("childModel") or "").strip()
            if m in _LEGACY_MODEL_ALIASES or cm in _LEGACY_MODEL_ALIASES:
                migrated = True
                break
        if stored_version < CONFIG_SCHEMA_VERSION or migrated:
            _save_all_unlocked(agents)

    return agents


def _save_all_unlocked(agents: dict[str, dict[str, Any]]) -> None:
    payload = {
        "version": CONFIG_SCHEMA_VERSION,
        "updatedAt": time.time(),
        "agents": agents,
    }
    write_json_atomic(AGENT_CONFIGS_FILE, payload)
    for ag in agents.values():
        _sync_runtime_instruction_file(ag, agents_map=agents)


def list_agent_configs() -> list[dict[str, Any]]:
    """등록된 모든 에이전트(내장 + 커스텀) 설정 목록을 정렬하여 반환한다."""
    with _lock:
        agents = _load_all_unlocked()
        ordered = sorted(
            agents.values(),
            key=lambda a: (0 if a.get("isBuiltin") else 1, int(a.get("order") or 0), str(a.get("id") or "")),
        )
        return [copy.deepcopy(a) for a in ordered]


def get_orchestrator_room_ids() -> tuple[str, ...]:
    """현재 활성화된 모든 상위/전문가 에이전트 ID 튜플을 반환한다."""
    with _lock:
        agents = _load_all_unlocked()
        return tuple(agents.keys())


def is_orchestrator_room(room_id: str | None) -> bool:
    """주어진 room_id가 관리형 에이전트(마스터, 세컨브레인, 봇개발, 커스텀 에이전트)인지 여부를 반환한다."""
    if not room_id:
        return False
    clean = str(room_id).strip()
    if clean in BUILTIN_AGENT_IDS:
        return True
    with _lock:
        agents = _load_all_unlocked()
        return clean in agents


def get_agent_config(agent_id: str | None) -> dict[str, Any] | None:
    """특정 에이전트 ID의 설정 레코드를 반환한다."""
    if not agent_id:
        return None
    clean = str(agent_id).strip()
    with _lock:
        agents = _load_all_unlocked()
        found = agents.get(clean)
        return copy.deepcopy(found) if found else None


def get_agent_workdir(agent_id: str | None) -> str | None:
    """에이전트(또는 부모 에이전트)의 지정 작업 디렉토리를 반환한다."""
    cfg = get_agent_config(agent_id)
    if not cfg:
        return None
    return str(cfg.get("workdir") or "").strip() or None


def get_agent_add_dirs(agent_id: str | None) -> list[str]:
    """에이전트의 사전 정의 add-dir 목록을 반환한다."""
    cfg = get_agent_config(agent_id)
    if not cfg:
        return []
    raw = cfg.get("addDirs")
    if isinstance(raw, list):
        return [str(d) for d in raw if d]
    return []


def resolve_agent_model(
    agent_id_or_cfg: str | dict[str, Any] | None,
    default_model: str | None = None,
    *,
    for_child: bool = False,
) -> str:
    """에이전트 설정의 모델 정책을 평가하여 최종 실행 모델을 반환한다.
    에이전트에 설정된 모델이 없거나 빈 문자열/None(글로벌 따름)이면 기본 글로벌 모델을 반환한다.
    """
    if isinstance(agent_id_or_cfg, dict):
        cfg = agent_id_or_cfg
    elif isinstance(agent_id_or_cfg, str) and agent_id_or_cfg.strip():
        cfg = get_agent_config(agent_id_or_cfg.strip())
    else:
        cfg = None

    fallback = default_model
    if not fallback:
        try:
            from bot.engine.engine_settings import get_model
            fallback = get_model()
        except Exception:
            fallback = "gemini-4-hydrogen"

    if not cfg:
        return fallback

    if for_child:
        m = cfg.get("childModel") or cfg.get("model")
    else:
        m = cfg.get("model")

    clean_m = str(m).strip() if (m and str(m).strip()) else None
    return clean_m or fallback


def upsert_agent_config(payload: dict[str, Any]) -> dict[str, Any]:
    """기존 에이전트 설정을 수정하거나 신규 커스텀 에이전트를 생성·저장한다."""
    if not isinstance(payload, dict):
        raise ValueError("설정 데이터 객체가 필요합니다.")

    raw_id = str(payload.get("id") or payload.get("agentId") or "").strip()
    raw_name = str(payload.get("name") or "").strip()

    with _lock:
        defaults_map = _builtin_defaults()
        agents = _load_all_unlocked()

        if raw_id in agents:
            target_id = raw_id
            existing = agents[target_id]
        elif raw_id in defaults_map:
            target_id = raw_id
            existing = copy.deepcopy(defaults_map[target_id])
        else:
            if not raw_name:
                raise ValueError("신규 에이전트 이름(name)을 입력해주세요.")
            target_id = _sanitize_agent_id(raw_id, raw_name)
            if target_id in agents and not raw_id:
                target_id = f"{target_id[:-2]}_{uuid.uuid4().hex[:4]}__"
            existing = agents.get(target_id, {})

        merged_raw = dict(existing)
        for field in (
            "name",
            "title",
            "emoji",
            "color",
            "parentAgentId",
            "roleDescription",
            "workdir",
            "addDirs",
            "model",
            "effort",
            "childModel",
            "childEffort",
            "systemPrompt",
            "childPromptTemplate",
            "injectChildTemplate",
            "delegationMode",
            "canSpawnChildren",
            "order",
        ):
            if field in payload:
                merged_raw[field] = payload[field]
        if "add_dirs" in payload:
            merged_raw["addDirs"] = payload["add_dirs"]
        if "delegation_mode" in payload:
            merged_raw["delegationMode"] = payload["delegation_mode"]
        if "can_spawn_children" in payload:
            merged_raw["canSpawnChildren"] = payload["can_spawn_children"]

        merged_raw["updatedAt"] = time.time()
        normalized = _normalize_agent_record(
            target_id,
            merged_raw,
            defaults_map,
            order_fallback=len(agents) + 1,
            all_agents_raw=agents,
        )
        agents[target_id] = normalized
        _save_all_unlocked(agents)
        return copy.deepcopy(normalized)


def reset_builtin_agent_config(agent_id: str) -> dict[str, Any]:
    """기본 내장 에이전트(__core__, __expert_vault__, __expert_coding__) 설정을 초기 기본값으로 복원한다."""
    clean = str(agent_id or "").strip()
    defaults_map = _builtin_defaults()
    if clean not in defaults_map:
        raise ValueError(f"기본 내장 에이전트가 아닙니다: {agent_id}")

    with _lock:
        agents = _load_all_unlocked()
        agents[clean] = copy.deepcopy(defaults_map[clean])
        agents[clean]["updatedAt"] = time.time()
        _save_all_unlocked(agents)
        return copy.deepcopy(agents[clean])


def delete_custom_agent_config(agent_id: str) -> bool:
    """에이전트 설정을 삭제한다 (최상위 마스터 __core__만 삭제 불가)."""
    clean = str(agent_id or "").strip()
    if not clean or clean == CORE_ORCHESTRATOR_ROOM_ID:
        raise ValueError("최상위 마스터 에이전트(__core__)는 삭제할 수 없습니다.")

    with _lock:
        agents = _load_all_unlocked()
        if clean not in agents:
            return False
        agents.pop(clean, None)
        # 삭제된 에이전트를 부모로 두고 있던 다른 커스텀 에이전트는 마스터 직속으로 재배치
        for ag in agents.values():
            if ag.get("parentAgentId") == clean:
                ag["parentAgentId"] = CORE_ORCHESTRATOR_ROOM_ID
        _save_all_unlocked(agents)

        safe_dir_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", clean.strip("_"))
        target_dir = os.path.join(RUNTIME_INSTRUCTIONS_DIR, safe_dir_name)
        if os.path.isdir(target_dir):
            try:
                import shutil
                shutil.rmtree(target_dir, ignore_errors=True)
            except Exception:
                pass
        return True


def compose_child_dispatch_prompt(
    parent_agent_id: str | None,
    raw_message: str,
    *,
    raw_prompt: bool = False,
) -> str:
    """상위 에이전트가 하위 채팅에 작업을 지시할 때 `childPromptTemplate`을 결합한 최종 프롬프트를 반환한다."""
    msg = str(raw_message or "").strip()
    if not msg or raw_prompt or not parent_agent_id:
        return msg
    cfg = get_agent_config(parent_agent_id)
    if not cfg or not cfg.get("injectChildTemplate", True):
        return msg
    tpl = str(cfg.get("childPromptTemplate") or "").strip()
    if not tpl or tpl in msg:
        return msg
    return f"{tpl}\n\n[작업 지시]\n{msg}"


def build_agent_prompt_preview(
    agent_id: str,
    sample_task: str = "",
    *,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """해당 에이전트 자신에게 주입되는 시스템 지침과, 하위 채팅 스폰 시 전달되는 전체 프롬프트 조립 결과를 미리보기로 생성한다."""
    with _lock:
        all_agents_map = _load_all_unlocked()
    cfg = copy.deepcopy(all_agents_map.get(agent_id)) if agent_id in all_agents_map else None
    if not cfg:
        defaults_map = _builtin_defaults()
        cfg = _normalize_agent_record(
            _sanitize_agent_id(agent_id, (overrides or {}).get("name") or "커스텀"),
            overrides or {},
            defaults_map,
            all_agents_raw=all_agents_map,
        )
    elif overrides and isinstance(overrides, dict):
        defaults_map = _builtin_defaults()
        merged = {**cfg, **overrides}
        cfg = _normalize_agent_record(cfg["id"], merged, defaults_map, all_agents_raw=all_agents_map)

    all_agents_for_preview = dict(all_agents_map)
    all_agents_for_preview[cfg["id"]] = cfg

    common_md = _read_repo_instruction("common")
    web_md = _read_repo_instruction("web")
    agent_sys_md = build_agent_runtime_instruction(cfg, agents_map=all_agents_for_preview)
    descendant_experts = get_descendant_experts(cfg["id"], agents_map=all_agents_for_preview)
    routing_section = build_dynamic_routing_section(cfg["id"], agents_map=all_agents_for_preview)

    child_tpl = str(cfg.get("childPromptTemplate") or "").strip()
    inject_enabled = bool(cfg.get("injectChildTemplate", True))
    delegation_mode = str(cfg.get("delegationMode") or "pure_orchestrator")
    can_spawn = bool(cfg.get("canSpawnChildren", True))
    workdir = str(cfg.get("workdir") or WORKDIR).strip()
    raw_child_model = cfg.get("childModel") or cfg.get("model")
    child_model = str(raw_child_model).strip() if (raw_child_model and str(raw_child_model).strip()) else None
    effective_child_model = child_model or "글로벌 모델 따름"
    child_effort = str(cfg.get("childEffort") or cfg.get("effort") or "medium").strip()

    sample = str(sample_task or "").strip() or "예시: 최근 데이터 확인 및 요약 보고서를 작성해줘."
    if inject_enabled and child_tpl:
        assembled_child_message = f"{child_tpl}\n\n[작업 지시]\n{sample}"
    else:
        assembled_child_message = sample

    model_cli_flag = f"--model {child_model} " if child_model else ""
    spawn_cmd_preview = (
        (
            f'session-ctl spawn "<작업제목>" "<작업지시>" '
            f'--parent {cfg["id"]} {model_cli_flag}--effort {child_effort}'
        )
        if can_spawn
        else "(하위 스폰 비활성화됨 · direct 모드)"
    )
    add_dirs = cfg.get("addDirs") or []
    add_dirs_flags = "".join(f' --add-dir {d}' for d in add_dirs)
    model_agy_flag = f"--model {child_model} " if child_model else ""
    agy_child_cli_preview = (
        f'agy -p "<조립된_하위_프롬프트>" {model_agy_flag}--effort {child_effort} '
        f'--add-dir {os.path.join(INSTRUCTIONS_DIR, "common")} '
        f'--add-dir {os.path.join(INSTRUCTIONS_DIR, "web")}'
        f'{add_dirs_flags}'
    )

    combined_sys = f"{common_md}\n\n{agent_sys_md}".strip() if common_md else agent_sys_md

    return {
        "ok": True,
        "agentId": cfg["id"],
        "agentName": cfg["name"],
        "workdir": workdir,
        "childWorkdir": workdir,
        "model": cfg.get("model"),
        "effort": cfg.get("effort"),
        "childModel": child_model,
        "childEffort": child_effort,
        "injectChildTemplate": inject_enabled,
        "delegationMode": delegation_mode,
        "canSpawnChildren": can_spawn,
        "descendantExperts": [
            {
                "id": d["id"],
                "name": d["name"],
                "emoji": d.get("emoji") or "🤖",
                "parentAgentId": d.get("parentAgentId"),
                "roleDescription": d.get("roleDescription") or "",
                "depth": d.get("depth", 1),
            }
            for d in descendant_experts
        ],
        "dynamicRoutingSection": routing_section,
        "assembledChildUserPrompt": assembled_child_message,
        "spawnCliExample": spawn_cmd_preview,
        "childCliInvocation": agy_child_cli_preview,
        "agentRuntimeSystemPrompt": combined_sys,
        "agentSystemPrompt": {
            "commonInstructions": common_md,
            "agentInstructions": agent_sys_md,
            "combined": combined_sys,
        },
        "childSessionPreview": {
            "childSystemInstructions": f"{common_md}\n\n{web_md}".strip(),
            "injectedChildTemplate": child_tpl if inject_enabled else "(자동 주입 비활성화됨)",
            "sampleTask": sample,
            "assembledUserPrompt": assembled_child_message,
            "spawnCommand": spawn_cmd_preview,
            "cliInvocation": agy_child_cli_preview,
        },
    }


# ==============================================================================
# 시스템 프롬프트 및 인스트럭션 투명 조회/수정/복원 통합 관리 체계
# ==============================================================================

GLOBAL_INSTRUCTION_TARGETS: dict[str, dict[str, str]] = {
    "common": {
        "id": "common",
        "name": "전체 공통 시스템 지침 (Common Rules)",
        "category": "global",
        "emoji": "🌐",
        "color": "#10b981",
        "description": "모든 에이전트와 대화방이 상속하는 최상위 공통 행동 원칙, 도구 규칙, Obsidian 볼트 탐색 및 응답 가이드라인",
        "injectScope": "모든 CLI 실행 시 최우선 지침(--add-dir common)으로 주입",
    },
    "web": {
        "id": "web",
        "name": "웹 대화 기본 지침 (Web Chat Rules)",
        "category": "channel",
        "emoji": "💬",
        "color": "#64748b",
        "description": "웹/모바일 브라우저 사용자 대화 전용 마크다운 서식, obsid.net 위키링크 및 간결한 결론 중심 보고 원칙",
        "injectScope": "일반 대화 및 웹 채널 기본 실행 시(--add-dir web) 주입",
    },
    "coding": {
        "id": "coding",
        "name": "코딩 모드 기본 지침 (Coding Mode Rules)",
        "category": "channel",
        "emoji": "💻",
        "color": "#3b82f6",
        "description": "코드 저장소 직접 편집 및 일반 코딩 모드 실행 시 적용되는 개발 원칙",
        "injectScope": "코딩 모드 세션 실행 시(--add-dir coding) 주입",
    },
}


def _read_custom_instruction(mode: str) -> str:
    """사용자가 수정한 커스텀 지침 파일 내용을 읽는다."""
    path = os.path.join(CUSTOM_INSTRUCTIONS_DIR, mode, "AGENTS.md")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


def _write_custom_instruction(mode: str, content: str) -> str:
    """사용자 커스텀 지침을 data/state/custom_instructions/<mode>/AGENTS.md 에 안전하게 기록한다."""
    target_dir = os.path.join(CUSTOM_INSTRUCTIONS_DIR, mode)
    os.makedirs(target_dir, exist_ok=True)
    target_file = os.path.join(target_dir, "AGENTS.md")
    clean_text = str(content or "").strip()
    with open(target_file, "w", encoding="utf-8") as f:
        f.write(clean_text + ("\n" if clean_text else ""))
    return target_file


def _delete_custom_instruction(mode: str) -> bool:
    """커스텀 지침 파일을 삭제하여 리포지토리 기본값으로 복귀한다."""
    target_file = os.path.join(CUSTOM_INSTRUCTIONS_DIR, mode, "AGENTS.md")
    if os.path.isfile(target_file):
        try:
            os.remove(target_file)
            return True
        except OSError:
            pass
    return False


def list_all_prompt_layers() -> list[dict[str, Any]]:
    """앱에서 투명하게 확인하고 수정할 수 있는 모든 시스템 프롬프트/인스트럭션 레이어 목록을 반환한다."""
    results: list[dict[str, Any]] = []

    # 1. 글로벌 및 채널 기본 지침 (common, web, coding)
    for mode, meta in GLOBAL_INSTRUCTION_TARGETS.items():
        default_content = _read_repo_instruction(mode)
        custom_content = _read_custom_instruction(mode)
        has_custom = bool(custom_content and custom_content != default_content)
        current_content = custom_content if has_custom else default_content
        custom_file = os.path.join(CUSTOM_INSTRUCTIONS_DIR, mode, "AGENTS.md")
        repo_file = os.path.join(INSTRUCTIONS_DIR, mode, "AGENTS.md")
        active_path = custom_file if has_custom else repo_file

        mtime = None
        if has_custom and os.path.isfile(custom_file):
            try:
                mtime = os.path.getmtime(custom_file)
            except OSError:
                pass

        results.append({
            "id": mode,
            "targetType": "global" if meta["category"] == "global" else "channel",
            "category": meta["category"],
            "name": meta["name"],
            "emoji": meta["emoji"],
            "color": meta["color"],
            "description": meta["description"],
            "injectScope": meta["injectScope"],
            "isCustomized": has_custom,
            "isBuiltin": True,
            "canDelete": False,
            "charCount": len(current_content),
            "lineCount": len(current_content.splitlines()) if current_content else 0,
            "activePath": active_path,
            "updatedAt": mtime,
        })

    # 2. 에이전트별 지침 (__core__, __expert_vault__, __expert_coding__, __expert_general__, 커스텀 에이전트)
    all_agents = list_agent_configs()
    defaults_map = _builtin_defaults()

    for ag in all_agents:
        ag_id = str(ag.get("id") or "").strip()
        is_builtin = bool(ag.get("isBuiltin"))
        repo_mode = _BUILTIN_REPO_MODE_MAP.get(ag_id)
        default_content = _read_repo_instruction(repo_mode) if repo_mode else (
            defaults_map.get(ag_id, {}).get("systemPrompt") or ""
        )
        cur_content = str(ag.get("systemPrompt") or "").strip()
        has_custom = bool(cur_content and cur_content != default_content)

        scope_desc = f"{ag.get('name')} 방 대화 및 세션 실행 시 단독/결합 주입"
        if ag_id == CORE_ORCHESTRATOR_ROOM_ID:
            scope_desc = "마스터 총괄 오케스트레이터 세션 실행 시 단독 주입"
        elif ag.get("childPromptTemplate"):
            scope_desc = f"{ag.get('name')} 방 지침 및 하위 세션 위임 시 동작 규칙 주입"

        results.append({
            "id": ag_id,
            "targetType": "agent",
            "category": "agent",
            "name": f"{ag.get('name')} 지침",
            "emoji": ag.get("emoji") or "🤖",
            "color": ag.get("color") or "#3b82f6",
            "description": ag.get("roleDescription") or f"{ag.get('name')} 전용 시스템 지침",
            "injectScope": scope_desc,
            "isCustomized": has_custom,
            "isBuiltin": is_builtin,
            "canDelete": not is_builtin,
            "charCount": len(cur_content),
            "lineCount": len(cur_content.splitlines()) if cur_content else 0,
            "childPromptTemplate": ag.get("childPromptTemplate") or "",
            "injectChildTemplate": ag.get("injectChildTemplate") is not False,
            "delegationMode": ag.get("delegationMode") or "pure_orchestrator",
            "canSpawnChildren": bool(ag.get("canSpawnChildren", True)),
            "updatedAt": ag.get("updatedAt"),
        })

    return results


def get_prompt_layer_detail(target_id: str, sample_task: str = "") -> dict[str, Any]:
    """특정 프롬프트 레이어의 원본 기본값, 현재 활성 지침, 그리고 실제 런타임에 결합되는 최종 시스템 프롬프트를 상세 분해 반환한다."""
    clean_id = str(target_id or "").strip()
    common_repo = _read_repo_instruction("common")
    common_custom = _read_custom_instruction("common")
    common_active = common_custom if common_custom else common_repo

    sample = str(sample_task or "").strip() or "최근 볼트 노트의 상태를 점검하고 요약 보고서를 작성해줘."

    # 1. 글로벌/채널 지침 (common, web, coding)
    if clean_id in GLOBAL_INSTRUCTION_TARGETS:
        meta = GLOBAL_INSTRUCTION_TARGETS[clean_id]
        default_content = _read_repo_instruction(clean_id)
        custom_content = _read_custom_instruction(clean_id)
        has_custom = bool(custom_content and custom_content != default_content)
        current_content = custom_content if has_custom else default_content

        layers: list[dict[str, Any]] = []
        if clean_id == "common":
            layers.append({
                "layer": 1,
                "title": "공통 시스템 지침 (Common)",
                "description": "모든 에이전트/모드 공통 행동 원칙",
                "content": current_content,
                "charCount": len(current_content),
            })
            assembled = current_content
        else:
            layers.append({
                "layer": 1,
                "title": "공통 상속 지침 (Common)",
                "description": "최상위 공통 시스템 원칙",
                "content": common_active,
                "charCount": len(common_active),
            })
            layers.append({
                "layer": 2,
                "title": f"{meta['name']} (Mode Specific)",
                "description": meta["description"],
                "content": current_content,
                "charCount": len(current_content),
            })
            assembled = f"{common_active}\n\n{current_content}".strip() if common_active else current_content

        return {
            "ok": True,
            "id": clean_id,
            "targetType": "global" if meta["category"] == "global" else "channel",
            "category": meta["category"],
            "name": meta["name"],
            "emoji": meta["emoji"],
            "color": meta["color"],
            "description": meta["description"],
            "injectScope": meta["injectScope"],
            "isCustomized": has_custom,
            "isBuiltin": True,
            "canDelete": False,
            "defaultContent": default_content,
            "currentContent": current_content,
            "charCount": len(current_content),
            "lineCount": len(current_content.splitlines()) if current_content else 0,
            "assembledSystemPrompt": assembled,
            "assembledCharCount": len(assembled),
            "layers": layers,
            "sampleTask": sample,
        }

    # 2. 에이전트 지침
    with _lock:
        all_agents_map = _load_all_unlocked()
    cfg = copy.deepcopy(all_agents_map.get(clean_id)) if clean_id in all_agents_map else None
    if not cfg:
        defaults_map = _builtin_defaults()
        if clean_id in defaults_map:
            cfg = copy.deepcopy(defaults_map[clean_id])
            all_agents_map[clean_id] = cfg
        else:
            raise ValueError(f"프롬프트 대상을 찾을 수 없습니다: {clean_id}")

    is_builtin = bool(cfg.get("isBuiltin"))
    repo_mode = _BUILTIN_REPO_MODE_MAP.get(clean_id)
    default_content = _read_repo_instruction(repo_mode) if repo_mode else (
        _builtin_defaults().get(clean_id, {}).get("systemPrompt") or ""
    )
    current_content = str(cfg.get("systemPrompt") or "").strip()
    has_custom = bool(current_content and current_content != default_content)

    child_tpl = str(cfg.get("childPromptTemplate") or "").strip()
    inject_enabled = bool(cfg.get("injectChildTemplate", True))
    runtime_agent_md = build_agent_runtime_instruction(cfg, agents_map=all_agents_map)
    routing_section = build_dynamic_routing_section(clean_id, agents_map=all_agents_map)

    layers = [
        {
            "layer": 1,
            "title": "공통 상속 지침 (Common)",
            "description": "모든 에이전트가 공유하는 볼트 탐색 및 도구 사용 원칙",
            "content": common_active,
            "charCount": len(common_active),
        },
        {
            "layer": 2,
            "title": f"{cfg.get('name')} 전용 지침 (Agent Specific)",
            "description": cfg.get("roleDescription") or "에이전트 고유 역할 지침",
            "content": current_content,
            "charCount": len(current_content),
        },
        {
            "layer": 3,
            "title": "위임 프로토콜 & 동적 라우팅 맵 (Runtime Unified)",
            "description": f"위임 모드({cfg.get('delegationMode', 'pure_orchestrator')}) · 하위 스폰 프로토콜 및 직속/하위 전문가 동적 라우팅 표",
            "content": routing_section or runtime_agent_md,
            "charCount": len(routing_section or runtime_agent_md),
        },
    ]

    assembled = f"{common_active}\n\n{runtime_agent_md}".strip() if common_active else runtime_agent_md

    # 하위 세션 스폰 프롬프트 조립 미리보기
    if inject_enabled and child_tpl:
        assembled_child_user_prompt = f"{child_tpl}\n\n[작업 지시]\n{sample}"
    else:
        assembled_child_user_prompt = sample

    child_preview = {
        "childPromptTemplate": child_tpl,
        "injectChildTemplate": inject_enabled,
        "sampleTask": sample,
        "assembledChildUserPrompt": assembled_child_user_prompt,
    }

    return {
        "ok": True,
        "id": clean_id,
        "targetType": "agent",
        "category": "agent",
        "name": f"{cfg.get('name')} 지침",
        "emoji": cfg.get("emoji") or "🤖",
        "color": cfg.get("color") or "#3b82f6",
        "description": cfg.get("roleDescription") or "에이전트 전용 시스템 지침",
        "injectScope": f"{cfg.get('name')} 방 대화 및 세션 실행 시 자동 주입",
        "isCustomized": has_custom,
        "isBuiltin": is_builtin,
        "canDelete": not is_builtin,
        "defaultContent": default_content,
        "currentContent": current_content,
        "charCount": len(current_content),
        "lineCount": len(current_content.splitlines()) if current_content else 0,
        "assembledSystemPrompt": assembled,
        "assembledCharCount": len(assembled),
        "delegationMode": cfg.get("delegationMode") or "pure_orchestrator",
        "canSpawnChildren": bool(cfg.get("canSpawnChildren", True)),
        "layers": layers,
        "childPreview": child_preview,
    }


def save_prompt_layer(
    target_id: str,
    content: str,
    *,
    child_prompt: str | None = None,
    inject_child: bool | None = None,
) -> dict[str, Any]:
    """프롬프트 레이어(공통/채널/에이전트)의 시스템 프롬프트를 저장하고 런타임에 즉시 반영한다."""
    clean_id = str(target_id or "").strip()
    clean_content = str(content or "").strip()

    if clean_id in GLOBAL_INSTRUCTION_TARGETS:
        default_content = _read_repo_instruction(clean_id)
        if clean_content == default_content:
            _delete_custom_instruction(clean_id)
        else:
            _write_custom_instruction(clean_id, clean_content)
        return get_prompt_layer_detail(clean_id)

    # 에이전트 지침인 경우
    cfg = get_agent_config(clean_id)
    if not cfg:
        defaults_map = _builtin_defaults()
        if clean_id in defaults_map:
            cfg = copy.deepcopy(defaults_map[clean_id])
        else:
            raise ValueError(f"에이전트를 찾을 수 없습니다: {clean_id}")

    payload: dict[str, Any] = {
        "id": clean_id,
        "systemPrompt": clean_content,
    }
    if child_prompt is not None:
        payload["childPromptTemplate"] = str(child_prompt).strip()
    if inject_child is not None:
        payload["injectChildTemplate"] = bool(inject_child)

    upsert_agent_config(payload)
    return get_prompt_layer_detail(clean_id)


def reset_prompt_layer(target_id: str) -> dict[str, Any]:
    """프롬프트 레이어를 초기 리포지토리 기본값으로 복원한다."""
    clean_id = str(target_id or "").strip()
    if clean_id in GLOBAL_INSTRUCTION_TARGETS:
        _delete_custom_instruction(clean_id)
        return get_prompt_layer_detail(clean_id)

    if clean_id in BUILTIN_AGENT_IDS:
        reset_builtin_agent_config(clean_id)
        return get_prompt_layer_detail(clean_id)

    # 커스텀 에이전트의 경우 systemPrompt 비우기
    upsert_agent_config({"id": clean_id, "systemPrompt": ""})
    return get_prompt_layer_detail(clean_id)
