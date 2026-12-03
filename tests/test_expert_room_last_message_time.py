"""전문가 채팅방(__expert_*__)의 마지막 메시지 시각(lastMessageAt) 조회 및 프론트엔드 노출 검증 테스트."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bot.core import chat_db
from bot.web import rooms


class TestExpertRoomLastMessageTime(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        chat_db.init_db(db_path=self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_expert_room_last_message_at_none_when_empty(self) -> None:
        chat_db.get_or_create_room(
            "__expert_coding__",
            title="봇개발 에이전트",
            db_path=self.db_path,
        )
        room = chat_db.get_room("__expert_coding__", db_path=self.db_path)
        self.assertIsNotNone(room)
        self.assertEqual(room["messageCount"], 0)
        self.assertIsNone(room["lastMessageAt"])

        all_rooms = chat_db.get_rooms(limit=50, db_path=self.db_path)
        matched = next((r for r in all_rooms if r["id"] == "__expert_coding__"), None)
        self.assertIsNotNone(matched)
        self.assertIsNone(matched["lastMessageAt"])

    def test_expert_room_last_message_at_ignores_meta_updates(self) -> None:
        chat_db.get_or_create_room(
            "__expert_vault__",
            title="세컨브레인 에이전트",
            db_path=self.db_path,
        )
        t1 = 1700000100.0
        t2 = 1700000200.0
        chat_db.add_message(
            "__expert_vault__",
            role="user",
            text="볼트 정리해줘",
            created_at=t1,
            db_path=self.db_path,
        )
        chat_db.add_message(
            "__expert_vault__",
            role="assistant",
            text="완료했습니다.",
            created_at=t2,
            db_path=self.db_path,
        )
        # 이후 모델/설정 변경으로 rooms.updated_at 이 훨씬 뒤로 갱신되어도
        # lastMessageAt 은 실제 마지막 메시지 시각(t2)을 유지해야 함
        chat_db.update_room(
            "__expert_vault__",
            model="gemini-4-hydrogen",
            updated_at=1800000000.0,
            db_path=self.db_path,
        )

        room = chat_db.get_room("__expert_vault__", db_path=self.db_path)
        self.assertIsNotNone(room)
        self.assertAlmostEqual(room["lastMessageAt"], t2, places=3)

        searched = chat_db.search_rooms("볼트", db_path=self.db_path)
        s_matched = next((r for r in searched if r["id"] == "__expert_vault__"), None)
        self.assertIsNotNone(s_matched)
        self.assertAlmostEqual(s_matched["lastMessageAt"], t2, places=3)

    def test_load_chat_rooms_index_preserves_last_message_at(self) -> None:
        t_msg = 1700000555.0
        chat_db.get_or_create_room(
            "__expert_general__",
            title="일반 대화",
            db_path=self.db_path,
        )
        chat_db.get_or_create_room(
            "__expert_coding__",
            title="봇개발 에이전트",
            db_path=self.db_path,
        )
        chat_db.add_message(
            "__expert_coding__",
            role="assistant",
            text="테스트 통과",
            created_at=t_msg,
            db_path=self.db_path,
        )

        db_rooms = chat_db.get_rooms(limit=50, db_path=self.db_path)
        with (
            mock.patch.object(rooms.chat_db, "get_rooms", return_value=db_rooms),
            mock.patch.object(rooms, "_load_hidden_rooms", return_value=set()),
        ):
            indexed = rooms._load_chat_rooms_index()

        by_id = {r["id"]: r for r in indexed}
        self.assertIn("__expert_general__", by_id)
        self.assertIsNone(by_id["__expert_general__"]["lastMessageAt"])
        self.assertIn("__expert_coding__", by_id)
        self.assertAlmostEqual(by_id["__expert_coding__"]["lastMessageAt"], t_msg, places=3)

    def test_frontend_rooms_sync_renders_last_message_time(self) -> None:
        static_js = (
            Path(__file__).resolve().parent.parent
            / "src"
            / "bot"
            / "web"
            / "static"
            / "js"
            / "rooms-sync.js"
        ).read_text(encoding="utf-8")
        self.assertIn("_resolveAgentSlotLastMessageTs", static_js)
        self.assertIn("_formatAgentSlotSubMeta", static_js)
        self.assertNotIn("updatedAt: sRoom.updatedAt || Date.now()", static_js)


if __name__ == "__main__":
    unittest.main()
