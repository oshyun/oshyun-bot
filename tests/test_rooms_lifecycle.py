"""test_rooms_lifecycle — 대화방 삭제·아카이브·메시지 정리 및 보호 가드 회귀 테스트."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import make_mocked_request

import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
import bot.web.rooms as web_rooms
import bot.web.rooms_lifecycle as rooms_lifecycle
import bot.web.rooms_storage as rooms_storage
import bot.web.runtime_state as runtime_state
import bot.web.turn_finalize as turn_finalize


def _json_request(method: str, path: str, body: object, *, match_info: dict | None = None):
    req = make_mocked_request(method, path, match_info=match_info or {})
    if isinstance(body, (bytes, bytearray)):
        req._read_bytes = bytes(body)
    else:
        req._read_bytes = json.dumps(body).encode("utf-8")
    return req


class TestRoomsLifecycleParsingHelpers(unittest.TestCase):
    def test_parse_positive_int_and_list_reject_booleans_and_non_integer_floats(self):
        self.assertIsNone(rooms_lifecycle._parse_positive_int(True))
        self.assertIsNone(rooms_lifecycle._parse_positive_int(False))
        self.assertIsNone(rooms_lifecycle._parse_positive_int(0))
        self.assertIsNone(rooms_lifecycle._parse_positive_int(-5))
        self.assertIsNone(rooms_lifecycle._parse_positive_int(3.5))
        self.assertIsNone(rooms_lifecycle._parse_positive_int(float("nan")))
        self.assertEqual(rooms_lifecycle._parse_positive_int(4.0), 4)
        self.assertEqual(rooms_lifecycle._parse_positive_int(" 12 "), 12)

        self.assertEqual(
            rooms_lifecycle._parse_int_list([True, False, 0, -1, 2.5, "3", 3, 7, "bad"]),
            [3, 7],
        )

    def test_parse_bool_flag_handles_strings_and_defaults(self):
        self.assertTrue(rooms_lifecycle._parse_bool_flag(True))
        self.assertFalse(rooms_lifecycle._parse_bool_flag(False))
        self.assertFalse(rooms_lifecycle._parse_bool_flag("false", default=True))
        self.assertFalse(rooms_lifecycle._parse_bool_flag("0", default=True))
        self.assertFalse(rooms_lifecycle._parse_bool_flag("off", default=True))
        self.assertTrue(rooms_lifecycle._parse_bool_flag("true", default=False))
        self.assertTrue(rooms_lifecycle._parse_bool_flag("1", default=False))
        self.assertTrue(rooms_lifecycle._parse_bool_flag("YES", default=False))
        self.assertIsNone(rooms_lifecycle._parse_bool_flag("unknown", default=None))
        self.assertFalse(rooms_lifecycle._parse_bool_flag(float("nan"), default=False))
        self.assertTrue(rooms_lifecycle._parse_bool_flag(None, default=True))


class TestDeleteRoomsAndSessionsHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_rooms_lifecycle_")
        self.db_path = os.path.join(self.tmp_dir, "chat.db")
        self.hidden_file = os.path.join(self.tmp_dir, "hidden_chat_rooms.json")
        self.tasks_file = os.path.join(self.tmp_dir, "master_tasks.json")
        self.mem_file = os.path.join(self.tmp_dir, "master_memory.json")
        self.chats_dir = os.path.join(self.tmp_dir, "chats")
        os.makedirs(self.chats_dir, exist_ok=True)

        self.orig_db = chat_db.CHAT_DB_FILE
        self.orig_hidden_storage = rooms_storage.HIDDEN_ROOMS_FILE
        self.orig_hidden_rooms = web_rooms.HIDDEN_ROOMS_FILE
        self.orig_tasks = master_tasks.MASTER_TASKS_FILE
        self.orig_mem = master_memory.MASTER_MEMORY_FILE

        chat_db.CHAT_DB_FILE = self.db_path
        rooms_storage.HIDDEN_ROOMS_FILE = self.hidden_file
        web_rooms.HIDDEN_ROOMS_FILE = self.hidden_file
        master_tasks.MASTER_TASKS_FILE = self.tasks_file
        master_memory.MASTER_MEMORY_FILE = self.mem_file
        chat_db.init_db(self.db_path, migrate_legacy=False)

        runtime_state._room_session_ids.clear()
        runtime_state._room_group_ids.clear()
        runtime_state._room_last_turn_times.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._active_watch_tasks.clear()

    def tearDown(self):
        runtime_state._room_session_ids.clear()
        runtime_state._room_group_ids.clear()
        runtime_state._room_last_turn_times.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._active_watch_tasks.clear()
        chat_db.CHAT_DB_FILE = self.orig_db
        rooms_storage.HIDDEN_ROOMS_FILE = self.orig_hidden_storage
        web_rooms.HIDDEN_ROOMS_FILE = self.orig_hidden_rooms
        master_tasks.MASTER_TASKS_FILE = self.orig_tasks
        master_memory.MASTER_MEMORY_FILE = self.orig_mem
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def test_orchestrator_delete_does_not_leak_session_id_to_hidden_or_deleted_rooms(self):
        """오케스트레이터 방(또는 그 sessionId) 삭제 시 hidden_rooms·master_tasks.deleted_rooms에 누출되지 않고 세션만 리셋된다."""
        chat_db.get_or_create_room("__core__", session_id="sess-core-999", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-norm-1", session_id="sess-norm-111", title="일반 방", db_path=self.db_path)
        runtime_state._room_session_ids["__core__"] = "sess-core-999"
        runtime_state._room_session_ids["room-norm-1"] = "sess-norm-111"
        runtime_state._room_group_ids["room-norm-1"] = "grp-1"
        runtime_state._room_last_turn_times["room-norm-1"] = 1234.5

        core_legacy = os.path.join(self.chats_dir, "__core__.jsonl")
        norm_legacy = os.path.join(self.chats_dir, "room-norm-1.jsonl")
        with open(core_legacy, "w", encoding="utf-8") as f:
            f.write("{}\n")
        with open(norm_legacy, "w", encoding="utf-8") as f:
            f.write("{}\n")

        clear_mock = MagicMock()
        del_files_mock = MagicMock(return_value={"deleted": True})
        broadcast_mock = AsyncMock()
        with patch.object(rooms_lifecycle, "_get_mod_attr", side_effect=lambda k, d=None: d), \
             patch.object(rooms_lifecycle, "_get_room_chat_file", side_effect=lambda rid: os.path.join(self.chats_dir, f"{rid}.jsonl")), \
             patch("bot.master.master_tasks.handle_rooms_deleted", wraps=master_tasks.handle_rooms_deleted) as spy_deleted:
            res = await rooms_lifecycle.delete_rooms_and_sessions(
                target_room_ids=["__core__", "room-norm-1"],
                clear_session_fn=clear_mock,
                delete_session_files_fn=del_files_mock,
                broadcast_fn=broadcast_mock,
                vault_log_fn=MagicMock(),
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["hidden"])
        clear_mock.assert_called_once_with(ns="core_")

        # __core__ 및 sess-core-999 는 숨김 목록·삭제 원장·DB 삭제 대상에서 완전히 보호되어야 함
        hidden = rooms_storage._load_hidden_rooms()
        self.assertNotIn("__core__", hidden)
        self.assertNotIn("sess-core-999", hidden)
        self.assertIn("room-norm-1", hidden)

        spy_deleted.assert_called_once()
        deleted_arg = spy_deleted.call_args.args[0]
        self.assertNotIn("__core__", deleted_arg)
        self.assertNotIn("sess-core-999", deleted_arg)
        self.assertIn("room-norm-1", deleted_arg)

        # __core__는 DB에 남아있고 sessionId만 정리됨, 일반 방은 영구 삭제
        core_room = chat_db.get_room("__core__", db_path=self.db_path)
        self.assertIsNotNone(core_room)
        self.assertIsNone(core_room.get("sessionId"))
        self.assertIsNone(chat_db.get_room("room-norm-1", db_path=self.db_path))

        # 레거시 파일: 일반 방만 삭제, 오케스트레이터 파일은 보존
        self.assertTrue(os.path.isfile(core_legacy))
        self.assertFalse(os.path.isfile(norm_legacy))

        # 런타임 맵 누수 정리 검증
        self.assertNotIn("__core__", runtime_state._room_session_ids)
        self.assertNotIn("room-norm-1", runtime_state._room_session_ids)
        self.assertNotIn("room-norm-1", runtime_state._room_group_ids)
        self.assertNotIn("room-norm-1", runtime_state._room_last_turn_times)

    async def test_delete_orchestrator_by_session_id_only_resets_without_hiding(self):
        """오케스트레이터의 sessionId만으로 삭제 요청해도 방이 숨겨지거나 삭제되지 않고 리셋된다."""
        chat_db.get_or_create_room("__expert_vault__", session_id="sess-vault-77", title="세컨브레인", db_path=self.db_path)
        clear_mock = MagicMock()
        with patch.object(rooms_lifecycle, "_get_mod_attr", side_effect=lambda k, d=None: d):
            res = await rooms_lifecycle.delete_rooms_and_sessions(
                session_id="sess-vault-77",
                clear_session_fn=clear_mock,
                delete_session_files_fn=MagicMock(return_value={"deleted": True}),
                broadcast_fn=AsyncMock(),
                vault_log_fn=MagicMock(),
            )

        self.assertTrue(res["ok"])
        self.assertFalse(res["hidden"])
        clear_mock.assert_called_once_with(ns="vault_")
        self.assertEqual(rooms_storage._load_hidden_rooms(), set())
        room = chat_db.get_room("__expert_vault__", db_path=self.db_path)
        self.assertIsNotNone(room)
        self.assertIsNone(room.get("sessionId"))

    async def test_delete_isolates_kill_job_failure_and_removes_job_temp_files(self):
        """활성 job 종료 중 kill_job 예외가 발생해도 임시 파일·job 레코드·대화방 삭제가 중단되지 않는다."""
        chat_db.get_or_create_room("room-job-err", session_id="sess-je", title="작업 방", db_path=self.db_path)
        out_path = os.path.join(self.tmp_dir, "job-1.jsonl")
        err_path = os.path.join(self.tmp_dir, "job-1.err")
        for p in (out_path, err_path):
            with open(p, "w", encoding="utf-8") as f:
                f.write("temp")

        removed_jobs: list[str] = []
        jobs = {
            "job-1": {
                "room_id": "room-job-err",
                "session_id": "sess-je",
                "pid": 999991,
                "out_file": out_path,
                "err_file": err_path,
            }
        }

        def _fake_get_mod_attr(name: str, default=None):
            if name == "_load_web_jobs":
                return lambda: dict(jobs)
            if name == "_remove_web_job":
                return lambda jid: removed_jobs.append(jid)
            if name == "kill_job":
                return MagicMock(side_effect=RuntimeError("kill boom"))
            return default

        del_files_err = MagicMock(side_effect=OSError("disk locked"))
        broadcast_mock = AsyncMock()
        with patch.object(rooms_lifecycle, "_get_mod_attr", side_effect=_fake_get_mod_attr):
            res = await rooms_lifecycle.delete_rooms_and_sessions(
                room_id="room-job-err",
                delete_session_files_fn=del_files_err,
                broadcast_fn=broadcast_mock,
                vault_log_fn=MagicMock(),
            )

        self.assertTrue(res["ok"])
        self.assertEqual(removed_jobs, ["job-1"])
        self.assertFalse(os.path.exists(out_path))
        self.assertFalse(os.path.exists(err_path))
        self.assertIsNone(chat_db.get_room("room-job-err", db_path=self.db_path))
        self.assertEqual(res["result"]["deleted"], False)
        broadcast_mock.assert_awaited()


class TestArchiveHandlersHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_archive_handlers_")
        self.db_path = os.path.join(self.tmp_dir, "chat.db")
        self.orig_db = chat_db.CHAT_DB_FILE
        chat_db.CHAT_DB_FILE = self.db_path
        chat_db.init_db(self.db_path, migrate_legacy=False)

    def tearDown(self):
        chat_db.CHAT_DB_FILE = self.orig_db
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def test_archive_single_room_resolves_session_id_and_blocks_protected_session_id(self):
        """단일 아카이브 시 sessionId 전달에도 정규 roomId로 브로드캐스트하고, 보호 방의 sessionId는 400으로 차단한다."""
        chat_db.get_or_create_room("__core__", session_id="sess-core-arch", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("room-arch-1", session_id="sess-arch-1", title="일반 방", db_path=self.db_path)

        broadcast_mock = AsyncMock()
        with patch.object(
            rooms_lifecycle,
            "_get_mod_attr",
            side_effect=lambda k, d=None: broadcast_mock if k == "broadcast_ws_json" else d,
        ):
            # 1) 보호 방의 sessionId 전달 → 400 차단
            req_core = _json_request("POST", "/api/chat/rooms/archive", {"roomId": "sess-core-arch", "isArchived": True})
            resp_core = await rooms_lifecycle.handle_archive_chat_room(req_core)
            self.assertEqual(resp_core.status, 400)

            # 2) 일반 방의 sessionId + 문자열 "false" 플래그 검증
            chat_db.archive_room("room-arch-1", is_archived=True, db_path=self.db_path)
            req_unarch = _json_request(
                "POST",
                "/api/chat/rooms/sess-arch-1/archive",
                {"isArchived": "false"},
                match_info={"room_id": "sess-arch-1"},
            )
            resp_unarch = await rooms_lifecycle.handle_archive_chat_room(req_unarch)
            self.assertEqual(resp_unarch.status, 200)
            body = json.loads(resp_unarch.text)
            self.assertEqual(body["roomId"], "room-arch-1")
            self.assertFalse(body["isArchived"])

        self.assertFalse(chat_db.get_room("room-arch-1", db_path=self.db_path)["isArchived"])
        broadcast_mock.assert_awaited_once_with({
            "type": "room_archived",
            "roomId": "room-arch-1",
            "isArchived": False,
        })

    async def test_batch_archive_skips_protected_session_ids_and_parses_string_false(self):
        chat_db.get_or_create_room("__custom_finance__", session_id="sess-cfin", title="재무", db_path=self.db_path)
        chat_db.get_or_create_room("room-b1", session_id="sess-b1", title="방1", db_path=self.db_path)
        chat_db.archive_room("room-b1", is_archived=True, db_path=self.db_path)

        broadcast_mock = AsyncMock()
        with patch.object(
            rooms_lifecycle,
            "_get_mod_attr",
            side_effect=lambda k, d=None: broadcast_mock if k == "broadcast_ws_json" else d,
        ):
            req = _json_request(
                "POST",
                "/api/chat/rooms/batch-archive",
                {"targets": ["sess-cfin", "sess-b1"], "isArchived": "false"},
            )
            resp = await rooms_lifecycle.handle_batch_archive_chat_rooms(req)

        self.assertEqual(resp.status, 200)
        body = json.loads(resp.text)
        self.assertEqual(body["archivedCount"], 1)
        self.assertEqual(body["roomIds"], ["room-b1"])
        self.assertFalse(body["isArchived"])
        self.assertFalse(chat_db.get_room("room-b1", db_path=self.db_path)["isArchived"])
        self.assertFalse(chat_db.get_room("__custom_finance__", db_path=self.db_path)["isArchived"])

    async def test_archive_stale_rejects_nan_inf_bool_and_handles_string_dry_run(self):
        now = time.time()
        chat_db.get_or_create_room("room-stale-1", title="오래된 방", db_path=self.db_path)
        chat_db.add_message("room-stale-1", "user", "옛 질문", created_at=now - 10 * 86400, db_path=self.db_path)

        with patch.object(rooms_lifecycle, "_get_mod_attr", side_effect=lambda k, d=None: d):
            for bad_val in ("NaN", "inf", "-inf", True, -1, "abc"):
                req_bad = _json_request("POST", "/api/chat/rooms/archive-stale", {"maxAgeDays": bad_val})
                resp_bad = await rooms_lifecycle.handle_archive_stale_chat_rooms(req_bad)
                self.assertEqual(resp_bad.status, 400, f"bad_val={bad_val!r} should return 400")

            # dryRun="false" 문자열은 False로 해석되어 실제 아카이브 실행
            req_ok = _json_request("POST", "/api/chat/rooms/archive-stale", {"maxAgeDays": 7, "dryRun": "false"})
            resp_ok = await rooms_lifecycle.handle_archive_stale_chat_rooms(req_ok)
            self.assertEqual(resp_ok.status, 200)
            body = json.loads(resp_ok.text)
            self.assertFalse(body["dryRun"])
            self.assertEqual(body["archivedCount"], 1)
            self.assertTrue(chat_db.get_room("room-stale-1", db_path=self.db_path)["isArchived"])


class TestMessageDeleteHardeningAndTurnFinalizeProtection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="test_msg_del_harden_")
        self.db_path = os.path.join(self.tmp_dir, "chat.db")
        self.tasks_file = os.path.join(self.tmp_dir, "master_tasks.json")
        self.mem_file = os.path.join(self.tmp_dir, "master_memory.json")

        self.orig_db = chat_db.CHAT_DB_FILE
        self.orig_tasks = master_tasks.MASTER_TASKS_FILE
        self.orig_mem = master_memory.MASTER_MEMORY_FILE

        chat_db.CHAT_DB_FILE = self.db_path
        master_tasks.MASTER_TASKS_FILE = self.tasks_file
        master_memory.MASTER_MEMORY_FILE = self.mem_file
        chat_db.init_db(self.db_path, migrate_legacy=False)

        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_session_ids.clear()

    def tearDown(self):
        runtime_state._active_watch_tasks.clear()
        runtime_state._active_agent_pids.clear()
        runtime_state._room_live_snapshots.clear()
        runtime_state._room_session_ids.clear()
        chat_db.CHAT_DB_FILE = self.orig_db
        master_tasks.MASTER_TASKS_FILE = self.orig_tasks
        master_memory.MASTER_MEMORY_FILE = self.orig_mem
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    async def test_delete_old_message_while_room_running_preserves_live_session_and_blocks_active_group(self):
        """실행 중인 방에서 오래된 완료 메시지 삭제 시 라이브 세션을 초기화하지 않고 경고만 반환하며, 활성 턴·강제 리셋은 409 차단."""
        chat_db.get_or_create_room("room-live", session_id="sess-live-1", title="진행중 방", db_path=self.db_path)
        u1 = chat_db.add_message("room-live", "user", "이전 질문", group_id="g-old", session_id="sess-live-1", db_path=self.db_path)
        a1 = chat_db.add_message("room-live", "assistant", "이전 답변", group_id="g-old", session_id="sess-live-1", db_path=self.db_path)
        u2 = chat_db.add_message("room-live", "user", "현재 질문", group_id="g-live", session_id="sess-live-1", db_path=self.db_path)
        extra_live = chat_db.add_message("room-live", "assistant", "중간 슬롯", group_id="g-live", session_id="sess-live-1", db_path=self.db_path)
        a2 = chat_db.add_message("room-live", "assistant", "", group_id="g-live", session_id="sess-live-1", db_path=self.db_path)

        runtime_state._room_session_ids["room-live"] = "sess-live-1"
        runtime_state._room_live_snapshots["room-live"] = {
            "roomId": "room-live",
            "userMsgId": u2,
            "asstMsgId": a2,
            "groupId": "g-live",
        }

        # 1) 같은 활성 groupId 내 다른 메시지 삭제 시도 → 409 차단
        status_grp, _ = await rooms_lifecycle.delete_room_messages_and_context(
            room_id="room-live",
            message_id=extra_live,
        )
        self.assertEqual(status_grp, 409)

        # 2) 오래된 메시지지만 명시적 reset_session=True → 409 차단
        status_rst, _ = await rooms_lifecycle.delete_room_messages_and_context(
            room_id="room-live",
            message_id=a1,
            reset_session=True,
        )
        self.assertEqual(status_rst, 409)

        # 3) 오래된 메시지 삭제(reset_session=None) → 200 성공하되 라이브 세션은 보존
        mock_broadcast = AsyncMock()
        mock_clear = MagicMock()
        with patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast), \
             patch.object(rooms_lifecycle, "clear_session", mock_clear), \
             patch.object(rooms_lifecycle, "vault_log"):
            status_ok, body_ok = await rooms_lifecycle.delete_room_messages_and_context(
                room_id="room-live",
                message_id=a1,
            )

        self.assertEqual(status_ok, 200)
        self.assertEqual(body_ok["deletedIds"], [a1])
        self.assertFalse(body_ok["sessionReset"])
        self.assertIn("실행 중", body_ok["sessionPollutionWarning"])
        mock_clear.assert_not_called()
        self.assertEqual(runtime_state._room_session_ids.get("room-live"), "sess-live-1")
        self.assertEqual(chat_db.get_room("room-live", db_path=self.db_path)["sessionId"], "sess-live-1")
        self.assertEqual(len(chat_db.get_messages("room-live", db_path=self.db_path)), 4)
        self.assertEqual(u1, chat_db.get_messages("room-live", db_path=self.db_path)[0]["id"])

    async def test_delete_message_completes_session_reset_and_broadcast_even_when_side_effects_fail(self):
        """DB 삭제 커밋 후 master_tasks·master_memory 정리가 실패해도 세션 리셋·WS 브로드캐스트·200 응답을 완수한다."""
        chat_db.get_or_create_room("room-resilient", session_id="sess-res-1", title="복원 방", db_path=self.db_path)
        m1 = chat_db.add_message("room-resilient", "user", "질문", session_id="sess-res-1", db_path=self.db_path)
        runtime_state._room_session_ids["room-resilient"] = "sess-res-1"

        mock_broadcast = AsyncMock()
        with patch("bot.master.master_tasks.cleanup_tasks_for_deleted_messages", side_effect=OSError("tasks io fail")), \
             patch("bot.master.master_memory.remove_memories_for_deleted_messages", side_effect=RuntimeError("mem fail")), \
             patch("bot.web.runtime_state.broadcast_ws_json", mock_broadcast), \
             patch.object(rooms_lifecycle, "vault_log"):
            status, body = await rooms_lifecycle.delete_room_messages_and_context(
                room_id="room-resilient",
                message_id=m1,
            )

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["sessionReset"])
        self.assertEqual(body["memoryRemovedCount"], 0)
        self.assertEqual(body["tasksRemovedCount"], 0)
        self.assertNotIn("room-resilient", runtime_state._room_session_ids)
        self.assertIsNone(chat_db.get_room("room-resilient", db_path=self.db_path)["sessionId"])
        self.assertTrue(any(c.args[0].get("type") == "message_deleted" for c in mock_broadcast.await_args_list))

    async def test_handle_api_delete_message_rejects_boolean_and_non_positive_message_id(self):
        for bad_id in (True, False, 0, -3, 1.5, "abc"):
            req = _json_request("POST", "/api/chat/message/delete", {"roomId": "room-1", "messageId": bad_id})
            resp = await rooms_lifecycle.handle_api_delete_message(req)
            self.assertEqual(resp.status, 400, f"bad messageId={bad_id!r} should return 400")

    async def test_turn_finalize_protects_custom_orchestrator_from_hidden_room_drop(self):
        """커스텀 오케스트레이터 방(__custom_*__)은 hidden 목록에 sessionId가 있더라도 삭제 방으로 오판해 응답을 버리지 않는다."""
        chat_db.get_or_create_room("__custom_tax__", session_id="sess-tax-1", title="세무", db_path=self.db_path)
        asst_id = chat_db.add_message("__custom_tax__", "assistant", "", db_path=self.db_path)

        mock_broadcast = AsyncMock()
        mock_update_meta = MagicMock()
        with patch.object(turn_finalize, "record_orchestrator_memory_if_needed"), \
             patch.object(turn_finalize, "poke_master_supervisor"), \
             patch("bot.web.orchestrator.classify_turn_notification", return_value=("final", "normal", False, [])):
            res = await turn_finalize._finalize_and_broadcast_turn_result(
                room_id="__custom_tax__",
                room_key="__custom_tax__",
                job_id="job-tax-1",
                current_pid=None,
                active_temp_files=[],
                asst_msg_id=asst_id,
                actual_user_msg_id=None,
                client_msg_id=None,
                user_text="세금 확인",
                reply_text="세무 검토 완료 결과입니다.",
                agent_output={"model": "gemini-helium"},
                collected_steps=[],
                is_dev_task=False,
                is_orchestrator=True,
                is_voice_mode=False,
                channel="web",
                task_id=None,
                resolved_session_id="sess-tax-1",
                active_model="gemini-helium",
                active_effort="medium",
                turn_group_state={},
                active_group_id=None,
                full_raw_prompt="세금 확인",
                elapsed_seconds=1,
                on_complete=None,
                current_chat_db=chat_db,
                current_broadcast=mock_broadcast,
                current_vault_log=MagicMock(),
                load_hidden_rooms_fn=lambda: {"__custom_tax__", "sess-tax-1"},
                append_room_message_fn=MagicMock(),
                update_room_metadata_fn=mock_update_meta,
                finalize_completion_fn=AsyncMock(),
                remove_job_fn=MagicMock(),
                remove_job_files_fn=MagicMock(),
                get_engine_fn=lambda: "agy",
                get_model_fn=lambda: "gemini-helium",
                get_effort_fn=lambda: "medium",
                schedule_quota_refresh_fn=MagicMock(),
                get_mod_attr_fn=lambda k, d=None: d,
            )

        self.assertTrue(res["ok"])
        saved = chat_db.get_message(asst_id, db_path=self.db_path)
        self.assertEqual(saved["text"], "세무 검토 완료 결과입니다.")
        mock_update_meta.assert_called_once()


if __name__ == "__main__":
    unittest.main()
