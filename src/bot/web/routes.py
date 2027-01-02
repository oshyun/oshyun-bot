"""web_routes — aiohttp REST API 및 WebSocket 라우트 테이블 등록 모듈."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from bot.web.app_update import register_app_update_routes
from bot.web.fcm import register_fcm_routes
from bot.web.prompt_suggestions import register_prompt_suggestions_routes
from bot.web.push import register_push_routes
from bot.web.skills_api import register_skills_routes
from bot.web.widget import register_widget_routes


def register_api_routes(web_app: web.Application, handlers: Any) -> None:
    """인증·상태·대화방·오케스트레이터·자동화·볼트·구글·WebPush 라우트를 등록한다.

    `handlers` 는 `bot.web.server` 모듈 객체(또는 동일 심볼을 제공하는 객체)로,
    테스트에서 `patch("bot.web.server.handle_...")` 로 패치한 핸들러도 그대로 바인딩된다.
    """
    r = web_app.router
    h = handlers

    # 보안 게이트웨이 인증 엔드포인트
    r.add_get("/login", h.handle_login_page)
    r.add_post("/login", h.handle_login_submit)
    r.add_post("/logout", h.handle_logout)

    # 시스템 상태·설정·음성·WebSocket
    r.add_get("/api/status", h.handle_status)
    r.add_get("/api/usage", h.handle_usage)
    r.add_post("/api/settings", h.handle_settings)
    r.add_post("/api/client-errors", h.handle_client_errors)
    r.add_get("/api/tts", h.handle_tts)
    r.add_post("/api/tts", h.handle_tts)
    r.add_get("/ws", h.handle_websocket)
    r.add_get("/api/stream/events", h.handle_stream_sse)
    r.add_get("/api/chat/rooms/{room_id}/stream", h.handle_stream_sse)

    # 세션/대화방/메시지 수명주기 및 조회
    r.add_post("/api/session/delete", h.handle_api_delete_session)
    r.add_post("/api/session/batch-delete", h.handle_api_delete_session)
    r.add_post("/api/session/batch-archive", h.handle_batch_archive_chat_rooms)
    r.add_post("/api/chat/rooms/batch-archive", h.handle_batch_archive_chat_rooms)
    r.add_post("/api/chat/rooms/archive-stale", h.handle_archive_stale_chat_rooms)
    r.add_post("/api/chat/room/rename", h.handle_api_rename_room)
    r.add_post("/api/chat/room/settings", h.handle_api_room_settings)
    r.add_post("/api/chat/room/container", h.handle_api_room_container)
    r.add_post("/api/chat/room/cancel", h.handle_api_cancel_room)
    r.add_post("/api/chat/rooms/{room_id}/cancel", h.handle_api_cancel_room)
    r.add_post("/api/chat/message/delete", h.handle_api_delete_message)
    r.add_post("/api/chat/turn/delete", h.handle_api_delete_message)
    r.add_get("/api/chat/rooms", h.handle_chat_rooms)
    r.add_get("/api/chat/rooms/search", h.handle_search_chat_rooms)
    r.add_post("/api/chat/rooms/archive", h.handle_archive_chat_room)
    r.add_post("/api/chat/rooms/{room_id}/archive", h.handle_archive_chat_room)
    r.add_get("/api/chat/rooms/backup", h.handle_chat_rooms_backup)
    r.add_post("/api/chat/rooms/backup", h.handle_chat_rooms_backup_save)
    r.add_get("/api/chat/history", h.handle_chat_history)
    r.add_get("/api/chat/container-messages", h.handle_chat_container_messages)

    # 첨부파일
    r.add_get("/api/attachments/{filename}", h.handle_get_attachment)
    r.add_post("/api/upload", h.handle_api_upload)
    r.add_post("/api/attachments/upload", h.handle_api_upload)

    # 시스템 프롬프트 및 인스트럭션 투명 조회/수정/복원
    r.add_get("/api/prompts", h.handle_prompts_list)
    r.add_get("/api/prompts/detail", h.handle_prompt_detail)
    r.add_post("/api/prompts/save", h.handle_prompt_save)
    r.add_post("/api/prompts/reset", h.handle_prompt_reset)
    register_prompt_suggestions_routes(web_app)
    register_skills_routes(web_app)

    # 총괄 에이전트 (Core Orchestrator) 모니터 REST API
    r.add_get("/api/orchestrator/agents", h.handle_orchestrator_agents_get)
    r.add_post("/api/orchestrator/agents", h.handle_orchestrator_agent_upsert)
    r.add_post("/api/orchestrator/agents/delete", h.handle_orchestrator_agent_delete)
    r.add_delete("/api/orchestrator/agents/{agent_id}", h.handle_orchestrator_agent_delete)
    r.add_get("/api/orchestrator/agents/preview", h.handle_orchestrator_agent_preview)
    r.add_post("/api/orchestrator/agents/preview", h.handle_orchestrator_agent_preview)
    r.add_get("/api/orchestrator/sessions", h.handle_orchestrator_sessions)
    r.add_get("/api/orchestrator/summaries", h.handle_orchestrator_summaries)
    r.add_get("/api/orchestrator/session/read", h.handle_orchestrator_read)
    r.add_post("/api/orchestrator/session/summary", h.handle_orchestrator_summary_update)
    r.add_post("/api/orchestrator/dispatch", h.handle_orchestrator_dispatch)
    r.add_post("/api/orchestrator/fanout", h.handle_orchestrator_fanout)
    r.add_post("/api/orchestrator/notify", h.handle_orchestrator_notify)
    r.add_get("/api/orchestrator/graph", h.handle_orchestrator_graph)
    r.add_get("/api/orchestrator/memory", h.handle_orchestrator_memory_get)
    r.add_post("/api/orchestrator/memory", h.handle_orchestrator_memory_post)
    r.add_post("/api/orchestrator/skill", h.handle_orchestrator_skill_post)
    r.add_post("/api/orchestrator/reset", h.handle_orchestrator_reset)
    r.add_get("/api/orchestrator/tasks", h.handle_orchestrator_tasks)
    r.add_post("/api/orchestrator/task/update", h.handle_orchestrator_task_update)
    r.add_post("/api/orchestrator/room/mark-read", h.handle_orchestrator_room_mark_read)
    r.add_post("/api/orchestrator/patrol/trigger", h.handle_orchestrator_patrol_trigger)
    r.add_post("/api/orchestrator/session/archive", h.handle_orchestrator_archive_session)
    r.add_post("/api/orchestrator/containers/classify", h.handle_api_containers_classify)
    r.add_post("/v1/callbacks/task-events", h.handle_task_events_callback)
    r.add_post("/api/orchestrator/task-events", h.handle_task_events_callback)

    # 정기 작업(Schedules) 및 토큰 버닝(Token Burn) 자동화 API
    r.add_get("/api/schedules", h.handle_schedules_list)
    r.add_post("/api/schedules", h.handle_schedules_create)
    r.add_patch("/api/schedules/{id}", h.handle_schedules_update)
    r.add_put("/api/schedules/{id}", h.handle_schedules_update)
    r.add_delete("/api/schedules/{id}", h.handle_schedules_delete)
    r.add_post("/api/schedules/{id}/run", h.handle_schedules_run)
    r.add_get("/api/burn/status", h.handle_burn_status)
    r.add_post("/api/burn/todo", h.handle_burn_todo_create)
    r.add_delete("/api/burn/todo/{id}", h.handle_burn_todo_delete)
    r.add_post("/api/burn/run", h.handle_burn_run)

    # 세컨드브레인 볼트 파일 관리 엔드포인트
    r.add_get("/api/vault/tree", h.handle_vault_tree)
    r.add_get("/api/vault/recent", h.handle_vault_recent)
    r.add_get("/api/vault/file", h.handle_vault_get_file)
    r.add_post("/api/vault/file", h.handle_vault_save_file)
    r.add_post("/api/vault/create", h.handle_vault_create_file)

    # Google OAuth2 및 Gmail 연동 API
    r.add_get("/api/google/status", h.handle_google_status)
    r.add_post("/api/google/credentials", h.handle_google_credentials)
    r.add_get("/api/google/auth/url", h.handle_google_auth_url)
    r.add_get("/api/google/auth/callback", h.handle_google_auth_callback)
    r.add_post("/api/google/auth/code", h.handle_google_auth_code)
    r.add_post("/api/google/disconnect", h.handle_google_disconnect)
    r.add_get("/api/gmail/status", h.handle_gmail_status)
    r.add_post("/api/gmail/sync", h.handle_gmail_sync)
    r.add_post("/api/gmail/trash", h.handle_gmail_trash)
    r.add_post("/api/schedules/ensure-gmail", h.handle_schedules_ensure_gmail)

    # Web Push (VAPID) 구독 및 테스트 API
    register_push_routes(web_app)
    # Android FCM (HTTP v1) 토큰 등록·발송 및 인라인 빠른 답장 API
    register_fcm_routes(web_app)
    # Android OTA 자동 업데이트 메타데이터·다운로드·알림 API
    register_app_update_routes(web_app)
    # Android 홈 화면 위젯 API
    register_widget_routes(web_app)
