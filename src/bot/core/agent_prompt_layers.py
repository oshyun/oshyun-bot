"""agent_prompt_layers — 하위 위임 프롬프트 조립·미리보기 및 투명 시스템 프롬프트 레이어 CRUD 모듈."""

from __future__ import annotations

import copy
import os
from typing import Any

from bot.core.agent_defaults import (
    BUILTIN_AGENT_IDS,
    CORE_ORCHESTRATOR_ROOM_ID,
    _BUILTIN_REPO_MODE_MAP,
    _builtin_defaults,
    _lock,
    _normalize_agent_record,
    _read_repo_instruction,
    _sanitize_agent_id,
)
from bot.core.agent_instructions import (
    build_agent_runtime_instruction,
    build_dynamic_routing_section,
    get_descendant_experts,
)
from bot.core.agent_store import (
    _load_all_unlocked,
    get_agent_config,
    list_agent_configs,
    reset_builtin_agent_config,
    upsert_agent_config,
)
from bot.core.paths import CUSTOM_INSTRUCTIONS_DIR, INSTRUCTIONS_DIR, WORKDIR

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
    child_effort = str(cfg.get("childEffort") or cfg.get("effort") or "medium").strip()

    sample = str(sample_task or "").strip() or "예시: 최근 데이터 확인 및 요약 보고서를 작성해줘."
    assembled_child_message = f"{child_tpl}\n\n[작업 지시]\n{sample}" if (inject_enabled and child_tpl) else sample

    model_cli_flag = f"--model {child_model} " if child_model else ""
    spawn_cmd_preview = (
        f'session-ctl spawn "<작업제목>" "<작업지시>" --parent {cfg["id"]} {model_cli_flag}--effort {child_effort}'
        if can_spawn
        else "(하위 스폰 비활성화됨 · direct 모드)"
    )
    add_dirs = cfg.get("addDirs") or []
    add_dirs_flags = "".join(f' --add-dir {d}' for d in add_dirs)
    agy_child_cli_preview = (
        f'agy -p "<조립된_하위_프롬프트>" {model_cli_flag}--effort {child_effort} '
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

    if clean_id in GLOBAL_INSTRUCTION_TARGETS:
        meta = GLOBAL_INSTRUCTION_TARGETS[clean_id]
        default_content = _read_repo_instruction(clean_id)
        custom_content = _read_custom_instruction(clean_id)
        has_custom = bool(custom_content and custom_content != default_content)
        current_content = custom_content if has_custom else default_content

        if clean_id == "common":
            layers = [{
                "layer": 1,
                "title": "공통 시스템 지침 (Common)",
                "description": "모든 에이전트/모드 공통 행동 원칙",
                "content": current_content,
                "charCount": len(current_content),
            }]
            assembled = current_content
        else:
            layers = [
                {
                    "layer": 1,
                    "title": "공통 상속 지침 (Common)",
                    "description": "최상위 공통 시스템 원칙",
                    "content": common_active,
                    "charCount": len(common_active),
                },
                {
                    "layer": 2,
                    "title": f"{meta['name']} (Mode Specific)",
                    "description": meta["description"],
                    "content": current_content,
                    "charCount": len(current_content),
                },
            ]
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
    assembled_child_user_prompt = f"{child_tpl}\n\n[작업 지시]\n{sample}" if (inject_enabled and child_tpl) else sample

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
        "childPreview": {
            "childPromptTemplate": child_tpl,
            "injectChildTemplate": inject_enabled,
            "sampleTask": sample,
            "assembledChildUserPrompt": assembled_child_user_prompt,
        },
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

    upsert_agent_config({"id": clean_id, "systemPrompt": ""})
    return get_prompt_layer_detail(clean_id)
