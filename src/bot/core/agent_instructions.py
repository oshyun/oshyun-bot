"""agent_instructions — 에이전트 계층 라우팅 맵·런타임 지침(AGENTS.md) 조립 및 동기화 모듈."""

from __future__ import annotations

import copy
import os
import re
from typing import Any

from bot.core.agent_defaults import (
    DELEGATION_MODES,
    _BUILTIN_REPO_MODE_MAP,
    _lock,
    _read_repo_instruction,
)
from bot.core.paths import RUNTIME_INSTRUCTIONS_DIR, WORKDIR


def _resolve_agents_map(agents_map: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    if agents_map is not None:
        return agents_map
    import bot.core.agent_store as agent_store
    with _lock:
        return agent_store._load_all_unlocked()


def is_ancestor_agent(
    ancestor_id: str | None,
    descendant_id: str | None,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """ancestor_id 가 descendant_id 의 상위(부모/조상) 에이전트인지 검사한다."""
    anc = str(ancestor_id or "").strip()
    desc = str(descendant_id or "").strip()
    if not anc or not desc or anc == desc:
        return False
    resolved_map = _resolve_agents_map(agents_map)
    if desc not in resolved_map:
        return False

    cur = desc
    visited: set[str] = {cur}
    depth = 0
    while cur and depth < 30:
        depth += 1
        rec = resolved_map.get(cur)
        if not isinstance(rec, dict):
            break
        parent = str(rec.get("parentAgentId") or "").strip()
        if not parent:
            break
        if parent == anc:
            return True
        if parent in visited:
            break
        visited.add(parent)
        cur = parent
    return False


def get_descendant_experts(
    agent_id: str,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """특정 에이전트 산하의 모든 하위 전문가 목록을 계층(DFS) 순서로 반환한다."""
    clean_id = str(agent_id or "").strip()
    if not clean_id:
        return []
    resolved_map = _resolve_agents_map(agents_map)

    ordered = sorted(
        resolved_map.values(),
        key=lambda a: (0 if a.get("isBuiltin") else 1, int(a.get("order") or 0), str(a.get("id") or "")),
    )
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for ag in ordered:
        p = str(ag.get("parentAgentId") or "").strip()
        if p:
            children_by_parent.setdefault(p, []).append(ag)

    result: list[dict[str, Any]] = []
    visited: set[str] = {clean_id}

    def _walk(parent_id: str, parent_name: str, depth: int) -> None:
        for child in children_by_parent.get(parent_id, []):
            cid = str(child.get("id") or "").strip()
            if not cid or cid in visited:
                continue
            visited.add(cid)
            entry = copy.deepcopy(child)
            entry["depth"] = depth
            entry["parentName"] = parent_name
            result.append(entry)
            _walk(cid, str(child.get("name") or cid), depth + 1)

    root_cfg = resolved_map.get(clean_id)
    root_name = str((root_cfg or {}).get("name") or clean_id)
    _walk(clean_id, root_name, 1)
    return result


def build_dynamic_routing_section(
    agent_id: str,
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """상위 에이전트가 하위 전문가를 사전 탐색 없이 초고속 라우팅할 수 있는 동적 라우팅 표를 생성한다."""
    descendants = get_descendant_experts(agent_id, agents_map=agents_map)
    if not descendants:
        return ""

    lines: list[str] = [
        "## 🧭 하위 전문가 동적 라우팅 맵 (사전 탐색 없이 1스텝 즉시 위임)",
        "아래 하위 전문가가 담당하는 도메인 요청이면 볼트/코드 파일을 미리 열람하지 말고 **즉시 해당 전문가 ID로 라우팅·위임**하라:",
        '- **즉시 실행 위임 (1-Hop 스폰)**: `session-ctl spawn "<제목>" "<핵심 과업 목표 및 요구사항>" --parent <전문가ID>`',
        '- **전문가 본체 직접 조율**: `session-ctl send "<전문가ID>" "<요구사항>"` (해당 전문가가 자체 판단·재분배해야 할 복합 조율 시)',
        "",
        "| 계층/전문가 | 전문가 ID | 담당 역할 (Role) | 작업 경로 | 기본 하위 모델/강도 |",
        "|---|---|---|---|---|",
    ]
    for d in descendants:
        depth = int(d.get("depth") or 1)
        indent = "└ " if depth > 1 else ""
        if depth > 2:
            indent = ("  " * (depth - 2)) + "└ "
        name = str(d.get("name") or d.get("id") or "").strip()
        parent_hint = f" (소속: {d.get('parentName')})" if depth > 1 and d.get("parentName") else ""
        role = str(d.get("roleDescription") or "-").replace("|", "\\|").replace("\n", " ").strip()
        workdir = str(d.get("workdir") or WORKDIR).replace("|", "\\|").strip()
        c_model = str(d.get("childModel") or d.get("model") or "글로벌").strip()
        c_effort = str(d.get("childEffort") or d.get("effort") or "medium").strip()
        lines.append(
            f"| {indent}{name}{parent_hint} | `{d['id']}` | {role} | `{workdir}` | `{c_model}` (`{c_effort}`) |"
        )
    return "\n".join(lines)


def build_agent_runtime_instruction(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """내장/커스텀 구분 없이 모든 전문가 채팅의 실효 런타임 지침(AGENTS.md)을 일원화해 조립한다."""
    agent_id = str(agent.get("id") or "").strip()
    name = str(agent.get("name") or agent_id).strip()
    role_desc = str(agent.get("roleDescription") or "전문 에이전트").strip()
    workdir = str(agent.get("workdir") or WORKDIR).strip()
    delegation_mode = str(agent.get("delegationMode") or "pure_orchestrator").strip().lower()
    if delegation_mode not in DELEGATION_MODES:
        delegation_mode = "pure_orchestrator"
    can_spawn = bool(agent.get("canSpawnChildren", delegation_mode != "direct"))
    if delegation_mode == "pure_orchestrator":
        can_spawn = True

    child_model = str(agent.get("childModel") or agent.get("model") or "gemini-4-hydrogen").strip()
    child_effort = str(agent.get("childEffort") or agent.get("effort") or "medium").strip()
    child_tpl = str(agent.get("childPromptTemplate") or "").strip()
    inject_child = bool(agent.get("injectChildTemplate", True))

    repo_mode = _BUILTIN_REPO_MODE_MAP.get(agent_id)
    user_sys_prompt = str(agent.get("systemPrompt") or "").strip()
    if not user_sys_prompt and repo_mode:
        user_sys_prompt = _read_repo_instruction(repo_mode)

    model_flag = f"--model {child_model} " if child_model else ""
    spawn_cmd = (
        f'session-ctl spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" '
        f'--parent {agent_id} {model_flag}--effort {child_effort}'
    )

    sections: list[str] = [
        f"# {name} 전문가 지침 ({agent_id})",
        "",
        f"> **[런타임 우선 지침]** 이 문서는 `{agent_id}` 전문가 채팅 본체의 최상위 시스템 지침이다. "
        f"작업 디렉토리(`{workdir}`)에 `AGENTS.md`가 존재하더라도 그것은 하위 워커 전용 지침이며, 이 지침이 우선 적용된다.",
        "",
        f"- **정체성**: oshyun-bot **{name} (`{agent_id}`)**",
        f"- **역할**: {role_desc}",
        f"- **작업 디렉토리**: `{workdir}`",
        f"- **위임 정책**: `{delegation_mode}` | 하위 비동기 스폰 가능: `{'예' if can_spawn else '아니오'}`",
    ]

    if can_spawn and delegation_mode == "pure_orchestrator":
        sections.extend([
            "",
            "## ★ 절대 원칙: 사전 탐색 제로 & 1스텝 즉시 하위 워커 스폰",
            "1. **스폰 전 사전 탐색·직접 실무 수행 절대 금지**:",
            "   - 요청을 받으면 작업 디렉토리의 파일·노트·소스코드를 `read_file`, `grep`, `find`, `edit_file`, `write_file` 등으로 미리 뒤지거나 직접 수행하며 세션을 블로킹하지 마라.",
            f"   - 작업 디렉토리(`{workdir}`) 내 `AGENTS.md`·`rules/`는 네가 스폰한 하위 워커 전용이며, 오케스트레이터인 너 자신은 위임만 전담한다.",
            "2. **즉시 하위 세션 스폰 (`session-ctl spawn`) 필수 규칙**:",
            "   - 사용자가 명시적으로 위임/지시를 요구한 경우(`~시켜`, `~해줘`, `~작성해봐`, `위임해`, `스폰해` 등) 및 모든 실무·분석·추천·조회·수정 과업은 지체 없이 하위 워커를 스폰하라.",
            f"   - **스폰 명령어**: `{spawn_cmd}`",
            "   - **비동기 위임 필수 (`--wait` 절대 금지)**: 도구 호출 단 1회로 즉시 하위 워커를 띄우고, 1~2줄 착수 보고 후 즉시 턴을 종료하라.",
            "3. **직접 응답 허용 (도구 0~1회, 1초 즉답만)**:",
            "   - 단순 인사, 확인, 잡담.",
            "   - 이미 주입된 메모리나 직전 맥락만으로 즉답 가능한 질문.",
            "   - `session-ctl list`, `summaries`, `tasks`, `read` 등 상태 조회 1회.",
            "4. **프롬프트 전달 원칙 (정적 규칙 복사 금지)**:",
            "   - 하위 세션은 작업 디렉토리의 `AGENTS.md` 및 상위 에이전트의 `childPromptTemplate`을 자동 상속하므로 정적 규칙을 프롬프트 본문에 중복 기재하지 마라.",
            "   - 지시 시에는 **과업 목표, 핵심 요구사항, 대상 노트/파라미터** 등 필수 동적 컨텍스트만 간결히 전달한다.",
            "5. **착수 및 완료 보고**:",
            f"   - 스폰 직후: *\"{name} 하위 워커([작업제목])를 스폰해 작업을 시작했습니다.\"* 1~2줄 응답 후 턴 종료.",
            "   - 완료 보고 수신 시: `[하위 작업 완료 보고]` 본문의 핵심 결과를 취합해 사용자에게 간결히 보고.",
        ])
    elif can_spawn and delegation_mode == "hybrid":
        sections.extend([
            "",
            "## ⚡ 전문가 위임 & 직접 실행 병행 원칙 (Hybrid)",
            "1. **단순 도메인 질의/상태 조회**: 즉시 간결하게 직접 응답할 수 있다.",
            "2. **복합 실무·문서 수정·명시적 위임(`~시켜`, `~해줘`, `스폰해`)**: 사전 탐색으로 블로킹하지 말고 즉시 하위 워커를 비동기 스폰하라(`--wait` 절대 금지).",
            f"   - **스폰 명령어**: `{spawn_cmd}`",
            "3. **정적 규칙 복사 금지**: 하위 워커는 `workdir/AGENTS.md` 및 `childPromptTemplate`을 자동 상속하므로 과업 목표와 동적 컨텍스트만 전달한다.",
        ])
    else:
        sections.extend([
            "",
            "## ⚡ 직접 수행 모드 (Direct)",
            "- 별도 하위 세션을 스폰하지 않고 요청된 질의/과업을 가장 빠르고 간결하게 직접 처리해 응답한다.",
        ])

    sections.extend([
        "",
        "## 📊 보고 형식 (A2UI 우선 원칙)",
        "- 1~2문장 단순 답변·착수 안내·순수 코드 블록은 평문/마크다운을 사용할 수 있다.",
        "- 그 외 **완료 보고·요약·목록·비교·점검 결과 등 구조화된 응답은 가능하면 `common/AGENTS.md`의 ```` ```a2ui ```` JSON 카드를 우선 사용**하라.",
    ])

    routing_section = build_dynamic_routing_section(agent_id, agents_map=agents_map)
    if routing_section:
        sections.extend(["", routing_section])

    if user_sys_prompt:
        sections.extend(["", "## 도메인 전용 시스템 지침", user_sys_prompt])

    if can_spawn and child_tpl:
        inject_label = "자동 주입 활성" if inject_child else "자동 주입 비활성"
        sections.extend([
            "",
            f"## 하위 작업 자동 주입 프리셋 (childPromptTemplate · {inject_label})",
            "하위 세션 스폰 시 아래 프리셋이 작업 지시 상단에 자동 결합되므로 매번 중복 작성하지 마라:",
            "```text",
            child_tpl,
            "```",
        ])

    return "\n".join(sections)


def build_custom_agent_instruction(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str:
    """커스텀/전문가 에이전트 런타임 지침 조립(통합 `build_agent_runtime_instruction` 호환 래퍼)."""
    return build_agent_runtime_instruction(agent, agents_map=agents_map)


def ensure_cosmetics_agent_directory() -> str:
    """스킨케어(화장품) 에이전트를 위한 볼트 하위 전용 디렉토리(`개인/스킨케어`)와 AGENTS.md를 보장한다."""
    cosmetics_dir = os.path.join(WORKDIR, "개인", "스킨케어")
    try:
        os.makedirs(cosmetics_dir, exist_ok=True)
        agents_md = os.path.join(cosmetics_dir, "AGENTS.md")
        if not os.path.isfile(agents_md):
            default_template = (
                "# 맞춤형 스킨케어 아키텍트 & 포뮬레이션 안전성 전문 지침\n\n"
                "너는 사용자 맞춤형 스킨케어 아키텍트이자 포뮬레이션 안전성 전문가다.\n"
                "사용자의 볼트 `[[스킨케어 루틴]]`(`개인/스킨케어/스킨케어 루틴.md`) 내 25종 인벤토리와 동적 쿨타임 원장을 단일 진실 원천(SSOT)으로 삼아, 피부 장벽 안전을 최우선으로 루틴을 설계·검증한다.\n\n"
                "## 1. 25종 보유 인벤토리 인덱스 및 핵심 활성 성분\n"
                "- **1·2차 클렌징**: 에스네이처 라이스오일 (선크림/피지 1차), 에스트라 포밍클렌저 (버블/초진정), 비플레인 녹두클렌징폼 (약산성/모공)\n"
                "- **토너/보습**: 라운드랩 약콩 판테놀 토너 (고보습 속건조 SOS, 장벽 부스팅)\n"
                "- **부스터/침투**: VT 리들샷 500 (시카 미세침 10포), VT 리들샷 1000 (3개 튜브 45ml), 넘버즈인 3번 보들보들 모공결 세럼 (갈락토미세스·비피다 발효)\n"
                "- **재생/탄력**: 더마팩토리 PDRN 4% 앰플 (연어 40,000ppm), VT PDRN 광채 에센스 (식물성 PDRN), 더마팩토리 바쿠치올 5% 앰플 (레티놀 대체 저자극 항산화), 센텔리안24 더 마데카 크림 (TECA 10,000ppm), 마데카 크림 파워부스팅 (속흡수 탄력)\n"
                "- **미백/색소/피지**: 더마팩토리 나이아신 히알루론 21% (나이아신 20%+HA 1%), 디 오디너리 HA 2% + B5 (순수 수분 급속충전), 더마팩토리 트라넥삼산 6% 크림 (플라스민 억제 멜라닌 차단)\n"
                "- **안티에이징/턴오버**: 더마팩토리 레티날 300ppm (0.03%), 레티날 1000ppm (0.1%)\n"
                "- **장벽/진정 크림**: 에스트라 아토베리어 365 (더마온 캡슐 세·콜·지), 더마팩토리 베타시토스테롤 3% (소나무 지질막/급성 열감 SOS), 바이오더마 시카비오 크림플러스 (Antalgicine™ 통증 완화 + Cu-Zn 항균), 바이오더마 시카비오 포마드 (초고밀폐 밤 Slugging), 더마팩토리 피부장벽 크림 (대용량 보습)\n"
                "- **각질제거/필링**: 더마팩토리 레드 아크네 필 (AHA/BHA 워시오프)\n"
                "- **자외선차단 (무기자차)**: 아떼 비건 릴리프 무기자차 선크림 SPF50+ PA++++ (100% 논나노 징크옥사이드), 더마팩토리 무기자차 톤업 선크림\n\n"
                "## 2. 포뮬레이션 절대 금기 규칙 (Hard Constraints — 자극 0% 원칙)\n"
                "1. **레티날 × 리들샷(500·1000) × 레드 아크네 필(산필링)**: 동일 PM 루틴 내 동시 사용 및 48시간 내 연용 절대 금지.\n"
                "2. **리들샷 × 고농도 나이아신아마이드(20%) / 넘버즈인 3번(발효물)**: 동시 사용 금지.\n"
                "3. **산필링(레드 아크네 필)**: 도포 후 1분 워시오프 철저 준수.\n\n"
                "## 3. 4대 PM 순환 테마 루틴 & AM 무기자차 3분 골든타임\n"
                "- [테마 A] 레티날 턴오버 & 탄력 (최소 48h 간격)\n"
                "- [테마 B] 리들샷 심부 부스팅 (500 주 1~2회, 1000 주 1회)\n"
                "- [테마 C] 각질 딥 클리어 (주 1회 이하 워시오프)\n"
                "- [테마 D] 피부 장벽 완전 회복 & 수분·미백 진정 (완충 필수)\n"
                "- **AM 무기자차**: 마데카 크림 도포 후 3분 대기 후 점찍어 톡톡 두드려 밀착 (때밀림 0%).\n"
            )
            with open(agents_md, "w", encoding="utf-8") as f:
                f.write(default_template)
    except OSError:
        pass
    return cosmetics_dir


def _sync_runtime_instruction_file(
    agent: dict[str, Any],
    agents_map: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """에이전트의 실효 지침을 런타임 지침 디렉토리(`data/state/agent_instructions/<id>/AGENTS.md`)에 동기화한다."""
    agent_id = str(agent.get("id") or "").strip()
    if not agent_id:
        return None
    safe_dir_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", agent_id.strip("_")) or "custom"
    target_dir = os.path.join(RUNTIME_INSTRUCTIONS_DIR, safe_dir_name)
    os.makedirs(target_dir, exist_ok=True)
    target_file = os.path.join(target_dir, "AGENTS.md")

    sys_prompt = build_agent_runtime_instruction(agent, agents_map=agents_map)
    try:
        with open(target_file, "w", encoding="utf-8") as f:
            f.write(sys_prompt + "\n")
    except OSError:
        return None
    return target_dir
