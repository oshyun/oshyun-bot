"""통합 SQLite 대화 데이터베이스 모듈 (chat_db.py) 통합 Facade.

실제 구현은 책임별 3개 모듈로 분리되어 있으며, 이 모듈은 기존 `import bot.core.chat_db`
및 테스트의 `patch("bot.core.chat_db.CHAT_DB_FILE", ...)` 하위호환을 보장하는 얇은 Facade 역할을 한다:
- `bot.core.chat_db_schema`: SQLite 커넥션, 스키마 초기화·마이그레이션, 중복 정리, 행 정규화 유틸
- `bot.core.chat_db_rooms`: 대화방 CRUD, 상태 동기화, 아카이브·일괄 정리
- `bot.core.chat_db_messages`: 메시지 및 턴/주제 컨테이너 CRUD
"""

from __future__ import annotations

from bot.core.module_facade import install_facade

from bot.core.chat_db_schema import (  # noqa: F401
    CHAT_DB_FILE,
    CHAT_ROOMS_FILE,
    CHATS_DIR,
    CORE_ORCHESTRATOR_ROOM_ID,
    EXPERT_CODING_ROOM_ID,
    EXPERT_GENERAL_ROOM_ID,
    EXPERT_VAULT_ROOM_ID,
    HIDDEN_ROOMS_FILE,
    PROTECTED_ROOM_IDS,
    STATE_DIR,
    _SUB_AGENT_REPORT_PREFIXES,
    _UNSET,
    _is_protected_room_id,
    _normalize_room_dict_payload,
    _normalize_room_rows,
    _parse_json_meta,
    _parse_timestamp,
    _resolve_message_role,
    _row_to_room_dict,
    _serialize_add_dirs,
    _serialize_json_meta,
    cleanup_duplicate_rooms,
    get_connection,
    init_db,
    is_valid_session_id,
    logger,
    migrate_legacy_files_if_needed,
    sanitize_session_id,
)
from bot.core.chat_db_rooms import (  # noqa: F401
    _ROOM_SELECT_COLS,
    _extract_match_snippet,
    _filter_unprotected_targets,
    archive_room,
    archive_rooms_bulk,
    archive_stale_rooms,
    cleanup_stale_running_rooms,
    cleanup_stale_slot_messages,
    delete_room,
    delete_rooms_bulk,
    find_unhydrated_slot_msg,
    get_or_create_room,
    get_room,
    get_rooms,
    search_rooms,
    update_room,
    update_room_status,
)
from bot.core.chat_db_messages import (  # noqa: F401
    _clean_response_summary,
    _load_turn_titles_map,
    _recompute_room_after_message_delete,
    _row_to_message_dict,
    add_message,
    assign_container,
    clear_room_messages,
    delete_message,
    delete_messages,
    get_container_messages,
    get_message,
    get_messages,
    get_messages_page,
    get_recent_messages,
    get_room_lazy_history,
    list_containers,
    list_expert_containers,
    list_turn_groups,
    reassign_messages_group,
    set_turn_title,
    update_message,
    upsert_container,
)

_CHAT_DB_SUBMODULES = (
    "bot.core.chat_db_schema",
    "bot.core.chat_db_rooms",
    "bot.core.chat_db_messages",
    "bot.core.chat_db_containers",
)

install_facade(__name__, _CHAT_DB_SUBMODULES)
