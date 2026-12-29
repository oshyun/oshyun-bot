"""하위 세션 스폰 시 상설/관리형 에이전트 오매칭 방지 및 부모 에이전트 격리 단위 테스트."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
from bot.web.orchestrator import (
    CORE_ORCHESTRATOR_ROOM_ID,
    _find_similar_orchestrator_room,
    _SIMILAR_ROOM_THRESHOLD,
)


class TestSpawnSimilarityIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_spawn_isolation_")
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        self.state_dir = os.path.join(self.test_dir, "state")
        os.makedirs(self.state_dir, exist_ok=True)
        self.tasks_path = os.path.join(self.state_dir, "master_tasks.json")
        self.memory_path = os.path.join(self.state_dir, "master_memory.json")
        os.environ["CHAT_DB_FILE"] = self.db_path
        os.environ["MASTER_TASKS_FILE"] = self.tasks_path
        os.environ["MASTER_MEMORY_FILE"] = self.memory_path
        self.patch_chat_db_file = patch("bot.core.paths.CHAT_DB_FILE", self.db_path)
        self.patch_chat_db_mod = patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path)
        self.patch_tasks_file = patch("bot.core.paths.MASTER_TASKS_FILE", self.tasks_path)
        self.patch_tasks_mod = patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path)
        self.patch_memory_file = patch("bot.core.paths.MASTER_MEMORY_FILE", self.memory_path)
        self.patch_memory_mod = patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.memory_path)
        self.patch_chat_db_file.start()
        self.patch_chat_db_mod.start()
        self.patch_tasks_file.start()
        self.patch_tasks_mod.start()
        self.patch_memory_file.start()
        self.patch_memory_mod.start()
        chat_db.init_db(self.db_path)
        self.custom_agent_id = "__custom_ebb5f245__"

    def tearDown(self):
        self.patch_chat_db_file.stop()
        self.patch_chat_db_mod.stop()
        self.patch_tasks_file.stop()
        self.patch_tasks_mod.stop()
        self.patch_memory_file.stop()
        self.patch_memory_mod.stop()
        os.environ.pop("CHAT_DB_FILE", None)
        os.environ.pop("MASTER_TASKS_FILE", None)
        os.environ.pop("MASTER_MEMORY_FILE", None)
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_permanent_and_custom_agents_excluded_from_spawn_similarity(self):
        """하위 세션 스폰 시 상설 전문가 및 커스텀 에이전트 룸이 유사도 재사용 후보에서 원천 배제되는지 검증."""
        # 1. 상설 커스텀 에이전트(화장품 에이전트) 등록
        custom_agent = {
            "id": self.custom_agent_id,
            "title": "화장품 에이전트",
            "name": "화장품 전문가",
            "systemPrompt": "스킨케어 전문",
        }
        with patch.object(agent_configs, "_load_all_unlocked", return_value={self.custom_agent_id: custom_agent}):
            # 방 목록 모의 구성: 상설 마스터, 코딩 전문가, 커스텀 화장품 에이전트
            candidate_rooms = [
                {"id": CORE_ORCHESTRATOR_ROOM_ID, "title": "마스터 에이전트", "updatedAt": 1000},
                {"id": "__expert_coding__", "title": "봇개발 에이전트", "updatedAt": 1000},
                {"id": self.custom_agent_id, "title": "화장품 에이전트", "updatedAt": 1000},
            ]

            # 2. '화장품 전문가 하위 채팅 미생성 버그 분석'이라는 작업으로 유사도 탐색 수행
            title = "화장품 전문가 하위 채팅 미생성 버그 분석 및 수정"
            prompt = "화장품 전문가 에이전트에게 하위 채팅을 만들도록 지시/설정했음에도 안 만드는 버그"

            # exclude_orchestrator_rooms=True(기본값)일 때, 화장품 에이전트 방과 유사도가 높더라도 매칭되지 않아야 함
            best_room, score = _find_similar_orchestrator_room(
                title,
                prompt,
                rooms=candidate_rooms,
                exclude_orchestrator_rooms=True,
            )
            self.assertIsNone(best_room, "상설/커스텀 에이전트 룸은 하위 세션 스폰 후보로 선택되어서는 안 됩니다.")
            self.assertEqual(score, 0.0)

    def test_parent_agent_id_isolation(self):
        """parent_agent_id가 지정된 경우 동일 부모 산하 하위 세션만 매칭되는지 검증."""
        candidate_rooms = [
            {
                "id": "room-coding-sub-1",
                "title": "화장품 버그 코드 분석",
                "parentAgentId": "__expert_coding__",
                "updatedAt": 1000,
            },
            {
                "id": "room-vault-sub-1",
                "title": "화장품 버그 볼트 기록",
                "parentAgentId": "__expert_vault__",
                "updatedAt": 1000,
            },
        ]

        title = "화장품 버그 코드 분석 작업"
        prompt = "코드 리포지토리 버그 수정"

        # 1. __expert_coding__ 산하로 스폰 요청 시: 코딩 하위 방만 매칭
        best_room, score = _find_similar_orchestrator_room(
            title,
            prompt,
            rooms=candidate_rooms,
            parent_agent_id="__expert_coding__",
        )
        self.assertIsNotNone(best_room)
        self.assertEqual(best_room["id"], "room-coding-sub-1")

        # 2. __expert_vault__ 산하로 스폰 요청 시: 볼트 하위 방만 매칭
        best_room_vault, score_vault = _find_similar_orchestrator_room(
            "화장품 버그 볼트 기록 작업",
            "볼트 문서 정리",
            rooms=candidate_rooms,
            parent_agent_id="__expert_vault__",
        )
        self.assertIsNotNone(best_room_vault)
        self.assertEqual(best_room_vault["id"], "room-vault-sub-1")

        # 3. 다른 부모 에이전트(예: __expert_other__)로 요청 시 매칭되지 않아야 함
        best_room_none, score_none = _find_similar_orchestrator_room(
            title,
            prompt,
            rooms=candidate_rooms,
            parent_agent_id="__expert_other__",
        )
        self.assertIsNone(best_room_none)


    async def test_dispatch_spawn_does_not_hijack_permanent_agent(self):
        """dispatch spawn 호출 시 상설 커스텀 에이전트 룸이 가로채지지 않고 신규 워커 방이 생성되는지 검증."""
        import json
        from aiohttp.test_utils import make_mocked_request
        from bot.web.orchestrator import handle_orchestrator_dispatch

        # 1. DB에 상설 커스텀 에이전트(화장품 에이전트) 방 등록
        chat_db.get_or_create_room(
            self.custom_agent_id,
            title="화장품 에이전트",
            db_path=self.db_path,
        )

        custom_agent = {
            "id": self.custom_agent_id,
            "title": "화장품 에이전트",
            "name": "화장품 전문가",
            "systemPrompt": "스킨케어 전문",
        }

        # 2. spawn 요청 생성
        payload = {
            "action": "spawn",
            "title": "화장품 전문가 하위 채팅 미생성 버그 분석 및 수정",
            "message": "화장품 전문가 에이전트의 하위 세션 스폰 버그 원인 분석 및 수정",
            "parentAgentId": "__expert_coding__",
            "wait": False,
        }
        async def mock_json():
            return payload

        req = make_mocked_request("POST", "/api/orchestrator/dispatch", payload=json.dumps(payload).encode("utf-8"))
        req.json = mock_json

        with patch.object(agent_configs, "_load_all_unlocked", return_value={self.custom_agent_id: custom_agent}), \
             patch("bot.web.orchestrator.chat_db", chat_db), \
             patch("bot.web.rooms.chat_db", chat_db), \
             patch("bot.web.rooms._append_room_message", return_value=123), \
             patch("bot.web.room_queue.enqueue_room_turn", return_value={"already_running": False, "queue_size": 1}):

            resp = await handle_orchestrator_dispatch(req)
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.text)
            self.assertTrue(data.get("ok"))
            # 상설 방(__custom_ebb5f245__)이 재사용되지 않았어야 함
            self.assertFalse(data.get("reused", False))
            self.assertNotEqual(data.get("roomId"), self.custom_agent_id)
            self.assertTrue(str(data.get("roomId", "")).startswith("room-"))

            # 테스트 격리: 생성된 임시 하위 방 정리
            created_rid = data.get("roomId")
            if created_rid:
                with chat_db.get_connection() as conn:
                    conn.execute("DELETE FROM rooms WHERE id = ?;", (created_rid,))
                    conn.commit()

    def test_reuse_matches_idle_and_skips_running(self):
        """유사도가 기준을 넘은 유휴 방을 재사용하고 실행 중인 방은 건너뛴다."""
        idle_room = {
            "id": "room-idle-1",
            "title": "스킨케어 저녁 루틴",
            "preview": "보유 화장품 기준 저녁 스킨케어 순서 추천",
            "parentAgentId": "__expert_vault__",
            "messageCount": 2,
            "updatedAt": 1000,
        }
        # 부분 키워드만 겹쳐도 유휴 방 재사용
        matched_idle, score_idle = _find_similar_orchestrator_room(
            "스킨케어 루틴 수정",
            "오늘 저녁 피부 루틴 다시 추천",
            rooms=[idle_room],
            parent_agent_id="__expert_vault__",
        )
        self.assertIsNotNone(matched_idle)
        self.assertEqual(matched_idle["id"], "room-idle-1")
        self.assertGreaterEqual(score_idle, _SIMILAR_ROOM_THRESHOLD)

        # 병렬 실행 중인 방은 완전 일치여도 건너뛰어 임시 새 방을 생성
        with patch("bot.web.orchestrator_similarity._is_room_currently_running", return_value=(True, 0, "")):
            matched_run, score_run = _find_similar_orchestrator_room(
                "스킨케어 저녁 루틴",
                "보유 화장품 기준 저녁 스킨케어 순서 추천",
                rooms=[idle_room],
                parent_agent_id="__expert_vault__",
            )
            self.assertIsNone(matched_run)
            self.assertEqual(score_run, 0.0)

    def test_unrelated_room_with_shared_attachment_paths_not_reused(self):
        """첨부파일 경로·보일러플레이트만 겹치는 무관한 기존 방(갤럭시 전원 버튼 등)은 재사용하지 않는다."""
        from bot.web.orchestrator_similarity import _score_room_similarity

        galaxy_room = {
            "id": "room-galaxy-1",
            "title": "갤럭시 전원 버튼 두 번 누르기 음성 바로가기",
            "preview": "독립 음성 컴패니언 앱 배포 완료",
            "parentAgentId": "__expert_coding__",
            "messageCount": 6,
            "updatedAt": 1000,
        }
        galaxy_summary = {
            "title": "갤럭시 전원 버튼 두 번 누르기 음성 바로가기",
            "queries": [
                "갤럭시(One UI) 전원(측면) 버튼 두 번 누르기 바로가기에 음성 모드 바로가기를 연결",
                "실기기 버그 보고 (첨부 스크린샷 2장: /Users/user/repos/oshyun-bot/data/attached_files/1798232887_c0a9f20310ca.jpeg, /Users/user/repos/oshyun-bot/data/attached_files/1798232888_f45bb05cae67.jpeg)",
            ],
        }

        msg_cmd_dup = (
            "현재 실행 중인 명령이 3줄씩 중복/과다 표시되는 버그의 원인을 파악하고 수정해줘. "
            "첨부 이미지: /Users/user/repos/oshyun-bot/data/attached_files/1798389626_c287537e54a9.jpeg"
        )
        msg_helium = (
            "첨부 이미지에서처럼 하위 세션이 계속 gemini-helium(low)로 생성되는 원인을 코드/설정/기본값에서 찾아 수정해줘. "
            "첨부 이미지: /Users/user/repos/oshyun-bot/data/attached_files/1798391666_abcdef123456.jpeg"
        )

        self.assertEqual(
            _score_room_similarity("실행 명령 3줄 중복 표시 수정", msg_cmd_dup, galaxy_room, room_summary=galaxy_summary),
            0.0,
        )
        self.assertEqual(
            _score_room_similarity("하위 세션 헬리움 로우 고정", msg_helium, galaxy_room, room_summary=galaxy_summary),
            0.0,
        )

        with patch("bot.web.orchestrator_similarity._load_room_summaries_map", return_value={"room-galaxy-1": galaxy_summary}):
            matched, score = _find_similar_orchestrator_room(
                "하위 세션 헬리움 로우 고정",
                msg_helium,
                rooms=[galaxy_room],
                parent_agent_id="__expert_coding__",
            )
            self.assertIsNone(matched)
            self.assertEqual(score, 0.0)

    def test_stale_room_exceeding_max_age_is_excluded_from_reuse(self):
        """최근 활동 시각이 max_age_seconds(기본 72시간)를 초과한 노후 방은 재사용 후보에서 제외된다."""
        import time

        now = time.time()
        stale_room = {
            "id": "room-stale-1",
            "title": "안드로이드 당겨서 새로고침 개선",
            "preview": "안드로이드 당겨서 새로고침 동작 개선",
            "parentAgentId": "__expert_coding__",
            "messageCount": 4,
            "lastMessageAt": now - 5 * 86400,
            "updatedAt": now - 100,  # 메타데이터 갱신으로 updatedAt만 최근인 경우에도 lastMessageAt 기준 차단
        }
        fresh_room = {
            "id": "room-fresh-1",
            "title": "안드로이드 당겨서 새로고침 개선",
            "preview": "안드로이드 당겨서 새로고침 동작 개선",
            "parentAgentId": "__expert_coding__",
            "messageCount": 4,
            "lastMessageAt": now - 2 * 3600,
            "updatedAt": now - 2 * 3600,
        }

        matched_stale, _ = _find_similar_orchestrator_room(
            "안드로이드 당겨서 새로고침 개선",
            "당겨서 새로고침 추가 패치",
            rooms=[stale_room],
            parent_agent_id="__expert_coding__",
        )
        self.assertIsNone(matched_stale)

        matched_fresh, score_fresh = _find_similar_orchestrator_room(
            "안드로이드 당겨서 새로고침 개선",
            "당겨서 새로고침 추가 패치",
            rooms=[stale_room, fresh_room],
            parent_agent_id="__expert_coding__",
        )
        self.assertIsNotNone(matched_fresh)
        self.assertEqual(matched_fresh["id"], "room-fresh-1")
        self.assertGreaterEqual(score_fresh, 0.55)

    def test_empty_room_excluded_from_similarity_matching(self):
        """메시지 수가 0건인 빈 방은 유사도가 완전 일치여도 재사용 후보에서 제외되어야 함."""
        title = "화장품 전문가 하위 채팅 미생성 버그 분석"
        for extra, eligible in (
            ({"messages": []}, False),
            ({"messages": [{"id": 1}]}, True),
            ({}, True),
            ({"messages": [], "messageCount": 2}, True),
        ):
            with self.subTest(extra=extra):
                matched, _ = _find_similar_orchestrator_room(title, rooms=[{"id": "r-mc", "title": title, **extra}])
                self.assertEqual(matched is not None, eligible)

        empty_room = {
            "id": "room-empty-1",
            "title": "화장품 전문가 하위 채팅 미생성 버그 분석 및 수정",
            "preview": "화장품 전문가 에이전트의 하위 세션 스폰 버그 원인 분석 및 수정",
            "messageCount": 0,
            "messages": [],
            "parentAgentId": "__expert_coding__",
            "isArchived": False,
        }
        valid_room = {
            **empty_room,
            "id": "room-valid-1",
            "messageCount": 2,
            "messages": [{"id": 1, "text": "시작"}, {"id": 2, "text": "완료"}],
        }
        matched_empty, score_empty = _find_similar_orchestrator_room(
            empty_room["title"], empty_room["preview"], rooms=[empty_room], parent_agent_id="__expert_coding__"
        )
        self.assertIsNone(matched_empty)
        self.assertEqual(score_empty, 0.0)

        matched_valid, score_valid = _find_similar_orchestrator_room(
            empty_room["title"], empty_room["preview"], rooms=[empty_room, valid_room], parent_agent_id="__expert_coding__"
        )
        self.assertIsNotNone(matched_valid)
        self.assertEqual(matched_valid["id"], "room-valid-1")
        self.assertGreater(score_valid, 0.7)


if __name__ == "__main__":
    unittest.main()
