"""memory_rebalance — LLM(flash low) 비동기 메모리 정제 및 자동 리밸런싱 엔진."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from typing import Any

from bot.master.memory_store import (
    _cascade_overflow_unlocked,
    _compact_and_dedup_unlocked,
    _load_unlocked,
    _lock,
    _reconcile_task_statuses_unlocked,
    _save_unlocked,
    _snapshot_unlocked,
    update_memory_item_text,
)
from bot.master.memory_text import (
    AUTO_SUMMARY_KINDS,
    AUTO_SUMMARY_MAX_CHARS,
    TIERS,
    _compact_prompt_tag,
    _now,
    _smart_clip,
    clean_memory_markdown,
    normalize_agent_id,
)

logger = logging.getLogger(__name__)

LLM_SUMMARY_MODEL = os.environ.get("OSHYUN_BOT_MEMORY_LLM_MODEL", "gemini-4-hydrogen")
LLM_SUMMARY_EFFORT = os.environ.get("OSHYUN_BOT_MEMORY_LLM_EFFORT", "low")
_llm_env = os.environ.get("OSHYUN_BOT_LLM_MEMORY_SUMMARY", "").strip().lower()
if _llm_env in ("1", "true", "yes", "on"):
    LLM_SUMMARY_ENABLED = True
elif _llm_env in ("0", "false", "no", "off"):
    LLM_SUMMARY_ENABLED = False
else:
    LLM_SUMMARY_ENABLED = "unittest" not in sys.modules

_bg_refine_tasks: set[asyncio.Task[Any]] = set()


async def _run_flash_low_summary(raw_text: str, *, kind: str, title: str) -> str:
    """경량 모델(flash low)로 원문을 개행 없는 1문장 핵심 요약으로 압축한다."""
    from bot.engine.agy_wrapper import run_agy_cli

    prompt = (
        "다음 에이전트 기억을 메모리 저장용으로 '사용자가 무엇을 요청/관심 가졌고, 어떤 답변/조치를 했는지' "
        "맥락이 자연스럽게 드러나도록 핵심 팩트·결론·수치·파일명만 남겨 개행 없는 평문 1문장(최대 100자)으로 요약하라.\n"
        "규칙: 마크다운·이모지·번호목록·인사말·상투어('확인했습니다', '진행할까요?' 등)·"
        "room-/mt- ID·'[제목]' 괄호 나열·'Q:/A:' 접두어 금지. 요약문만 출력.\n\n"
        f"유형: {kind}\n"
        f"제목(관심사/주제): {title}\n"
        f"원문:\n{str(raw_text or '')[:1500]}"
    )
    extra = ["--model", LLM_SUMMARY_MODEL, "--effort", LLM_SUMMARY_EFFORT, "--sandbox"]
    res = await run_agy_cli(prompt, timeout_sec=20, extra_args=extra)
    if res.exit_status != "NORMAL" or not (res.stdout or "").strip():
        return ""
    cleaned = clean_memory_markdown(res.stdout.strip())
    cleaned = " ".join(cleaned.split()).strip(" \"'·-:;")
    return _smart_clip(cleaned, AUTO_SUMMARY_MAX_CHARS)


async def _refine_memory_item_bg(
    item_id: str,
    raw_text: str,
    *,
    kind: str,
    title: str,
    existing_text: str,
    agent_id: str = "master",
) -> None:
    try:
        summarized = await _run_flash_low_summary(raw_text, kind=kind, title=title)
        if not summarized or len(summarized) < 6:
            return
        short_tag, _ = _compact_prompt_tag(existing_text)
        final_text = f"{short_tag} {summarized}".strip() if (short_tag and not summarized.startswith("[")) else summarized
        update_memory_item_text(item_id, final_text, llm_summarized=True, agent_id=agent_id)
    except Exception as exc:
        logger.debug("[master_memory] LLM 백그라운드 요약 생략 (id=%s): %s", item_id, exc)


def _schedule_llm_refine(
    item_id: str,
    raw_text: str,
    *,
    kind: str,
    title: str,
    existing_text: str,
    agent_id: str = "master",
) -> None:
    if not LLM_SUMMARY_ENABLED or kind not in AUTO_SUMMARY_KINDS:
        return
    if len(str(raw_text or "").strip()) < 45:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if len(_bg_refine_tasks) >= 4:
        return
    task = loop.create_task(
        _refine_memory_item_bg(
            item_id,
            raw_text,
            kind=kind,
            title=title,
            existing_text=existing_text,
            agent_id=agent_id,
        )
    )
    _bg_refine_tasks.add(task)
    task.add_done_callback(_bg_refine_tasks.discard)


def _format_age_label(ts: float, now: float) -> str:
    diff = max(0, int(now - float(ts or now)))
    if diff < 3600:
        return f"{max(1, diff // 60)}분 전"
    if diff < 86400:
        return f"{diff // 3600}시간 전"
    return f"{diff // 86400}일 전"


async def _run_flash_low_rebalance_batch(
    candidates: list[dict[str, Any]],
    *,
    now: float,
) -> dict[str, dict[str, str]]:
    """flash low 모델 1회 호출로 후보 항목들의 핵심 요약 및 적정 계층(hot/warm/cold/freeze)을 판단한다."""
    if not candidates:
        return {}
    from bot.engine.agy_wrapper import run_agy_cli

    compact_payload = [
        {
            "id": it["id"],
            "tier": it["tier"],
            "age": _format_age_label(float(it.get("updatedAt") or it.get("createdAt") or now), now),
            "kind": it.get("kind") or "note",
            "title": str(it.get("title") or "")[:40],
            "userIntent": str(it.get("userIntent") or "")[:48],
            "text": str(it.get("text") or "")[:240],
            "needsSummary": not bool(it.get("llmSummarized")),
        }
        for it in candidates
    ]
    prompt = (
        "너는 마스터 에이전트 4계층 메모리(hot→warm→cold→freeze) 리밸런싱 관리자다.\n"
        "아래 항목 목록을 보고 각 항목의 (1) 보존 가치 및 적정 계층(`tier`: `hot|warm|cold|freeze|delete`)을 판단하고, "
        "(2) 유지할 항목 중 `needsSummary=true`이거나 원문이 지저분하면 '사용자의 질문/관심사와 그에 대한 답변/조치 맥락'이 "
        "자연스럽게 드러나는 개행 없는 평문 1문장(최대 100자, 마크다운/이모지/ID/'[제목]' 괄호/'Q:/A:' 접두어/상투어 금지)으로 `summary`를 작성하라.\n\n"
        "엄격한 삭제(`delete`) 기준 — 다음에 해당하면 무조건 `\"tier\": \"delete\"`로 분류하라:\n"
        "- 시스템 내부 개발·코드 수정·버그픽스 히스토리 (예: 함수/파일 수정, 렌더링 오류 수정, UI/버튼/슬라이더 개편, 단위 테스트 통과, 내부 리셋/재부착/유사도 로직, 스킬/프레임워크 설정 변경 완료 이력)\n"
        "- 무의미한 정기점검·스케줄 패스 로그 (예: 토큰 버닝 기준 미달 패스, 이상 없음, 메모리 리밸런싱 자체 실행 완료 보고)\n"
        "- 단순 인사, 일회성 확인, 다른 항목과 내용이 겹치는 중복 기억\n\n"
        "보존할 가치 있는 기억 및 계층 배치 기준:\n"
        "- hot (최대 8건): **현재 진행 중·미완결 사용자 작업**, **사용자의 선호·지시·규칙**, **최근 핵심 의사결정**\n"
        "- warm (최대 16건): 최근 완료된 **옵시디언 볼트 지식/개인 기록**(가계부, 건강, 진료, 보험, 차량, 주유, 카드, 주식, 일정 등) 중 단기 참조 맥락\n"
        "- cold (최대 32건): 완전히 종결된 과거 볼트 작업, 일회성 유용한 조회 결과\n"
        "- freeze (최대 100건): 오래되었으나 장기 보존 가치가 있는 개인 기록·아카이브\n\n"
        "반드시 JSON 배열만 출력하라. 형식:\n"
        '[{"id":"...","tier":"hot|warm|cold|freeze|delete","summary":"...(변경 불필요 또는 delete 시 빈 문자열)"}]\n\n'
        f"항목 목록:\n{json.dumps(compact_payload, ensure_ascii=False)}"
    )
    extra = ["--model", LLM_SUMMARY_MODEL, "--effort", LLM_SUMMARY_EFFORT, "--sandbox"]
    res = await run_agy_cli(prompt, timeout_sec=30, extra_args=extra)
    if res.exit_status != "NORMAL" or not (res.stdout or "").strip():
        return {}

    raw_out = res.stdout.strip()
    m = re.search(r"\[[\s\S]*\]", raw_out)
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
    except Exception:
        return {}
    if not isinstance(parsed, list):
        return {}

    decisions: dict[str, dict[str, str]] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        eid = str(entry.get("id") or "").strip()
        if not eid:
            continue
        new_tier = str(entry.get("tier") or "").strip().lower()
        action = str(entry.get("action") or "").strip().lower()
        if action in ("delete", "remove") or new_tier in ("delete", "remove"):
            resolved_tier = "delete"
        elif new_tier in TIERS:
            resolved_tier = new_tier
        else:
            resolved_tier = ""
        decisions[eid] = {
            "tier": resolved_tier,
            "summary": str(entry.get("summary") or "").strip(),
        }
    return decisions


async def rebalance_memory_with_llm(*, agent_id: str = "master") -> dict[str, Any]:
    """flash low 요약 + 계층 승격/강등 판단을 수행한 뒤 중복 병합 및 용량 리밸런싱을 완료한다."""
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    candidates: list[dict[str, Any]] = []
    if LLM_SUMMARY_ENABLED:
        with _lock:
            data = _load_unlocked(norm_agent)
            if _reconcile_task_statuses_unlocked(data, now=now, agent_id=norm_agent):
                _save_unlocked(data, now=now, agent_id=norm_agent)
            pool: list[dict[str, Any]] = []
            for t in ("hot", "warm", "cold"):
                pool.extend(data["tiers"][t])
            pool.extend(data["tiers"]["freeze"][-12:])
            candidates = [dict(it) for it in pool[:60]]

    decisions: dict[str, dict[str, str]] = {}
    if candidates:
        try:
            decisions = await _run_flash_low_rebalance_batch(candidates, now=now)
        except Exception as exc:
            logger.debug("[master_memory] LLM 리밸런싱 배치 생략: %s", exc)
            decisions = {}

    tier_rank = {t: idx for idx, t in enumerate(TIERS)}
    summarized_cnt = 0
    promoted_cnt = 0
    demoted_cnt = 0
    purged_cnt = 0

    with _lock:
        data = _load_unlocked(norm_agent)
        if decisions:
            id_to_item: dict[str, tuple[str, dict[str, Any]]] = {}
            for t in TIERS:
                for it in data["tiers"][t]:
                    if it.get("id"):
                        id_to_item[it["id"]] = (t, it)

            for eid, dec in decisions.items():
                found = id_to_item.get(eid)
                if not found:
                    continue
                cur_tier, it = found
                target_tier = dec.get("tier") or ""
                if target_tier == "delete":
                    if it in data["tiers"][cur_tier]:
                        data["tiers"][cur_tier].remove(it)
                        purged_cnt += 1
                    continue

                new_sum = dec.get("summary") or ""
                if new_sum:
                    cleaned = clean_memory_markdown(new_sum)
                    cleaned = " ".join(cleaned.split()).strip(" \"'·-:;")
                    if len(cleaned) >= 6:
                        short_tag, _ = _compact_prompt_tag(str(it.get("text") or ""))
                        final_text = (
                            f"{short_tag} {cleaned}".strip()
                            if (short_tag and not cleaned.startswith("["))
                            else cleaned
                        )
                        final_text = _smart_clip(final_text, AUTO_SUMMARY_MAX_CHARS)
                        if final_text and final_text != it.get("text"):
                            it["text"] = final_text
                            it["chars"] = len(final_text)
                            it["llmSummarized"] = True
                            summarized_cnt += 1

                if target_tier in TIERS and target_tier != cur_tier:
                    if it in data["tiers"][cur_tier]:
                        data["tiers"][cur_tier].remove(it)
                        it["fromTier"] = cur_tier
                        it["movedAt"] = now
                        it["tier"] = target_tier
                        data["tiers"][target_tier].append(it)
                        if tier_rank[target_tier] < tier_rank[cur_tier]:
                            promoted_cnt += 1
                        else:
                            demoted_cnt += 1

        _reconcile_task_statuses_unlocked(data, now=now, agent_id=norm_agent)
        compact_info = _compact_and_dedup_unlocked(data, now=now, agent_id=norm_agent)
        cascade_info = _cascade_overflow_unlocked(data, now=now)
        _save_unlocked(data, now=now, agent_id=norm_agent)
        snap = _snapshot_unlocked(data, agent_id=norm_agent)
        snap["lastOperation"] = {
            "action": "rebalance",
            "purged": purged_cnt + compact_info.get("purged", 0),
            "summarized": summarized_cnt,
            "promoted": promoted_cnt,
            "demoted": demoted_cnt,
            "deduped": compact_info["merged"],
            "compacted": compact_info["compacted"],
            "cleaned": compact_info["cleaned"],
            "cascaded": cascade_info["cascaded"],
            "dropped": cascade_info["dropped"],
        }
        return snap
