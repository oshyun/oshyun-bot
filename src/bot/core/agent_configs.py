"""agent_configs — 에이전트 설정·지침·프롬프트 레이어 통합 Facade.

실제 구현은 책임별 4개 하위 모듈로 분리되어 있으며, 이 모듈은 기존
`from bot.core.agent_configs import ...` 및 `mock.patch("bot.core.agent_configs.X")`
하위호환을 보장하는 얇은 Facade 역할을 한다:
- `bot.core.agent_defaults`: 상수, 내장 기본값, ID/경로/순환 검증 및 레코드 정규화
- `bot.core.agent_instructions`: 계층 라우팅 맵, 런타임 지침(AGENTS.md) 조립 및 동기화
- `bot.core.agent_store`: JSON 영속화, 락 기반 CRUD/조회 및 모델 해석
- `bot.core.agent_prompt_layers`: 하위 위임 프롬프트 조립·미리보기 및 투명 프롬프트 레이어 CRUD
"""

from __future__ import annotations

from bot.core.module_facade import install_facade
from bot.core.paths import (  # noqa: F401
    AGENT_CONFIGS_FILE,
    CODEDIR,
    CUSTOM_INSTRUCTIONS_DIR,
    INSTRUCTIONS_DIR,
    ROOT_DIR,
    RUNTIME_INSTRUCTIONS_DIR,
    WORKDIR,
)

from bot.core.agent_defaults import (  # noqa: F401
    BUILTIN_AGENT_IDS,
    CONFIG_SCHEMA_VERSION,
    CORE_ORCHESTRATOR_ROOM_ID,
    DELEGATION_MODES,
    EXPERT_CODING_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    _BUILTIN_REPO_MODE_MAP,
    _LEGACY_MODEL_ALIASES,
    _STALE_PROMPT_MARKERS,
    _builtin_defaults,
    _has_parent_cycle,
    _lock,
    _needs_stale_prompt_refresh,
    _normalize_agent_record,
    _read_repo_instruction,
    _resolve_workdir_path,
    _sanitize_agent_id,
    sanitize_add_dirs,
)
from bot.core.agent_instructions import (  # noqa: F401
    _sync_runtime_instruction_file,
    build_agent_runtime_instruction,
    build_custom_agent_instruction,
    build_dynamic_routing_section,
    ensure_cosmetics_agent_directory,
    get_descendant_experts,
    is_ancestor_agent,
)
from bot.core.agent_store import (  # noqa: F401
    _load_all_unlocked,
    _save_all_unlocked,
    delete_custom_agent_config,
    get_agent_add_dirs,
    get_agent_config,
    get_agent_instruction_content,
    get_agent_workdir,
    get_effective_agent_system_prompt,
    get_orchestrator_room_ids,
    get_runtime_instruction_dir,
    is_orchestrator_room,
    list_agent_configs,
    reset_builtin_agent_config,
    resolve_agent_model,
    upsert_agent_config,
)
from bot.core.agent_prompt_layers import (  # noqa: F401
    GLOBAL_INSTRUCTION_TARGETS,
    _delete_custom_instruction,
    _read_custom_instruction,
    _write_custom_instruction,
    build_agent_prompt_preview,
    compose_child_dispatch_prompt,
    get_prompt_layer_detail,
    list_all_prompt_layers,
    reset_prompt_layer,
    save_prompt_layer,
)

_AGENT_CONFIG_SUBMODULES = (
    "bot.core.agent_defaults",
    "bot.core.agent_instructions",
    "bot.core.agent_store",
    "bot.core.agent_prompt_layers",
)

install_facade(__name__, _AGENT_CONFIG_SUBMODULES)
