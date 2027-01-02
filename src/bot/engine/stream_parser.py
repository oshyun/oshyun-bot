"""stream_parser — agy 의 stream-json 이벤트 파싱 및 피드 변환 헬퍼."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from typing import Callable

from bot.core.paths import SESSION_LOG_FILE as _SESSION_LOG_FILE
from bot.engine.agy_models import strip_agy_effort_suffix
from bot.engine.usage_pricing import _calc_cost

_SESSION_LOG_LOCK = threading.Lock()

# 빈 응답 판정용 표시 문구 — _parse_stream 이 결과 텍스트로 만들고,
# watch_agent 가 '사실상 비었는가' 판정에 재사용한다.
_EMPTY_OUTPUT_TEXT = "(빈 출력)"
_NO_RESULT_TEXT = "(결과 없음)"


def _clip(text: str, limit: int) -> str:
    """텍스트의 공백을 정규화하고 지정 길이를 초과하면 말줄임표(…)를 붙인다."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _tool_label(block: dict) -> str:
    """tool_use 블록을 'Read: `파일경로`' 처럼 사람이 읽을 한 줄로 변환한다."""
    name = block.get("name", "도구")
    tool_input = block.get("input") or {}
    path_hint = (
        tool_input.get("file_path") or tool_input.get("path") or tool_input.get("pattern")
    )
    text_hint = tool_input.get("command") or tool_input.get("query") or tool_input.get("prompt")
    if path_hint:
        return f"{name}: `{_clip(str(path_hint), 200)}`"
    if text_hint:
        return f"{name}: {_clip(str(text_hint), 200)}"
    return name


def _event_feed_lines(ev: dict) -> list[str]:
    """stream-json 이벤트 한 건을 진행 피드에 추가할 표시 줄로 변환한다.

    agy 의 에이전트 루프(생각 → 도구 호출 → 결과 → …)를 turn 단위로 노출해
    사용자가 '지금 무엇을 하는 중인지' 답답하지 않게 보도록 한다.
    """
    if not isinstance(ev, dict):
        return []

    # 1. assistant 이벤트 (type="assistant", content 블록 호환 포맷)
    if ev.get("type") == "assistant":
        msg = ev.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            return []
        lines: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "thinking":
                txt = block.get("thinking") or ""
                if isinstance(txt, str) and txt.strip():
                    lines.append("🤔 " + txt + "\n")
            elif block_type == "text":
                txt = block.get("text") or ""
                if isinstance(txt, str) and txt.strip():
                    lines.append("💬 " + txt)
            elif block_type == "tool_use":
                lines.append("🔧 " + _tool_label(block))
        return lines

    # 2. AGY 이벤트 (event="step_update")
    if ev.get("event") == "step_update":
        su = ev.get("step_update")
        if not isinstance(su, dict):
            return []
        st = su.get("step_type")
        state = su.get("state")
        lines = []
        if st == "tool" and state == "ACTIVE":
            tool_name = su.get("tool_name") or "도구"
            tool_info = su.get("tool_info")
            params = tool_info.get("parameters") if isinstance(tool_info, dict) else None
            if not isinstance(params, dict):
                params = {}
            hint = (
                params.get("CommandLine")
                or params.get("Path")
                or params.get("AbsolutePath")
                or params.get("TargetFile")
                or params.get("SearchPath")
                or params.get("Query")
                or params.get("Pattern")
                or params.get("Url")
                or params.get("DirectoryPath")
                or params.get("file_path")
                or params.get("path")
                or params.get("command")
                or params.get("query")
            )
            if hint:
                lines.append(f"🔧 {tool_name}: `{_clip(str(hint), 200)}`")
            else:
                lines.append(f"🔧 {tool_name}")
        elif st == "agent_response":
            delta = su.get("text_delta") or ""
            if delta.strip():
                lines.append("💬 " + delta)
        return lines

    return []


def _filter_stderr(err: str) -> str:
    """stderr 에서 agy 의 무해한 초기화/경고 로그를 걸러내 실제 오류만 남긴다."""
    if not err:
        return ""
    filtered = []
    for line in err.splitlines():
        # agy glog 초기화 전 무해한 경고/정보 로그 제거
        if "logging before google.Init" in line:
            continue
        if "Failed to resolve model flag" in line:
            continue
        if "Failed to refresh cache in background" in line:
            continue
        filtered.append(line)
    return "\n".join(filtered).strip()


def _append_session_log(out: str) -> None:
    """원본 스트림(JSONL)을 그대로 로그에 추가한다. 최근 100 세션 유지."""
    if ("unittest" in sys.modules or "pytest" in sys.modules) and not os.getenv("DATA_DIR"):
        return
    raw_lines = [line for line in out.splitlines() if line.strip()]
    if not raw_lines:
        return
    try:
        parent = os.path.dirname(_SESSION_LOG_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with _SESSION_LOG_LOCK:
            try:
                with open(_SESSION_LOG_FILE, encoding="utf-8") as log_reader:
                    existing = log_reader.read()
            except FileNotFoundError:
                existing = ""

            # 세션 구분: 고유 마커로 분리 (git diff '--- a/' 와의 충돌 방지)
            prefix = "=== SESSION_MARKER "
            marker = f"{prefix}{time.time()} ===\n"
            if prefix in existing:
                blocks = existing.split(prefix)
                blocks = [b for b in blocks if b.strip()]
            else:
                blocks = existing.split("--- ")
                blocks = [b for b in blocks if b.strip()]

            body_marker = marker[len(prefix):] if marker.startswith(prefix) else marker
            blocks.append(body_marker + "\n".join(raw_lines) + "\n")
            if len(blocks) > 100:
                blocks = blocks[-100:]

            tmp_path = f"{_SESSION_LOG_FILE}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
            with open(tmp_path, "w", encoding="utf-8") as log_writer:
                for block in blocks:
                    log_writer.write(prefix + block)
            os.replace(tmp_path, _SESSION_LOG_FILE)
    except Exception:
        pass


def extract_agy_transcript_final_response(
    conversation_id: str | None,
    *,
    min_step_index: int | None = None,
) -> str | None:
    """AGY 세션의 brain transcript.jsonl 에서 최종 턴(마지막 USER_INPUT 이후)의 PLANNER_RESPONSE 답변을 추출한다.

    중요: 과거 대화 턴의 답변이 현재 턴의 답변으로 오인(재발화/중복 출력)되지 않도록,
    반드시 '가장 마지막 USER_INPUT' 이후에 발생한 MODEL의 PLANNER_RESPONSE 만을 추출한다.
    만약 마지막 USER_INPUT 이후에 텍스트 응답이 없으면 절대 과거 턴의 응답을 반환하지 않고 None을 반환한다.
    """
    if not conversation_id:
        return None
    from bot.core.paths import AGY_BRAIN_DIR

    transcript_path = os.path.expanduser(
        os.path.join(
            AGY_BRAIN_DIR,
            str(conversation_id),
            ".system_generated",
            "logs",
            "transcript.jsonl",
        )
    )
    if not os.path.exists(transcript_path):
        return None

    final_content: str | None = None
    try:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    obj = json.loads(line_str)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue

                ev_type = obj.get("type")
                step_idx = obj.get("step_index")

                # 새 사용자 입력(USER_INPUT)이 등장하면 새로운 턴이 시작된 것이므로
                # 이전 턴의 어시스턴트 응답을 즉시 폐기(초기화)하여 과거 응답 누출/중복을 방지한다.
                if ev_type == "USER_INPUT":
                    final_content = None
                    continue

                if min_step_index is not None and step_idx is not None and step_idx < min_step_index:
                    continue

                # MODEL의 PLANNER_RESPONSE 이벤트만 어시스턴트 최종 답변으로 인정 (source가 명시되지 않은 레거시/목 객체 허용)
                if ev_type == "PLANNER_RESPONSE" and obj.get("source") in ("MODEL", None):
                    cnt = obj.get("content")
                    if cnt and isinstance(cnt, str) and cnt.strip():
                        if "<SYSTEM_MESSAGE>" not in cnt:
                            final_content = cnt.strip()
    except Exception:
        pass
    return final_content


def _parse_stream(
    out: str,
    *,
    fallback_session_id: str | None = None,
    fallback_model: str | Callable[[], str] = "",
) -> dict:
    """stream-json 출력을 파싱해 run_agent/watch_agent 반환 dict를 만들고 로그에 기록한다.

    stream-json 이벤트 타입:
      assistant 블록 호환 포맷:
        system/init   — session_id, 도구 목록
        assistant     — 응답 텍스트, 실제 model명
        result        — cost, duration, usage 등 최종 요약
      AGY:
        init          — conversation_id, tools, model
        step_update   — agent_response, tool
        result        — conversation_id, status, response, usage
    """
    events: list[dict] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed_ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed_ev, dict):
            events.append(parsed_ev)

    if not events:
        return {
            "result": out.strip() or _EMPTY_OUTPUT_TEXT,
            "session_id": fallback_session_id,
            "cost": None,
            "model": None,
            "usage": {},
        }

    # 이벤트별 값 추출
    result_text: str | None = None
    session_id: str | None = fallback_session_id
    cost: float | None = None
    actual_model: str | None = None
    result_event: dict = {}
    token_usage: dict = {}
    agy_text_deltas: list[str] = []
    agy_final_deltas: list[str] = []
    agy_reset_on_next: bool = False
    agy_had_segment_reset: bool = False
    agy_turn_has_error: bool = False
    turn_is_error: bool = False
    _RUNTIME_ABORT_ERROR_MARKERS = (
        "작업이 취소되었습니다",
        "사용자에 의해 취소되었습니다",
        "데몬 재시작",
        "서버 재시작으로 작업 중단",
    )

    for ev in events:
        # assistant 블록 호환 포맷
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            session_id = ev.get("session_id") or session_id
        elif t == "assistant":
            # 텍스트 블록에서 응답 추출
            msg = ev.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        result_text = block.get("text", "")
        elif t == "result":
            result_event = ev
            session_id = ev.get("session_id") or session_id
            raw_model_usage = ev.get("modelUsage")
            model_usage = raw_model_usage if isinstance(raw_model_usage, dict) else {}
            actual_model = next(iter(model_usage), None)
            mu = model_usage.get(actual_model, {}) if actual_model else {}
            if not isinstance(mu, dict):
                mu = {}
            token_usage = ev.get("usage") or mu or {}
            cost = _calc_cost(actual_model, mu) if actual_model else (ev.get("total_cost_usd") or 0.0)
            if result_text is None:
                result_text = ev.get("result")

        # AGY style
        event_name = ev.get("event")
        if event_name == "init":
            session_id = ev.get("conversation_id") or session_id
            init_info = ev.get("init")
            if isinstance(init_info, dict) and init_info.get("model"):
                actual_model = strip_agy_effort_suffix(str(init_info.get("model")))
        elif event_name == "step_update":
            su = ev.get("step_update")
            if not isinstance(su, dict):
                continue
            if su.get("conversation_id") and not session_id:
                session_id = su.get("conversation_id")
            st = su.get("step_type")
            if st == "error_message":
                agy_turn_has_error = True
            elif st in ("tool", "thought"):
                if agy_final_deltas:
                    agy_reset_on_next = True
            elif st == "agent_response":
                delta = su.get("text_delta")
                if delta and isinstance(delta, str):
                    agy_text_deltas.append(delta)
                    if agy_reset_on_next:
                        if delta.strip():
                            agy_final_deltas.clear()
                            agy_reset_on_next = False
                            agy_had_segment_reset = True
                            agy_final_deltas.append(delta)
                    else:
                        agy_final_deltas.append(delta)
                    agy_turn_has_error = False
        elif event_name == "result":
            result_event = ev
            res_obj = ev.get("result")
            if isinstance(res_obj, dict):
                session_id = res_obj.get("conversation_id") or session_id
                resp = res_obj.get("response")
                if resp is not None and str(resp).strip():
                    result_text = str(resp).strip()
                if res_obj.get("status") == "ERROR":
                    # AGY는 기존 세션을 재개할 때 과거 턴에 발생한 error_message가 남아있으면
                    # 현재 턴이 정상 응답을 반환해도 result.status="ERROR" 및 과거 error를 집계한다.
                    # 반면 ACPStreamJsonWriter 등 명시적 turn_error=True 또는 현재 턴 error_message 스텝이 있으면
                    # 부분 텍스트가 존재하더라도 오류로 판정한다.
                    has_valid_turn_response = bool(
                        result_text or "".join(agy_text_deltas).strip()
                    )
                    err_str = str(res_obj.get("error") or "")
                    is_runtime_abort_error = any(
                        marker in err_str for marker in _RUNTIME_ABORT_ERROR_MARKERS
                    )
                    explicit_turn_error = (
                        bool(res_obj.get("turn_error"))
                        or agy_turn_has_error
                        or is_runtime_abort_error
                    )
                    if explicit_turn_error or not has_valid_turn_response:
                        err = res_obj.get("error")
                        result_text = f"⚠️ {err or result_text or '실행 오류'}"
                        turn_is_error = True
                usage = res_obj.get("usage") or {}
                token_usage = usage
                if actual_model is None:
                    actual_model = fallback_model() if callable(fallback_model) else fallback_model
                cost = _calc_cost(actual_model, usage)
            elif isinstance(res_obj, str) and res_obj.strip():
                result_text = res_obj.strip()
                session_id = ev.get("session_id") or ev.get("conversation_id") or session_id

    # 정상 완료 시 도구/사고 경계 이전의 중간 진행·계획성 문구가 result.response 에 합쳐진 경우
    # 마지막 응답 세그먼트만 남긴다 (오류/취소 시에는 진행 내용 보존).
    is_error_turn = turn_is_error or bool(result_event.get("is_error"))
    if not is_error_turn and agy_had_segment_reset:
        final_segment = "".join(agy_final_deltas).strip()
        all_concat = "".join(agy_text_deltas).strip()
        if final_segment and (
            not result_text
            or result_text == _NO_RESULT_TEXT
            or result_text == all_concat
        ):
            result_text = final_segment

    # AGY 스트림에서 최종 result.response 가 비어있거나 누락된 경우, 스트리밍 delta 누적본으로 폴백
    if (not result_text or result_text == _NO_RESULT_TEXT) and agy_text_deltas:
        accumulated = "".join(agy_text_deltas).strip()
        if accumulated:
            result_text = accumulated

    # 스트림이 비정상 종료되었거나 결과 텍스트가 누락된 경우, AGY 세션 transcript.jsonl 로 폴백 복구
    if (not result_text or result_text in (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT)) and session_id:
        transcript_resp = extract_agy_transcript_final_response(session_id)
        if transcript_resp:
            result_text = transcript_resp

    if result_text is None:
        result_text = result_event.get("result") or _NO_RESULT_TEXT
    if result_event.get("is_error"):
        result_text = f"⚠️ {result_text}"
        turn_is_error = True

    # 원본 스트림을 그대로 로그에 기록. 세션 구분선 + 원본 JSONL 라인.
    _append_session_log(out)

    return {
        "result": result_text,
        "session_id": session_id,
        "cost": cost,
        "model": actual_model,
        "usage": token_usage,
        "is_error": turn_is_error,
    }
