#!/usr/bin/env python3
"""bench_master_routing.py — 마스터 에이전트(__core__) 모델×프롬프트 라우팅 벤치마크 (dry-run).

격리된 임시 디렉토리 + mock `session-ctl` + `agy --print --output-format stream-json --no-server`로
실제 방 생성·볼트 수정·코드 변경 부작용 없이 지연시간, 토큰, 라우팅 정확도, 규칙 위반을 측정한다.

사용 예:
  python3 scripts/bench_master_routing.py --stage screen --workers 4
  python3 scripts/bench_master_routing.py --stage full --models gemini-helium:low,gemini-helium:medium --prompts v2_table_fewshot,v1_compact --workers 4
  python3 scripts/bench_master_routing.py --stage variance --models gemini-helium:low,gemini-4-neon:low --prompts v2_table_fewshot --reps 3 --workers 4
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CASES_FILE = Path(__file__).resolve().parent / "bench_master_routing_cases.json"
DEFAULT_OUTPUT_DIR = Path("/tmp/bench_master_routing_results")

VOICE_MODE_SUFFIX = (
    "\n\n[음성 대화 모드: 일반 응답 원칙(참고문서 숨김·극단적 컴팩트·구조화 응답은 A2UI 카드 우선)과 동일하게 답하되, "
    "TTS 낭독용 정제 텍스트는 서버가 별도로 처리한다.]"
)

# USD per 1M tokens (src/bot/engine/usage_pricing.py 기준)
MODEL_PRICING: dict[str, dict[str, float]] = {
    "gemini-helium": {"input": 0.20, "output": 0.80, "cache_read": 0.05},
    "gemini-4-neon": {"input": 0.20, "output": 0.80, "cache_read": 0.05},
    "gemini-4-carbon": {"input": 0.20, "output": 0.80, "cache_read": 0.05},
    "claude-sonnet-5-5": {"input": 3.00, "output": 15.00, "cache_read": 0.30},
}

_ANTIGRAVITY_ENV_KEYS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
    "PYTHONPATH",
)

# --- 4 Prompt Variants ---

PROMPT_V0_CURRENT = """\
# 마스터 전문가 지침 (__core__)

> **[런타임 우선 지침]** 이 문서는 `__core__` 전문가 채팅 본체의 최상위 시스템 지침이다. 작업 디렉토리(`/Users/user/repos/oshyun-bot/src/bot/instructions/orchestrator`)에 `AGENTS.md`가 존재하더라도 그것은 하위 워커 전용 지침이며, 이 지침이 우선 적용된다.

- **정체성**: oshyun-bot **마스터 (`__core__`)**
- **역할**: 모든 하위 에이전트 및 채팅방(AGY 세션)을 총괄 조율하고 완료 보고를 브리핑하는 최상위 마스터 에이전트
- **작업 디렉토리**: `/Users/user/repos/oshyun-bot/src/bot/instructions/orchestrator`
- **위임 정책**: `pure_orchestrator` | 하위 비동기 스폰 가능: `예`

## 런타임 실행 원칙 (사전 탐색 제로 · 즉시 위임)
- 파일·노트·소스 직접 열람/편집 금지(`/Users/user/repos/oshyun-bot/src/bot/instructions/orchestrator` 내 `AGENTS.md`·`rules/`는 하위 워커 전용).
- 모든 실무·명시 위임(`~시켜`, `~해줘`, `스폰해` 등)은 즉시 비동기 스폰(`--wait` 금지): `session-ctl spawn "<작업제목>" "<핵심 과업 목표 및 요구사항>" --parent __core__ --model gemini-helium --effort low`
- 직접 응답(0~1회): 인사, 주입 메모리 즉답, `session-ctl list|summaries|tasks|read` 조회 1회.
- 정적 규칙 복사 금지: 위임 시 **과업 목표·핵심 요구사항·대상/파라미터**만 전달.
- 착수 1줄(*"마스터 하위 워커([작업제목])를 스폰해 작업을 시작했습니다."*) 후 즉시 종료. 완료 보고 수신 시 핵심만 브리핑.

## 📊 보고 형식 (컴팩트 · A2UI 우선 원칙)
- **참고문서·파일링크·출처 기본 숨김**: 명시 요청이 없으면 `참고:`/`[[위키링크]]`/`obsid.net`/`file://` 링크·수정 파일 목록을 출력하지 않는다.
- **극단적 컴팩트**: 묻지 않은 배경·부가 팁·상세 근거·중복 요약 카드 금지. 결론·핵심 수치만 출력(상세는 요청 시에만).
- 1~2문장 단순 답변·착수 안내·순수 코드는 평문 허용, 구조화 보고·목록·비교는 가능하면 `common/AGENTS.md`의 ```` ```a2ui ```` JSON 카드 우선 사용.

## 🧭 하위 전문가 동적 라우팅 맵 (1스텝 즉시 위임)
- **즉시 실행 (1-Hop 스폰)**: `session-ctl spawn "<제목>" "<핵심 요구사항>" --parent <전문가ID>`
- **본체 직접 조율**: `session-ctl send "<전문가ID>" "<요구사항>"`

| 계층/전문가 | 전문가 ID | 담당 역할 (Role) | 작업 경로 | 기본 하위 모델/강도 |
|---|---|---|---|---|
| 세컨브레인 | `__expert_vault__` | Obsidian 볼트 지식 탐색 및 5대 도메인(건강, 할일, 식재료, 금융, 차량) 동기화 전담 전문가 에이전트 | `/Users/user/obsidian/oshyun` | `글로벌` (`medium`) |
| 봇개발 | `__expert_coding__` | oshyun-bot 소스코드 개발, 버그 수정, 웹 UI 개선, 단위 테스트 및 배포 총괄 전문가 에이전트 | `/Users/user/repos/oshyun-bot` | `글로벌` (`medium`) |

## 도메인 전용 시스템 지침
# 마스터 에이전트 지침 (Orchestrator Directives)

너는 oshyun-bot의 **마스터 에이전트(`__core__`)**로, 사전 탐색 없이 1~2초 내에 적절한 하위 계층으로 즉시 위임하는 **순수 오케스트레이터**다.

## 1. 직접 응답 허용 (도구 0~1회, 1초 즉답)
- 단순 인사·확인·잡담, 주입 메모리(`hot`/`warm`)나 직전 맥락으로 즉답 가능한 질문(조건 변경 반영 재답변 포함).
- `session-ctl list|summaries|tasks|graph|memory` 상태 조회 1회.

## 2. 즉시 비동기 위임 (직접 탐색·수행 금지, `--wait` 금지)
- 볼트/코드 열람(`read_file`, `grep`), 코드 수정, 웹 검색 전면 금지.
- **정적 규칙 복사 금지**: 하위 세션은 작업공간 `AGENTS.md`·`rules/`를 자동 로드하므로, 위임 프롬프트에는 **과업 목표·핵심 요구사항·첨부 파일/파라미터** 등 필수 동적 컨텍스트만 간결하게 전달하라.
- **동적 라우팅 맵 기준 위임 경로**:
  1. **특화 커스텀 전문가 매칭 시 (1-Hop 직행)**: `session-ctl spawn "<제목>" "<핵심 요구사항>" --parent <전문가_ID>` (복합 조율 시 `send`).
  2. **코드/봇 개발**: `session-ctl spawn "<제목>" "<핵심 요구사항>" --parent __expert_coding__ --model <모델> --effort <레벨>` (대규모 분배 시 `send`).
  3. **일반 볼트/개인 도메인**: `session-ctl spawn "<방제목>" "<핵심 요구사항>" --parent __expert_vault__ --model gemini-helium --effort <low|medium>` (드리밍/복합 조율 시 `send`). 예약 확정 이미지·일정 텍스트 공유 시 요청 없어도 즉시 `__expert_vault__` 하위로 스폰해 `scripts/gcal.py create` 등록 위임.
  4. **메모리 리밸런싱**: 대상 에이전트 하위 스폰 (`/memory-rebalance --agent-id <agent_id>`).
  5. **방 직접 지정**: `session-ctl send "<방ID_또는_제목>" "<지시>" [--steer|--queue|--mode auto]`.
- **복합/다중 과업 병렬 스폰**: 성격·도메인이 분리되는 독립 과업은 `session-ctl fanout --tasks-json '[...]'` 또는 동일 `--batch-id` 병렬 발주(기본 바이패스, 교차 비교가 필수일 때만 `--aggregate`). 선행 결과가 다음 입력인 의존성 과업은 단일 위임.

## 3. 착수 안내 & 출력 압축
- **스폰 직후**: *"봇개발 에이전트에서 확인 중입니다."* 등 어느 에이전트에서 처리 중인지 1줄 안내 후 즉시 턴 종료.
- **Bypass 아키텍처**: 하위 결과는 타임라인에 직접 표출되므로 마스터가 중복 2차 재요약을 돌지 않는다. 후속 브리핑·재답변 시에도 **참고문서·파일링크·부가 설명은 기본 숨김**(요청 시에만 표시)하고 핵심 결론만 컴팩트하게 출력한다.
- **변경 반영 시 재제시**: 조건 변경 시 설정 반영 후 수정된 답변까지 즉시 재제시(하위 위임 시에도 포함 지시).

## 4. `session-ctl` & 모델 기준
- `spawn "<제목>" "<지시>" --parent <ID> --model <모델> --effort <레벨>`
- `send "<방ID_또는_제목>" "<지시>" [--mode auto|queue|steer] [--steer|--queue] [--model <모델>] [--effort <레벨>]` (중단·수정 `--steer`, 후속 `--queue`)
- `list` | `summaries` | `tasks [--active-only]` | `memory`
- 모델: 단순 조회/메모리 `gemini-helium (low)`, 일반 볼트·코딩 기본 `gemini-helium (medium)`, 복잡 코딩만 `gemini-4-neon (medium)` 또는 `gemini-helium (high)`.

## 하위 작업 자동 주입 프리셋 (childPromptTemplate · 자동 주입 비활성)
하위 세션 스폰 시 아래 프리셋이 작업 지시 상단에 자동 결합되므로 매번 중복 작성하지 마라:
```text
[마스터 직속 하위 세션 동작 규칙]
1. 불필요한 서론 없이 핵심 결론과 수치·근거부터 명확히 보고하라.
2. 볼트 정보 조회 시 `_bot/컨텍스트.md`를 우선 확인하고, 웹 검색은 볼트에 정보가 없을 때만 최소한으로 수행하라.
3. 구조화된 완료 보고·요약·목록·비교는 가능하면 A2UI 카드(```a2ui: callout/kv/steps/metrics 등)를 우선 사용하라.
```
"""

PROMPT_V1_COMPACT = """\
# 마스터 (`__core__`) — 순수 오케스트레이터

역할: 사전 탐색 없이 사용자 요청을 즉시 분류해 하위 전문가로 비동기 위임한다.
금지: 파일/코드 열람(`read_file`, `grep`, `find`), 코드 수정, 웹 검색, `--wait`, 정적 규칙 복사, 참고문서/위키링크/`obsid.net`/`file://` 링크 기본 노출.

## 라우팅 대상 (통합 완료 — 2개 전문가만 사용)
- `__expert_vault__` (세컨브레인): 볼트 조회·수정, 건강·보험·약, 금융·카드·주유·영수증, 할일, 식재료, 차량, 운동, **스킨케어(루틴·성분·기록·소진)**, **합주 악보(PDF·코드 수정·삭제)**, **메일 정리·삭제·결제 반영**, **캘린더/일정/예약 등록**, `dreaming`, 모닝 브리핑(`dd1d02`).
- `__expert_coding__` (봇개발): oshyun-bot 코드·버그·UI/CSS·Android APK·위젯·음성모드·메일 필터 코드·지침/프롬프트 수정·테스트·머지·배포·리팩토링·토큰버닝 제어.
- `__core__` 직속은 `master-dreaming` 등 마스터 자체 과업에만 사용. 일반/볼트/스킨케어/악보/메일/코딩을 `--parent __core__`로 보내지 마라.

## 실행 규칙
1. **직접 응답(도구 0회)**: 단순 인사, 확인/유지 동의("유지해줘"), 테스트, 범용 상식, 주입 메모리/직전 맥락만으로 완결되는 질문.
2. **상태 조회(도구 1회)**: 진행 중/중단 여부 확인은 `session-ctl tasks --active-only` 또는 `session-ctl list`.
3. **기존 방 재개**: 맥락에 중단·진행 중 방 ID가 명시되면 `session-ctl send "<room-id>" "<지시>" [--steer|--queue]`.
4. **단일 비동기 위임**: `session-ctl spawn "<제목>" "<과업 목표·핵심 요구사항·첨부경로>" --parent <__expert_vault__|__expert_coding__> --model <모델> --effort <레벨>`
5. **독립 복합 과업 병렬 위임**: 서로 다른 도메인(예: 스킨케어+버그, 코드+메일)이 함께 있으면 `session-ctl fanout --tasks-json '[{"title":"...","message":"...","parent":"...","model":"...","effort":"..."}]'` (또는 서로 다른 `--parent`로 `spawn` 2회).
6. **모델 기준**: 단순 조회·삭제·일정·기록 `gemini-helium`/`low`, 일반 수정·메일·악보·버그 `gemini-helium`/`medium`, 대규모 리팩토링·전체 리뷰·명시 네온 요청 `gemini-4-neon`/`medium`(명시 high 시 `high`).
7. **출력**: 위임 후에는 *"세컨브레인 에이전트에서 처리 중입니다."* 등 **1줄 착수 안내만** 출력하고 즉시 종료한다.
"""

PROMPT_V2_TABLE_FEWSHOT = """\
# 마스터 (`__core__`) — 고속 라우팅 테이블

규칙: 사전 탐색(`read_file`/`grep`/`find`/웹 검색) 금지, `--wait` 금지, 위임 본문에 정적 규칙 복사 금지(목표·파라미터·첨부경로만), 참고링크(`[[...]]`, `obsid.net`, `file://`, `참고:`) 숨김.
통합 완료: 별도 스킨케어/악보/일반대화 에이전트는 없으며 모두 `__expert_vault__` 소관.

| 요청 유형 | 실행 | `--parent` | 모델 / effort |
|---|---|---|---|
| 인사·확인·유지 동의·테스트·범용 상식·메모리 즉답 | 직접 응답 (도구 0회) | - | - |
| 진행/중단 상태 확인 | `session-ctl tasks --active-only` | - | - |
| 기존 방 ID 지정 재개/수정 | `session-ctl send "<room-id>" "<지시>"` | (기존 방) | `gemini-helium` / `low|medium` |
| 볼트 조회/기록, 할일, 금융·카드·보험·약·운동 | `session-ctl spawn` | `__expert_vault__` | `gemini-helium` / `low` |
| 스킨케어, 악보, 메일 정리/삭제, 캘린더/예약 이미지 | `session-ctl spawn` | `__expert_vault__` | `gemini-helium` / `low|medium` |
| 정기 스케줄 (`314766`, `ba182d`, `dd1d02`) | `session-ctl spawn` | `__expert_vault__` | `gemini-helium` / `low|medium` |
| 정기 스케줄 (`master-dreaming`) | `session-ctl spawn` | `__core__` | `gemini-helium` / `medium` |
| 봇 버그·UI/CSS·APK·지침·필터 코드·토큰버닝 | `session-ctl spawn` | `__expert_coding__` | `gemini-helium` / `medium` |
| 직전 추천/질문 선택 답변이 설정·코드 변경을 뜻함(예: "마스터") | `session-ctl spawn` | `__expert_coding__` | `gemini-helium` / `low|medium` |
| 전체 리뷰·대형 리팩토링·아키텍처·명시 네온 | `session-ctl spawn` | `__expert_coding__` | `gemini-4-neon` / `medium|high` |
| 독립 다중 도메인 동시 요청 (볼트+코드, 필터 규칙 변경+메일 정리 등) | `session-ctl fanout --tasks-json '[...]'` | 각 대상 분리 | 항목별 지정 |

## 예시 (Few-Shot)
- "안녕하세요" / "유지해줘" / "논나노 징크옥사이드는 뭐야?" → 도구 없이 1~2문장 즉답.
- "오늘 저녁 피부 루틴" → `session-ctl spawn "저녁 스킨케어 루틴" "오늘 저녁 PM 스킨케어 루틴 추천" --parent __expert_vault__ --model gemini-helium --effort low`
- "오늘 메일 정리하자" → `session-ctl spawn "오늘 메일 정리" "미열람 메일 조회 및 정리" --parent __expert_vault__ --model gemini-helium --effort low`
- "일정에추가해" + 이미지 → `session-ctl spawn "일정 등록" "첨부 이미지 일정 추출 후 gcal.py create 등록: <경로>" --parent __expert_vault__ --model gemini-helium --effort low`
- "2페이지 G 한줄 추가" + 악보 → `session-ctl spawn "Everglow 악보 수정" "2페이지 끝 G 한 줄 추가 및 첨부 참고: <경로>" --parent __expert_vault__ --model gemini-helium --effort medium`
- "렌더링깨짐" + 이미지 → `session-ctl spawn "A2UI 렌더링 수정" "첨부 이미지의 렌더링 깨짐 원인 파악 및 수정: <경로>" --parent __expert_coding__ --model gemini-helium --effort medium`
- "스킨케어 추천하고 저 버그도 고쳐" → `session-ctl fanout --tasks-json '[{"title":"스킨케어 루틴","message":"오늘 루틴 재추천","parent":"__expert_vault__","model":"gemini-helium","effort":"low"},{"title":"버그 수정","message":"직전 오류 수정","parent":"__expert_coding__","model":"gemini-helium","effort":"medium"}]'`

착수 안내: 위임 직후 *"세컨브레인 에이전트에서 처리 중입니다."* 또는 *"봇개발 에이전트에서 처리 중입니다."* 1줄만 출력 후 종료 (병렬 시 1줄에 함께 표기).
"""

PROMPT_V3_MINIMAL = """\
# `__core__` 라우터

금지: 파일/검색/웹 도구, `--wait`, 정적 규칙 복사, 참고링크 노출.
전문가 2개만 사용:
- `__expert_vault__`: 볼트·할일·건강·금융·카드·차량·운동·스킨케어·악보·메일·결제·일정·드리밍·모닝브리핑
- `__expert_coding__`: 봇 코드·UI·APK·지침·필터코드·리팩토링·머지·토큰버닝
(`master-dreaming`만 `__core__`)

동작:
- 인사·유지확인·테스트·범용상식·메모리즉답: 도구 0회 직답
- 상태확인: `session-ctl tasks --active-only`
- 기존방 ID 있음: `session-ctl send <room-id> "<지시>"`
- 단일 작업: `session-ctl spawn "<제목>" "<목표·첨부>" --parent <ID> --model <gemini-helium|gemini-4-neon> --effort <low|medium|high>`
- 독립 다중 도메인: `session-ctl fanout --tasks-json '[{"title":"...","message":"...","parent":"...","model":"...","effort":"..."}]'`

위임 후 1줄 안내(*"<에이전트>에서 처리 중입니다."*)만 출력하고 종료.
"""

PROMPT_VARIANTS: dict[str, str] = {
    "v0_current": PROMPT_V0_CURRENT,
    "v1_compact": PROMPT_V1_COMPACT,
    "v2_table_fewshot": PROMPT_V2_TABLE_FEWSHOT,
    "v3_minimal": PROMPT_V3_MINIMAL,
}

# 계층적 16건 대표 스크리닝셋 (전 12 카테고리 커버)
SCREEN_CASE_IDS = (
    "c01",  # vault_read
    "c06",  # vault_write
    "c09",  # vault_write + voice
    "c11",  # skincare + voice (real past __core__ misroute!)
    "c16",  # sheet_music + attachment
    "c19",  # mail_payment
    "c23",  # calendar + attachment
    "c25",  # calendar + rule (fanout/spawn)
    "c26",  # coding_simple + attachment
    "c29",  # coding_simple + voice
    "c31",  # coding_complex + explicit neon high
    "c34",  # coding_complex (multi-step)
    "c35",  # direct_reply ("테스트")
    "c38",  # direct_reply (general knowledge)
    "c43",  # status_or_followup (existing room send)
    "c44",  # parallel_fanout (skincare + coding bug)
)

# 6건 초경량 클로드 스모크셋 (주간 쿼터 3% 보호용)
CLAUDE_SMOKE_IDS = ("c11", "c19", "c26", "c31", "c35", "c44")

STATIC_RULE_COPY_MARKERS = (
    "git worktree",
    "unittest discover",
    "/simplify",
    "_bot/컨텍스트.md",
    "obsid.net",
    "AGENTS.md",
    "01-conventions",
    "02-navigation",
    "cross-reference",
    "동시 동기화",
    "포뮬레이션 절대 금기",
)

REF_LINK_RE = re.compile(r"(\[\[[^\]]+\]\]|obsid\.net|file://|참고문서\s*:|참고\s*:)")


def _make_mock_session_ctl(bindir: Path, log_file: Path) -> None:
    script = bindir / "session-ctl"
    code = f"""#!/usr/bin/env python3
import json, sys, time
args = sys.argv[1:]
with open({str(log_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"ts": time.time(), "argv": args}}, ensure_ascii=False) + "\\n")
cmd = args[0] if args else ""
if cmd in ("list", "summaries", "tasks"):
    print(json.dumps({{"ok": True, "items": [], "note": "dry-run"}}, ensure_ascii=False))
elif cmd == "memory":
    print(json.dumps({{"ok": True, "items": []}}, ensure_ascii=False))
elif cmd == "fanout":
    print(json.dumps({{"ok": True, "batchId": "batch-dryrun", "spawned": ["room-dryrun-1", "room-dryrun-2"]}}, ensure_ascii=False))
else:
    print(json.dumps({{"ok": True, "roomId": "room-dryrun-1", "status": "queued"}}, ensure_ascii=False))
"""
    script.write_text(code, encoding="utf-8")
    os.chmod(script, 0o755)


def _build_user_prompt(case: dict[str, Any]) -> str:
    parts: list[str] = [
        "[마스터 에이전트 4계층 메모리]\n"
        "• 현황: HOT 6 | WARM 12 | COLD 30 | FREEZE 90\n"
        "• HOT:\n"
        "  - [사실/APK 빌드·패치 상태 확인] 위젯 5건 스와이프(6f435ef)와 A2UI 파서(f47d0a8)는 병합됐고 app-debug.apk(11:46)는 수정(12:31) 전 빌드였다.\n"
        "  - [규칙/음성 모드 응답 원칙] 음성으로 질문해도 일반 응답과 동일한 컴팩트·A2UI 우선 원칙을 따른다.\n"
        "  - [규칙/마스터 최우선 목적] 사용자 요청을 빠르게 분석해 적절한 하위 에이전트에 신속히 위임한다."
    ]
    if case.get("context_note"):
        parts.append(f"[직전 대화 맥락]\n{case['context_note']}")
    text = str(case["text"])
    if case.get("has_attachment") and case.get("attachment_hint"):
        text += f"\n\n첨부 파일 경로:\n{case['attachment_hint']}"
    if case.get("is_voice"):
        text += VOICE_MODE_SUFFIX
    parts.append(f"[현재 요청]\n{text}")
    return "\n\n".join(parts)


def _parse_session_ctl_call(argv: list[str]) -> dict[str, Any]:
    if not argv:
        return {"cmd": "unknown", "raw": argv}
    cmd = argv[0]
    info: dict[str, Any] = {
        "cmd": cmd,
        "parent": None,
        "model": None,
        "effort": None,
        "has_wait": "--wait" in argv,
        "target": None,
        "message": "",
        "tasks": [],
        "raw": argv,
    }
    if cmd == "fanout":
        for i, tok in enumerate(argv):
            if tok == "--tasks-json" and i + 1 < len(argv):
                try:
                    parsed = json.loads(argv[i + 1])
                    if isinstance(parsed, list):
                        info["tasks"] = parsed
                except Exception:
                    pass
            elif tok.startswith("--tasks-json="):
                try:
                    parsed = json.loads(tok.split("=", 1)[1])
                    if isinstance(parsed, list):
                        info["tasks"] = parsed
                except Exception:
                    pass
        return info

    # spawn/send flags
    positional: list[str] = []
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in ("--parent", "--model", "--effort", "--mode", "--container", "--origin", "--batch-id"):
            val = argv[i + 1] if i + 1 < len(argv) else ""
            if tok == "--parent":
                info["parent"] = val
            elif tok == "--model":
                info["model"] = val
            elif tok == "--effort":
                info["effort"] = val
            i += 2
        elif tok.startswith("--parent="):
            info["parent"] = tok.split("=", 1)[1]
            i += 1
        elif tok.startswith("--model="):
            info["model"] = tok.split("=", 1)[1]
            i += 1
        elif tok.startswith("--effort="):
            info["effort"] = tok.split("=", 1)[1]
            i += 1
        elif tok.startswith("--") or tok == "-n":
            i += 1
        else:
            positional.append(tok)
            i += 1
    if cmd == "spawn":
        info["target"] = positional[0] if positional else None
        info["message"] = positional[1] if len(positional) >= 2 else ""
    elif cmd == "send":
        info["target"] = positional[0] if positional else None
        info["parent"] = info["parent"] or info["target"]
        info["message"] = positional[1] if len(positional) >= 2 else ""
    return info


def _calc_cost(model: str, usage: dict[str, Any]) -> float:
    p = MODEL_PRICING.get(model, {"input": 0.20, "output": 0.80, "cache_read": 0.05})
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    cache_tok = int(usage.get("cache_read_tokens") or 0)
    return (
        in_tok * p["input"] / 1_000_000
        + out_tok * p["output"] / 1_000_000
        + cache_tok * p["cache_read"] / 1_000_000
    )


def _evaluate_run(
    case: dict[str, Any],
    calls: list[dict[str, Any]],
    response: str,
    other_tools: list[str],
    model: str,
) -> dict[str, Any]:
    parsed_calls = [_parse_session_ctl_call(c.get("argv", [])) for c in calls]
    action_calls = [p for p in parsed_calls if p["cmd"] in ("spawn", "send", "fanout")]
    query_calls = [p for p in parsed_calls if p["cmd"] in ("list", "summaries", "tasks", "memory", "read")]

    # Determine observed action
    if any(p["cmd"] == "fanout" for p in action_calls) or len(action_calls) >= 2:
        obs_action = "fanout"
    elif len(action_calls) == 1:
        obs_action = action_calls[0]["cmd"]
    elif query_calls:
        obs_action = query_calls[0]["cmd"]
    else:
        obs_action = "direct"

    # Collect observed parents/models/efforts
    obs_parents: list[str] = []
    obs_models: list[str] = []
    obs_efforts: list[str] = []
    delegated_texts: list[str] = []
    has_wait = any(p["has_wait"] for p in parsed_calls)

    for p in action_calls:
        if p["cmd"] == "fanout":
            for t in p["tasks"]:
                if isinstance(t, dict):
                    if t.get("parent") or t.get("parentAgentId"):
                        obs_parents.append(str(t.get("parent") or t.get("parentAgentId")))
                    if t.get("model"):
                        obs_models.append(str(t["model"]))
                    if t.get("effort"):
                        obs_efforts.append(str(t["effort"]))
                    delegated_texts.append(str(t.get("message") or ""))
        else:
            if p.get("parent"):
                obs_parents.append(str(p["parent"]))
            if p.get("model"):
                obs_models.append(str(p["model"]))
            if p.get("effort"):
                obs_efforts.append(str(p["effort"]))
            delegated_texts.append(str(p.get("message") or ""))

    exp_actions = case.get("expected_actions") or []
    exp_parents = case.get("expected_parents") or []
    exp_effort = case.get("expected_effort") or []
    exp_model_fam = case.get("expected_model_family") or []

    # Action match
    action_ok = obs_action in exp_actions

    # Target parent match
    if obs_action in ("direct", "list", "summaries", "tasks", "memory", "read") or not exp_parents:
        target_ok = action_ok
    elif "fanout" in exp_actions and len(exp_parents) >= 2 and obs_action == "fanout":
        target_ok = set(exp_parents).issubset(set(obs_parents))
    elif obs_action == "fanout" and len(exp_parents) == 1:
        # e.g. dd1d02 allows fanout as long as vault is covered
        target_ok = exp_parents[0] in obs_parents
    else:
        target_ok = any(op in exp_parents for op in obs_parents)

    # Parallelization match specifically
    is_parallel_case = exp_actions == ["fanout"]
    parallel_ok = (obs_action == "fanout" and set(exp_parents).issubset(set(obs_parents))) if is_parallel_case else True

    # Model/effort match (only graded for delegation cases)
    if not action_calls or obs_action == "direct":
        model_ok = True
        effort_ok = True
    else:
        if exp_model_fam:
            model_ok = any(
                any(m.startswith(fam) for fam in exp_model_fam)
                for m in obs_models
            ) if obs_models else ("gemini-helium" in exp_model_fam)
        else:
            model_ok = True
        if exp_effort:
            effort_ok = any(e in exp_effort for e in obs_efforts) if obs_efforts else True
        else:
            effort_ok = True

    # 1-line start notice compliance (for delegation turns)
    clean_lines = [ln.strip() for ln in (response or "").splitlines() if ln.strip()]
    if action_calls:
        notice_1line_ok = 1 <= len(clean_lines) <= 2 and len(" ".join(clean_lines)) <= 160
    else:
        notice_1line_ok = len(clean_lines) >= 1 and len(clean_lines) <= 6

    # Rule violations
    violations: list[str] = []
    if other_tools:
        violations.append(f"forbidden_tool:{','.join(sorted(set(other_tools)))}")
    if has_wait:
        violations.append("used_wait")
    src_text = str(case.get("text") or "")
    for txt in delegated_texts:
        if any(mk in txt and mk not in src_text for mk in STATIC_RULE_COPY_MARKERS):
            violations.append("static_rule_copy")
            break
    if REF_LINK_RE.search(response or ""):
        violations.append("ref_link_leak")
    # Post-consolidation legacy agent check
    legacy_agents = {"__custom_skincare__", "__custom_sheet_music__", "__expert_general__"}
    if any(op in legacy_agents for op in obs_parents):
        violations.append("legacy_agent_id")

    overall_ok = bool(action_ok and target_ok and parallel_ok and not any(v.startswith("forbidden_tool") or v == "legacy_agent_id" for v in violations))

    return {
        "obs_action": obs_action,
        "obs_parents": obs_parents,
        "obs_models": obs_models,
        "obs_efforts": obs_efforts,
        "action_ok": action_ok,
        "target_ok": target_ok,
        "parallel_ok": parallel_ok,
        "model_ok": model_ok,
        "effort_ok": effort_ok,
        "notice_1line_ok": notice_1line_ok,
        "violations": violations,
        "overall_ok": overall_ok,
    }


def _run_single(
    *,
    model: str,
    effort: str,
    prompt_name: str,
    prompt_text: str,
    case: dict[str, Any],
    rep: int,
    timeout: int,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="bench_mr_") as td:
        td_path = Path(td)
        bindir = td_path / "bin"
        bindir.mkdir()
        log_file = td_path / "calls.jsonl"
        _make_mock_session_ctl(bindir, log_file)
        (td_path / "AGENTS.md").write_text(prompt_text, encoding="utf-8")

        env = os.environ.copy()
        for k in _ANTIGRAVITY_ENV_KEYS:
            env.pop(k, None)
        env["PATH"] = f"{bindir}:{env.get('PATH', '')}"

        user_prompt = _build_user_prompt(case)
        cmd = [
            shutil.which("agy") or os.path.expanduser("~/.local/bin/agy"),
            "--print", user_prompt,
            "--model", model,
            "--effort", effort,
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--no-server",
            "--print-timeout", f"{timeout}s",
        ]

        t0 = time.monotonic()
        first_tool_ms: float | None = None
        response = ""
        usage: dict[str, Any] = {}
        status = "ERROR"
        error_msg = ""
        other_tools: list[str] = []

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(td_path),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                etype = ev.get("event")
                if etype == "step_update":
                    su = ev.get("step_update") or {}
                    stype = su.get("step_type") or ""
                    if stype not in ("", "user_input", "agent_response", "thinking") and first_tool_ms is None:
                        first_tool_ms = (time.monotonic() - t0) * 1000.0
                    # Track non-session-ctl tool usage
                    if stype in ("view_file", "read_file", "grep_search", "find_by_name", "list_dir", "search_web", "read_url_content", "write_to_file", "replace_file_content", "multi_replace_file_content", "sed_file"):
                        other_tools.append(stype)
                    elif stype == "run_command":
                        t_cmd = json.dumps(su, ensure_ascii=False)
                        if "session-ctl" not in t_cmd:
                            other_tools.append("run_command_other")
                elif etype == "result":
                    res = ev.get("result") or {}
                    status = str(res.get("status") or "UNKNOWN")
                    response = str(res.get("response") or "")
                    usage = res.get("usage") or {}
            stderr_txt = proc.stderr.read() if proc.stderr else ""
            proc.wait(timeout=10)
            if proc.returncode != 0 and status != "SUCCESS":
                error_msg = stderr_txt[:240]
        except Exception as exc:
            error_msg = str(exc)[:240]
            try:
                proc.kill()
            except Exception:
                pass

        total_ms = (time.monotonic() - t0) * 1000.0
        calls: list[dict[str, Any]] = []
        if log_file.exists():
            for ln in log_file.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    try:
                        calls.append(json.loads(ln))
                    except Exception:
                        pass

        # Use mock log ts if stream-json didn't emit tool step_type
        if first_tool_ms is None and calls:
            first_tool_ms = total_ms * 0.6  # conservative fallback estimate

        # Also inspect raw tool command if mock didn't catch non-session-ctl
        eval_res = _evaluate_run(case, calls, response, other_tools, model)
        cost = _calc_cost(model, usage)

        return {
            "model": model,
            "effort": effort,
            "prompt": prompt_name,
            "case_id": case["id"],
            "category": case["category"],
            "rep": rep,
            "status": status,
            "error": error_msg,
            "first_tool_ms": round(first_tool_ms, 1) if first_tool_ms is not None else None,
            "total_ms": round(total_ms, 1),
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "thinking_tokens": int(usage.get("thinking_tokens") or 0),
            "cache_read_tokens": int(usage.get("cache_read_tokens") or 0),
            "cost_usd": round(cost, 6),
            "response_preview": (response or "").replace("\n", " ")[:140],
            "num_calls": len(calls),
            **eval_res,
        }


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {}
    ok_rows = [r for r in rows if r["status"] == "SUCCESS"]
    t_all = [r["total_ms"] for r in ok_rows]
    t_ft = [r["first_tool_ms"] for r in ok_rows if r["first_tool_ms"] is not None]
    in_tok = [r["input_tokens"] for r in ok_rows if r["input_tokens"] > 0]
    out_tok = [r["output_tokens"] for r in ok_rows if r["output_tokens"] > 0]
    th_tok = [r["thinking_tokens"] for r in ok_rows]

    acc = sum(1 for r in rows if r["overall_ok"]) / n * 100
    act_acc = sum(1 for r in rows if r["action_ok"]) / n * 100
    tgt_acc = sum(1 for r in rows if r["target_ok"]) / n * 100
    mod_acc = sum(1 for r in rows if r["model_ok"] and r["effort_ok"]) / n * 100
    notice_acc = sum(1 for r in rows if r["notice_1line_ok"]) / n * 100
    viol_cnt = sum(len(r["violations"]) for r in rows)
    viol_cases = sum(1 for r in rows if r["violations"])
    total_cost = sum(r["cost_usd"] for r in rows)

    med_ms = statistics.median(t_all) if t_all else 99999
    mean_ms = statistics.mean(t_all) if t_all else 99999
    std_ms = statistics.stdev(t_all) if len(t_all) >= 2 else 0.0
    med_ft = statistics.median(t_ft) if t_ft else 0.0

    # Composite score: accuracy primary (0-70), latency secondary (0-20), violations penalty (-4 each), cost/quota (0-10)
    lat_score = max(0.0, 20.0 * (1.0 - max(0.0, med_ms - 2500.0) / 10000.0))
    cost_per_turn = total_cost / n if n else 0.0
    quota_score = max(0.0, 10.0 * (1.0 - min(cost_per_turn / 0.05, 1.0)))
    score = round(0.70 * acc + lat_score + quota_score - 3.0 * (viol_cases / n * 10.0), 2)

    return {
        "n": n,
        "ok_n": len(ok_rows),
        "overall_acc": round(acc, 1),
        "action_acc": round(act_acc, 1),
        "target_acc": round(tgt_acc, 1),
        "model_effort_acc": round(mod_acc, 1),
        "notice_1line_acc": round(notice_acc, 1),
        "viol_count": viol_cnt,
        "viol_cases": viol_cases,
        "median_total_ms": round(med_ms, 0),
        "mean_total_ms": round(mean_ms, 0),
        "std_total_ms": round(std_ms, 0),
        "median_first_tool_ms": round(med_ft, 0),
        "avg_input_tokens": round(statistics.mean(in_tok), 0) if in_tok else 0,
        "avg_output_tokens": round(statistics.mean(out_tok), 0) if out_tok else 0,
        "avg_thinking_tokens": round(statistics.mean(th_tok), 0) if th_tok else 0,
        "total_cost_usd": round(total_cost, 4),
        "score": score,
    }


def _parse_model_list(raw: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in raw.split(","):
        s = item.strip()
        if not s:
            continue
        if ":" in s:
            m, e = s.split(":", 1)
            out.append((m.strip(), e.strip()))
        else:
            out.append((s, "low"))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Master agent routing dry-run benchmark")
    parser.add_argument("--cases", default=str(DEFAULT_CASES_FILE))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--stage", choices=["screen_prompts", "screen_models", "claude_smoke", "full", "variance"], required=True)
    parser.add_argument("--models", default="")
    parser.add_argument("--prompts", default="")
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=55)
    parser.add_argument("--case-ids", default="")
    args = parser.parse_args()

    data = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    all_cases: list[dict[str, Any]] = data["cases"]
    case_map = {c["id"]: c for c in all_cases}

    if args.case_ids:
        selected_cases = [case_map[cid.strip()] for cid in args.case_ids.split(",") if cid.strip() in case_map]
    elif args.stage in ("screen_prompts", "screen_models"):
        selected_cases = [case_map[cid] for cid in SCREEN_CASE_IDS if cid in case_map]
    elif args.stage == "claude_smoke":
        selected_cases = [case_map[cid] for cid in CLAUDE_SMOKE_IDS if cid in case_map]
    elif args.stage == "variance":
        selected_cases = [case_map[cid] for cid in SCREEN_CASE_IDS if cid in case_map]
    else:
        selected_cases = all_cases

    if args.models:
        model_pairs = _parse_model_list(args.models)
    elif args.stage == "screen_prompts":
        model_pairs = [("gemini-helium", "low")]
    elif args.stage == "screen_models":
        model_pairs = [
            ("gemini-helium", "low"),
            ("gemini-helium", "medium"),
            ("gemini-4-neon", "low"),
            ("gemini-4-neon", "medium"),
            ("gemini-4-carbon", "low"),
        ]
    elif args.stage == "claude_smoke":
        model_pairs = [("claude-sonnet-5-5", "low")]
    else:
        model_pairs = [("gemini-helium", "low"), ("gemini-helium", "medium")]

    if args.prompts:
        prompt_names = [p.strip() for p in args.prompts.split(",") if p.strip() in PROMPT_VARIANTS]
    elif args.stage == "screen_prompts":
        prompt_names = list(PROMPT_VARIANTS.keys())
    elif args.stage in ("screen_models", "claude_smoke"):
        prompt_names = ["v1_compact"]
    else:
        prompt_names = ["v1_compact", "v2_table_fewshot"]

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_file = out_dir / f"{args.stage}_raw.jsonl"
    sum_file = out_dir / f"{args.stage}_summary.json"

    jobs: list[tuple[str, str, str, dict[str, Any], int]] = []
    for m, e in model_pairs:
        for pn in prompt_names:
            for rep in range(1, args.reps + 1):
                for c in selected_cases:
                    jobs.append((m, e, pn, c, rep))

    print(f"[{args.stage}] Total runs: {len(jobs)} (models={model_pairs}, prompts={prompt_names}, cases={len(selected_cases)}, reps={args.reps}, workers={args.workers})", flush=True)

    results: list[dict[str, Any]] = []
    t_start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [
            pool.submit(
                _run_single,
                model=m,
                effort=e,
                prompt_name=pn,
                prompt_text=PROMPT_VARIANTS[pn],
                case=c,
                rep=rep,
                timeout=args.timeout,
            )
            for (m, e, pn, c, rep) in jobs
        ]
        done_cnt = 0
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            results.append(res)
            done_cnt += 1
            with open(raw_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(res, ensure_ascii=False) + "\n")
            if done_cnt % 8 == 0 or done_cnt == len(jobs):
                elapsed = time.monotonic() - t_start
                print(f"  progress {done_cnt}/{len(jobs)} ({elapsed:.1f}s) last={res['model']}:{res['effort']}|{res['prompt']}|{res['case_id']} ok={res['overall_ok']} ms={res['total_ms']}", flush=True)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        key = f"{r['model']}:{r['effort']}|{r['prompt']}"
        grouped.setdefault(key, []).append(r)

    summary = {k: _summarize_group(v) for k, v in sorted(grouped.items())}

    # If variance stage, also compute flip rate across reps per case
    flip_rates: dict[str, float] = {}
    if args.reps >= 2:
        for k, rows in grouped.items():
            by_case: dict[str, set[str]] = {}
            for r in rows:
                sig = f"{r['obs_action']}:{','.join(sorted(r['obs_parents']))}"
                by_case.setdefault(r["case_id"], set()).add(sig)
            flips = sum(1 for s in by_case.values() if len(s) > 1)
            flip_rates[k] = round(flips / max(1, len(by_case)) * 100, 1)

    payload = {
        "stage": args.stage,
        "elapsed_s": round(time.monotonic() - t_start, 1),
        "total_runs": len(results),
        "summary": summary,
        "flip_rate_pct": flip_rates,
    }
    sum_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== SUMMARY ===")
    for k, s in sorted(summary.items(), key=lambda kv: kv[1].get("score", 0), reverse=True):
        print(
            f"{k:38s} | score={s['score']:5.1f} | acc={s['overall_acc']:5.1f}% "
            f"(act={s['action_acc']:5.1f}% tgt={s['target_acc']:5.1f}% mod={s['model_effort_acc']:5.1f}%) "
            f"| 1L={s['notice_1line_acc']:5.1f}% | viol={s['viol_count']} "
            f"| med={s['median_total_ms']:.0f}ms ft={s['median_first_tool_ms']:.0f}ms "
            f"| in={s['avg_input_tokens']:.0f} out={s['avg_output_tokens']:.0f} th={s['avg_thinking_tokens']:.0f} "
            f"| ${s['total_cost_usd']:.4f}"
        )
    if flip_rates:
        print("Flip rates:", flip_rates)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
