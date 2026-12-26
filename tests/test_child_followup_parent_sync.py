"""test_child_followup_parent_sync.py — 스폰 하위 채팅방 직접 후속 대화의 상위 에이전트 동기화 검증."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.execution as web_execution
import bot.web.job_recovery as job_recovery
import bot.web.server as web_server
import bot.web.stream_watch as stream_watch


class TestChildFollowupParentSync(unittest.IsolatedAsyncioTestCase):
    """하위 방 직접 후속 대화 -> 부모/조상 메모리 Upsert, room_summaries 갱신, 동시성/루프 가드 검증."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self.jobs_path = os.path.join(self._tmp.name, "web_jobs.json")

        self._stack = ExitStack()
        self._stack.enter_context(patch.object(chat_db, "CHAT_DB_FILE", self.db_path))
        self._stack.enter_context(patch.object(master_tasks, "MASTER_TASKS_FILE", self.tasks_path))
        self._stack.enter_context(patch.object(master_memory, "MASTER_MEMORY_FILE", self.mem_path))
        self._stack.enter_context(patch.object(master_memory, "LLM_SUMMARY_ENABLED", False))
        self._stack.enter_context(patch.object(web_execution, "WEB_JOBS_FILE", self.jobs_path))
        self._stack.enter_context(patch.object(web_server, "WEB_JOBS_FILE", self.jobs_path))

        chat_db.init_db(self.db_path)
        master_memory._prompt_checkpoints.clear()
        agent_reporting._recent_reported_rooms.clear()
        agent_reporting._followup_sync_locks.clear()

    def tearDown(self):
        self._stack.close()
        self._tmp.cleanup()

    async def test_direct_followup_syncs_parent_hot_memory_room_summary_and_delta_checkpoint(self):
        """하위 방 직접 후속 대화 성공 시:
        - 부모 LLM 세션은 깨우지 않음(enqueue_room_turn 미호출)
        - 직속 부모 HOT 메모리 & 마스터 WARM 메모리에 동기화
        - room_summaries 최신화
        - 경량 WS 이벤트(child_followup_synced) 발송 및 부모 타임라인 미오염
        - 다음 부모 턴의 build_memory_prompt_context 에 HOT 변경분 자동 주입
        """
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        chat_db.get_or_create_room("__expert_coding__", title="봇개발", db_path=self.db_path)
        chat_db.get_or_create_room(
            "room-sub-code-1",
            title="로그인 버그 수정",
            parent_agent_id="__expert_coding__",
            db_path=self.db_path,
        )
        master_tasks.create_task(
            room_id="room-sub-code-1",
            instruction="로그인 타임아웃 버그 수정",
            title="로그인 버그 수정",
            parent_agent_id="__expert_coding__",
            origin_room_id="__core__",
            task_id="mt-code-1",
        )

        # 부모(__expert_coding__) 기존 체크포인트 고정
        master_memory.add_memory("기존 작업 기억", title="기존", kind="note", agent_id="bot_dev")
        master_memory.commit_memory_prompt_checkpoint("parent-sid-1", agent_id="bot_dev")
        # 변경 없으면 빈 문자열
        self.assertEqual(
            master_memory.build_memory_prompt_context(session_key="parent-sid-1", agent_id="bot_dev"),
            "",
        )

        mock_broadcast = AsyncMock()
        mock_enqueue = AsyncMock()
        mock_notify = AsyncMock()

        with (
            patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast),
            patch.object(web_server, "broadcast_ws_json", mock_broadcast),
            patch.object(web_execution, "enqueue_room_turn", mock_enqueue),
            patch.object(web_server, "enqueue_room_turn", mock_enqueue),
            patch.object(agent_reporting, "_notify_master_agent", mock_notify),
        ):
            await agent_reporting._finalize_orchestrator_completion(
                room_id="room-sub-code-1",
                task_id=None,
                channel="web",
                is_orchestrator=False,
                is_success=True,
                result_text="JWT 만료 시간을 30분에서 2시간으로 연장하고 단위 테스트 통과했습니다.",
                status="done",
                resolved_session_id="sub-sid-2",
                user_text="토큰 만료 시간도 2시간으로 늘려줘",
                asst_msg_id=101,
                model="gemini-4-hydrogen",
                effort="medium",
            )

        # 1. 부모 LLM 세션 깨우기 및 delegation 바이패스 미호출 검증
        mock_enqueue.assert_not_awaited()
        mock_notify.assert_not_awaited()

        # 2. 부모 방 DB 타임라인에 새 버블이 오염 삽입되지 않았는지 검증
        self.assertEqual(len(chat_db.get_messages("__expert_coding__", db_path=self.db_path)), 0)
        self.assertEqual(len(chat_db.get_messages("__core__", db_path=self.db_path)), 0)

        # 3. 직속 부모(bot_dev) HOT 메모리에 child_followup 적재 확인
        bot_dev_mem = master_memory.get_memory_snapshot(agent_id="bot_dev")
        hot_items = [it for it in bot_dev_mem["tiers"]["hot"]["items"] if it.get("kind") == "child_followup"]
        self.assertEqual(len(hot_items), 1)
        self.assertEqual(hot_items[0]["roomId"], "room-sub-code-1")
        self.assertIn("2시간", hot_items[0]["text"])

        # 4. 조상(__core__ -> master) WARM 메모리에 1줄 상향 동기화 확인 (HOT 오염 없음)
        master_mem = master_memory.get_memory_snapshot(agent_id="master")
        self.assertEqual([it for it in master_mem["tiers"]["hot"]["items"] if it.get("kind") == "child_followup"], [])
        warm_items = [it for it in master_mem["tiers"]["warm"]["items"] if it.get("kind") == "child_followup"]
        self.assertEqual(len(warm_items), 1)
        self.assertEqual(warm_items[0]["roomId"], "room-sub-code-1")
        self.assertIn("2시간", warm_items[0]["text"])

        # 5. 다음 부모 턴 프롬프트에 HOT 변경분 자동 주입 확인
        delta_ctx = master_memory.build_memory_prompt_context(session_key="parent-sid-1", agent_id="bot_dev")
        self.assertIn("HOT 변경분", delta_ctx)
        self.assertIn("2시간", delta_ctx)

        # 6. room_summaries 최신화 확인
        rs = master_tasks.get_room_summary("room-sub-code-1")
        self.assertIsNotNone(rs)
        self.assertEqual(rs["sessionId"], "sub-sid-2")
        self.assertEqual(rs["lastSyncedMsgId"], 101)
        self.assertEqual(rs["followupCount"], 1)
        self.assertIn("2시간", rs["lastResult"])

        # 7. 경량 WS 이벤트 브로드캐스트 확인
        mock_broadcast.assert_awaited_once()
        ws_ev = mock_broadcast.call_args.args[0]
        self.assertEqual(ws_ev["type"], "child_followup_synced")
        self.assertEqual(ws_ev["roomId"], "__expert_coding__")
        self.assertEqual(ws_ev["childRoomId"], "room-sub-code-1")
        self.assertEqual(ws_ev["ancestors"], ["__core__"])
        self.assertEqual(ws_ev["followupCount"], 1)

    async def test_consecutive_followups_upsert_single_hot_slot_no_flooding(self):
        """동일 하위 방에서 10턴 연속 후속 대화를 진행해도 부모 HOT 메모리는 단 1슬롯만 점유한다."""
        chat_db.get_or_create_room(
            "room-sub-flood",
            title="연속 대화 방",
            parent_agent_id="__core__",
            db_path=self.db_path,
        )
        # 다른 중요 기억 5개 선행 적재
        for i in range(5):
            master_memory.add_memory(f"중요 기억 #{i}", title=f"기억{i}", kind="note", agent_id="master")

        with patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()):
            for turn in range(1, 11):
                synced = await agent_reporting._sync_child_followup_to_parent(
                    room_id="room-sub-flood",
                    user_text=f"후속 질문 {turn}",
                    result_text=f"후속 결론 #{turn} 반영 완료",
                    asst_msg_id=200 + turn,
                )
                self.assertTrue(synced)

        snap = master_memory.get_memory_snapshot(agent_id="master")
        followups = [it for it in snap["tiers"]["hot"]["items"] if it.get("roomId") == "room-sub-flood"]
        self.assertEqual(len(followups), 1)
        self.assertIn("후속 결론 #10", followups[0]["text"])
        # 기존 5개 기억이 단 하나도 밀려나지 않음
        notes = [it for it in snap["tiers"]["hot"]["items"] if it.get("kind") == "note"]
        self.assertEqual(len(notes), 5)

    async def test_multilevel_custom_agent_hierarchy_and_cycle_guard(self):
        """다단계 커스텀 계층(하위방 -> __custom_stock__ -> __expert_vault__ -> __core__) 전파 및 순환 가드 검증."""
        chat_db.get_or_create_room(
            "room-sub-stock",
            title="삼성전자 분석",
            parent_agent_id="__custom_stock__",
            db_path=self.db_path,
        )

        fake_configs = {
            "__custom_stock__": {
                "id": "__custom_stock__",
                "name": "주식 전문가",
                "parentAgentId": "__expert_vault__",
                "memoryScope": "custom_stock",
            },
            "__expert_vault__": {
                "id": "__expert_vault__",
                "name": "세컨브레인",
                "parentAgentId": "__core__",
                "memoryScope": "second_brain",
            },
            "__core__": {
                "id": "__core__",
                "name": "마스터",
                "parentAgentId": None,
                "memoryScope": "master",
            },
        }

        with (
            patch.object(agent_configs, "get_agent_config", side_effect=lambda aid: fake_configs.get(aid)),
            patch.object(agent_configs, "is_orchestrator_room", side_effect=lambda aid: aid in fake_configs),
            patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()),
        ):
            ok = await agent_reporting._sync_child_followup_to_parent(
                room_id="room-sub-stock",
                user_text="배당수익률도 확인해줘",
                result_text="2026년 예상 배당수익률은 2.4%입니다.",
                asst_msg_id=301,
            )

        self.assertTrue(ok)
        # 직속 커스텀 에이전트: HOT
        custom_snap = master_memory.get_memory_snapshot(agent_id="custom_stock")
        self.assertEqual(len([i for i in custom_snap["tiers"]["hot"]["items"] if i.get("roomId") == "room-sub-stock"]), 1)
        # 상위 전문가(__expert_vault__): WARM
        vault_snap = master_memory.get_memory_snapshot(agent_id="second_brain")
        self.assertEqual(len([i for i in vault_snap["tiers"]["warm"]["items"] if i.get("roomId") == "room-sub-stock"]), 1)
        # 최상위 마스터(__core__): WARM
        master_snap = master_memory.get_memory_snapshot(agent_id="master")
        self.assertEqual(len([i for i in master_snap["tiers"]["warm"]["items"] if i.get("roomId") == "room-sub-stock"]), 1)

        # 순환 체인(__custom_a__ <-> __custom_b__)에서도 무한 루프 없이 안전 종료
        cyclic_configs = {
            "__custom_a__": {"id": "__custom_a__", "parentAgentId": "__custom_b__"},
            "__custom_b__": {"id": "__custom_b__", "parentAgentId": "__custom_a__"},
        }
        with (
            patch.object(agent_configs, "get_agent_config", side_effect=lambda aid: cyclic_configs.get(aid)),
            patch.object(agent_configs, "is_orchestrator_room", side_effect=lambda aid: aid in cyclic_configs),
        ):
            direct, ancestors = agent_reporting._resolve_parent_hierarchy(
                "room-sub-cycle",
                {"id": "room-sub-cycle", "parentAgentId": "__custom_a__"},
            )
        self.assertEqual(direct, "__custom_a__")
        self.assertEqual(ancestors, ["__custom_b__"])

    async def test_concurrency_and_idempotency_guards(self):
        """동일 (room_id, msg_id)에 대한 동시/중복 동기화 요청은 정확히 1회만 반영된다."""
        chat_db.get_or_create_room(
            "room-sub-race",
            title="경합 방",
            parent_agent_id="__core__",
            db_path=self.db_path,
        )
        mock_broadcast = AsyncMock()
        with patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast):
            results = await asyncio.gather(
                *[
                    agent_reporting._sync_child_followup_to_parent(
                        room_id="room-sub-race",
                        user_text="동시 요청",
                        result_text="동시 결과 처리 완료",
                        asst_msg_id=500,
                    )
                    for _ in range(5)
                ]
            )
            # 이전 msg_id(499) 재요청도 차단
            older = await agent_reporting._sync_child_followup_to_parent(
                room_id="room-sub-race",
                user_text="오래된 요청",
                result_text="오래된 결과",
                asst_msg_id=499,
            )

        self.assertEqual(sum(1 for r in results if r), 1)
        self.assertFalse(older)
        self.assertEqual(mock_broadcast.await_count, 1)

    async def test_loop_guards_and_non_child_exclusions(self):
        """독립 방(부모 없음), 오케스트레이터 방, 내부 채널, 오류/플레이스홀더 응답은 동기화하지 않는다."""
        chat_db.get_or_create_room("room-standalone", title="독립 대화", db_path=self.db_path)
        chat_db.get_or_create_room(
            "room-child-guard",
            title="하위 방",
            parent_agent_id="__core__",
            db_path=self.db_path,
        )
        mock_sync = AsyncMock()
        with patch.object(agent_reporting, "_sync_child_followup_to_parent", mock_sync):
            # 1. 부모 없는 일반 방
            await agent_reporting._finalize_orchestrator_completion(
                room_id="room-standalone", task_id=None, channel="web",
                is_orchestrator=False, is_success=True, result_text="일반 답변", status="done",
            )
            # 2. 오케스트레이터 방 자체
            await agent_reporting._finalize_orchestrator_completion(
                room_id="__core__", task_id=None, channel="web",
                is_orchestrator=True, is_success=True, result_text="마스터 답변", status="done",
            )
            # 3. task_report / master_patrol / schedule_trigger 채널
            for ch in ("task_report", "master_patrol", "schedule_trigger"):
                await agent_reporting._finalize_orchestrator_completion(
                    room_id="room-child-guard", task_id=None, channel=ch,
                    is_orchestrator=False, is_success=True, result_text="내부 보고", status="done",
                )
        mock_sync.assert_not_awaited()

        # 4. 오류/빈 플레이스홀더 응답은 직접 호출해도 거부
        self.assertFalse(
            await agent_reporting._sync_child_followup_to_parent(
                room_id="room-child-guard", user_text="hi", result_text="(응답 없음)", asst_msg_id=601
            )
        )
        self.assertFalse(
            await agent_reporting._sync_child_followup_to_parent(
                room_id="room-child-guard", user_text="hi", result_text="⚠️ 오류 발생", asst_msg_id=602
            )
        )

    async def test_job_recovery_and_stream_watch_sync_child_followup(self):
        """서버 재시작 복구(job_recovery) 및 재부착(stream_watch) 경로에서도 하위 방 후속 대화가 동기화된다."""
        chat_db.get_or_create_room(
            "room-sub-recover",
            title="복구 대상 하위방",
            parent_agent_id="__expert_vault__",
            db_path=self.db_path,
        )
        msg_id = chat_db.add_message("room-sub-recover", "assistant", "", db_path=self.db_path)
        out_file = os.path.join(self._tmp.name, "job-rec.jsonl")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "result", "result": "재시작 중 완료된 후속 답변입니다.", "session_id": "sid-rec"}) + "\n")

        rec = {
            "job_id": "web-rec-1",
            "room_id": "room-sub-recover",
            "msg_id": msg_id,
            "out_file": out_file,
            "err_file": os.path.join(self._tmp.name, "job-rec.err"),
            "pid": None,
            "started_at": 100.0,
            "session_id": "sid-rec",
            "channel": "web",
            "user_text": "이어서 조사해줘",
            "model": "gemini-4-hydrogen",
            "effort": "medium",
            "task_id": None,
        }

        with (
            patch.object(job_recovery, "watch_agent", AsyncMock(return_value={"result": "재시작 중 완료된 후속 답변입니다.", "session_id": "sid-rec", "interrupted": False})),
            patch.object(agent_reporting, "broadcast_ws_json", AsyncMock()),
        ):
            await job_recovery._recover_single_web_job("web-rec-1", rec)

        gen_snap = master_memory.get_memory_snapshot(agent_id="second_brain")
        self.assertEqual(len([i for i in gen_snap["tiers"]["hot"]["items"] if i.get("roomId") == "room-sub-recover"]), 1)
        rs = master_tasks.get_room_summary("room-sub-recover")
        self.assertEqual(rs["lastSyncedMsgId"], msg_id)

        # 동일 msg_id 로 stream_watch 경로가 겹쳐도 멱등하게 스킵됨
        mock_broadcast = AsyncMock()
        with (
            patch.object(stream_watch, "watch_agent", AsyncMock(return_value={"result": "재시작 중 완료된 후속 답변입니다.", "session_id": "sid-rec", "interrupted": False})),
            patch.object(stream_watch, "broadcast_ws_json", mock_broadcast),
            patch.object(agent_reporting, "broadcast_ws_json", mock_broadcast),
        ):
            await stream_watch._watch_and_finish_web_job("web-rec-1", rec, steps=[], initial_offset=0)
        # stream_watch 자체 result 브로드캐스트는 발생하지만 child_followup_synced 중복 발송은 0건
        synced_events = [
            call.args[0] for call in mock_broadcast.await_args_list
            if isinstance(call.args[0], dict) and call.args[0].get("type") == "child_followup_synced"
        ]
        self.assertEqual(len(synced_events), 0)


if __name__ == "__main__":
    unittest.main()
