"""burn_todo — 주간 잔여 쿼터 토큰 버닝 개선 TODO 리스트 관리.

주간 리셋 직전 잔여 토큰이 충분할 때 워크트리에서 실행할 프로젝트 개선 작업 백로그를 영속화(burn_todo.json)한다.
json_store 의 원자적 저장(tmp 쓰기 → os.replace)을 따르며, 초기 상태에서는 유용한 기본 개선 작업 프리셋을 제공한다.
"""

from __future__ import annotations

import copy
import os
import re
import uuid
from datetime import datetime
from typing import Any

from bot.core.json_store import read_json, write_json_atomic
from bot.core.paths import BURN_TODO_FILE


class DuplicateBurnTaskError(ValueError):
    """동일한 제목 또는 프롬프트의 버닝 과제가 이미 존재할 때 발생한다."""


_LEGACY_PROMPT_MARKERS = (
    "src/telegram-bot/",
    "tg_format.py",
    "스크래치패드.md",
)

# 기본 개선 작업 프리셋
DEFAULT_BURN_TASKS: list[dict[str, Any]] = [
    {
        "id": "burn-test-suite",
        "title": "핵심 단위 테스트(unittest) 커버리지 확충",
        "category": "test",
        "workdir_type": "repo",  # repo (워크트리에서 코드 개선) or vault (볼트 개선)
        "prompt": (
            "src/bot/core/ 및 src/bot/scheduler/ 핵심 모듈(cron.py, json_store.py, paths.py, burn_todo.py 등)에 대한 "
            "unittest 단위 테스트를 tests/ 디렉토리에 보강해줘. "
            "독립적으로 실행 가능한 테스트여야 하며, 외부 API 의존성은 mock 처리해. "
            "작업 완료 후 `PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests` 로 통과 검증 후 변경사항을 커밋해줘."
        ),
        "priority": 1,
        "status": "pending",
        "repeatable": True,
        "last_run": None,
        "result_summary": None,
    },
    {
        "id": "burn-refactor-audit",
        "title": "비대 모듈(master_memory.py/orchestrator.py) 복잡도 분석 및 리팩토링",
        "category": "refactor",
        "workdir_type": "repo",
        "prompt": (
            "src/bot/master/master_memory.py 와 src/bot/web/orchestrator.py 등 비대해진 모듈의 함수와 중복 로직을 분석해줘. "
            "안전하게 분리할 수 있는 헬퍼 함수나 서브 모듈을 추출하고, 기존 기능이 깨지지 않도록 리팩토링해줘. "
            "단위 테스트 통과를 검증하고 요약 리포트를 커밋 메시지에 남겨줘."
        ),
        "priority": 2,
        "status": "pending",
        "repeatable": True,
        "last_run": None,
        "result_summary": None,
    },
    {
        "id": "burn-typing-audit",
        "title": "타입 힌트 및 예외 처리 견고성 보강",
        "category": "typing",
        "workdir_type": "repo",
        "prompt": (
            "src/bot/ 내 파이썬 파일의 함수 매개변수 및 반환값에 typing 힌트를 점검·보강해줘. "
            "특히 bare except(`except:`) 또는 의미 없이 삼켜지는 예외(`pass`)가 있는지 점검하여 "
            "명시적 예외 처리와 로깅으로 보완하고 테스트 검증 후 커밋해줘."
        ),
        "priority": 3,
        "status": "pending",
        "repeatable": True,
        "last_run": None,
        "result_summary": None,
    },
    {
        "id": "burn-security-audit",
        "title": "샌드박스(engine_sandbox.py) 및 경로 탈출 정적 감사",
        "category": "security",
        "workdir_type": "repo",
        "prompt": (
            "src/bot/engine/engine_sandbox.py 의 Seatbelt 샌드박스 정책과 src/bot/core/paths.py, src/bot/engine/agent_engine.py 의 경로 처리 로직을 점검해줘. "
            "의도치 않은 홈 디렉토리 접근이나 파일 유출 가능성이 있는지 정적 분석하고, "
            "필요 시 테스트와 정책을 보강한 뒤 커밋해줘."
        ),
        "priority": 4,
        "status": "pending",
        "repeatable": True,
        "last_run": None,
        "result_summary": None,
    },
    {
        "id": "burn-vault-dreaming",
        "title": "Obsidian 볼트 드리밍 및 지식 정돈",
        "category": "dreaming",
        "workdir_type": "vault",
        "prompt": (
            "Obsidian 볼트의 _bot/컨텍스트.md 인박스를 확인하고 미분류 메모를 적절한 장기 노트로 이전 정리해줘. "
            "깨진 위키링크나 고립 노트를 점검하고, dreaming 규칙(_agents/skills/dreaming/SKILL.md)에 따라 정돈해줘."
        ),
        "priority": 5,
        "status": "pending",
        "repeatable": True,
        "last_run": None,
        "result_summary": None,
    },
]

_DEFAULT_BY_ID: dict[str, dict[str, Any]] = {t["id"]: t for t in DEFAULT_BURN_TASKS}


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def _needs_legacy_migration(prompt: str) -> bool:
    return any(marker in prompt for marker in _LEGACY_PROMPT_MARKERS) or (
        "sandbox.sb" in prompt and "engine_sandbox.py" not in prompt
    )


def migrate_tasks_in_place(items: list[dict[str, Any]]) -> bool:
    """구 경로 프롬프트를 현행 구조로 마이그레이션하고, 삭제된 stale wt_path를 정리한다."""
    changed = False
    for item in items:
        tid = str(item.get("id") or "")
        prompt = str(item.get("prompt") or "")

        if _needs_legacy_migration(prompt):
            preset = _DEFAULT_BY_ID.get(tid)
            if preset:
                item["title"] = preset["title"]
                item["prompt"] = preset["prompt"]
            else:
                item["prompt"] = (
                    prompt.replace("src/telegram-bot/", "src/bot/")
                    .replace("스크래치패드.md", "_bot/컨텍스트.md")
                )
            changed = True

        wt_path = item.get("wt_path")
        if wt_path and item.get("status") != "running" and not os.path.exists(str(wt_path)):
            item["wt_path"] = None
            changed = True

    return changed


def list_all() -> list[dict[str, Any]]:
    """모든 TODO 항목을 반환한다. 파일이 없으면 기본 프리셋을 시드하고, 구 경로·stale wt_path를 자동 정비한다."""
    items = read_json(BURN_TODO_FILE, None, expect_type=list)
    if items is None:
        items = copy.deepcopy(DEFAULT_BURN_TASKS)
        write_json_atomic(BURN_TODO_FILE, items, indent=2)
        return items
    if migrate_tasks_in_place(items):
        write_json_atomic(BURN_TODO_FILE, items, indent=2)
    return items


def add(
    title: str,
    prompt: str,
    *,
    category: str = "custom",
    priority: int = 10,
    workdir_type: str = "repo",
    repeatable: bool = False,
    allow_duplicate: bool = False,
) -> dict[str, Any]:
    """새 개선 작업을 추가하고 저장된 항목을 반환한다. 기본값으로 제목·프롬프트 중복을 방지한다."""
    items = list_all()
    clean_title = title.strip()
    clean_prompt = prompt.strip()
    if not allow_duplicate:
        norm_title = _normalize_text(clean_title)
        norm_prompt = _normalize_text(clean_prompt)
        for existing in items:
            if _normalize_text(existing.get("title", "")) == norm_title:
                raise DuplicateBurnTaskError(f"동일한 제목의 버닝 과제가 이미 존재합니다: {clean_title}")
            if norm_prompt and _normalize_text(existing.get("prompt", "")) == norm_prompt:
                raise DuplicateBurnTaskError("동일한 프롬프트의 버닝 과제가 이미 존재합니다.")

    task_id = f"burn-{uuid.uuid4().hex[:6]}"
    entry: dict[str, Any] = {
        "id": task_id,
        "title": clean_title,
        "category": category.strip(),
        "workdir_type": workdir_type,
        "prompt": clean_prompt,
        "priority": priority,
        "status": "pending",
        "repeatable": repeatable,
        "last_run": None,
        "result_summary": None,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    items.append(entry)
    # 우선순위 기준 정렬
    items.sort(key=lambda x: (x.get("priority", 999), x.get("id", "")))
    write_json_atomic(BURN_TODO_FILE, items, indent=2)
    return entry


def remove(task_id: str) -> bool:
    """task_id 로 작업을 삭제한다. 삭제 성공 시 True."""
    items = list_all()
    kept = [x for x in items if x.get("id") != task_id]
    if len(kept) == len(items):
        return False
    write_json_atomic(BURN_TODO_FILE, kept, indent=2)
    return True


def get_task(task_id: str) -> dict[str, Any] | None:
    """특정 task_id의 항목을 조회한다."""
    for item in list_all():
        if item.get("id") == task_id:
            return item
    return None


def get_next_pending() -> dict[str, Any] | None:
    """우선순위가 가장 높은 대기(pending) 작업을 반환한다.

    모든 pending 작업이 소진된 경우 repeatable 완료 항목을 가장 오래전에 실행된 순(라운드로빈)으로
    공정하게 순환 선택하여 특정 우선순위(priority 1) 편향을 방지한다.
    """
    items = list_all()
    pending = [x for x in items if x.get("status") == "pending"]
    if not pending:
        repeatables = [x for x in items if x.get("repeatable") and x.get("status") == "completed"]
        if repeatables:
            repeatables.sort(key=lambda x: (x.get("last_run") or "", x.get("priority", 999), x.get("id") or ""))
            return repeatables[0]
        return None
    pending.sort(key=lambda x: x.get("priority", 999))
    return pending[0]


def update_task(task_id: str, **kwargs) -> bool:
    """작업의 필드를 업데이트한다."""
    items = list_all()
    found = False
    for item in items:
        if item.get("id") == task_id:
            for k, v in kwargs.items():
                item[k] = v
            found = True
            break
    if found:
        write_json_atomic(BURN_TODO_FILE, items, indent=2)
    return found


def reset_all() -> int:
    """완료되거나 실패한 모든 작업을 다시 'pending' 상태로 리셋한다."""
    items = list_all()
    count = 0
    for item in items:
        if item.get("status") in ("completed", "failed"):
            item["status"] = "pending"
            count += 1
    write_json_atomic(BURN_TODO_FILE, items, indent=2)
    return count
