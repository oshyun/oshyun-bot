"""agent_store — 에이전트 설정 JSON 영속화 및 CRUD/조회 모듈."""

from __future__ import annotations

import copy
import os
import re
import time
import uuid
from typing import Any

from bot.core.agent_defaults import (
    BUILTIN_AGENT_IDS,
    CONFIG_SCHEMA_VERSION,
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
    _LEGACY_MODEL_ALIASES,
    _builtin_defaults,
    _lock,
    _needs_stale_prompt_refresh,
    _normalize_agent_record,
    _sanitize_agent_id,
)
from bot.core.agent_instructions import (
    _sync_runtime_instruction_file,
    build_agent_runtime_instruction,
)
from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import AGENT_CONFIGS_FILE, CODEDIR, INSTRUCTIONS_DIR, RUNTIME_INSTRUCTIONS_DIR, WORKDIR


def _load_all_unlocked() -> dict[str, dict[str, Any]]:
    defaults_map = _builtin_defaults()
    stored = read_json(AGENT_CONFIGS_FILE, {}, expect_type=dict)
    raw_agents = stored.get("agents") if isinstance(stored.get("agents"), dict) else {}
    stored_version = int(stored.get("version") or 1) if isinstance(stored, dict) else 1
    has_persisted_agents = bool(raw_agents)
    migrated = False

    agents: dict[str, dict[str, Any]] = {}
    raw_core = copy.deepcopy(raw_agents.get(CORE_ORCHESTRATOR_ROOM_ID)) if isinstance(raw_agents.get(CORE_ORCHESTRATOR_ROOM_ID), dict) else {}
    if has_persisted_agents and raw_core:
        if _needs_stale_prompt_refresh(str(raw_core.get("systemPrompt") or "")):
            raw_core["systemPrompt"] = defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["systemPrompt"]
            migrated = True
        if _needs_stale_prompt_refresh(str(raw_core.get("childPromptTemplate") or "")):
            raw_core["childPromptTemplate"] = defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["childPromptTemplate"]
            migrated = True
        old_orch_dir = os.path.join(INSTRUCTIONS_DIR, "orchestrator")
        if str(raw_core.get("workdir") or "").strip() in (WORKDIR, old_orch_dir) and os.path.isdir(defaults_map[CORE_ORCHESTRATOR_ROOM_ID]["workdir"]):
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
        if _needs_stale_prompt_refresh(str(raw_rec.get("childPromptTemplate") or "")):
            raw_rec["childPromptTemplate"] = defaults_map[b_id]["childPromptTemplate"]
            migrated = True
        if b_id == EXPERT_CODING_ROOM_ID and str(raw_rec.get("workdir") or "").strip() in (CODEDIR, WORKDIR):
            raw_rec["workdir"] = defaults_map[b_id]["workdir"]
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
        for raw_rec in raw_agents.values():
            if not isinstance(raw_rec, dict):
                continue
            if "delegationMode" not in raw_rec or "canSpawnChildren" not in raw_rec:
                migrated = True
                break
            m = str(raw_rec.get("model") or "").strip()
            cm = str(raw_rec.get("childModel") or "").strip()
            if (
                m in _LEGACY_MODEL_ALIASES
                or cm in _LEGACY_MODEL_ALIASES
                or "hydrogen" in m.lower()
                or "hydrogen" in cm.lower()
            ):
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
    """에이전트 설정의 모델 정책을 평가하여 최종 실행 모델을 반환한다."""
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
            fallback = "gemini-helium"

    if not cfg:
        return fallback

    m = (cfg.get("childModel") or cfg.get("model")) if for_child else cfg.get("model")
    clean_m = str(m).strip() if (m and str(m).strip()) else None
    return clean_m or fallback


def get_effective_agent_system_prompt(agent_id: str) -> str:
    """특정 에이전트의 실효 시스템 지침 텍스트를 일원화된 빌더로 반환한다."""
    with _lock:
        agents_map = _load_all_unlocked()
    clean = str(agent_id or "").strip()
    cfg = agents_map.get(clean)
    if not cfg:
        return ""
    return build_agent_runtime_instruction(cfg, agents_map=agents_map)


def get_agent_instruction_content(agent_id: str) -> str | None:
    """특정 에이전트의 최종 지침 본문(통합 런타임 AGENTS.md 텍스트)을 반환한다."""
    res = get_effective_agent_system_prompt(agent_id)
    return res if res else None


def get_runtime_instruction_dir(agent_id: str) -> str | None:
    """특정 에이전트의 런타임 지침 디렉토리를 동기화해 반환한다."""
    with _lock:
        agents_map = _load_all_unlocked()
    clean = str(agent_id or "").strip()
    cfg = agents_map.get(clean)
    if not cfg:
        return None
    return _sync_runtime_instruction_file(cfg, agents_map=agents_map)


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
