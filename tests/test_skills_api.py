"""skills_api — /api/skills 동적 스킬 탐색·캐시·라우트 및 프론트엔드 계약 테스트."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.web.skills_api import (
    BUILTIN_SLASH_COMMANDS,
    clear_skills_cache,
    discover_skills,
    register_skills_routes,
)


def _create_skill(base: Path, folder: str, content: str) -> Path:
    d = base / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content, encoding="utf-8")
    return d


class TestSkillsApi(unittest.TestCase):
    def setUp(self) -> None:
        clear_skills_cache()

    def tearDown(self) -> None:
        clear_skills_cache()

    def test_discover_skills_merges_dedups_and_parses_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            workdir = root / "vault"
            gemini_skills = home / ".gemini" / "config" / "skills"
            agents_skills = home / ".agents" / "skills"
            vault_skills = workdir / ".agents" / "skills"

            a2ui_dir = _create_skill(
                agents_skills,
                "a2ui-cards",
                "---\nname: a2ui-cards\ndescription: A2UI 카드 가이드\n---\n# body\n",
            )
            gemini_skills.mkdir(parents=True, exist_ok=True)
            os.symlink(a2ui_dir, gemini_skills / "a2ui-cards")

            _create_skill(
                agents_skills,
                "cardtech-finance",
                "---\nname: cardtech-finance\ndescription: >-\n  신용카드 혜택 조회 및\n  가계부 정산 스킬\n---\n",
            )
            _create_skill(
                vault_skills,
                "skincare-routine",
                "# 제목\n\n피부 컨디션 기반 AM/PM 루틴 추천\n",
            )
            # 동일 이름 중복은 우선순위(전역)가 유지되어야 함
            _create_skill(
                vault_skills,
                "a2ui-cards",
                "---\nname: a2ui-cards\ndescription: 중복 볼트 사본\n---\n",
            )
            # 숨김·임시(_drafts)·SKILL.md 없는 폴더는 제외
            (agents_skills / "_drafts").mkdir(parents=True, exist_ok=True)
            (agents_skills / ".hidden").mkdir(parents=True, exist_ok=True)
            (agents_skills / "empty-dir").mkdir(parents=True, exist_ok=True)

            items = discover_skills(workdir=str(workdir), home=str(home), force_refresh=True)
            cmds = [item["cmd"] for item in items]

            for builtin in BUILTIN_SLASH_COMMANDS:
                self.assertIn(builtin["cmd"], cmds)
            self.assertEqual(cmds[: len(BUILTIN_SLASH_COMMANDS)], [b["cmd"] for b in BUILTIN_SLASH_COMMANDS])
            self.assertEqual(cmds.count("/a2ui-cards"), 1)
            self.assertIn("/cardtech-finance", cmds)
            self.assertIn("/skincare-routine", cmds)
            self.assertNotIn("/_drafts", cmds)
            self.assertNotIn("/.hidden", cmds)
            self.assertNotIn("/empty-dir", cmds)

            by_cmd = {item["cmd"]: item for item in items}
            self.assertEqual(by_cmd["/a2ui-cards"]["source"], "전역")
            self.assertEqual(by_cmd["/a2ui-cards"]["desc"], "A2UI 카드 가이드")
            self.assertEqual(by_cmd["/cardtech-finance"]["desc"], "신용카드 혜택 조회 및 가계부 정산 스킬")
            self.assertEqual(by_cmd["/skincare-routine"]["source"], "볼트")
            self.assertEqual(by_cmd["/skincare-routine"]["desc"], "피부 컨디션 기반 AM/PM 루틴 추천")

    def test_discover_skills_cache_and_force_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            workdir = root / "vault"
            vault_skills = workdir / ".agents" / "skills"
            _create_skill(vault_skills, "alpha", "---\nname: alpha\ndescription: 첫 스킬\n---\n")

            first = discover_skills(workdir=str(workdir), home=str(home))
            self.assertIn("/alpha", [i["cmd"] for i in first])

            _create_skill(vault_skills, "beta", "---\nname: beta\ndescription: 둘째 스킬\n---\n")
            cached = discover_skills(workdir=str(workdir), home=str(home))
            self.assertNotIn("/beta", [i["cmd"] for i in cached])

            refreshed = discover_skills(workdir=str(workdir), home=str(home), force_refresh=True)
            self.assertIn("/beta", [i["cmd"] for i in refreshed])

    def test_http_route_returns_skills_json(self) -> None:
        async def _run() -> None:
            app = web.Application()
            register_skills_routes(app)
            sample = [
                *BUILTIN_SLASH_COMMANDS,
                {
                    "cmd": "/dreaming",
                    "name": "dreaming",
                    "alias": "",
                    "desc": "볼트 지식 정돈",
                    "source": "볼트",
                    "category": "skill",
                },
            ]
            with patch("bot.web.skills_api.discover_skills", return_value=sample) as mock_disc:
                async with TestClient(TestServer(app)) as client:
                    resp = await client.get("/api/skills?refresh=1")
                    self.assertEqual(resp.status, 200)
                    data = await resp.json()
                    self.assertTrue(data["ok"])
                    self.assertEqual(data["count"], len(sample))
                    self.assertEqual(data["skills"][-1]["cmd"], "/dreaming")
                    mock_disc.assert_called_once_with(force_refresh=True)

        asyncio.run(_run())

    def test_frontend_slash_popup_scroll_and_dynamic_fetch_contract(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        html = (repo_root / "src/bot/web/static/index.html").read_text(encoding="utf-8")
        js = (repo_root / "src/bot/web/static/js/composer.js").read_text(encoding="utf-8")
        css = (repo_root / "src/bot/web/static/css/chat-composer.css").read_text(encoding="utf-8")

        self.assertNotIn('id="btn-slash"', html)
        self.assertNotIn("toggleSlashCommandMenu", html)
        self.assertNotIn(".slash-trigger-btn", css)
        self.assertIn("/api/skills", js)
        self.assertIn("function fetchSlashCommands(", js)
        self.assertIn("data-cmd=", js)
        self.assertNotIn("onpointerdown=\"event.preventDefault(); selectSlashCommand(", js)
        self.assertIn("function _bindSlashCommandMenuEvents(", js)
        self.assertIn("menu.addEventListener('click'", js)
        self.assertIn("overflow-y: auto;", css)
        self.assertIn("flex-shrink: 0;", css)
        self.assertIn("max-height: min(320px, 42vh);", css)


if __name__ == "__main__":
    unittest.main()
