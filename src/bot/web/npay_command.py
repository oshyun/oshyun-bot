"""npay_command — 웹 앱 '/npay'(별칭 '/네이버페이') 선(先)파싱 커맨드 처리기.

사용자가 네이버페이 수입·지출 전체 복사 텍스트를 '/npay <텍스트>' 형태로 보내면
AGY 호출 전에 백엔드에서 즉시 파싱·검증하여 JSON 및 요약 마크다운 파일을 저장한다.
- 추가 지시어가 없으면 AGY를 호출하지 않고(토큰 0 소모) 즉시 파싱 요약을 반환한다.
- 추가 지시어(질문·볼트 반영 등)가 있으면 원본 대신 압축 요약 + 저장 파일 경로만 AGY에 전달한다.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import logging
import os
import re
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from bot.core.paths import DATA_DIR, WORKDIR

logger = logging.getLogger("bot.web.npay_command")

DEFAULT_NPAY_PARSER_PATH = os.path.expanduser(
    "~/.agents/skills/naverpay-parser/scripts/parse_naverpay.py"
)
NPAY_PARSED_DIR = os.path.join(DATA_DIR, "npay", "parsed")
NPAY_VAULT_SUBDIR = os.path.join("개인", "금융 💰", "가계부")
NPAY_AUTO_START = "<!-- NPAY_AUTO_START -->"
NPAY_AUTO_END = "<!-- NPAY_AUTO_END -->"

_CMD_LINE_RE = re.compile(r"^\s*(/npay|/네이버페이)(?:(?:\s+)(.*))?$", re.IGNORECASE)
_NPAY_AUTO_PREFIX_RE = re.compile(r"^\s*네이버페이\s*수입\s*지출")
_NPAY_BODY_START_RE = re.compile(
    r"^(?:네이버페이\s*수입\s*지출|목록형 월 수입·지출 요약|일별 수입지출 상세내역|\d{1,2}월$|\d{1,2}일 \((?:월|화|수|목|금|토|일)\)총 사용금액)"
)


@dataclass
class NpayPreparseResult:
    """선파싱 결과 및 실행 모드."""

    mode: str  # "direct" | "agent" | "error_help"
    command: str
    instruction: str
    reply_text: str = ""
    agent_prompt: str = ""
    json_path: str = ""
    summary_path: str = ""
    vault_analysis_path: str = ""
    vault_ledger_path: str = ""
    month: int | None = None
    total_transactions: int = 0
    effective_transactions: int = 0


@lru_cache(maxsize=1)
def _load_parser_module(parser_path: str = DEFAULT_NPAY_PARSER_PATH) -> Any:
    """스킬 디렉토리의 parse_naverpay.py 모듈을 동적 로드한다."""
    resolved = os.path.expanduser(os.getenv("NPAY_PARSER_PATH", "").strip() or parser_path)
    if not os.path.isfile(resolved):
        raise FileNotFoundError(f"네이버페이 파서 스크립트를 찾을 수 없습니다: {resolved}")
    spec = importlib.util.spec_from_file_location("naverpay_parser_mod", resolved)
    if spec is None or spec.loader is None:
        raise ImportError(f"네이버페이 파서 모듈 로드 실패: {resolved}")
    mod = importlib.util.module_from_spec(spec)
    # Python 3.9+ dataclass 데코레이터가 sys.modules 조회를 요구하므로 등록
    import sys
    sys.modules.setdefault("naverpay_parser_mod", mod)
    spec.loader.exec_module(mod)
    return mod


def _extract_npay_command_with_source(user_text: str) -> tuple[str, str, str, bool] | None:
    """사용자 입력에서 (커맨드, 지시어, 네이버페이 본문, 자동감지여부)를 추출한다.

    - '/npay' 또는 '/네이버페이'가 첫 줄/마지막 줄에 있으면 명시적 커맨드로 처리한다.
    - 커맨드 없이 '네이버페이수입지출'(공백 허용)로 시작하면 '/npay'로 자동 감지한다.
    """
    if not user_text or not isinstance(user_text, str):
        return None

    stripped = user_text.strip()
    if not stripped:
        return None

    lines = user_text.splitlines()
    first_match = _CMD_LINE_RE.match(lines[0])
    if first_match:
        cmd = first_match.group(1)
        inline_rest = (first_match.group(2) or "").strip()
        body_lines = lines[1:]
        body = "\n".join(body_lines).strip()

        if inline_rest:
            if not body:
                # 한 줄에 '/npay <본문>' 또는 '/npay <지시어>'만 들어온 경우
                if _NPAY_BODY_START_RE.match(inline_rest) or "사용금액" in inline_rest:
                    return cmd, "", inline_rest, False
                return cmd, inline_rest, "", False
            if _NPAY_BODY_START_RE.match(inline_rest):
                return cmd, "", f"{inline_rest}\n{body}", False
            return cmd, inline_rest, body, False
        return cmd, "", body, False

    # long-paste가 앞에 붙고 사용자가 뒤에 '/npay [지시어]'를 입력한 경우 폴백
    last_non_empty_idx = -1
    for idx in range(len(lines) - 1, -1, -1):
        if lines[idx].strip():
            last_non_empty_idx = idx
            break
    if last_non_empty_idx > 0:
        last_match = _CMD_LINE_RE.match(lines[last_non_empty_idx])
        if last_match:
            cmd = last_match.group(1)
            instr = (last_match.group(2) or "").strip()
            body = "\n".join(lines[:last_non_empty_idx]).strip()
            if body:
                return cmd, instr, body, False

    if _NPAY_AUTO_PREFIX_RE.match(user_text):
        return "/npay", "", stripped, True

    return None


def extract_npay_command(user_text: str) -> tuple[str, str, str] | None:
    """사용자 입력에서 (/npay|/네이버페이, 지시어, 네이버페이 본문)을 추출한다.

    프론트엔드 long-paste 조합으로 인해 '/npay'가 첫 줄 또는 마지막 줄에 위치할 수 있으며,
    커맨드 없이 '네이버페이수입지출'(공백 허용)로 시작하는 경우에도 자동 감지한다.
    """
    extracted = _extract_npay_command_with_source(user_text)
    if extracted is None:
        return None
    cmd, instr, body, _auto = extracted
    return cmd, instr, body


def _build_usage_help(command: str) -> str:
    return (
        f"### 💳 `{command}` 사용법\n\n"
        "- **즉시 파싱·집계 (토큰 0 소모)**:\n"
        f"  `{command}` 입력 후 네이버페이 수입·지출 전체 복사 텍스트를 붙여넣고 전송하세요.\n"
        "- **파싱 후 AI 분석·볼트 반영**:\n"
        f"  `{command} 식비 상세 분석 및 볼트에 저장해줘` 처럼 첫 줄에 지시어를 적고 다음 줄에 복사 텍스트를 붙여넣으세요.\n"
        "- 지원 별칭: `/npay`, `/네이버페이`"
    )


def _save_parsed_artifacts(
    stmt: Any,
    rec: dict[str, Any],
    summary_text: str,
    np_mod: Any,
    output_dir: str = NPAY_PARSED_DIR,
) -> tuple[str, str]:
    """파싱된 JSON과 요약 마크다운 파일을 저장하고 (json_path, summary_path)를 반환한다."""
    os.makedirs(output_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:6]
    month_tag = f"{stmt.month_summary.month}m" if stmt.month_summary.month else "unknown"
    base_name = f"npay_{ts}_{month_tag}_{short_id}"

    json_path = os.path.join(output_dir, f"{base_name}.json")
    summary_path = os.path.join(output_dir, f"{base_name}_summary.md")

    eff_tx = [t for t in stmt.all_transactions if t.is_effective]
    payload = {
        "month_summary": asdict(stmt.month_summary),
        "reconciliation": rec,
        "by_category": np_mod.aggregate_by_field(eff_tx, "category"),
        "by_payment_method": np_mod.aggregate_by_field(eff_tx, "payment_method"),
        "transactions": [
            {**asdict(t), "is_effective": t.is_effective}
            for t in stmt.all_transactions
        ],
    }

    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(payload, jf, ensure_ascii=False, indent=2)

    day_rows = ["", "[일별 요약]"]
    for d in stmt.days:
        day_rows.append(
            f"  - {d.day}일 ({d.weekday}): 헤더 {d.header_count}건({d.header_amount:+,}원) / "
            f"파싱 {d.parsed_count}건 / 실거래 {d.effective_amount:+,}원"
        )
    full_md = summary_text + "\n" + "\n".join(day_rows) + "\n"
    with open(summary_path, "w", encoding="utf-8") as sf:
        sf.write(full_md)

    return json_path, summary_path


def _infer_statement_year(month: int | None, today: datetime.date | None = None) -> int:
    """파싱된 월과 현재 날짜를 기준으로 연도를 추론한다 (연말·연초 경계 보정)."""
    ref = today or datetime.date.today()
    if month is None:
        return ref.year
    if month - ref.month >= 2:
        return ref.year - 1
    return ref.year


def _atomic_write_text(path: str, content: str) -> None:
    """임시 파일에 쓴 뒤 os.replace로 원자적으로 교체한다."""
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as tf:
        tf.write(content)
    os.replace(tmp_path, path)


def _upsert_vault_note(path: str, header_prefix: str, auto_body: str) -> None:
    """기존 수동 노트를 보존하면서 NPAY_AUTO 마커 구간만 멱등 갱신한다."""
    marked_block = f"{NPAY_AUTO_START}\n{auto_body.rstrip()}\n{NPAY_AUTO_END}\n"
    if not os.path.exists(path):
        _atomic_write_text(path, header_prefix.rstrip() + "\n\n" + marked_block)
        return

    with open(path, "r", encoding="utf-8") as rf:
        existing = rf.read()

    if NPAY_AUTO_START in existing and NPAY_AUTO_END in existing:
        start_idx = existing.index(NPAY_AUTO_START)
        end_idx = existing.index(NPAY_AUTO_END) + len(NPAY_AUTO_END)
        updated = existing[:start_idx] + marked_block.rstrip() + existing[end_idx:]
        _atomic_write_text(path, updated)
        return

    # 수동 작성 노트가 이미 있는 경우 백업 후 하단에 자동 파싱 섹션 추가
    bak_path = f"{path}.{time.strftime('%Y%m%d_%H%M%S')}.bak"
    shutil.copy2(path, bak_path)
    sep = "\n\n---\n\n" if existing.strip() else ""
    _atomic_write_text(path, existing.rstrip() + sep + marked_block)


def _esc_md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def _format_ledger_amount_and_flag(tx: Any) -> tuple[str, str]:
    amt = tx.raw_amount
    if tx.is_own_transfer:
        return f"{amt:+,}원", "➖ 제외(내계좌이체)"
    if tx.is_card_bill:
        return f"{amt:+,}원", "➖ 제외(카드청구서)"
    if tx.is_void_cancel:
        return f"{amt:+,}원", "➖ 제외(미청구취소)"
    if amt > 0:
        return f'<span style="color:#2e9b3f">{amt:+,}원</span>', "✅ 실수입"
    if amt < 0:
        return f'<span style="color:#e03131">{amt:+,}원</span>', "✅ 실지출"
    return "0원", "✅ 0원"


def _build_vault_ledger_note(stmt: Any, rec: dict[str, Any], year: int, month: int) -> tuple[str, str]:
    header = (
        "---\n"
        "tags: [가계부, 거래내역, 금융]\n"
        "---\n\n"
        f"관련 문서: [[가계부 대시보드]] · [[{year}년 {month}월 수입 및 지출 분석]]"
    )
    lines = [
        f"## 📒 {year}년 {month}월 전체 거래내역 원장 (네이버페이 자동 파싱)",
        "",
        f"> 파싱 일시: {time.strftime('%Y-%m-%d %H:%M')} · 총 **{rec['days_total']}일 / 원본 {rec['total_transactions']}건** "
        f"(실거래 **{rec['effective_transactions']}건**, 제외 {rec['total_transactions'] - rec['effective_transactions']}건)",
        f"> 요약 분석: [[{year}년 {month}월 수입 및 지출 분석]]",
        "",
        "| 일자 | 카테고리 | 가맹점 / 내역 | 결제수단 | 금액 | 상태(구분) | 실가계부 반영 |",
        "| :---: | :--- | :--- | :--- | ---: | :--- | :--- |",
    ]
    for tx in stmt.all_transactions:
        date_col = f"{tx.day}일 ({tx.weekday})"
        cat_col = _esc_md_cell(tx.point_profile if tx.is_point and tx.point_profile else tx.category)
        merch_col = _esc_md_cell(tx.merchant)
        if tx.detail_memo:
            merch_col += f" *({_esc_md_cell(tx.detail_memo)})*"
        method_col = _esc_md_cell(tx.payment_method)
        if tx.is_point and tx.point_count is not None:
            method_col = f"{tx.point_count}건"
        elif tx.extra_methods:
            method_col = f"{method_col} {tx.extra_methods}".strip()
        amt_col, flag_col = _format_ledger_amount_and_flag(tx)
        status_col = _esc_md_cell(tx.status)
        lines.append(
            f"| {date_col} | {cat_col} | {merch_col} | {method_col} | {amt_col} | {status_col} | {flag_col} |"
        )
    return header, "\n".join(lines)


def _build_vault_analysis_note(
    stmt: Any, rec: dict[str, Any], np_mod: Any, year: int, month: int
) -> tuple[str, str]:
    ms = stmt.month_summary
    eff_tx = [t for t in stmt.all_transactions if t.is_effective]
    by_cat = np_mod.aggregate_by_field(eff_tx, "category")
    by_method = np_mod.aggregate_by_field(eff_tx, "payment_method")

    header = (
        "---\n"
        "tags:\n"
        "  - 금융\n"
        "  - 지출\n"
        "  - 가계부\n"
        "---\n\n"
        f"관련 문서: [[가계부 대시보드]] · [[{year}년 {month}월 거래내역]] · [[고정지출 현황]]"
    )
    lines = [
        f"# 📊 {year}년 {month}월 수입 및 지출 분석 (네이버페이 자동 파싱)",
        "",
        f"> 파싱 일시: {time.strftime('%Y-%m-%d %H:%M')} · 원본 **{rec['total_transactions']}건** 중 실거래 **{rec['effective_transactions']}건** 집계 "
        f"(일별 건수 불일치 {len(rec['count_mismatches'])}일 · 금액 차이 {len(rec['amount_mismatches'])}일)",
        "",
        f"## 📌 1. {month}월 월간 총괄 요약",
        "",
        "| 구분 | 네이버페이 원본 요약 | 실거래 파싱 집계 | 비고 |",
        "| :--- | :---: | :---: | :--- |",
        f"| 🟢 **총 수입** | **{ms.income or 0:+,}원** | **{rec['effective_income']:+,}원** | 양수 결제취소(환불) {rec['positive_refunds']}건 포함 |",
        f"| 🔴 **총 지출** | **{ms.expense or 0:+,}원** | **{rec['effective_expense']:+,}원** | 내계좌이체 {rec['own_transfers_excluded']}·청구서 {rec['card_bills_excluded']}·음수취소 {rec['void_cancels_excluded']}건 제외 |",
        f"| ⚖️ **월간 수지차** | **{ms.net or 0:+,}원** | **{rec['effective_net']:+,}원** | 상세 원장: [[{year}년 {month}월 거래내역]] |",
        "",
        f"## 💳 2. {month}월 결제수단·카드별 집계 (실거래)",
        "",
        "| 결제수단 / 카드 | 건수 | 수입 | 지출 | 순합계 |",
        "| :--- | :---: | ---: | ---: | ---: |",
    ]
    for method, v in by_method.items():
        lines.append(
            f"| **{_esc_md_cell(method)}** | {v['count']}건 | {v['income']:+,}원 | {v['expense']:+,}원 | **{v['net']:+,}원** |"
        )
    lines.extend([
        "",
        f"## 💰 3. {month}월 카테고리별 집계 (실거래)",
        "",
        "| 카테고리 | 건수 | 수입 | 지출 | 순합계 |",
        "| :--- | :---: | ---: | ---: | ---: |",
    ])
    for cat, v in by_cat.items():
        lines.append(
            f"| **{_esc_md_cell(cat)}** | {v['count']}건 | {v['income']:+,}원 | {v['expense']:+,}원 | **{v['net']:+,}원** |"
        )
    return header, "\n".join(lines)


def _save_vault_notes(
    stmt: Any,
    rec: dict[str, Any],
    np_mod: Any,
    vault_dir: str | None = None,
) -> tuple[str, str]:
    """Obsidian 볼트 가계부 폴더에 거래내역 및 수입·지출 분석 노트를 저장한다."""
    if vault_dir is None:
        if not WORKDIR or not os.path.isdir(WORKDIR):
            return "", ""
        target_dir = os.path.join(WORKDIR, NPAY_VAULT_SUBDIR)
    elif not vault_dir:
        return "", ""
    else:
        target_dir = vault_dir

    month = stmt.month_summary.month or datetime.date.today().month
    year = _infer_statement_year(month)

    ledger_path = os.path.join(target_dir, f"{year}년 {month}월 거래내역.md")
    analysis_path = os.path.join(target_dir, f"{year}년 {month}월 수입 및 지출 분석.md")

    l_hdr, l_body = _build_vault_ledger_note(stmt, rec, year, month)
    a_hdr, a_body = _build_vault_analysis_note(stmt, rec, np_mod, year, month)

    _upsert_vault_note(ledger_path, l_hdr, l_body)
    _upsert_vault_note(analysis_path, a_hdr, a_body)
    return analysis_path, ledger_path


def _format_direct_reply(
    stmt: Any,
    rec: dict[str, Any],
    np_mod: Any,
    json_path: str,
    summary_path: str,
    vault_analysis_path: str = "",
    vault_ledger_path: str = "",
) -> str:
    ms = stmt.month_summary
    month_label = f"{ms.month}월" if ms.month else "전체"
    eff_tx = [t for t in stmt.all_transactions if t.is_effective]
    by_cat = np_mod.aggregate_by_field(eff_tx, "category")
    by_method = np_mod.aggregate_by_field(eff_tx, "payment_method")

    lines = [
        f"### 💳 네이버페이 {month_label} 파싱·검증 완료 (AGY 미호출 · 즉시 처리)",
        "",
        f"- **거래 건수**: 전체 **{rec['total_transactions']}건** ({rec['days_total']}일) → 실거래 **{rec['effective_transactions']}건**",
        f"  - 제외: 내 계좌 이체 {rec['own_transfers_excluded']}건 · 청구서 {rec['card_bills_excluded']}건 · 음수 결제취소 {rec['void_cancels_excluded']}건",
        f"- **월 요약 헤더**: 합계 `{ms.net or 0:+,}원` (수입 `{ms.income or 0:+,}원` / 지출 `{ms.expense or 0:+,}원`)",
        f"- **실거래 집계**: 합계 `{rec['effective_net']:+,}원` (수입 `{rec['effective_income']:+,}원` / 지출 `{rec['effective_expense']:+,}원`)",
        f"- **일별 검증**: 건수 불일치 **{len(rec['count_mismatches'])}일** · 금액 차이 **{len(rec['amount_mismatches'])}일**",
        "",
        "#### 📊 카테고리별 집계 (실거래)",
        "| 카테고리 | 건수 | 수입 | 지출 | 순합계 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for cat, v in by_cat.items():
        lines.append(
            f"| {cat} | {v['count']}건 | {v['income']:+,}원 | {v['expense']:+,}원 | **{v['net']:+,}원** |"
        )

    lines.extend([
        "",
        "#### 💳 결제수단·카드별 집계 (실거래)",
        "| 결제수단 | 건수 | 수입 | 지출 | 순합계 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ])
    for method, v in by_method.items():
        lines.append(
            f"| {method} | {v['count']}건 | {v['income']:+,}원 | {v['expense']:+,}원 | **{v['net']:+,}원** |"
        )

    lines.extend([
        "",
        "#### 📁 저장된 파싱 산출물",
        f"- JSON: `{json_path}`",
        f"- 요약 MD: `{summary_path}`",
    ])
    if vault_analysis_path or vault_ledger_path:
        lines.extend(["", "#### 🗂️ Obsidian 볼트 자동 저장 완료"])
        if vault_analysis_path:
            lines.append(f"- 분석 노트: `{vault_analysis_path}`")
        if vault_ledger_path:
            lines.append(f"- 거래원장: `{vault_ledger_path}`")
    return "\n".join(lines)


def _format_agent_prompt(
    instruction: str,
    summary_text: str,
    json_path: str,
    summary_path: str,
    raw_char_count: int,
    vault_analysis_path: str = "",
    vault_ledger_path: str = "",
) -> str:
    vault_lines = ""
    if vault_analysis_path or vault_ledger_path:
        vault_lines = (
            f"- 저장된 볼트 분석 노트: `{vault_analysis_path}`\n"
            f"- 저장된 볼트 거래원장: `{vault_ledger_path}`\n"
        )
    return (
        "[네이버페이 선(先)파싱 완료 — 압축 요약 및 저장 경로]\n"
        f"백엔드 파서가 사용자의 네이버페이 원본 텍스트({raw_char_count:,}자)를 사전 파싱·검증해 Obsidian 볼트와 내부 캐시에 저장했습니다.\n"
        "원본 전체를 다시 요청하지 말고 아래 요약과 저장된 파일을 활용해 사용자 지시를 처리하세요.\n\n"
        f"- 저장된 JSON 경로: `{json_path}`\n"
        f"- 저장된 요약 MD 경로: `{summary_path}`\n"
        f"{vault_lines}\n"
        f"[사용자 지시]\n{instruction}\n\n"
        f"[사전 파싱 요약]\n{summary_text}"
    )


def prepare_npay_turn(
    user_text: str,
    *,
    attached_files: list[str] | None = None,
    output_dir: str = NPAY_PARSED_DIR,
    vault_dir: str | None = None,
) -> NpayPreparseResult | None:
    """'/npay' 또는 '/네이버페이' 커맨드를 감지하고 선파싱 결과를 반환한다."""
    extracted = _extract_npay_command_with_source(user_text)
    if extracted is None:
        return None

    cmd, instruction, body, auto_detected = extracted

    # 본문이 비어있고 첨부된 텍스트 파일이 있으면 본문으로 읽기 시도
    if not body and attached_files:
        for path in attached_files:
            if isinstance(path, str) and os.path.isfile(path) and path.lower().endswith((".txt", ".log", ".md")):
                try:
                    with open(path, "r", encoding="utf-8") as af:
                        body = af.read().strip()
                    if body:
                        break
                except Exception as exc:
                    logger.warning("[npay_command] 첨부 파일 읽기 실패(%s): %s", path, exc)

    if not body:
        return NpayPreparseResult(
            mode="error_help",
            command=cmd,
            instruction=instruction,
            reply_text=_build_usage_help(cmd),
        )

    try:
        np_mod = _load_parser_module()
        stmt = np_mod.parse_naverpay_text(body)
        rec = np_mod.reconcile_statement(stmt)
    except Exception as exc:
        if auto_detected:
            logger.warning("[npay_command] 자동 감지 파싱 오류 (일반 턴 폴백): %s", exc)
            return None
        logger.error("[npay_command] 파싱 오류: %s", exc, exc_info=True)
        return NpayPreparseResult(
            mode="error_help",
            command=cmd,
            instruction=instruction,
            reply_text=f"⚠️ 네이버페이 텍스트 파싱 중 오류가 발생했습니다: `{exc}`",
        )

    if rec["days_total"] == 0 and rec["total_transactions"] == 0:
        if auto_detected:
            return None
        return NpayPreparseResult(
            mode="error_help",
            command=cmd,
            instruction=instruction,
            reply_text=(
                "⚠️ 유효한 네이버페이 수입·지출 내역(일별 헤더 또는 `사용금액...원` 블록)을 찾지 못했습니다.\n\n"
                + _build_usage_help(cmd)
            ),
        )

    summary_text = np_mod.format_summary(stmt)
    json_path, summary_path = _save_parsed_artifacts(
        stmt, rec, summary_text, np_mod, output_dir=output_dir
    )
    vault_analysis_path, vault_ledger_path = _save_vault_notes(
        stmt, rec, np_mod, vault_dir=vault_dir
    )

    if instruction:
        agent_prompt = _format_agent_prompt(
            instruction=instruction,
            summary_text=summary_text,
            json_path=json_path,
            summary_path=summary_path,
            raw_char_count=len(body),
            vault_analysis_path=vault_analysis_path,
            vault_ledger_path=vault_ledger_path,
        )
        return NpayPreparseResult(
            mode="agent",
            command=cmd,
            instruction=instruction,
            agent_prompt=agent_prompt,
            json_path=json_path,
            summary_path=summary_path,
            vault_analysis_path=vault_analysis_path,
            vault_ledger_path=vault_ledger_path,
            month=stmt.month_summary.month,
            total_transactions=rec["total_transactions"],
            effective_transactions=rec["effective_transactions"],
        )

    reply_text = _format_direct_reply(
        stmt,
        rec,
        np_mod,
        json_path,
        summary_path,
        vault_analysis_path=vault_analysis_path,
        vault_ledger_path=vault_ledger_path,
    )
    return NpayPreparseResult(
        mode="direct",
        command=cmd,
        instruction="",
        reply_text=reply_text,
        json_path=json_path,
        summary_path=summary_path,
        vault_analysis_path=vault_analysis_path,
        vault_ledger_path=vault_ledger_path,
        month=stmt.month_summary.month,
        total_transactions=rec["total_transactions"],
        effective_transactions=rec["effective_transactions"],
    )
