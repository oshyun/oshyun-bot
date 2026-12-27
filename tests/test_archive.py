"""test_archive.py — 채팅방 보관(아카이브) 및 일괄 보관 chat_db 검증."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC_DIR = os.path.join(_REPO_ROOT, "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import bot.core.chat_db as chat_db


class TestChatDbArchive(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="archive_test_")
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        self.orig_chats_dir = chat_db.CHATS_DIR
        self.orig_rooms_file = chat_db.CHAT_ROOMS_FILE
        chat_db.CHATS_DIR = os.path.join(self.test_dir, "empty_chats")
        chat_db.CHAT_ROOMS_FILE = os.path.join(self.test_dir, "empty_rooms.json")
        chat_db.init_db(self.db_path, migrate_legacy=False)

    def tearDown(self):
        chat_db.CHATS_DIR = self.orig_chats_dir
        chat_db.CHAT_ROOMS_FILE = self.orig_rooms_file
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_archive_normal_room(self):
        """일반 대화방 아카이브 및 복원 테스트."""
        chat_db.get_or_create_room("room-worker-1", title="워커 1", db_path=self.db_path)
        
        # 기본: 미보관 상태
        room = chat_db.get_room("room-worker-1", db_path=self.db_path)
        self.assertFalse(bool(room.get("isArchived")))

        # 아카이브 처리
        ok = chat_db.archive_room("room-worker-1", is_archived=True, db_path=self.db_path)
        self.assertTrue(ok)

        room_archived = chat_db.get_room("room-worker-1", db_path=self.db_path)
        self.assertTrue(bool(room_archived.get("isArchived")))

        # include_archived=False 시 제외 확인
        active_rooms = chat_db.get_rooms(include_archived=False, db_path=self.db_path)
        self.assertEqual(len(active_rooms), 0)

        # archived_only=True 시 조회 확인
        archived_rooms = chat_db.get_rooms(archived_only=True, db_path=self.db_path)
        self.assertEqual(len(archived_rooms), 1)

        # 복원 처리
        ok_restore = chat_db.archive_room("room-worker-1", is_archived=False, db_path=self.db_path)
        self.assertTrue(ok_restore)
        room_restored = chat_db.get_room("room-worker-1", db_path=self.db_path)
        self.assertFalse(bool(room_restored.get("isArchived")))

    def test_protected_room_cannot_be_archived(self):
        """마스터 및 전문가 코어 세션은 보관 처리 거부 확인."""
        chat_db.get_or_create_room("__core__", title="마스터 에이전트", db_path=self.db_path)
        chat_db.get_or_create_room("__expert_vault__", title="세컨브레인", db_path=self.db_path)
        chat_db.get_or_create_room("__expert_coding__", title="봇개발", db_path=self.db_path)

        for core_id in ("__core__", "__expert_vault__", "__expert_coding__"):
            ok = chat_db.archive_room(core_id, is_archived=True, db_path=self.db_path)
            self.assertFalse(ok, f"{core_id}는 보관 처리가 거부되어야 함")
            r = chat_db.get_room(core_id, db_path=self.db_path)
            self.assertFalse(bool(r.get("isArchived")))

    def test_archive_rooms_bulk(self):
        """일괄 아카이브 및 코어 세션 보호 테스트."""
        chat_db.get_or_create_room("room-w1", title="워커 1", db_path=self.db_path)
        chat_db.get_or_create_room("room-w2", title="워커 2", db_path=self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)

        # 코어가 포함된 리스트로 일괄 아카이브 시도
        count = chat_db.archive_rooms_bulk(["room-w1", "room-w2", "__core__"], is_archived=True, db_path=self.db_path)
        self.assertEqual(count, 2)  # __core__는 제외되고 2개만 보관됨

        # 상태 검증
        self.assertTrue(bool(chat_db.get_room("room-w1", db_path=self.db_path).get("isArchived")))
        self.assertTrue(bool(chat_db.get_room("room-w2", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("__core__", db_path=self.db_path).get("isArchived")))

        # 일괄 복원
        restore_count = chat_db.archive_rooms_bulk(["room-w1", "room-w2"], is_archived=False, db_path=self.db_path)
        self.assertEqual(restore_count, 2)
        self.assertFalse(bool(chat_db.get_room("room-w1", db_path=self.db_path).get("isArchived")))

    def test_archive_stale_rooms_safety_and_cutoff(self):
        """노후 유휴 대화방만 안전 보관하고, 상설/실행중/최근/제외 방은 보호하는지 검증."""
        import time

        now = time.time()
        old_ts = now - 10 * 86400
        fresh_ts = now - 2 * 86400

        # 상설 방 + 노후 유휴 방 + 최근 방 + 실행중 방 + exclude 방
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("__custom_skincare__", title="스킨케어", db_path=self.db_path)
        chat_db.get_or_create_room("room-old-idle", title="오래된 유휴 방", db_path=self.db_path)
        chat_db.get_or_create_room("room-old-running", title="오래된 실행중 방", db_path=self.db_path)
        chat_db.get_or_create_room("room-old-excluded", title="제외 방", db_path=self.db_path)
        chat_db.get_or_create_room("room-fresh", title="최근 방", db_path=self.db_path)

        chat_db.add_message("room-old-idle", "user", "옛날 질문", created_at=old_ts, db_path=self.db_path)
        chat_db.add_message("room-old-running", "user", "실행중 질문", created_at=old_ts, db_path=self.db_path)
        chat_db.add_message("room-old-excluded", "user", "제외 질문", created_at=old_ts, db_path=self.db_path)
        chat_db.add_message("room-fresh", "user", "최근 질문", created_at=fresh_ts, db_path=self.db_path)
        chat_db.update_room_status("room-old-running", status="running", db_path=self.db_path)

        # dry_run은 DB를 변경하지 않고 대상만 반환
        dry = chat_db.archive_stale_rooms(
            max_age_days=7.0,
            exclude_room_ids={"room-old-excluded"},
            dry_run=True,
            now_ts=now,
            db_path=self.db_path,
        )
        self.assertTrue(dry["dryRun"])
        self.assertEqual(dry["roomIds"], ["room-old-idle"])
        self.assertFalse(bool(chat_db.get_room("room-old-idle", db_path=self.db_path).get("isArchived")))

        # 실제 실행
        res = chat_db.archive_stale_rooms(
            max_age_days=7.0,
            exclude_room_ids={"room-old-excluded"},
            dry_run=False,
            now_ts=now,
            db_path=self.db_path,
        )
        self.assertEqual(res["archivedCount"], 1)
        self.assertEqual(res["roomIds"], ["room-old-idle"])
        self.assertTrue(bool(chat_db.get_room("room-old-idle", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("room-old-running", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("room-old-excluded", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("room-fresh", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("__core__", db_path=self.db_path).get("isArchived")))
        self.assertFalse(bool(chat_db.get_room("__custom_skincare__", db_path=self.db_path).get("isArchived")))


if __name__ == "__main__":
    unittest.main()

