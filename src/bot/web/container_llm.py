"""container_llm — AI 컨테이너 분류 공용 Gemini Flash JSON 클라이언트 및 락 유틸."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import urllib.request
import uuid
from typing import Any

from bot.web.turn_title import (
    _DEFAULT_MODEL,
    _build_ssl_context,
    resolve_gemini_api_key,
)

logger = logging.getLogger("osh-bot.container_classifier")

_owner_locks: dict[str, asyncio.Lock] = {}


def make_container_id(title: str) -> str:
    """컨테이너 제목으로부터 안정적인 결정론적 컨테이너 ID(`ctr-<hash>`)를 생성한다."""
    norm = re.sub(r"\s+", " ", str(title or "").strip()).lower()
    if not norm:
        return f"ctr-{uuid.uuid4().hex[:8]}"
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]
    return f"ctr-{digest}"


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """LLM 출력 텍스트에서 JSON 객체를 안전하게 추출한다."""
    text = str(raw_text or "").strip()
    if not text:
        return None
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()
    if not text.startswith("{"):
        obj_match = re.search(r"\{.*\}", text, re.DOTALL)
        if obj_match:
            text = obj_match.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _call_gemini_flash_json(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = _DEFAULT_MODEL,
    timeout: float = 5.0,
    max_output_tokens: int = 256,
    api_key: str | None = None,
) -> dict[str, Any] | None:
    """Gemini Flash를 저지연 JSON 모드로 동기 호출한다."""
    key = api_key or resolve_gemini_api_key()
    if not key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=_build_ssl_context(), timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        candidates = body.get("candidates") or []
        if not candidates:
            return None
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        raw_text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
        return _extract_json_object(raw_text)
    except Exception as exc:
        logger.warning("[container_classifier] Gemini 분류 호출 실패: %s", exc)
        return None


def _safe_confidence(val: Any) -> float:
    try:
        c = float(val)
        return max(0.0, min(1.0, c))
    except (TypeError, ValueError):
        return 0.0


def _get_owner_lock(scope: str, owner_id: str) -> asyncio.Lock:
    """동일 소유자(room_id 또는 parent_agent_id) 내 동시 분류 시 중복 컨테이너 생성을 방지하는 락."""
    key = f"{scope}:{owner_id or '__default__'}"
    lock = _owner_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _owner_locks[key] = lock
    return lock
