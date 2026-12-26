"""memory_rebalance — LLM(flash low) 비동기 메모리 정제 및 자동 리밸런싱 엔진."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from typing import Any

from bot.master.memory_batch import upsert_extracted_memory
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
    MEMORY_CATEGORIES,
    TIERS,
    _compact_prompt_tag,
    _now,
    _smart_clip,
    clean_memory_markdown,
    extract_clean_topic,
    normalize_agent_id,
    normalize_category,
    strip_memory_meta_tags,
)

logger = logging.getLogger(__name__)

LLM_SUMMARY_MODEL = os.environ.get("OSHYUN_BOT_MEMORY_LLM_MODEL", "gemini-helium")
LLM_SUMMARY_EFFORT = os.environ.get("OSHYUN_BOT_MEMORY_LLM_EFFORT", "low")
_llm_env = os.environ.get("OSHYUN_BOT_LLM_MEMORY_SUMMARY", "").strip().lower()
if _llm_env in ("1", "true", "yes", "on"):
    LLM_SUMMARY_ENABLED = True
elif _llm_env in ("0", "false", "no", "off"):
    LLM_SUMMARY_ENABLED = False
else:
    LLM_SUMMARY_ENABLED = "unittest" not in sys.modules

_bg_refine_tasks: set[asyncio.Task[Any]] = set()
_agent_extract_locks: dict[str, asyncio.Lock] = {}


def _get_extract_lock(agent_id: str) -> asyncio.Lock:
    lock = _agent_extract_locks.get(agent_id)
    if lock is None:
        lock = asyncio.Lock()
        _agent_extract_locks[agent_id] = lock
    return lock


async def extract_and_upsert_turn_memories(
    *,
    user_text: str,
    reply_text: str,
    channel: str = "web",
    room_id: str = "",
    task_id: str = "",
    agent_id: str = "master",
) -> int:
    """채팅 내용을 분석해 기억할 가치가 있는 단위(fact/preference/rule/decision/qa/interest/task)만 추출·병합한다."""
    if not LLM_SUMMARY_ENABLED:
        return 0
    norm_agent = normalize_agent_id(agent_id)
    lock = _get_extract_lock(norm_agent)
    async with lock:
        from bot.engine.agy_wrapper import run_agy_cli

        with _lock:
            data = _load_unlocked(norm_agent)
            existing_pool = []
            for t in ("hot", "warm"):
                for it in data["tiers"][t][-12:]:
                    existing_pool.append({
                        "id": it.get("id"),
                        "tier": t,
                        "category": it.get("category") or "fact",
                        "topic": it.get("topic") or "",
                        "summary": str(it.get("text") or "")[:120],
                    })

        prompt = (
            "너는 개인 비서 봇의 장기·단기 메모리 추출기다.\n"
            "아래 대화 턴을 분석해 '1채팅=1메모리'로 기계적 저장하지 말고, '사용자가 최근 어떤 대화를 했고 어떤 관심사·규칙·선호·결정사항이 있는지' 한눈에 읽히는 고품질 기억만 0~3건 추출하라.\n"
            "단순 인사·일회성 확인·일시적 지시('오늘만 ~해줘')·내부 코드/버그수정 잡담·무의미한 점검 로그·단순 위임 중계('~에이전트에서 ~작업 진행 중이다', '확인/수정 중이다')는 반드시 빈 배열 `[]`을 반환하라.\n\n"
            "카테고리(`category`):\n"
            "- `fact`: 개인/생활/일정/볼트/건강/자산 등 객관적 사실·최근 대화 요약\n"
            "- `preference`: 사용자 취향·선호·비선호\n"
            "- `rule`: 앞으로 계속 지켜야 할 영구 규칙·원칙\n"
            "- `decision`: 확정된 결정사항·변경사항\n"
            "- `qa`: 재참조 가치가 높은 핵심 질문→답변 결론\n"
            "- `interest`: 사용자가 지속적으로 관심 갖는 주제\n"
            "- `task`: 사용자가 직접 챙겨야 하는 지속·후속 추적 작업(`status`: `진행중|완료`, 단순 내부 에이전트 실행 중계 금지)\n\n"
            "규칙:\n"
            "1. 기존 메모리에 동일 주제나 상반되는 선호/결정이 있으면 새 항목을 추가하지 말고 `action: \"update\"`와 해당 `targetId`로 덮어쓰기/병합하라.\n"
            "2. `summary`는 제목과 내용을 기계적으로 쪼개지 않고, 개행 없는 자연스러운 평문 1문장(최대 120자)으로 작성하라. `room-`/`mt-` ID, `Q:`/`A:`, `[제목]`, 이모지, 마크다운, JSON 조각, 상투어 절대 금지.\n"
            "3. `topic`은 꼭 필요할 때만 2~12자 핵심 키워드로 짧게 적고(방 제목 복사나 summary 앞부분 중복 금지), 불필요하면 빈 문자열로 둬라.\n"
            "4. `tier`는 영구 규칙·선호·핵심 결정·지금 당장 이어지는 중요 관심사이면 `hot`, 최근 대화 요약·일반 사실·완료 지식·Q&A는 `warm`으로 지정하라.\n\n"
            "반드시 JSON 배열만 출력하라:\n"
            '[{"action":"add|update","targetId":"(update시 기존 id)","category":"fact|preference|rule|decision|qa|interest|task","topic":"2~14자 주제","summary":"핵심 1문장","status":"진행중|완료|(비작업은 빈문자열)","tier":"hot|warm"}]\n\n'
            f"기존 메모리:\n{json.dumps(existing_pool, ensure_ascii=False)}\n\n"
            f"채널: {channel}\n"
            f"사용자 발화:\n{str(user_text or '')[:900]}\n\n"
            f"에이전트 응답:\n{str(reply_text or '')[:1200]}"
        )
        extra = ["--model", LLM_SUMMARY_MODEL, "--effort", LLM_SUMMARY_EFFORT, "--sandbox"]
        try:
            res = await run_agy_cli(prompt, timeout_sec=25, extra_args=extra)
        except Exception as exc:
            logger.debug("[master_memory] 턴 메모리 추출 LLM 호출 실패: %s", exc)
            return 0
        if res.exit_status != "NORMAL" or not (res.stdout or "").strip():
            return 0

        m = re.search(r"\[[\s\S]*\]", res.stdout.strip())
        if not m:
            return 0
        try:
            parsed = json.loads(m.group(0))
        except Exception:
            return 0
        if not isinstance(parsed, list):
            return 0

        applied = 0
        for entry in parsed[:3]:
            if not isinstance(entry, dict):
                continue
            action = str(entry.get("action") or "add").strip().lower()
            if action == "skip":
                continue
            summary = str(entry.get("summary") or "").strip()
            if not summary or len(summary) < 4:
                continue
            cat = normalize_category(str(entry.get("category") or "fact"), text=summary, status=str(entry.get("status") or ""))
            topic = extract_clean_topic(str(entry.get("topic") or ""), text=summary)
            tier = str(entry.get("tier") or ("hot" if cat in ("rule", "preference", "decision", "task") else "warm")).strip().lower()
            if tier not in ("hot", "warm"):
                tier = "warm"
            target_id = str(entry.get("targetId") or "").strip() if action == "update" else ""
            status = str(entry.get("status") or "").strip()
            res_snap = upsert_extracted_memory(
                text=summary,
                category=cat,
                topic=topic,
                tier=tier,
                status=status,
                target_id=target_id,
                room_id=room_id,
                task_id=task_id,
                agent_id=norm_agent,
                llm_summarized=True,
            )
            if res_snap and res_snap.get("addedItem"):
                applied += 1
        return applied


def _schedule_turn_memory_extraction(
    *,
    user_text: str,
    reply_text: str,
    channel: str = "web",
    room_id: str = "",
    task_id: str = "",
    agent_id: str = "master",
) -> bool:
    """비동기 이벤트 루프에서 채팅 내용 분석·메모리 추출 태스크를 예약한다."""
    if not LLM_SUMMARY_ENABLED:
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    if len(_bg_refine_tasks) >= 6:
        return False
    task = loop.create_task(
        extract_and_upsert_turn_memories(
            user_text=user_text,
            reply_text=reply_text,
            channel=channel,
            room_id=room_id,
            task_id=task_id,
            agent_id=agent_id,
        )
    )
    _bg_refine_tasks.add(task)
    task.add_done_callback(_bg_refine_tasks.discard)
    return True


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
            "category": it.get("category") or "fact",
            "topic": str(it.get("topic") or "")[:24],
            "text": str(it.get("text") or "")[:240],
            "needsSummary": not bool(it.get("llmSummarized")),
        }
        for it in candidates
    ]
    prompt = (
        "너는 마스터 에이전트 4계층 메모리(hot→warm→cold→freeze) 리밸런싱 관리자다.\n"
        "전 계층(HOT/WARM/COLD/FREEZE)을 제목/내용 구분 없는 단일 의미 단위(`category`, `topic`, `summary`)로 통일한다.\n"
        "각 항목의 (1) 보존 가치 및 적정 계층(`tier`: `hot|warm|cold|freeze|delete`), "
        "(2) `category`(`fact|preference|rule|decision|qa|interest|task`)와 짧은 `topic`(2~14자), "
        "(3) `needsSummary=true`이거나 원문에 ID/태그가 섞여 있으면 개행 없는 평문 1문장(최대 100자, 마크다운/이모지/ID/'[제목]'/'Q:/A:'/상투어 금지)으로 `summary`를 작성하라.\n\n"
        "엄격한 삭제(`delete`) 기준:\n"
        "- `[완료|room-...|mt-...]` 같은 빈 태그 파편, 깨진 JSON 조각\n"
        "- '~에이전트에서 ~작업 진행 중이다' 같은 단순 위임/진행중 중계 문구\n"
        "- 시스템 내부 개발·코드 수정·버그픽스 히스토리\n"
        "- 무의미한 정기점검·스케줄 패스 로그 (이상 없음, 리밸런싱 완료 등)\n"
        "- 단순 인사, 일회성 확인, 다른 항목과 중복되는 기억\n\n"
        "계층 배치 기준:\n"
        "- hot (최대 8건): 영구 규칙·선호, 최신 핵심 결정, 지금 당장 이어지는 중요 관심사/활성 작업\n"
        "- warm (최대 16건): 최근 나눈 대화 요약, 완료된 볼트 지식/개인 기록/관심사/핵심 Q&A\n"
        "- cold (최대 32건): 종결된 과거 기록·참조용 사실\n"
        "- freeze (최대 100건): 장기 보존 아카이브\n\n"
        "반드시 JSON 배열만 출력하라:\n"
        '[{"id":"...","tier":"hot|warm|cold|freeze|delete","category":"fact|preference|rule|decision|qa|interest|task","topic":"주제","summary":"...(변경 불필요 또는 delete 시 빈 문자열)"}]\n\n'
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
            "category": str(entry.get("category") or "").strip().lower(),
            "topic": str(entry.get("topic") or "").strip(),
        }
    return decisions


async def rebalance_memory_with_llm(*, agent_id: str = "master") -> dict[str, Any]:
    """flash low 요약 + 계층 승격/강등 판단을 수행한 뒤 중복 병합 및 용량 리밸런싱을 완료한다."""
    norm_agent = normalize_agent_id(agent_id)
    now = _now()
    candidates: list[dict[str, Any]] = []
    candidate_updated_at: dict[str, Any] = {}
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
            candidate_updated_at = {
                str(it["id"]): it.get("updatedAt")
                for it in candidates
                if it.get("id")
            }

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
        now = _now()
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
                if eid in candidate_updated_at and it.get("updatedAt") != candidate_updated_at[eid]:
                    continue
                target_tier = dec.get("tier") or ""
                if target_tier == "delete":
                    if it in data["tiers"][cur_tier]:
                        data["tiers"][cur_tier].remove(it)
                        purged_cnt += 1
                    continue

                new_sum = dec.get("summary") or ""
                if new_sum:
                    cleaned = strip_memory_meta_tags(clean_memory_markdown(new_sum))
                    cleaned = " ".join(cleaned.split()).strip(" \"'·-:;")
                    if len(cleaned) >= 6:
                        final_text = _smart_clip(cleaned, AUTO_SUMMARY_MAX_CHARS)
                        if final_text and final_text != it.get("text"):
                            it["text"] = final_text
                            it["chars"] = len(final_text)
                            it["llmSummarized"] = True
                            summarized_cnt += 1
                new_cat = dec.get("category") or ""
                if new_cat in MEMORY_CATEGORIES:
                    it["category"] = new_cat
                new_topic = dec.get("topic") or ""
                if new_topic:
                    cleaned_topic = extract_clean_topic(new_topic, text=str(it.get("text") or ""))
                    if cleaned_topic:
                        it["topic"] = cleaned_topic
                it.pop("title", None)
                it.pop("userIntent", None)
                it.pop("actionTaken", None)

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
