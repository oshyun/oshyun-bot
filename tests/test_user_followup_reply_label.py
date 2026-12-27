"""사용자 말풍선 상단 후속 질문(이어서 답장) 라벨 영속화 및 렌더링 계약 단위 테스트."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.core import chat_db
from bot.web import rooms_storage, turn_context

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "bot" / "web" / "static"


class TestUserFollowupReplyLabel(unittest.TestCase):
    def test_build_reply_meta_resolves_preview_and_truncates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path=db_path)
            chat_db.add_message(
                room_id="__core__",
                role="user",
                text="이번 달 카드테크 실적 정리해줘 그리고 남은 한도도 알려줘",
                group_id="grp-card-01",
                db_path=db_path,
            )

            class _DbProxy:
                def get_messages(self, room_id):
                    return chat_db.get_messages(room_id, db_path=db_path)

            meta = turn_context.build_reply_meta(
                room_key="__core__",
                explicit_reply_gid="grp-card-01",
                current_chat_db=_DbProxy(),
            )
            self.assertIsNotNone(meta)
            self.assertEqual(meta["groupId"], "grp-card-01")
            self.assertTrue(meta["preview"].startswith("이번 달 카드테크"))

            meta_thread = turn_context.build_reply_meta(
                room_key="__core__",
                reply_to_child_room_id="room-sub-1",
                reply_to_thread_title="A" * 60,
                reply_to_preview="",
            )
            self.assertEqual(meta_thread["childRoomId"], "room-sub-1")
            self.assertLessEqual(len(meta_thread["threadTitle"]), 40)
            self.assertLessEqual(len(meta_thread["preview"]), 40)
            self.assertTrue(meta_thread["preview"].endswith("…"))

            self.assertIsNone(turn_context.build_reply_meta(room_key="__core__"))

    def test_persist_initial_turn_messages_saves_and_exposes_reply_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path=db_path)

            class _DbProxy:
                def add_message(self, **kwargs):
                    return chat_db.add_message(db_path=db_path, **kwargs)

                def get_message(self, msg_id):
                    return chat_db.get_message(msg_id, db_path=db_path)

                def get_room(self, room_id):
                    return chat_db.get_room(room_id, db_path=db_path)

                def update_message(self, msg_id, **kwargs):
                    return chat_db.update_message(msg_id, db_path=db_path, **kwargs)

            db_proxy = _DbProxy()
            reply_meta = {
                "groupId": "grp-prev",
                "threadTitle": "카드 실적",
                "preview": "카드 실적",
            }
            with (
                patch.object(rooms_storage, "chat_db", db_proxy),
                patch.object(rooms_storage, "_get_mod_attr", side_effect=lambda name, default: db_proxy if name == "chat_db" else default),
                patch("bot.web.rooms._update_room_metadata"),
            ):
                res = turn_context.persist_initial_turn_messages(
                    room_key="room-followup-test",
                    user_text="추가 질문이야",
                    channel="web",
                    attachments=None,
                    attached_paths=[],
                    user_msg_id=None,
                    user_created_at=1700000000.0,
                    current_session_id=None,
                    active_group_id="grp-new",
                    is_locked_group=True,
                    full_raw_prompt="추가 질문이야",
                    active_model="gemini-helium",
                    active_effort="medium",
                    current_chat_db=db_proxy,
                    reply_meta=reply_meta,
                )

            loaded = chat_db.get_messages("room-followup-test", db_path=db_path)
            user_msg = next(m for m in loaded if m["id"] == res["actual_user_msg_id"])
            self.assertEqual(user_msg["replyMeta"], reply_meta)
            self.assertEqual(user_msg["classificationMeta"]["replyMeta"], reply_meta)
            self.assertTrue(user_msg["groupLocked"])

            # 기존 메시지에 다른 classificationMeta가 있어도 replyMeta만 병합 보존되는지 검증
            existing_id = chat_db.add_message(
                room_id="room-followup-test",
                role="user",
                text="기존 대기 메시지",
                classification_meta={"source": "ai", "confidence": 0.9},
                db_path=db_path,
            )
            with patch("bot.web.rooms._update_room_metadata"):
                turn_context.persist_initial_turn_messages(
                    room_key="room-followup-test",
                    user_text="기존 대기 메시지",
                    channel="web",
                    attachments=None,
                    attached_paths=[],
                    user_msg_id=existing_id,
                    user_created_at=1700000010.0,
                    current_session_id=None,
                    active_group_id="grp-merged",
                    is_locked_group=True,
                    full_raw_prompt="기존 대기 메시지",
                    active_model="gemini-helium",
                    active_effort="medium",
                    current_chat_db=db_proxy,
                    reply_meta={"groupId": "grp-prev", "preview": "원본 질문"},
                )
            merged = chat_db.get_message(existing_id, db_path=db_path)
            self.assertEqual(merged["classificationMeta"]["source"], "ai")
            self.assertEqual(merged["replyMeta"]["preview"], "원본 질문")

    def test_frontend_contract_for_user_reply_context_label(self):
        composer_js = (STATIC_DIR / "js" / "composer.js").read_text(encoding="utf-8")
        ws_js = (STATIC_DIR / "js" / "ws.js").read_text(encoding="utf-8")
        ws_turn_js = (STATIC_DIR / "js" / "ws-turn-events.js").read_text(encoding="utf-8")
        messages_js = (STATIC_DIR / "js" / "messages.js").read_text(encoding="utf-8")
        css = (STATIC_DIR / "css" / "chat-turns.css").read_text(encoding="utf-8")

        self.assertIn("replyMeta: replyMeta", composer_js)
        self.assertIn("replyToPreview: replyPreview || undefined", composer_js)
        self.assertIn("if (msgObj.replyMeta && typeof msgObj.replyMeta === 'object')", ws_js)
        self.assertIn("replyMeta: data.replyMeta || undefined", ws_turn_js)
        self.assertIn("function buildUserReplyContextLabelDom(", messages_js)
        self.assertIn("에 대한 후속 질문", messages_js)
        self.assertIn("user-reply-context-label", css)
        self.assertIn("var(--bg-subtle)", css)
        self.assertIn("var(--text-2)", css)
        self.assertIn("align-self: flex-end", css)
        self.assertNotIn("↳", messages_js)


if __name__ == "__main__":
    unittest.main()
