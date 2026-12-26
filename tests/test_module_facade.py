"""분할된 도메인 모듈 및 공용 Facade(`bot.core.module_facade`)의 패치 관통·복원·DAG 안전성을 검증."""

from __future__ import annotations

import os
import subprocess
import shutil
import unittest
from unittest.mock import patch

import bot.core.chat_db as chat_db
import bot.core.chat_db_schema as chat_db_schema
import bot.master.master_memory as master_memory
import bot.master.memory_batch as memory_batch
import bot.master.memory_rebalance as memory_rebalance
import bot.master.memory_store as memory_store
import bot.web.orchestrator as web_orchestrator
import bot.web.orchestrator_similarity as orchestrator_similarity
import bot.web.orchestrator_state as orchestrator_state


class TestModuleFacadeAndSplit(unittest.TestCase):
    """Facade mock.patch 관통, 원복 격리 및 프론트엔드 분리 스크립트 순서를 검증한다."""

    def test_orchestrator_facade_patch_penetrates_and_restores(self):
        orig_state_file = orchestrator_state.MASTER_STATE_FILE
        orig_resolve_fn = orchestrator_similarity._resolve_orchestrator_target_room

        with patch("bot.web.orchestrator.MASTER_STATE_FILE", "/tmp/patched_state.json"), \
             patch("bot.web.orchestrator._resolve_orchestrator_target_room", return_value={"id": "r-1"}):
            self.assertEqual(orchestrator_state.MASTER_STATE_FILE, "/tmp/patched_state.json")
            self.assertEqual(web_orchestrator.MASTER_STATE_FILE, "/tmp/patched_state.json")
            self.assertEqual(orchestrator_similarity._resolve_orchestrator_target_room("x"), {"id": "r-1"})

        self.assertEqual(orchestrator_state.MASTER_STATE_FILE, orig_state_file)
        self.assertIs(orchestrator_similarity._resolve_orchestrator_target_room, orig_resolve_fn)

    def test_master_memory_facade_patch_penetrates_and_restores(self):
        orig_mem_file = memory_store.MASTER_MEMORY_FILE
        orig_llm_enabled = memory_rebalance.LLM_SUMMARY_ENABLED

        with patch("bot.master.master_memory.MASTER_MEMORY_FILE", "/tmp/patched_mem.json"), \
             patch("bot.master.master_memory._now", return_value=1234.0), \
             patch.object(master_memory, "LLM_SUMMARY_ENABLED", not orig_llm_enabled):
            self.assertEqual(memory_store.MASTER_MEMORY_FILE, "/tmp/patched_mem.json")
            self.assertEqual(memory_batch._now(), 1234.0)
            self.assertEqual(memory_rebalance.LLM_SUMMARY_ENABLED, not orig_llm_enabled)

        self.assertEqual(memory_store.MASTER_MEMORY_FILE, orig_mem_file)
        self.assertEqual(memory_rebalance.LLM_SUMMARY_ENABLED, orig_llm_enabled)

    def test_chat_db_facade_patch_penetrates_and_restores(self):
        orig_db_file = chat_db_schema.CHAT_DB_FILE
        orig_migrate = chat_db_schema.migrate_legacy_files_if_needed

        with patch("bot.core.chat_db.CHAT_DB_FILE", "/tmp/patched_chat.db"), \
             patch("bot.core.chat_db.migrate_legacy_files_if_needed") as mock_mig:
            self.assertEqual(chat_db_schema.CHAT_DB_FILE, "/tmp/patched_chat.db")
            self.assertIs(chat_db_schema.migrate_legacy_files_if_needed, mock_mig)
            self.assertIs(chat_db.migrate_legacy_files_if_needed, mock_mig)

        self.assertEqual(chat_db_schema.CHAT_DB_FILE, orig_db_file)
        self.assertIs(chat_db_schema.migrate_legacy_files_if_needed, orig_migrate)

    def test_frontend_split_script_order_and_syntax(self):
        static_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "src", "bot", "web", "static")
        )
        with open(os.path.join(static_dir, "index.html"), encoding="utf-8") as f:
            html = f.read()

        idx_rooms_sync = html.index("/js/rooms-sync.js")
        idx_agent_cfg = html.index("/js/agent-config-modal.js")
        idx_ws = html.index("/js/ws.js")
        idx_init = html.index("/js/init.js")
        self.assertLess(idx_rooms_sync, idx_agent_cfg)
        self.assertLess(idx_agent_cfg, idx_ws)
        self.assertLess(idx_ws, idx_init)

        node_bin = shutil.which("node")
        if node_bin:
            for rel in (
                "core-icons.js",
                "core.js",
                "core-preferences.js",
                "rooms-sync.js",
                "rooms-history.js",
                "master-memory.js",
                "master-memory-dnd.js",
                "agent-config-modal.js",
                "ws.js",
                "ws-turn-events.js",
                "image-lightbox.js",
                "composer.js",
                "rooms-ui.js",
                "room-config-bar.js",
                "topbar-customizer.js",
                "messages-subagent-parse.js", "messages-subagents.js",
                "messages-actions.js",
                "messages-context-menu.js",
                "messages.js",
                "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js",
                "settings-notifications.js",
                "settings-google.js",
                "settings.js",
            ):
                proc = subprocess.run(
                    [node_bin, "-c", os.path.join(static_dir, "js", rel)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(proc.returncode, 0, f"{rel} syntax error: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
