"""a2ui_parser — 관대한 A2UI v1.0 호환 JSON 블록 파서 SSOT.

단일 JSON 객체, JSON 배열, `{"components": [...]}`, A2UI v1.0 엔벨로프
(`agent_to_renderer` / `createSurface` / `updateComponents`), 배열 없는 연속 객체
(JSONL / 공백 구분 / 들여쓴 다중 줄 객체)를 모두 일관되게 파싱한다. 일부 조각이
깨져 있어도 정상 컴포넌트는 살리고 깨진 조각만 별도 리스트로 반환한다.
"""

from __future__ import annotations

import json
from typing import Any

A2UI_PROTOCOL_VERSION = "1.0"
A2UI_APP_CATALOG_ID = "oshyun.bot.cards.v1"


def _append_parsed_value(value: Any, nodes: list[dict[str, Any]]) -> None:
    """파싱된 JSON 값에서 A2UI 컴포넌트 dict 목록을 평탄화해 추가한다."""
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                nodes.append(item)
    elif isinstance(value, dict):
        # A2UI v1.0 wire envelope: agent_to_renderer -> createSurface / updateComponents
        envelope = value.get("agent_to_renderer")
        if isinstance(envelope, dict):
            before = len(nodes)
            _append_parsed_value(envelope, nodes)
            if len(nodes) > before:
                return
        for surface_key in ("createSurface", "updateComponents"):
            surface = value.get(surface_key)
            if isinstance(surface, dict) and isinstance(surface.get("components"), list):
                for item in surface["components"]:
                    if isinstance(item, dict):
                        nodes.append(item)
                return
        comps = value.get("components")
        if isinstance(comps, list):
            for item in comps:
                if isinstance(item, dict):
                    nodes.append(item)
        else:
            nodes.append(value)


def _find_balanced_end(text: str, start: int) -> int:
    """문자열·이스케이프를 무시하며 최상위 `{...}` 또는 `[...]` 의 닫는 인덱스를 찾는다.

    닫히지 않았으면 -1을 반환한다.
    """
    opener = text[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_string = False
    escaped = False
    length = len(text)
    for i in range(start, length):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i
    return -1


def _next_candidate_line_start(text: str, from_idx: int) -> int:
    """닫히지 않은 조각 이후 다음 줄의 `{` 또는 `[` 시작 위치를 찾는다."""
    pos = from_idx
    length = len(text)
    while pos < length:
        nl = text.find("\n", pos)
        if nl == -1:
            return -1
        j = nl + 1
        while j < length and text[j] in " \t\r":
            j += 1
        if j < length and text[j] in "{[":
            return j
        pos = nl + 1
    return -1


def _merge_js_string_concat(text: str) -> str:
    """JSON 문자열 리터럴 사이의 JS식 `+` 연결(예: `"a" + "b"`)을 단일 문자열로 병합한다."""
    out: list[str] = []
    i = 0
    length = len(text)
    while i < length:
        if text[i] == '"':
            out.append('"')
            i += 1
            while i < length:
                ch = text[i]
                if ch == "\\" and i + 1 < length:
                    out.append(ch)
                    out.append(text[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    j = i + 1
                    while j < length and text[j] in " \t\r\n":
                        j += 1
                    if j < length and text[j] == "+":
                        j += 1
                        while j < length and text[j] in " \t\r\n":
                            j += 1
                        if j < length and text[j] == '"':
                            i = j + 1
                            continue
                    out.append('"')
                    i += 1
                    break
                out.append(ch)
                i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _try_parse_json(raw: str) -> Any:
    """표준 JSON 파싱을 우선 시도하고, 실패 시 JS식 문자열 연결(`+`) 복구 후 재시도한다."""
    try:
        return json.loads(raw)
    except Exception:
        if "+" in raw:
            merged = _merge_js_string_concat(raw)
            if merged != raw:
                return json.loads(merged)
        raise


def parse_a2ui_nodes(raw_json: str | None) -> tuple[list[dict[str, Any]], list[str]]:
    """A2UI 펜스 본문을 `(정상 컴포넌트 dict 목록, 깨진/미완성 조각 목록)`으로 파싱한다."""
    trimmed = str(raw_json or "").strip()
    if not trimmed:
        return [], []

    # 1) 표준 단일 JSON / 배열 / {"components": [...]} (+ JS식 문자열 연결 복구) 빠른 경로
    try:
        parsed = _try_parse_json(trimmed)
        nodes: list[dict[str, Any]] = []
        _append_parsed_value(parsed, nodes)
        if nodes or isinstance(parsed, (dict, list)):
            return nodes, []
    except Exception:
        pass

    # 2) 최상위 배열이 부분 손상된 경우 껍데기를 벗겨 내부 정상 카드를 개별 복구
    if trimmed.startswith("["):
        inner = trimmed[1:-1].strip() if trimmed.endswith("]") else trimmed[1:].strip()
        if inner.startswith("{"):
            return parse_a2ui_nodes(inner)

    # 3) 관대한 연속 JSON 스캔 (JSONL, 공백 구분 객체, 들여쓴 다중 줄 객체, 부분 손상 허용)
    nodes = []
    broken: list[str] = []
    length = len(trimmed)
    i = 0
    while i < length:
        # 공백·쉼표 구분자는 건너뜀
        while i < length and trimmed[i] in " \t\r\n,":
            i += 1
        if i >= length:
            break

        if trimmed[i] in "{[":
            end_idx = _find_balanced_end(trimmed, i)
            if end_idx != -1:
                fragment = trimmed[i : end_idx + 1]
                try:
                    parsed_frag = _try_parse_json(fragment)
                    before = len(nodes)
                    _append_parsed_value(parsed_frag, nodes)
                    if len(nodes) == before and not isinstance(parsed_frag, (dict, list)):
                        broken.append(fragment)
                except Exception:
                    broken.append(fragment)
                i = end_idx + 1
                continue

            # 닫히지 않은 조각: 다음 줄의 `{` 또는 `[`가 있으면 거기서 재동기화해 뒤쪽 정상 카드를 살림
            next_start = _next_candidate_line_start(trimmed, i + 1)
            if next_start != -1:
                chunk = trimmed[i:next_start].strip()
                if chunk:
                    broken.append(chunk)
                i = next_start
                continue
            chunk = trimmed[i:].strip()
            if chunk:
                broken.append(chunk)
            break

        # JSON 시작 문자가 아닌 잡음 텍스트는 다음 줄 후보 또는 끝까지 폴백 조각으로 수집
        next_start = _next_candidate_line_start(trimmed, i)
        if next_start != -1:
            chunk = trimmed[i:next_start].strip()
            if chunk:
                broken.append(chunk)
            i = next_start
            continue
        chunk = trimmed[i:].strip()
        if chunk:
            broken.append(chunk)
        break

    return nodes, broken


def parse_a2ui_components(raw_json: str | None) -> list[dict[str, Any]]:
    """A2UI 펜스 본문에서 정상 파싱된 컴포넌트 dict 목록만 반환한다."""
    nodes, _ = parse_a2ui_nodes(raw_json)
    return nodes
