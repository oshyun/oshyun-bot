"""npay_command — 웹 앱 '/npay'(별칭 '/네이버페이') 선(先)파싱 커맨드 처리기.

사용자가 네이버페이 수입·지출 전체 복사 텍스트를 '/npay <텍스트>' 형태로 보내면
AGY 호출 전에 백엔드에서 즉시 파싱·검증하여 JSON 및 요약 마크다운 파일을 저장한다.
- 추가 지시어가 없으면 AGY를 호출하지 않고(토큰 0 소모) 즉시 파싱 요약을 반환한다.
- 추가 지시어(질문·볼트 반영 등)가 있으면 원본 대신 압축 요약 + 저장 파일 경로만 AGY에 전달한다.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from bot.core.paths import DATA_DIR

logger = logging.getLogger("bot.web.npay_command")

DEFAULT_NPAY_PARSER_PATH = os.path.expanduser(
    "~/.agents/skills/naverpay-parser/scripts/parse_naverpay.py"
)
NPAY_PARSED_DIR = os.path.join(DATA_DIR, "npay", "parsed")

_CMD_LINE_RE = re.compile(r"^\s*(/npay|/네이버페이)(?:(?:\s+)(.*))?$", re.IGNORECASE)
_NPAY_BODY_START_RE = re.compile(
    r"^(?:네이버페이수입지출|목록형 월 수입·지출 요약|일별 수입지출 상세내역|\d{1,2}월$|\d{1,2}일 \((?:월|화|수|목|금|토|일)\)총 사용금액)"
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


def extract_npay_command(user_text: str) -> tuple[str, str, str] | None:
    """사용자 입력에서 (/npay|/네이버페이, 지시어, 네이버페이 본문)을 추출한다.

    프론트엔드 long-paste 조합으로 인해 '/npay'가 첫 줄 또는 마지막 줄에 위치할 수 있어 둘 다 지원한다.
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
                    return cmd, "", inline_rest
                return cmd, inline_rest, ""
            if _NPAY_BODY_START_RE.match(inline_rest):
                return cmd, "", f"{inline_rest}\n{body}"
            return cmd, inline_rest, body
        return cmd, "", body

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
                return cmd, instr, body

    return None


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


def _format_direct_reply(
    stmt: Any,
    rec: dict[str, Any],
    np_mod: Any,
    json_path: str,
    summary_path: str,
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
    return "\n".join(lines)


def _format_agent_prompt(
    instruction: str,
    summary_text: str,
    json_path: str,
    summary_path: str,
    raw_char_count: int,
) -> str:
    return (
        "[네이버페이 선(先)파싱 완료 — 압축 요약 및 저장 경로]\n"
        f"백엔드 파서가 사용자의 네이버페이 원본 텍스트({raw_char_count:,}자)를 사전 파싱·검증해 저장했습니다.\n"
        "원본 전체를 다시 요청하지 말고 아래 요약과 저장된 JSON/요약 파일을 활용해 사용자 지시를 처리하세요.\n\n"
        f"- 저장된 JSON 경로: `{json_path}`\n"
        f"- 저장된 요약 MD 경로: `{summary_path}`\n\n"
        f"[사용자 지시]\n{instruction}\n\n"
        f"[사전 파싱 요약]\n{summary_text}"
    )


def prepare_npay_turn(
    user_text: str,
    *,
    attached_files: list[str] | None = None,
    output_dir: str = NPAY_PARSED_DIR,
) -> NpayPreparseResult | None:
    """'/npay' 또는 '/네이버페이' 커맨드를 감지하고 선파싱 결과를 반환한다."""
    extracted = extract_npay_command(user_text)
    if extracted is None:
        return None

    cmd, instruction, body = extracted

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
        logger.error("[npay_command] 파싱 오류: %s", exc, exc_info=True)
        return NpayPreparseResult(
            mode="error_help",
            command=cmd,
            instruction=instruction,
            reply_text=f"⚠️ 네이버페이 텍스트 파싱 중 오류가 발생했습니다: `{exc}`",
        )

    if rec["days_total"] == 0 and rec["total_transactions"] == 0:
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

    if instruction:
        agent_prompt = _format_agent_prompt(
            instruction=instruction,
            summary_text=summary_text,
            json_path=json_path,
            summary_path=summary_path,
            raw_char_count=len(body),
        )
        return NpayPreparseResult(
            mode="agent",
            command=cmd,
            instruction=instruction,
            agent_prompt=agent_prompt,
            json_path=json_path,
            summary_path=summary_path,
            month=stmt.month_summary.month,
            total_transactions=rec["total_transactions"],
            effective_transactions=rec["effective_transactions"],
        )

    reply_text = _format_direct_reply(stmt, rec, np_mod, json_path, summary_path)
    return NpayPreparseResult(
        mode="direct",
        command=cmd,
        instruction="",
        reply_text=reply_text,
        json_path=json_path,
        summary_path=summary_path,
        month=stmt.month_summary.month,
        total_transactions=rec["total_transactions"],
        effective_transactions=rec["effective_transactions"],
    )
