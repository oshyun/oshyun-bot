"""gmail_filters — 항목별 Gmail 서버측 검색 필터 레지스트리 및 안전 가드.

단일 JSON 설정 파일(gmail_filters.json)을 로드하여 Gmail `q=` 검색 쿼리를
생성하고, 삭제(trash) 전 발신 도메인·제목 포함/제외 안전 가드를 검증한다.
"""

from __future__ import annotations

import json
import os
from email.utils import parseaddr
from typing import Any

DEFAULT_FILTERS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "gmail_filters.json",
)

_ALLOWED_ACTIONS = {"trash", "report"}


def extract_sender_domain(from_header: str) -> str:
    """From 헤더에서 발신 이메일의 소문자 도메인을 안전하게 추출한다."""
    if not from_header:
        return ""
    _, addr = parseaddr(from_header)
    addr = addr.strip().lower()
    if "@" not in addr:
        return ""
    return addr.rsplit("@", 1)[1].strip()


def domain_matches_allowed(domain: str, allowed_domains: list[str]) -> bool:
    """정확한 도메인 또는 서브도메인 경계 일치 여부를 판정한다.

    예: allowed=['notion.so']
      - 'mail.notion.so' -> True
      - 'notion.so' -> True
      - 'evil-notion.so' -> False
      - 'notion.so.evil.com' -> False
    """
    if not domain:
        return False
    norm_domain = domain.lower().strip().rstrip(".")
    for raw in allowed_domains:
        allowed = raw.lower().strip().lstrip("@").rstrip(".")
        if not allowed:
            continue
        if norm_domain == allowed or norm_domain.endswith(f".{allowed}"):
            return True
    return False


def load_filter_registry(path: str | None = None) -> dict[str, Any]:
    """필터 레지스트리 JSON을 로드하고 기본 스키마를 검증한다."""
    file_path = path or DEFAULT_FILTERS_FILE
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError("Gmail 필터 레지스트리는 JSON 객체여야 합니다.")

    raw_filters = data.get("filters")
    if not isinstance(raw_filters, list):
        raise ValueError("Gmail 필터 레지스트리에 'filters' 배열이 필요합니다.")

    global_excludes = [
        str(t).strip() for t in (data.get("global_exclude_terms") or []) if str(t).strip()
    ]

    seen_ids: set[str] = set()
    validated: list[dict[str, Any]] = []
    for item in raw_filters:
        if not isinstance(item, dict):
            raise ValueError("각 필터 항목은 객체여야 합니다.")
        fid = str(item.get("id") or "").strip()
        if not fid:
            raise ValueError("필터 항목에 비어 있지 않은 'id'가 필요합니다.")
        if fid in seen_ids:
            raise ValueError(f"중복된 필터 ID: {fid}")
        seen_ids.add(fid)

        query = str(item.get("query") or "").strip()
        if not query:
            raise ValueError(f"필터 '{fid}'에 비어 있지 않은 'query'가 필요합니다.")

        action = str(item.get("action") or "trash").strip().lower()
        if action not in _ALLOWED_ACTIONS:
            raise ValueError(f"필터 '{fid}'의 action이 허용되지 않습니다: {action}")

        validated.append({
            "id": fid,
            "name": str(item.get("name") or fid).strip(),
            "description": str(item.get("description") or "").strip(),
            "enabled": bool(item.get("enabled", True)),
            "action": action,
            "query": query,
            "allowed_sender_domains": [
                str(d).strip().lower()
                for d in (item.get("allowed_sender_domains") or [])
                if str(d).strip()
            ],
            "subject_include_any": [
                str(t).strip() for t in (item.get("subject_include_any") or []) if str(t).strip()
            ],
            "subject_exclude_any": [
                str(t).strip() for t in (item.get("subject_exclude_any") or []) if str(t).strip()
            ],
        })

    return {
        "version": int(data.get("version", 1)),
        "global_exclude_terms": global_excludes,
        "filters": validated,
    }


def list_filters(
    path: str | None = None,
    enabled_only: bool = False,
) -> list[dict[str, Any]]:
    """등록된 필터 목록을 반환한다."""
    registry = load_filter_registry(path)
    items = registry["filters"]
    if enabled_only:
        return [f for f in items if f["enabled"]]
    return items


def get_filter(filter_id: str, path: str | None = None) -> dict[str, Any]:
    """필터 ID로 단일 필터 정의를 조회한다."""
    registry = load_filter_registry(path)
    for item in registry["filters"]:
        if item["id"] == filter_id:
            return item
    available = ", ".join(f["id"] for f in registry["filters"])
    raise KeyError(f"알 수 없는 필터 ID '{filter_id}'. 사용 가능: {available}")


def build_search_query(
    filter_def: dict[str, Any],
    extra_query: str = "",
) -> str:
    """Gmail 서버측 검색 쿼리(`q=`)를 안전 가드(-in:trash -in:spam)와 함께 조합한다."""
    base_query = str(filter_def.get("query") or "").strip()
    if not base_query:
        raise ValueError("필터 query가 비어 있습니다.")

    parts = [f"({base_query})", "-in:trash", "-in:spam"]
    extra = (extra_query or "").strip()
    if extra:
        parts.append(f"({extra})")
    return " ".join(parts)


def evaluate_message_safety(
    message: dict[str, Any],
    filter_def: dict[str, Any],
    global_exclude_terms: list[str] | None = None,
) -> tuple[bool, str]:
    """후보 메일이 필터의 안전 가드(발신 도메인, 제목 포함/제외, 전역 보호어)를 통과하는지 검사.

    반환: (승인 여부, 사유)
    """
    subject = str(message.get("subject") or "")
    subject_lower = subject.lower()
    from_header = str(message.get("from") or "")

    # 1. 발신 도메인 화이트리스트 검증 (설정된 경우 엄격히 검사)
    allowed_domains = filter_def.get("allowed_sender_domains") or []
    if allowed_domains:
        domain = extract_sender_domain(from_header)
        if not domain_matches_allowed(domain, allowed_domains):
            return False, f"허용되지 않은 발신 도메인: {domain or '(미상)'}"

    # 2. 전역 보호 키워드 검사 (결제·보안·영수증 등 절대 보호)
    for term in global_exclude_terms or []:
        t_low = term.lower()
        if t_low and t_low in subject_lower:
            return False, f"전역 보호 키워드 감지: {term}"

    # 3. 필터별 제외 키워드 검사
    for term in filter_def.get("subject_exclude_any") or []:
        t_low = term.lower()
        if t_low and t_low in subject_lower:
            return False, f"제외 키워드 감지: {term}"

    # 4. 필터별 제목 포함 키워드 검사
    include_terms = filter_def.get("subject_include_any") or []
    if include_terms:
        if not any(term.lower() in subject_lower for term in include_terms):
            return False, "제목 필수 키워드 미일치"

    return True, "ok"
