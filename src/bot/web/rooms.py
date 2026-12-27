"""web_rooms — 대화방 목록(SSOT)·히스토리·세션 수명주기·첨부파일 REST API 통합 Facade.

실제 구현은 책임별 4개 하위 모듈로 분리되어 있으며, 이 모듈은 기존
`from bot.web.rooms import ...` 및 `mock.patch("bot.web.rooms.X")` 하위호환을 보장한다:
- `bot.web.rooms_storage`: 숨김 목록, SQLite 메시지/방 인덱스 병합, 메타데이터 갱신
- `bot.web.rooms_attachments`: 첨부파일 업로드·다운로드 API
- `bot.web.rooms_lifecycle`: 세션/메시지 삭제, 컨텍스트 정리, 아카이브, 취소 API
- `bot.web.rooms_queries`: 대화방 목록/검색/히스토리/컨테이너/설정 조회·변경 API
"""

from __future__ import annotations

# ── 테스트 patch 대상 심볼(관통 patch 를 위해 이 모듈에 존재해야 함) ──
import bot.core.agent_configs as agent_configs  # noqa: F401
import bot.core.chat_db as chat_db  # noqa: F401
import bot.core.paths as paths  # noqa: F401
from bot.core.bot_logger import logger, vault_log  # noqa: F401
from bot.core.module_facade import install_facade
from bot.core.paths import ATTACHED_FILES_DIR, CHATS_DIR, STATE_DIR, child_default_workdir  # noqa: F401
from bot.engine.agent_engine import clear_session, delete_session_files, kill_job  # noqa: F401
from bot.engine.engine_settings import get_effort, get_model  # noqa: F401
from bot.web.runtime_state import _get_mod_attr, get_master_supervisor  # noqa: F401

# ── 도메인별 하위 모듈 심볼 재-익스포트 ──
from bot.web.rooms_storage import (  # noqa: F401
    CORE_ORCHESTRATOR_ROOM_ID,
    CORE_ORCHESTRATOR_TITLE,
    EXPERT_CODING_ROOM_ID,
    EXPERT_CODING_TITLE,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_GENERAL_TITLE,
    EXPERT_VAULT_ROOM_ID,
    EXPERT_VAULT_TITLE,
    HIDDEN_ROOMS_FILE,
    ORCHESTRATOR_ROOM_IDS,
    SLOW_API_THRESHOLD_SECONDS,
    _all_orchestrator_room_ids,
    _append_room_message,
    _attach_delegated_subagents,
    _cluster_raw_rooms,
    _get_hidden_file,
    _get_room_chat_file,
    _is_orchestrator_room_id,
    _load_chat_rooms_index,
    _load_hidden_rooms,
    _load_room_messages,
    _merge_room_cluster,
    _normalize_room_ts,
    _save_chat_rooms_index,
    _save_hidden_room,
    _save_hidden_rooms,
    _update_room_metadata,
)
from bot.web.rooms_attachments import (  # noqa: F401
    handle_api_upload,
    handle_get_attachment,
)
from bot.web.rooms_lifecycle import (  # noqa: F401
    _RE_DELETED_ROOM_ID,
    _RE_DELETED_TASK_ID,
    _collect_memory_agent_scopes,
    _parse_int_list,
    delete_room_messages_and_context,
    handle_api_cancel_room,
    handle_api_delete_message,
    handle_api_delete_session,
    handle_archive_chat_room,
    handle_archive_stale_chat_rooms,
    handle_batch_archive_chat_rooms,
)
from bot.web.rooms_queries import (  # noqa: F401
    _filter_active_live_messages,
    handle_api_containers_classify,
    handle_api_rename_room,
    handle_api_room_container,
    handle_api_room_settings,
    handle_chat_container_messages,
    handle_chat_history,
    handle_chat_rooms,
    handle_chat_rooms_backup,
    handle_chat_rooms_backup_save,
    handle_search_chat_rooms,
)

_ROOMS_SUBMODULES = (
    "bot.web.rooms_storage",
    "bot.web.rooms_attachments",
    "bot.web.rooms_lifecycle",
    "bot.web.rooms_queries",
)

install_facade(__name__, _ROOMS_SUBMODULES, extra_targets=("bot.web.server",))
