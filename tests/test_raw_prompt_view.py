"""주입된 전체 프롬프트(Raw Prompt) 표시 및 전달 체계 단위 테스트."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

import bot.core.chat_db as chat_db
from bot.engine.agent_engine import get_full_raw_prompt


class TestRawPromptView(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_raw_prompt_")
        self.db_path = os.path.join(self.tmp_dir, "test_chat.db")
        chat_db.init_db(self.db_path)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_chat_db_stores_and_returns_raw_prompt(self) -> None:
        """chat_db에서 raw_prompt 컬럼에 프롬프트 원문이 정상 저장되고 조회되는지 검증."""
        user_prompt = "안녕하세요 볼트 확인 부탁해요"
        assembled_raw = "[시스템 프롬프트]\n너는 비서다.\n\n[주입된 프롬프트]\n" + user_prompt

        # 1. add_message with raw_prompt
        msg_id = chat_db.add_message(
            room_id="room-test-1",
            role="user",
            text=user_prompt,
            raw_prompt=assembled_raw,
            db_path=self.db_path,
        )
        self.assertGreater(msg_id, 0)

        # 2. get_message verification
        rec = chat_db.get_message(msg_id, db_path=self.db_path)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["rawPrompt"], assembled_raw)
        self.assertEqual(rec["text"], user_prompt)

        # 3. get_messages verification
        msgs = chat_db.get_messages("room-test-1", db_path=self.db_path)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["rawPrompt"], assembled_raw)

        # 4. update_message with updated raw_prompt
        updated_raw = assembled_raw + "\n[추가 메타데이터]"
        ok = chat_db.update_message(msg_id, raw_prompt=updated_raw, db_path=self.db_path)
        self.assertTrue(ok)
        rec_updated = chat_db.get_message(msg_id, db_path=self.db_path)
        self.assertEqual(rec_updated["rawPrompt"], updated_raw)

    def test_get_full_raw_prompt_assembly(self) -> None:
        """get_full_raw_prompt가 정적 시스템 프롬프트를 배제하고 동적 메모리/메타데이터 및 사용자 프롬프트를 온전하게 반환하는지 검증."""
        effective_prompt = "[런타임 작업 메타데이터]\n• 작업 ID: t-123\n\n실제 질의 내용입니다."
        full_raw = get_full_raw_prompt(
            effective_prompt,
            expert_coding=True,
        )
        self.assertIn("실제 질의 내용입니다.", full_raw)
        self.assertIn("[런타임 작업 메타데이터]", full_raw)
        # AGENTS.md 네이티브 로드 개편에 따라 정적 시스템 프롬프트 헤더([시스템 프롬프트 (System Prompt)])는 전면 배제됨
        self.assertNotIn("[시스템 프롬프트 (System Prompt)]", full_raw)

    def test_frontend_static_assets_contain_raw_prompt_support(self) -> None:
        """프론트엔드 static 파일에 Raw Prompt 토글 옵션, DOM 빌더, CSS가 정상 포함되었는지 검증."""
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        static_dir = os.path.join(repo_root, "src", "bot", "web", "static")

        # 1. index.html에 select-show-raw-prompt 확인
        index_html_path = os.path.join(static_dir, "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            index_content = f.read()
        self.assertIn("select-show-raw-prompt", index_content)
        self.assertIn("주입된 전체 프롬프트 (Raw Prompt) 표시", index_content)

        # 2. core.js / core-preferences.js에 STORAGE_KEY_SHOW_RAW_PROMPT 및 isShowRawPromptEnabled 확인
        core_content = ""
        for fname in ("core-icons.js", "core.js", "core-preferences.js"):
            with open(os.path.join(static_dir, "js", fname), "r", encoding="utf-8") as f:
                core_content += f.read() + "\n"
        self.assertIn("STORAGE_KEY_SHOW_RAW_PROMPT", core_content)
        self.assertIn("isShowRawPromptEnabled", core_content)
        self.assertIn("onShowRawPromptChange", core_content)

        # 3. messages*.js에 buildRawPromptDetailsDom 및 복사 기능 확인
        messages_content = ""
        for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
            with open(os.path.join(static_dir, "js", fname), "r", encoding="utf-8") as f:
                messages_content += f.read() + "\n"
        self.assertIn("buildRawPromptDetailsDom", messages_content)
        self.assertIn("copyRawPromptByIndex", messages_content)
        self.assertIn("raw-prompt-details", messages_content)

        # 4. chat.css에 .raw-prompt-details 스타일 확인
        css_path = os.path.join(static_dir, "css", "chat.css")
        with open(css_path, "r", encoding="utf-8") as f:
            css_content = f.read()
        self.assertIn(".raw-prompt-details", css_content)
        self.assertIn(".raw-prompt-summary", css_content)
        self.assertIn(".raw-prompt-pre", css_content)
