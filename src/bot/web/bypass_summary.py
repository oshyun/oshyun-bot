"""bypass_summary — 하위 에이전트 바이패스 응답을 백그라운드에서 핵심 결과 위주로 요약하는 모듈."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import time
import urllib.request
from typing import Any, Awaitable, Callable

from bot.web.turn_title import _build_ssl_context, resolve_gemini_api_key

logger = logging.getLogger("osh-bot.bypass_summary")

_DEFAULT_MODEL = "gemini-3.8-flash"
_MIN_LINES_TO_SUMMARIZE = 8
_MIN_CHARS_TO_SUMMARIZE = 450
_MAX_INPUT_CHARS = 18000
_MAX_OUTPUT_TOKENS = 1280

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FENCE_OR_A2UI_RE = re.compile(r"```")
_TABLE_SEP_RE = re.compile(r"(?m)^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")

_SYSTEM_PROMPT = (
    "당신은 하위 에이전트의 작업 결과를 마스터/사용자에게 보고하는 시니어 테크니컬 리드입니다. "
    "사용자가 **원문을 다시 열어보지 않아도** 작업의 전말과 핵심 사실을 한눈에 완벽히 파악할 수 있도록 정리하세요.\n\n"
    "[작성 원칙]\n"
    "1. 인사말, 진행 중계('~요청했습니다', '~확인하겠습니다'), 추상적 표현('일부 수정', '관련 파일 점검')은 금지합니다.\n"
    "2. 원문에 포함된 **핵심 결론, 구체적 변경점과 이유/원인, 수치·건수·커밋/해시·포트/ID, 파일/모듈 경로(`백틱`), "
    "실행한 검증(테스트·명령어·결과), 남은 주의/후속 사항**을 빠짐없이 보존하세요.\n"
    "3. 아래 섹션 구조를 기준으로 간결한 한국어 마크다운으로 작성하되, 원문에 해당 내용이 전혀 없는 섹션은 억지로 지어내지 말고 생략하세요.\n\n"
    "[출력 구조]\n"
    "**결론**: 무엇을 왜 처리했는지 핵심 결과 1~2문장 (상태·커밋 해시/ID 등 포함)\n"
    "- **변경점 및 이유**:\n"
    "  - 구체적 변경/조사 내역과 그렇게 한 이유·원인 (수치·옵션·값 포함)\n"
    "- **대상/경로**: `파일명 또는 경로`, `모듈/심볼` 등 (원문에 나온 주요 경로 유지)\n"
    "- **검증 결과**: 실행한 테스트/명령어, 통과·실패 건수, 동작/시각 확인 결과\n"
    "- **주의/후속**: 남은 과제, 제약, 사이드이펙트, 다음 액션 (있을 때만)"
)


def is_bypass_summary_enabled() -> bool:
    """바이패스 백그라운드 요약 기능의 opt-in 활성화 여부를 반환한다(기본 비활성)."""
    for key in ("BYPASS_SUMMARY_ENABLED", "WEB__BYPASS_SUMMARY_ENABLED"):
        raw = os.getenv(key)
        if raw is not None and raw.strip() != "":
            return raw.strip().lower() in _TRUTHY_VALUES
    return False


def has_structured_formatting(text: str | None) -> bool:
    """원문에 마크다운 표, 코드 블록, A2UI 카드 블록 등 구조화 서식이 포함되었는지 판별한다."""
    clean = (text or "").strip()
    if not clean:
        return False
    if _FENCE_OR_A2UI_RE.search(clean):
        return True
    if _TABLE_SEP_RE.search(clean):
        return True
    return False


def should_summarize_bypass_text(text: str | None, *, is_success: bool = True) -> bool:
    """원문이 백그라운드 요약 대상인지 판별한다(기본 비활성 opt-in 및 구조화 서식 가드)."""
    if not is_bypass_summary_enabled():
        return False
    if not is_success:
        return False
    clean = (text or "").strip()
    if not clean:
        return False
    if has_structured_formatting(clean):
        return False
    non_empty_lines = [line for line in clean.splitlines() if line.strip()]
    return len(non_empty_lines) > _MIN_LINES_TO_SUMMARIZE or len(clean) > _MIN_CHARS_TO_SUMMARIZE


def _truncate_input(text: str) -> str:
    """과도하게 긴 원문은 앞/뒤 핵심을 보존해 입력 토큰을 제한한다."""
    clean = (text or "").strip()
    if len(clean) <= _MAX_INPUT_CHARS:
        return clean
    head = clean[:11000].rstrip()
    tail = clean[-6500:].lstrip()
    return f"{head}\n\n...(중간 생략)...\n\n{tail}"


def summarize_bypass_result_sync(
    result_text: str,
    *,
    room_title: str = "",
    agent_name: str = "",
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

    context_headers: list[str] = []
    if agent_name:
        context_headers.append(f"[담당 에이전트: {agent_name}]")
    if room_title:
        context_headers.append(f"[하위 작업: {room_title}]")
    user_prompt = _truncate_input(clean)
    if context_headers:
        user_prompt = f"{' '.join(context_headers)}\n\n{user_prompt}"

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": _MAX_OUTPUT_TOKENS,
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
    agent_name: str = "",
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
                agent_name=agent_name,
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
