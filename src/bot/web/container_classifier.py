"""container_classifier — AI(Gemini Flash) 기반 대화 턴·전문가 채팅방 컨테이너 분류 통합 Facade.

실제 구현은 책임별 3개 하위 모듈로 분리되어 있으며, 이 모듈은 기존
`from bot.web.container_classifier import ...` 및 `mock.patch("bot.web.container_classifier.X")`
하위호환을 보장하는 얇은 Facade 역할을 한다:
- `bot.web.container_llm`: Gemini Flash JSON 클라이언트, ID 생성, 락 유틸
- `bot.web.container_turn`: 타임라인 턴 컨테이너(`group_id`) 분류 및 지연 병합
- `bot.web.container_room`: 전문가 하위 채팅방 컨테이너 분류·폴백·주기적 복구 루프
"""

from __future__ import annotations

from bot.core.module_facade import install_facade
from bot.web.turn_title import _DEFAULT_MODEL, _build_ssl_context, _clean_title, resolve_gemini_api_key  # noqa: F401

from bot.web.container_llm import (  # noqa: F401
    _call_gemini_flash_json,
    _extract_json_object,
    _get_owner_lock,
    _owner_locks,
    _safe_confidence,
    logger,
    make_container_id,
)
from bot.web.container_turn import (  # noqa: F401
    _INTERROGATIVE_HINTS,
    _TURN_ATTACH_CONFIDENCE_MIN,
    _TURN_SPLIT_CONFIDENCE_MIN,
    _TURN_SYSTEM_PROMPT,
    classify_turn_container_sync,
    is_short_continuation_text,
    schedule_turn_container_classification,
    should_skip_turn_classification,
)
from bot.web.container_room import (  # noqa: F401
    _RECONCILE_FAILURE_COOLDOWN_SEC,
    _RECONCILE_MAX_FAILURES,
    _ROOM_CONTAINER_CONFIDENCE_MIN,
    _ROOM_REUSE_CONFIDENCE_MIN,
    _ROOM_SYSTEM_PROMPT,
    _build_parent_question_context,
    _get_reconcile_lock,
    _parse_msg_ts,
    _reconcile_failures,
    _reconcile_lock,
    classify_and_assign_room_container,
    classify_room_container_sync,
    fallback_room_container,
    reconcile_unclassified_rooms_once,
    run_container_reconcile_loop,
    schedule_room_container_classification,
)

_CONTAINER_SUBMODULES = (
    "bot.web.container_llm",
    "bot.web.container_turn",
    "bot.web.container_room",
)

install_facade(__name__, _CONTAINER_SUBMODULES)
