"""bypass_summary — 하위 에이전트 바이패스 응답을 백그라운드에서 핵심 결과 위주로 요약하는 모듈."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import urllib.request
from typing import Any, Awaitable, Callable

from bot.web.turn_title import _build_ssl_context, resolve_gemini_api_key

logger = logging.getLogger("osh-bot.bypass_summary")

_DEFAULT_MODEL = "gemini-3.8-flash"
_MIN_LINES_TO_SUMMARIZE = 4
_MIN_CHARS_TO_SUMMARIZE = 260
_MAX_INPUT_CHARS = 12000

_SYSTEM_PROMPT = (
    "당신은 소프트웨어/개인비서 하위 에이전트 작업 결과 요약기입니다. "
    "하위 에이전트의 원문 응답에서 인사말, 진행 과정 중계('~요청했습니다', '~확인하겠습니다', '~기다리는 중입니다'), "
    "불필요한 서론/마무리를 모두 제거하고 **최종 결과, 핵심 결론, 변경된 파일/항목, 검증(테스트) 결과**만 "
    "간결한 한국어 마크다운으로 정리하세요.\n"
    "- 핵심 결론 1문장 + 필요 시 핵심 불릿(1~5개) 형식으로 작성하세요.\n"
    "- 수치, 파일명, 상태(성공/실패/건수) 등 구체적 사실은 누락하지 마세요.\n"
    "- 원문이 이미 짧거나 단순하면 불필요하게 늘리지 마세요."
)


def should_summarize_bypass_text(text: str | None, *, is_success: bool = True) -> bool:
    """원문이 백그라운드 요약이 필요한 길이/줄 수인지 판별한다."""
    if not is_success:
        return False
    clean = (text or "").strip()
    if not clean:
        return False
    non_empty_lines = [line for line in clean.splitlines() if line.strip()]
    return len(non_empty_lines) > _MIN_LINES_TO_SUMMARIZE or len(clean) > _MIN_CHARS_TO_SUMMARIZE


def _truncate_input(text: str) -> str:
    """과도하게 긴 원문은 앞/뒤 핵심을 보존해 입력 토큰을 제한한다."""
    clean = (text or "").strip()
    if len(clean) <= _MAX_INPUT_CHARS:
        return clean
    head = clean[:8000].rstrip()
    tail = clean[-3500:].lstrip()
    return f"{head}\n\n...(중간 생략)...\n\n{tail}"


def summarize_bypass_result_sync(
    result_text: str,
    *,
    room_title: str = "",
    model: str = _DEFAULT_MODEL,
    api_key: str | None = None,
) -> str | None:
    """독립 Gemini API를 동기 호출해 바이패스 응답의 핵심 결과를 요약한다."""
    key = api_key or resolve_gemini_api_key()
    if not key:
        return None
    clean = (result_text or "").strip()
    if not clean:
        return None

    user_prompt = _truncate_input(clean)
    if room_title:
        user_prompt = f"[하위 작업: {room_title}]\n\n{user_prompt}"

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 512,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_build_ssl_context(), timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        if not candidates:
            return None
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        summary = "".join(str(p.get("text") or "") for p in parts if not p.get("thought")).strip()
        return summary or None
    except Exception as exc:
        logger.debug("[bypass_summary] Gemini 요약 실패: %s", exc)
        return None


def _attach_summary_to_steps(steps: list[dict[str, Any]], summary_text: str) -> list[dict[str, Any]]:
    """steps 리스트 내 subagent_bypass 스텝에 summaryText를 기록한 새 리스트를 반환한다."""
    updated = copy.deepcopy(steps) if isinstance(steps, list) else []
    now_ts = time.time()
    for step in updated:
        if isinstance(step, dict) and (step.get("kind") == "subagent_bypass" or step.get("tool") == "bypass"):
            step["summaryText"] = summary_text
            step["summarizedAt"] = now_ts
            return updated
    updated.insert(0, {
        "kind": "subagent_bypass",
        "tool": "bypass",
        "summaryText": summary_text,
        "summarizedAt": now_ts,
    })
    return updated


def schedule_bypass_summary_update(
    *,
    room_id: str,
    msg_id: int | None,
    task_id: str | None,
    child_room_id: str,
    room_title: str,
    result_text: str,
    steps: list[dict[str, Any]],
    is_success: bool,
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None,
) -> None:
    """바이패스 응답 발송 후 백그라운드에서 핵심 요약 생성·DB 반영·WS 푸시를 수행한다."""
    if not room_id or not chat_db_mod or not hasattr(chat_db_mod, "update_message"):
        return
    if not isinstance(msg_id, int) or isinstance(msg_id, bool) or msg_id <= 0:
        return
    if not should_summarize_bypass_text(result_text, is_success=is_success):
        return

    async def _run() -> None:
        try:
            summary = await asyncio.to_thread(
                summarize_bypass_result_sync,
                result_text,
                room_title=room_title,
            )
            if not summary:
                return

            base_steps = steps
            if hasattr(chat_db_mod, "get_message"):
                try:
                    existing_msg = chat_db_mod.get_message(msg_id)
                    if isinstance(existing_msg, dict) and isinstance(existing_msg.get("steps"), list):
                        base_steps = existing_msg["steps"]
                except Exception:
                    pass

            updated_steps = _attach_summary_to_steps(base_steps, summary)
            chat_db_mod.update_message(
                msg_id,
                steps=updated_steps,
                update_preview=False,
            )
            if broadcast_fn:
                await broadcast_fn({
                    "type": "subagent_bypass_summary",
                    "roomId": room_id,
                    "msgId": msg_id,
                    "taskId": task_id,
                    "bypassedFromRoomId": child_room_id,
                    "summaryText": summary,
                    "steps": updated_steps,
                })
        except Exception as exc:
            logger.debug("[bypass_summary] 백그라운드 요약 갱신 오류 (msg=%s): %s", msg_id, exc)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        pass
