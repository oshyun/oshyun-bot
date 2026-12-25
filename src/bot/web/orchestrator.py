"""web_orchestrator — 총괄 에이전트(Core Orchestrator) 및 하위 도메인 모듈 통합 Facade.

실제 구현은 책임별 5개 모듈로 분리되어 있으며, 이 모듈은 기존 `from bot.web.orchestrator import ...`
및 테스트의 `mock.patch("bot.web.orchestrator.X")` 하위호환을 보장하는 얇은 Facade 역할을 한다:
- `bot.web.orchestrator_state`: 핵심 상수, 슈퍼바이저 호스트, 방 수명주기·초기화, 상태 기록
- `bot.web.orchestrator_similarity`: 주제 유사도 계산 및 대상 방 해결
- `bot.web.orchestrator_api`: 세션/요약/그래프/태스크/메모리/스킬/보고·콜백 API
- `bot.web.orchestrator_dispatch`: 디스패치(spawn/send/delegate) 파이프라인 및 위임 추출
- `bot.web.orchestrator_agents`: 에이전트 및 프롬프트 레이어 CRUD API
"""

from __future__ import annotations

# ── 테스트 patch 대상 심볼(관통 patch 를 위해 이 모듈에 존재해야 함) ──
import bot.core.agent_configs as agent_configs  # noqa: F401
import bot.core.chat_db as chat_db  # noqa: F401
import bot.master.master_memory as master_memory  # noqa: F401
import bot.master.master_tasks as master_tasks  # noqa: F401
from bot.core.bot_logger import vault_log  # noqa: F401
from bot.core.module_facade import install_facade
from bot.core.paths import MASTER_STATE_FILE, WORKDIR  # noqa: F401
from bot.engine.agent_engine import clear_session, get_session  # noqa: F401
from bot.master.master_supervisor import MASTER_PATROL_CHANNEL, build_graph as build_master_graph  # noqa: F401
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor  # noqa: F401

# ── 도메인별 하위 모듈 심볼 재-익스포트 ──
from bot.web.orchestrator_state import (  # noqa: F401
    AGY_BRAIN_DIR,
    CORE_ORCHESTRATOR_ROOM_ID,
    CORE_ORCHESTRATOR_TITLE,
    EXPERT_CODING_ROOM_ID,
    EXPERT_CODING_TITLE,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_VAULT_TITLE,
    ORCHESTRATOR_ROOM_IDS,
    _WebServerSupervisorHost,
    _all_orchestrator_room_ids,
    _bg_skill_tasks,
    _format_updated_at,
    _get_master_state_file,
    _is_orchestrator_room_id,
    _is_room_currently_running,
    _master_state_lock,
    _record_master_state_event,
    ensure_core_orchestrator_room,
    ensure_orchestrator_room,
    reset_core_orchestrator_state,
)
from bot.web.orchestrator_similarity import (  # noqa: F401
    _GENERIC_SINGLE_TOKENS,
    _KO_MULTI_SUFFIXES,
    _SIMILAR_ROOM_THRESHOLD,
    _TOPIC_STOPWORDS,
    _collect_orchestrator_candidate_rooms,
    _compute_set_similarity,
    _extract_char_bigrams,
    _extract_ordered_tokens,
    _find_similar_orchestrator_room,
    _load_room_summaries_map,
    _resolve_orchestrator_target_room,
    _score_query_history_similarity,
    _score_room_similarity,
    _strip_ko_suffix,
)
from bot.web.orchestrator_api import (  # noqa: F401
    _inspect_agy_brain,
    handle_orchestrator_archive_session,
    handle_orchestrator_graph,
    handle_orchestrator_memory_get,
    handle_orchestrator_memory_post,
    handle_orchestrator_notify,
    handle_orchestrator_patrol_trigger,
    handle_orchestrator_read,
    handle_orchestrator_reset,
    handle_orchestrator_room_mark_read,
    handle_orchestrator_sessions,
    handle_orchestrator_skill_post,
    handle_orchestrator_summaries,
    handle_orchestrator_summary_update,
    handle_orchestrator_task_update,
    handle_orchestrator_tasks,
    handle_task_events_callback,
)
from bot.web.orchestrator_delegation import (  # noqa: F401
    classify_turn_notification,
    extract_delegated_subagents,
)
from bot.web.orchestrator_dispatch import (  # noqa: F401
    _bind_existing_room_for_dispatch,
    _collect_parent_spawn_candidates,
    _merge_room_titles,
    _resolve_spawn_room_and_container,
    handle_orchestrator_dispatch,
    handle_orchestrator_fanout,
)
from bot.web.orchestrator_agents import (  # noqa: F401
    handle_orchestrator_agent_delete,
    handle_orchestrator_agent_preview,
    handle_orchestrator_agent_upsert,
    handle_orchestrator_agents_get,
    handle_prompt_detail,
    handle_prompt_reset,
    handle_prompt_save,
    handle_prompts_list,
)

_ORCHESTRATOR_SUBMODULES = (
    "bot.web.orchestrator_state",
    "bot.web.orchestrator_similarity",
    "bot.web.orchestrator_api",
    "bot.web.orchestrator_delegation",
    "bot.web.orchestrator_dispatch",
    "bot.web.orchestrator_agents",
)

install_facade(__name__, _ORCHESTRATOR_SUBMODULES, extra_targets=("bot.web.server",))
