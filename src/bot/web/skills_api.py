"""skills_api — 등록된 전역·볼트 스킬 및 내장 슬래시 커맨드 동적 조회 API."""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from bot.core.paths import WORKDIR

logger = logging.getLogger("bot.web.skills_api")

_CACHE_TTL_SEC = 30.0
_DESC_MAX_LEN = 120
_cache: dict[tuple[tuple[str, str], ...], tuple[float, list[dict[str, str]]]] = {}

BUILTIN_SLASH_COMMANDS: list[dict[str, str]] = [
    {
        "cmd": "/npay",
        "name": "npay",
        "alias": "/네이버페이",
        "desc": "네이버페이 복붙 내역 선파싱·집계 (토큰 절약)",
        "source": "내장",
        "category": "builtin",
    },
    {
        "cmd": "/네이버페이",
        "name": "네이버페이",
        "alias": "/npay",
        "desc": "네이버페이 수입·지출 복붙 내역 선파싱·집계",
        "source": "내장",
        "category": "builtin",
    },
]

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---(?:\s*\n|$)", re.DOTALL)
_SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9가-힣_-]{1,64}$")


def get_skill_search_dirs(
    workdir: str | None = None,
    home: str | None = None,
) -> list[tuple[str, str]]:
    """스킬 탐색 디렉터리 목록을 우선순위 순 `(source_label, abs_path)` 로 반환한다."""
    resolved_home = os.path.expanduser(home or "~")
    resolved_workdir = os.path.expanduser(workdir or WORKDIR or "")
    dirs: list[tuple[str, str]] = [
        ("전역", os.path.join(resolved_home, ".gemini", "config", "skills")),
        ("전역", os.path.join(resolved_home, ".agents", "skills")),
    ]
    if resolved_workdir:
        dirs.append(("볼트", os.path.join(resolved_workdir, ".agents", "skills")))
        dirs.append(("볼트", os.path.join(resolved_workdir, "_agents", "skills")))
    return dirs


def _strip_yaml_quotes(value: str) -> str:
    val = value.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1].strip()
    return val


def _parse_frontmatter_fields(raw_fm: str) -> dict[str, str]:
    """외부 YAML 라이브러리 없이 `SKILL.md` frontmatter의 단일/다중행 필드를 파싱한다."""
    fields: dict[str, str] = {}
    lines = raw_fm.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^([a-zA-Z0-9_-]+)\s*:\s*(.*)$", line)
        if not m:
            i += 1
            continue
        key = m.group(1).strip().lower()
        rest = m.group(2).strip()
        if rest in (">", ">-", "|", "|-", ""):
            folded: list[str] = []
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if nxt.startswith((" ", "\t")):
                    folded.append(nxt.strip())
                    i += 1
                elif not nxt.strip():
                    i += 1
                    continue
                else:
                    break
            fields[key] = " ".join(part for part in folded if part).strip()
            continue
        fields[key] = _strip_yaml_quotes(rest)
        i += 1
    return fields


def _truncate_desc(text: str, max_len: int = _DESC_MAX_LEN) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def _parse_skill_md(skill_md_path: Path, fallback_name: str) -> tuple[str, str]:
    """`SKILL.md`에서 `(name, desc)` 를 추출한다."""
    try:
        content = skill_md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        logger.debug("[skills_api] SKILL.md 읽기 실패 (%s): %s", skill_md_path, exc)
        return fallback_name, ""

    body = content
    name = fallback_name
    desc = ""

    fm_match = _FRONTMATTER_RE.match(content)
    if fm_match:
        fields = _parse_frontmatter_fields(fm_match.group(1))
        cand_name = fields.get("name", "").strip()
        if cand_name and _SKILL_NAME_RE.match(cand_name):
            name = cand_name
        desc = fields.get("description", "").strip()
        body = content[fm_match.end() :]

    if not desc:
        for line in body.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("---"):
                continue
            desc = s.lstrip(">*- ").strip()
            if desc:
                break

    return name, _truncate_desc(desc)


def discover_skills(
    workdir: str | None = None,
    home: str | None = None,
    *,
    force_refresh: bool = False,
) -> list[dict[str, str]]:
    """내장 슬래시 커맨드 + 등록된 모든 전역/볼트 스킬 목록을 반환한다."""
    search_dirs = get_skill_search_dirs(workdir=workdir, home=home)
    cache_key = tuple(search_dirs)
    now = time.monotonic()

    if not force_refresh:
        cached = _cache.get(cache_key)
        if cached and (now - cached[0]) < _CACHE_TTL_SEC:
            return [dict(item) for item in cached[1]]

    seen_names: set[str] = set()
    seen_realpaths: set[str] = set()
    skills: list[dict[str, str]] = []

    for source_label, raw_dir in search_dirs:
        if not raw_dir or not os.path.isdir(raw_dir):
            continue
        try:
            entries = sorted(os.listdir(raw_dir))
        except OSError as exc:
            logger.debug("[skills_api] 디렉터리 조회 실패 (%s): %s", raw_dir, exc)
            continue

        for entry in entries:
            if entry.startswith((".", "_")):
                continue
            entry_path = os.path.join(raw_dir, entry)
            if not os.path.isdir(entry_path):
                continue
            skill_md = Path(entry_path) / "SKILL.md"
            if not skill_md.is_file():
                continue

            real_dir = os.path.realpath(entry_path)
            name, desc = _parse_skill_md(skill_md, fallback_name=entry)
            norm_name = name.lower()
            if norm_name in seen_names or real_dir in seen_realpaths:
                continue

            seen_names.add(norm_name)
            seen_realpaths.add(real_dir)
            skills.append(
                {
                    "cmd": f"/{name}",
                    "name": name,
                    "alias": "",
                    "desc": desc,
                    "source": source_label,
                    "category": "skill",
                }
            )

    skills.sort(key=lambda item: item["cmd"].lower())
    result = [dict(item) for item in BUILTIN_SLASH_COMMANDS] + skills
    _cache[cache_key] = (now, result)
    return [dict(item) for item in result]


def clear_skills_cache() -> None:
    """테스트·수동 갱신용 캐시 초기화."""
    _cache.clear()


async def handle_skills_list(request: web.Request) -> web.Response:
    """GET /api/skills — 등록된 슬래시 커맨드 및 스킬 목록 JSON 반환."""
    force_refresh = request.query.get("refresh", "").strip().lower() in ("1", "true", "yes")
    items = discover_skills(force_refresh=force_refresh)
    return web.json_response({"ok": True, "skills": items, "count": len(items)})


def register_skills_routes(web_app: web.Application) -> None:
    """스킬 목록 조회 API 라우트를 등록한다."""
    web_app.router.add_get("/api/skills", handle_skills_list)
