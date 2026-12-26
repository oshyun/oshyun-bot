"""초기 로딩 Lazy Loading 개선 검증 단위·API 테스트."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from bot.core import chat_db
from bot.web import rooms as web_rooms

_WT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_JS_DIR = os.path.join(_WT_ROOT, "src", "bot", "web", "static", "js")


class TestLazyHistoryAllRoomsApi(AioHTTPTestCase):
    """일반 방 및 전문가 방에서도 /api/chat/history?lazy=1 및 container-messages가 정상 동작하는지 검증."""

    async def get_application(self):
        app = web.Application()
        app.router.add_get("/api/chat/history", web_rooms.handle_chat_history)
        app.router.add_get("/api/chat/container-messages", web_rooms.handle_chat_container_messages)
        return app

    async def setUpAsync(self):
        await super().setUpAsync()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)
        self.now = time.time()

        # 1) 일반 대화방: 오래된 컨테이너 + 최근 컨테이너
        chat_db.get_or_create_room("room-user-1", title="일반 방", db_path=self.db_path)
        chat_db.add_message(
            "room-user-1", "user", "오래된 일반 질문",
            group_id="grp-u-old", container_id="grp-u-old",
            created_at=self.now - 10800, db_path=self.db_path,
        )
        chat_db.add_message(
            "room-user-1", "assistant", "오래된 일반 답변",
            group_id="grp-u-old", container_id="grp-u-old",
            created_at=self.now - 10790, db_path=self.db_path,
        )
        chat_db.add_message(
            "room-user-1", "user", "최근 일반 질문",
            group_id="grp-u-new", container_id="grp-u-new",
            created_at=self.now - 60, db_path=self.db_path,
        )
        chat_db.add_message(
            "room-user-1", "assistant", "최근 일반 답변",
            group_id="grp-u-new", container_id="grp-u-new",
            created_at=self.now - 50, db_path=self.db_path,
        )

        # 2) 전문가 방(__expert_vault__): 오래된 위임 컨테이너 + 최근 위임 컨테이너
        chat_db.get_or_create_room("__expert_vault__", title="세컨브레인", db_path=self.db_path)
        chat_db.add_message(
            "__expert_vault__", "user", "오래된 볼트 질문",
            group_id="grp-v-old", container_id="grp-v-old",
            created_at=self.now - 10800, db_path=self.db_path,
        )
        chat_db.add_message(
            "__expert_vault__", "assistant", "오래된 볼트 답변",
            steps=json.dumps([{"tool": "spawn_subagent", "roomId": "room-sub-old"}]),
            group_id="grp-v-old", container_id="grp-v-old",
            created_at=self.now - 10790, db_path=self.db_path,
        )
        chat_db.add_message(
            "__expert_vault__", "user", "최근 볼트 질문",
            group_id="grp-v-new", container_id="grp-v-new",
            created_at=self.now - 60, db_path=self.db_path,
        )
        chat_db.add_message(
            "__expert_vault__", "assistant", "최근 볼트 답변",
            steps=json.dumps([{"tool": "spawn_subagent", "roomId": "room-sub-new"}]),
            group_id="grp-v-new", container_id="grp-v-new",
            created_at=self.now - 50, db_path=self.db_path,
        )

    async def tearDownAsync(self):
        self.tmp_dir.cleanup()
        await super().tearDownAsync()

    def _patch_env(self):
        orig_get_room = chat_db.get_room
        orig_get_lazy = chat_db.get_room_lazy_history
        orig_get_container = chat_db.get_container_messages
        return (
            mock.patch.object(web_rooms, "_load_hidden_rooms", return_value=set()),
            mock.patch("bot.web.job_recovery._load_web_jobs", return_value={}),
            mock.patch("bot.web.runtime_state.get_live_run_for_room", return_value=None),
            mock.patch.multiple(
                chat_db,
                get_room=lambda rid, **kw: orig_get_room(rid, db_path=self.db_path),
                get_room_lazy_history=lambda rid, **kw: orig_get_lazy(rid, db_path=self.db_path, **{k: v for k, v in kw.items() if k != "db_path"}),
                get_container_messages=lambda rid, cid, **kw: orig_get_container(rid, cid, db_path=self.db_path),
            ),
        )

    async def test_normal_room_lazy_history_loads_only_recent_container(self):
        p1, p2, p3, p4 = self._patch_env()
        with p1, p2, p3, p4:
            resp = await self.client.request("GET", "/api/chat/history?roomId=room-user-1&lazy=1")
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["lazy"])
            self.assertEqual([c["containerId"] for c in data["containers"]], ["grp-u-old", "grp-u-new"])
            self.assertEqual([m["text"] for m in data["messages"]], ["최근 일반 질문", "최근 일반 답변"])

    async def test_expert_room_lazy_and_container_attach_delegated_rooms(self):
        p1, p2, p3, p4 = self._patch_env()
        fake_chips = [{"roomId": "room-sub-mock", "title": "하위 작업"}]
        with p1, p2, p3, p4, mock.patch("bot.web.orchestrator.extract_delegated_subagents", return_value=fake_chips) as mock_extract:
            resp = await self.client.request("GET", "/api/chat/history?roomId=__expert_vault__&lazy=1")
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["lazy"])
            self.assertEqual(len(data["messages"]), 2)
            self.assertEqual(data["messages"][1]["delegatedRooms"], fake_chips)
            # 오래된 컨테이너의 어시스턴트 메시지는 스캔하지 않고 최근 1건만 추출
            self.assertEqual(mock_extract.call_count, 1)

            mock_extract.reset_mock()
            resp2 = await self.client.request("GET", "/api/chat/container-messages?roomId=__expert_vault__&containerId=grp-v-old")
            self.assertEqual(resp2.status, 200)
            data2 = await resp2.json()
            self.assertEqual(len(data2["messages"]), 2)
            self.assertEqual(data2["messages"][1]["delegatedRooms"], fake_chips)
            self.assertEqual(mock_extract.call_count, 1)


class TestFrontendLazyInitialLoading(unittest.TestCase):
    """프론트엔드 초기화 스크립트에서 Eager Loading 제거 여부를 정적 검증한다."""

    def _read_js(self, filename: str) -> str:
        with open(os.path.join(_JS_DIR, filename), "r", encoding="utf-8") as f:
            return f.read()

    def test_rooms_sync_enables_lazy_for_all_rooms_and_uses_swr_usage(self):
        src = self._read_js("rooms-sync.js") + "\n" + self._read_js("rooms-history.js") + "\n" + self._read_js("usage-quota.js")
        self.assertIn("const useLazyHistory = !(options && options.forceFull);", src)
        self.assertNotIn("const isMasterLazy = (roomId === CORE_ROOM_ID || sessionId === CORE_ROOM_ID)", src)
        init_start = src.index("function initUsagePolling()")
        init_body = src[init_start:]
        self.assertIn("fetchAgyUsage(false);", init_body)
        self.assertNotIn("fetchAgyUsage(true);", init_body)

    def test_google_status_moved_from_initial_load_to_settings_view(self):
        settings_src = self._read_js("settings.js")
        load_fn_start = settings_src.index("async function loadStatusAndSettings()")
        load_fn_end = settings_src.index("async function saveSettings()")
        load_fn_body = settings_src[load_fn_start:load_fn_end]
        self.assertNotIn("loadGoogleAuthStatus", load_fn_body)

        master_src = self._read_js("master-memory.js")
        self.assertIn("viewName === 'settings'", master_src)
        self.assertIn("loadGoogleAuthStatus()", master_src)

    def test_init_js_has_no_duplicate_deeplink_select_room_timer(self):
        init_src = self._read_js("init.js")
        self.assertNotIn("selectRoom(initialRoom, { historyMode: 'replace' })", init_src)

    def test_toggle_turn_accordion_defines_body_and_triggers_lazy_load(self):
        msg_src = self._read_js("messages-turn-groups.js")
        fn_start = msg_src.index("function toggleTurnAccordion(")
        fn_end = msg_src.index("function toggleAllTurnsInCurrentRoom(")
        fn_body = msg_src[fn_start:fn_end]
        self.assertIn("const body = turnEl.querySelector('.turn-body');", fn_body)
        self.assertLess(
            fn_body.index("const body = turnEl.querySelector('.turn-body');"),
            fn_body.index("if (body && !body.querySelector('.turn-lazy-loading'))"),
        )
        self.assertIn("loadContainerMessagesFromServer(roomId, containerId);", fn_body)

    def test_expanded_lazy_unloaded_turn_triggers_fetch_and_handles_failure(self):
        msg_src = self._read_js("messages-turns.js")
        build_start = msg_src.index("function _buildTurnContainerDom(")
        build_end = msg_src.index("function _buildInitialLiveTurnDom(")
        build_body = msg_src[build_start:build_end]
        self.assertIn("else if (!isCollapsed && cid && typeof loadContainerMessagesFromServer === 'function')", build_body)
        self.assertIn("loadContainerMessagesFromServer(room.id, cid);", build_body)
        self.assertIn("failedMap[fetchKey]", build_body)

        sync_src = self._read_js("rooms-history.js")
        load_start = sync_src.index("async function loadContainerMessagesFromServer(")
        load_end = sync_src.index("function openConfirmModal(")
        load_body = sync_src[load_start:load_end]
        self.assertIn("window._lazyContainerFailedMap[fetchKey] = true;", load_body)
        self.assertIn("if (!res || !res.ok)", load_body)


if __name__ == "__main__":
    unittest.main()
