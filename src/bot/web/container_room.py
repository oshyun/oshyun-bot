"""container_room — 전문가 하위 채팅방 주제 컨테이너 분류·폴백 및 주기적 자동 복구 모듈."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Awaitable, Callable

from bot.web.container_llm import (
    _call_gemini_flash_json,
    _get_owner_lock,
    _safe_confidence,
    logger,
    make_container_id,
)
from bot.web.turn_title import _clean_title, resolve_gemini_api_key

_ROOM_REUSE_CONFIDENCE_MIN = 0.78
_ROOM_CONTAINER_CONFIDENCE_MIN = 0.65

_ROOM_SYSTEM_PROMPT = (
    "당신은 전문가 에이전트 산하 하위 채팅방의 주제 컨테이너 분류기입니다.\n"
    "새 작업 요청(제목+프롬프트)을 보고 다음 중 하나를 JSON으로 결정하세요:\n"
    "1) 'reuse_room': 기존 대기 중인 동일·연속 작업 방을 이어서 실행 (기존 방 재사용이 허용되고 의미적으로 같은 작업일 때만)\n"
    "2) 'existing_container': 새 방을 만들되 기존 주제 컨테이너(containerId) 아래에 배치\n"
    "3) 'new_container': 새 주제 컨테이너(10~24자 한국어 명사구 containerTitle)를 생성하여 배치\n"
    "판단 순서 및 규칙:\n"
    "1. [1순위: 직전 작업·질문과의 연속성] 새 요청이 [직전 하위 작업방]의 작업/결론 또는 [상위 에이전트 최근 질문 흐름]에서 "
    "이어지는 후속 확인·비교·원인 분석·개선 작업인지 먼저 판단하세요. 이어진다면 'existing_container'로 [직전 하위 작업방]의 containerId에 병합하세요.\n"
    "2. [2순위: 비연속 시 분기] 직전 작업과 이어지지 않더라도 [기존 주제 컨테이너 목록]에 동일 주제가 있으면 'existing_container', "
    "완전히 새로운 주제면 'new_container'를 선택하세요.\n"
    "3. [통합 컨테이너명 갱신] 'existing_container'로 병합할 때는 기존 컨테이너명을 단순 반복하지 말고, "
    "기존 컨테이너의 이전 작업과 이번 새 작업을 모두 아우르는 한국어 명사구(10~24자 이내)로 containerTitle을 갱신하여 출력하세요.\n"
    "반드시 아래 JSON 스키마만 출력하세요:\n"
    '{"decision":"reuse_room"|"existing_container"|"new_container",'
    '"targetRoomId":"<기존 roomId 또는 null>",'
    '"containerId":"<기존 containerId 또는 null>",'
    '"containerTitle":"<10~24자 한국어 주제명>",'
    '"confidence":0.0~1.0,"reason":"<15자 이내 짧은 사유>"}'
)


def fallback_room_container(
    title: str,
    message: str,
    existing_containers: list[dict[str, Any]],
    *,
    allow_new_fallback: bool = False,
) -> dict[str, Any] | None:
    """AI 미사용/실패 시 키워드 겹침 기반으로 기존 컨테이너 매칭 폴백을 수행하고 필요 시 신규 컨테이너를 생성한다."""
    clean_title = _clean_title(str(title or ""))
    req_tokens = set(re.findall(r"[가-힣a-z0-9]{2,}", f"{title} {message[:200]}".lower()))
    if existing_containers and req_tokens:
        best_ctr = None
        best_ratio = 0.0
        for ctr in existing_containers:
            cid = str(ctr.get("containerId") or "").strip()
            ctitle = str(ctr.get("containerTitle") or "").strip()
            samples = str(ctr.get("sampleTitles") or "").strip()
            if not cid or not ctitle:
                continue
            c_tokens = set(re.findall(r"[가-힣a-z0-9]{2,}", f"{ctitle} {samples}".lower()))
            if not c_tokens:
                continue
            common = req_tokens & c_tokens
            ratio = len(common) / min(len(req_tokens), len(c_tokens))
            if len(common) >= 2 or ratio >= 0.65:
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_ctr = ctr
        if best_ctr:
            return {
                "decision": "existing_container",
                "targetRoomId": None,
                "containerId": best_ctr["containerId"],
                "containerTitle": best_ctr["containerTitle"],
                "confidence": round(min(0.85, best_ratio), 3),
                "reason": "keyword_fallback",
                "source": "fallback",
            }
    if allow_new_fallback and clean_title:
        fb_title = clean_title[:24]
        return {
            "decision": "new_container",
            "targetRoomId": None,
            "containerId": make_container_id(fb_title),
            "containerTitle": fb_title,
            "confidence": 0.35,
            "reason": "title_fallback_new",
            "source": "fallback_new",
        }
    return None


def classify_room_container_sync(
    title: str,
    message: str,
    *,
    parent_agent_id: str | None = None,
    candidate_rooms: list[dict[str, Any]] | None = None,
    existing_containers: list[dict[str, Any]] | None = None,
    allow_room_reuse: bool = True,
    parent_context: str = "",
    latest_container_id: str | None = None,
    api_key: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """전문가 산하 신규 채팅방 요청의 소속 컨테이너 및 기존 방 재사용 여부를 AI로 판별한다."""
    clean_title = str(title or "").strip()
    clean_msg = str(message or "").strip()
    if not clean_title and not clean_msg:
        return None

    eligible_rooms: dict[str, dict[str, Any]] = {}
    room_lines: list[str] = []
    for idx, r in enumerate((candidate_rooms or [])[:12], 1):
        rid = str(r.get("id") or r.get("roomId") or "").strip()
        if not rid:
            continue
        eligible_rooms[rid] = r
        r_title = str(r.get("title") or rid).strip()
        r_preview = re.sub(r"\s+", " ", str(r.get("preview") or "")).strip()[:200]
        r_cid = str(r.get("containerId") or "").strip()
        r_ctitle = str(r.get("containerTitle") or "").strip()
        ctr_str = f" | 컨테이너={r_ctitle}({r_cid})" if r_cid else ""
        latest_tag = " [직전 하위 작업방]" if idx == 1 else ""
        room_lines.append(f"{idx}. roomId={rid}{latest_tag} | 제목={r_title}{ctr_str} | 최근={r_preview}")

    eligible_containers: dict[str, dict[str, Any]] = {}
    ctr_lines: list[str] = []
    for idx, c in enumerate((existing_containers or [])[:12], 1):
        cid = str(c.get("containerId") or "").strip()
        ctitle = str(c.get("containerTitle") or "").strip()
        if not cid or not ctitle:
            continue
        eligible_containers[cid] = c
        samples = str(c.get("sampleTitles") or "").strip()[:140]
        latest_ctr_tag = " [직전 컨테이너]" if (latest_container_id and cid == latest_container_id) else ""
        ctr_lines.append(f"{idx}. containerId={cid}{latest_ctr_tag} | 이름={ctitle} | 포함방={samples}")

    parent_ctx_block = f"[상위 에이전트 최근 질문 흐름]\n{parent_context.strip()}\n\n" if parent_context and parent_context.strip() else ""
    user_prompt = (
        f"[상위 에이전트] {parent_agent_id or '__core__'}\n"
        f"[새 요청 제목] {clean_title}\n"
        f"[새 요청 본문] {clean_msg[:400]}\n"
        f"[기존 방 재사용 허용] {'예' if allow_room_reuse else '아니오(반드시 새 방)'}\n\n"
        f"{parent_ctx_block}"
        f"[기존 주제 컨테이너 목록]\n" + ("\n".join(ctr_lines) if ctr_lines else "(없음)") + "\n\n"
        f"[기존 하위 채팅방 목록]\n" + ("\n".join(room_lines) if room_lines else "(없음)")
    )

    parsed = _call_gemini_flash_json(_ROOM_SYSTEM_PROMPT, user_prompt, api_key=api_key, timeout=timeout)
    if not parsed and (api_key or resolve_gemini_api_key()):
        parsed = _call_gemini_flash_json(_ROOM_SYSTEM_PROMPT, user_prompt, api_key=api_key, timeout=timeout)
    if not parsed:
        return fallback_room_container(
            clean_title, clean_msg, existing_containers or [], allow_new_fallback=True
        )

    decision = str(parsed.get("decision") or "").strip().lower()
    target_rid = str(parsed.get("targetRoomId") or "").strip() or None
    target_cid = str(parsed.get("containerId") or "").strip() or None
    parsed_ctitle = _clean_title(str(parsed.get("containerTitle") or ""))
    confidence = _safe_confidence(parsed.get("confidence"))
    reason = str(parsed.get("reason") or "").strip()[:60]

    if (
        decision == "reuse_room"
        and allow_room_reuse
        and target_rid in eligible_rooms
        and confidence >= _ROOM_REUSE_CONFIDENCE_MIN
    ):
        matched_room = eligible_rooms[target_rid]
        inherited_cid = matched_room.get("containerId") or (target_cid if target_cid in eligible_containers else None)
        inherited_ctitle = matched_room.get("containerTitle") or (
            eligible_containers[inherited_cid]["containerTitle"]
            if inherited_cid and inherited_cid in eligible_containers
            else (parsed_ctitle or None)
        )
        return {
            "decision": "reuse_room",
            "targetRoomId": target_rid,
            "containerId": inherited_cid,
            "containerTitle": inherited_ctitle,
            "confidence": round(confidence, 3),
            "reason": reason or "ai_room_reuse",
            "source": "ai",
        }

    if decision == "existing_container":
        if (not target_cid or target_cid not in eligible_containers) and latest_container_id and latest_container_id in eligible_containers:
            target_cid = latest_container_id
        if target_cid in eligible_containers and confidence >= _ROOM_CONTAINER_CONFIDENCE_MIN:
            merged_ctitle = (parsed_ctitle[:24] if parsed_ctitle else None) or eligible_containers[target_cid]["containerTitle"]
            return {
                "decision": "existing_container",
                "targetRoomId": None,
                "containerId": target_cid,
                "containerTitle": merged_ctitle,
                "confidence": round(confidence, 3),
                "reason": reason or "ai_container_match",
                "source": "ai",
            }

    if parsed_ctitle:
        norm_parsed = re.sub(r"\s+", " ", parsed_ctitle).strip().lower()
        for cid, c in eligible_containers.items():
            if re.sub(r"\s+", " ", str(c.get("containerTitle") or "")).strip().lower() == norm_parsed:
                return {
                    "decision": "existing_container",
                    "targetRoomId": None,
                    "containerId": cid,
                    "containerTitle": c["containerTitle"],
                    "confidence": round(max(confidence, 0.75), 3),
                    "reason": reason or "ai_container_name_match",
                    "source": "ai",
                }
        return {
            "decision": "new_container",
            "targetRoomId": None,
            "containerId": make_container_id(parsed_ctitle),
            "containerTitle": parsed_ctitle[:24],
            "confidence": round(confidence, 3),
            "reason": reason or "ai_new_container",
            "source": "ai",
        }

    return fallback_room_container(
        clean_title, clean_msg, existing_containers or [], allow_new_fallback=True
    )


_reconcile_lock: asyncio.Lock | None = None
_reconcile_failures: dict[str, tuple[int, float]] = {}
_RECONCILE_MAX_FAILURES = 3
_RECONCILE_FAILURE_COOLDOWN_SEC = 300.0


def _get_reconcile_lock() -> asyncio.Lock:
    global _reconcile_lock
    if _reconcile_lock is None:
        _reconcile_lock = asyncio.Lock()
    return _reconcile_lock


def _parse_msg_ts(raw_ts: Any) -> float:
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    if isinstance(raw_ts, str) and raw_ts.strip():
        try:
            from bot.core.chat_db import parse_iso_to_unix
            return parse_iso_to_unix(raw_ts)
        except Exception:
            return 0.0
    return 0.0


def _build_parent_question_context(
    chat_db_mod: Any,
    parent_agent_id: str | None,
) -> tuple[str, str | None, bool]:
    """상위 에이전트 방의 최근 2개 사용자 질문과 턴 병합 여부를 요약 반환한다."""
    if not parent_agent_id or not chat_db_mod or not hasattr(chat_db_mod, "get_messages"):
        return "", None, False
    try:
        msgs = chat_db_mod.get_messages(parent_agent_id) or []
    except Exception:
        return "", None, False

    now = time.time()
    recent_users: list[dict[str, Any]] = []
    for m in reversed(msgs):
        if (m.get("role") or m.get("sender")) != "user":
            continue
        txt = str(m.get("text") or "").strip()
        if not txt or txt.startswith("[정기 스케줄 실행 요청]") or txt.startswith("[System Event]"):
            continue
        ts = _parse_msg_ts(m.get("createdAt"))
        if ts > 0 and (now - ts) > 7200.0:
            break
        recent_users.append(m)
        if len(recent_users) >= 2:
            break

    if not recent_users:
        return "", None, False
    recent_users.reverse()

    lines: list[str] = []
    gids: list[str] = []
    shared_title: str | None = None
    for idx, m in enumerate(recent_users, 1):
        gid = str(m.get("containerId") or m.get("groupId") or m.get("group_id") or "").strip()
        if gid:
            gids.append(gid)
        t_title = str(m.get("turnTitle") or m.get("containerTitle") or "").strip()
        if t_title:
            shared_title = t_title
        snippet = re.sub(r"\s+", " ", str(m.get("text") or "")).strip()[:160]
        lines.append(f"- 질문 {idx}: {snippet}")

    is_merged = len(recent_users) >= 2 and len(gids) == 2 and gids[0] == gids[1]
    if is_merged:
        if not shared_title and hasattr(chat_db_mod, "list_turn_groups"):
            try:
                for tg in chat_db_mod.list_turn_groups(parent_agent_id, limit=10) or []:
                    if tg.get("groupId") == gids[0]:
                        shared_title = str(tg.get("turnTitle") or tg.get("title") or "").strip() or None
                        break
            except Exception:
                pass
        title_note = f" (통합 제목: {shared_title})" if shared_title else ""
        lines.append(f"※ 위 두 질문은 상위 대화창에서 동일 턴 컨테이너({gids[0]})로 이미 병합됨{title_note}")
    return "\n".join(lines), shared_title, is_merged


async def classify_and_assign_room_container(
    room_id: str,
    *,
    title: str = "",
    message: str = "",
    parent_agent_id: str | None = None,
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """단일 방에 대해 AI/폴백 컨테이너 분류를 수행하고 DB 저장 및 브로드캐스트한다."""
    if not room_id or not chat_db_mod or not hasattr(chat_db_mod, "list_expert_containers"):
        return None
    existing_room = chat_db_mod.get_room(room_id)
    if not existing_room:
        return None
    if not force and existing_room.get("containerId"):
        return None

    eff_parent = existing_room.get("parentAgentId") or parent_agent_id
    eff_title = (title or str(existing_room.get("title") or "")).strip()
    eff_msg = (message or str(existing_room.get("preview") or "")).strip()
    if not eff_msg and hasattr(chat_db_mod, "get_messages"):
        try:
            msgs = chat_db_mod.get_messages(room_id, limit=4)
            for m in msgs:
                txt = str(m.get("text") or "").strip()
                if txt and not txt.startswith("⚠️"):
                    eff_msg = txt[:400]
                    break
        except Exception:
            pass

    async with _get_owner_lock("room_topic", eff_parent or "__core__"):
        containers = (
            chat_db_mod.list_containers("room_topic", eff_parent, limit=24)
            if hasattr(chat_db_mod, "list_containers")
            else chat_db_mod.list_expert_containers(parent_agent_id=eff_parent, limit=24)
        )
        candidate_rooms: list[dict[str, Any]] = []
        if eff_parent and hasattr(chat_db_mod, "get_rooms"):
            try:
                all_rooms = chat_db_mod.get_rooms(limit=30, include_hidden=False, include_archived=False) or []
                candidate_rooms = [
                    r for r in all_rooms
                    if r.get("id") != room_id and r.get("parentAgentId") == eff_parent
                ][:6]
            except Exception:
                candidate_rooms = []

        latest_container_id: str | None = None
        if candidate_rooms:
            first_cid = str(candidate_rooms[0].get("containerId") or "").strip() or None
            first_ts = _parse_msg_ts(candidate_rooms[0].get("updatedAt"))
            if first_cid and (first_ts <= 0 or (time.time() - first_ts) <= 7200.0):
                latest_container_id = first_cid

        parent_ctx, shared_turn_title, is_parent_merged = _build_parent_question_context(chat_db_mod, eff_parent)

        res = await asyncio.to_thread(
            classify_room_container_sync,
            eff_title,
            eff_msg,
            parent_agent_id=eff_parent,
            candidate_rooms=candidate_rooms,
            existing_containers=containers,
            allow_room_reuse=False,
            parent_context=parent_ctx,
            latest_container_id=latest_container_id,
        )
        if (not res or res.get("source") == "fallback_new") and is_parent_merged and latest_container_id:
            matched_ctr = next((c for c in containers if c.get("containerId") == latest_container_id), None)
            if matched_ctr:
                res = {
                    "decision": "existing_container",
                    "targetRoomId": None,
                    "containerId": latest_container_id,
                    "containerTitle": (shared_turn_title[:24] if shared_turn_title else None) or matched_ctr["containerTitle"],
                    "confidence": 0.75,
                    "reason": "parent_turn_merged_fallback",
                    "source": "fallback",
                }
        if not res or not res.get("containerId") or not res.get("containerTitle"):
            return None

        if not force:
            latest_room = chat_db_mod.get_room(room_id)
            if latest_room and latest_room.get("containerId"):
                return None

        meta = {
            "source": res.get("source", "ai"),
            "confidence": res.get("confidence"),
            "reason": res.get("reason"),
        }
        if hasattr(chat_db_mod, "assign_container"):
            chat_db_mod.assign_container(
                "room_topic",
                [room_id],
                res["containerId"],
                owner_id=eff_parent or "__core__",
                title=res["containerTitle"],
                meta=meta,
            )
        else:
            chat_db_mod.update_room(
                room_id,
                container_id=res["containerId"],
                container_title=res["containerTitle"],
                container_meta=meta,
            )
        info = {
            "roomId": room_id,
            "parentAgentId": eff_parent,
            "containerId": res["containerId"],
            "containerTitle": res["containerTitle"],
            "containerMeta": meta,
            "classificationMeta": meta,
            "isMerge": res.get("decision") == "existing_container",
        }
        if broadcast_fn:
            await broadcast_fn({"type": "container_assigned", "scope": "room_topic", **info})
        return info


def schedule_room_container_classification(
    *,
    room_id: str,
    title: str,
    message: str,
    parent_agent_id: str | None,
    chat_db_mod: Any,
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None,
) -> None:
    """UI에서 직접 생성된 방 등 컨테이너 미지정 방에 대해 비동기로 주제 컨테이너를 분류·저장한다."""
    if not room_id or not chat_db_mod:
        return
    if not hasattr(chat_db_mod, "list_expert_containers"):
        return

    async def _run() -> None:
        try:
            await classify_and_assign_room_container(
                room_id,
                title=title,
                message=message,
                parent_agent_id=parent_agent_id,
                chat_db_mod=chat_db_mod,
                broadcast_fn=broadcast_fn,
                force=False,
            )
        except Exception as exc:
            logger.warning("[container_classifier] 백그라운드 방 컨테이너 분류 오류 (room=%s): %s", room_id, exc)

    try:
        asyncio.create_task(_run())
    except RuntimeError:
        pass


async def reconcile_unclassified_rooms_once(
    *,
    chat_db_mod: Any,
    is_orchestrator_fn: Callable[[str | None], bool],
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """미분류 상태인 활성 전문가 하위 채팅방을 찾아 컨테이너로 자동 분류·반영한다."""
    if not chat_db_mod or not hasattr(chat_db_mod, "get_rooms"):
        return []
    lock = _get_reconcile_lock()
    if lock.locked():
        return []
    updated: list[dict[str, Any]] = []
    now = time.time()
    async with lock:
        rooms = chat_db_mod.get_rooms(limit=200, include_hidden=False, include_archived=False)
        targets = [
            r for r in rooms
            if r.get("id")
            and not is_orchestrator_fn(r.get("id"))
            and not r.get("containerId")
        ][:limit]
        for r in targets:
            rid = str(r["id"])
            fail_cnt, last_ts = _reconcile_failures.get(rid, (0, 0.0))
            if fail_cnt >= _RECONCILE_MAX_FAILURES:
                continue
            if fail_cnt > 0 and (now - last_ts) < _RECONCILE_FAILURE_COOLDOWN_SEC:
                continue
            try:
                info = await classify_and_assign_room_container(
                    rid,
                    title=str(r.get("title") or ""),
                    message=str(r.get("preview") or ""),
                    parent_agent_id=r.get("parentAgentId"),
                    chat_db_mod=chat_db_mod,
                    broadcast_fn=broadcast_fn,
                    force=False,
                )
                if info:
                    _reconcile_failures.pop(rid, None)
                    updated.append(info)
                else:
                    _reconcile_failures[rid] = (fail_cnt + 1, time.time())
            except Exception as exc:
                _reconcile_failures[rid] = (fail_cnt + 1, time.time())
                logger.warning("[container_classifier] 미분류 방 자동 복구 실패 (room=%s): %s", rid, exc)
    if updated:
        logger.info("[container_classifier] 미분류 하위 채팅방 %d건 자동 컨테이너 분류 완료", len(updated))
    return updated


async def run_container_reconcile_loop(
    *,
    chat_db_mod: Any,
    is_orchestrator_fn: Callable[[str | None], bool],
    broadcast_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    interval: float = 300.0,
    initial_delay: float = 3.0,
) -> None:
    """서버 기동 직후 및 주기적으로 미분류 하위 채팅방을 자동 분류하는 백그라운드 루프."""
    try:
        if initial_delay > 0:
            await asyncio.sleep(initial_delay)
        while True:
            try:
                await reconcile_unclassified_rooms_once(
                    chat_db_mod=chat_db_mod,
                    is_orchestrator_fn=is_orchestrator_fn,
                    broadcast_fn=broadcast_fn,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[container_classifier] 주기적 미분류 방 정리 루프 오류: %s", exc)
            await asyncio.sleep(max(30.0, float(interval)))
    except asyncio.CancelledError:
        pass
