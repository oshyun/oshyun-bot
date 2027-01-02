"""오케스트레이터 위임 파싱·디스패치 슬롯/롤백·Fan-out 원자성·배치 수명주기·이벤트 API 회귀 테스트."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import make_mocked_request

import bot.core.chat_db as chat_db
import bot.master.master_tasks as master_tasks
import bot.web.agent_reporting as agent_reporting
import bot.web.fanout_coordinator as fanout_coordinator
import bot.web.orchestrator_api as orchestrator_api
import bot.web.orchestrator_delegation as orchestrator_delegation
import bot.web.orchestrator_dispatch as orchestrator_dispatch
import bot.web.orchestrator_events_api as orchestrator_events_api
import bot.web.orchestrator_state as orchestrator_state
import bot.web.rooms_lifecycle as rooms_lifecycle


def _load_session_ctl():
    sc_path = Path(__file__).resolve().parents[1] / "scripts" / "session-ctl"
    loader = SourceFileLoader("session_ctl_dispatch_test", str(sc_path))
    spec = importlib.util.spec_from_loader("session_ctl_dispatch_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestOrchestratorDelegationHardening(unittest.TestCase):
    def test_spawn_and_send_parse_hyphenated_and_quoted_flags_before_positional(self) -> None:
        """하이픈 모델명·따옴표 부모·불리언 플래그가 위치 인자 앞에 와도 제목/대상을 정확히 추출한다."""
        steps = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "run_command",
                "detail": (
                    '$ /Users/user/repos/oshyun-bot/scripts/session-ctl spawn '
                    '--parent "__expert_coding__" --model gemini-4-neon --effort medium --force-new '
                    '"결제 API 리팩토링" "단위 테스트 포함 수정"'
                ),
            },
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "run_command",
                "detail": '$ session-ctl send --model=gemini-helium --steer room-target-42 "방향 전환"',
            },
        ]
        res = orchestrator_delegation.extract_delegated_subagents(steps)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["title"], "결제 API 리팩토링")
        self.assertEqual(res[0]["roomId"], "")
        self.assertEqual(res[1]["roomId"], "room-target-42")

    def test_truncated_multiline_quote_still_extracts_spawn_title(self) -> None:
        """두 번째 인자 따옴표가 줄바꿈으로 잘려 shlex가 실패해도 폴백 파서가 제목을 추출한다."""
        steps = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "run_command",
                "detail": '$ session-ctl spawn --model gemini-4-neon "장문 작업 제목" "첫째 줄\n둘째 줄"',
            }
        ]
        res = orchestrator_delegation.extract_delegated_subagents(steps)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["title"], "장문 작업 제목")

    def test_non_delegation_commands_and_tool_results_never_silence_notifications(self) -> None:
        """grep/read_file/tool_result 본문에 session-ctl spawn 문자열이 나와도 위임 오탐·알림 침묵이 발생하지 않는다."""
        steps = [
            {
                "kind": "thinking",
                "detail": 'session-ctl spawn "생각 속 문구" "테스트"',
            },
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "run_command: grep",
                "detail": '$ grep -rn "session-ctl spawn" src/bot/',
            },
            {
                "kind": "tool_result",
                "detail": 'AGENTS.md: session-ctl spawn "예시" "설명" (Room ID: room-doc-999)',
            },
            {
                "kind": "tool_call",
                "tool": "read_file",
                "title": "read_file: AGENTS.md",
                "detail": "AGENTS.md",
                "output": "session-ctl send room-doc-111 ...",
            },
        ]
        extracted = orchestrator_delegation.extract_delegated_subagents(steps)
        self.assertEqual(extracted, [])

        turn_type, notify_level, is_silent, delegated = orchestrator_delegation.classify_turn_notification(
            "web", steps, "문서 확인 결과입니다."
        )
        self.assertEqual(turn_type, "direct_answer")
        self.assertEqual(notify_level, "alert")
        self.assertFalse(is_silent)
        self.assertEqual(delegated, [])

    def test_adjacent_tool_result_lookahead_stops_at_next_tool_call(self) -> None:
        """첫 tool_call에 tool_result가 없을 때 다음 tool_call의 tool_result를 잘못 끌어오지 않는다."""
        steps = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "session-ctl spawn: 작업 A",
                "detail": '$ session-ctl spawn "작업 A" "지시 A"',
            },
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "session-ctl spawn: 작업 B",
                "detail": '$ session-ctl spawn "작업 B" "지시 B"',
            },
            {
                "kind": "tool_result",
                "detail": "🚀 새 채팅방(AGY 세션) [작업 B] (Room ID: room-only-b) 생성",
            },
        ]
        res = orchestrator_delegation.extract_delegated_subagents(steps)
        by_title = {r["title"]: r for r in res}
        self.assertEqual(len(res), 2)
        self.assertEqual(by_title["작업 A"]["roomId"], "")
        self.assertEqual(by_title["작업 B"]["roomId"], "room-only-b")

    def test_fanout_text_and_nested_json_extraction(self) -> None:
        """session-ctl fanout 단일 step의 텍스트 출력과 중첩 JSON 출력에서 복수 하위 방을 모두 추출한다."""
        steps_text = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "run_command",
                "detail": '$ session-ctl fanout --tasks-json \'[{"title":"A"},{"title":"B"}]\'',
            },
            {
                "kind": "tool_result",
                "detail": (
                    "🚀 Fan-out 병렬 발주 완료: batch=batch-1 (2건, 집계 Wake-up 활성)\n"
                    "  • [볼트 조사] room=room-fan-1 task=mt-1\n"
                    "  • [코드 분석] room=room-fan-2 task=mt-2"
                ),
            },
        ]
        res_text = orchestrator_delegation.extract_delegated_subagents(steps_text)
        self.assertEqual([(r["roomId"], r["title"]) for r in res_text], [
            ("room-fan-1", "볼트 조사"),
            ("room-fan-2", "코드 분석"),
        ])

        nested_json = json.dumps({
            "ok": True,
            "batchId": "batch-2",
            "tasks": [
                {"roomId": "room-json-1", "title": "JSON 작업 1", "tags": ["a", "b"], "meta": {"k": 1}},
                {"roomId": "room-json-2", "title": "JSON 작업 2", "tags": ["c"]},
            ],
        }, ensure_ascii=False)
        steps_json = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "session-ctl fanout",
                "detail": "$ session-ctl fanout --tasks-json '[...]' --json",
            },
            {
                "kind": "tool_result",
                "detail": f"Command exited with code 0.\nCommand output:\n{nested_json}",
            },
        ]
        res_json = orchestrator_delegation.extract_delegated_subagents(steps_json)
        self.assertEqual([(r["roomId"], r["title"]) for r in res_json], [
            ("room-json-1", "JSON 작업 1"),
            ("room-json-2", "JSON 작업 2"),
        ])

    def test_failed_delegation_not_masked_by_busy_room_and_triggers_alert(self) -> None:
        """모든 위임 호출이 실패한 경우 대상 방이 실행 중이어도 error를 유지하고 알림을 억제하지 않는다."""
        mock_exec = MagicMock()
        mock_exec.is_room_busy.return_value = True
        steps = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "session-ctl send: room-busy-err",
                "detail": '$ session-ctl send room-busy-err "후속 지시" --model bad-model',
            },
            {
                "kind": "tool_result",
                "detail": "⚠️ 세션 메시지 전송 실패: invalid model selection",
            },
        ]
        res = orchestrator_delegation.extract_delegated_subagents(steps, web_exec_module=mock_exec)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["status"], "error")
        self.assertIn("세션 메시지 전송 실패", res[0]["reason"])

        turn_type, notify_level, is_silent, _ = orchestrator_delegation.classify_turn_notification(
            "web",
            steps,
            "지시 전송에 실패했습니다.",
            extract_fn=lambda s, t, **kw: orchestrator_delegation.extract_delegated_subagents(
                s, t, web_exec_module=mock_exec
            ),
        )
        self.assertEqual(turn_type, "direct_answer")
        self.assertEqual(notify_level, "alert")
        self.assertFalse(is_silent)

    def test_resolve_status_prefers_get_latest_room_task(self) -> None:
        """master_tasks.get_latest_room_task 가 dict를 반환하면 list_tasks 제한(50건) 밖의 최신 태스크도 반영한다."""
        mock_tasks = MagicMock()
        mock_tasks.get_latest_room_task.return_value = {
            "roomId": "room-deep-1",
            "status": "failed",
            "error": "최신 태스크 실패",
        }
        mock_tasks.list_tasks.return_value = []
        steps = [
            {
                "kind": "tool_call",
                "tool": "run_command",
                "title": "session-ctl spawn: 깊은 작업",
                "detail": "🚀 새 채팅방 [깊은 작업] (Room ID: room-deep-1) 생성",
            }
        ]
        res = orchestrator_delegation.extract_delegated_subagents(
            steps,
            master_tasks_module=mock_tasks,
            web_exec_module=MagicMock(is_room_busy=MagicMock(return_value=False)),
        )
        self.assertEqual(res[0]["status"], "error")
        self.assertEqual(res[0]["reason"], "최신 태스크 실패")
        mock_tasks.list_tasks.assert_not_called()


class TestOrchestratorDispatchHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.mem_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        orchestrator_dispatch._inflight_spawn_claims.clear()

    def tearDown(self) -> None:
        orchestrator_dispatch._inflight_spawn_claims.clear()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    def test_parse_dispatch_options_normalizes_and_validates_effort(self) -> None:
        """대문자 effort는 소문자로 정규화하고, 허용되지 않는 effort는 400으로 거부한다."""
        opts, err = orchestrator_dispatch._parse_dispatch_options({
            "action": "spawn",
            "message": "작업 실행",
            "effort": "  HIGH ",
        })
        self.assertIsNone(err)
        self.assertEqual(opts["clean_effort"], "high")

        opts_bad, err_bad = orchestrator_dispatch._parse_dispatch_options({
            "action": "spawn",
            "message": "작업 실행",
            "effort": "ultra-turbo",
        })
        self.assertIsNone(opts_bad)
        self.assertIsNotNone(err_bad)
        self.assertEqual(err_bad.status, 400)
        body = json.loads(err_bad.text)
        self.assertIn("allowedEfforts", body)

    async def test_finalize_syncs_db_slot_when_enqueue_drifts_to_queued_or_steer(self) -> None:
        """사전 슬롯 예측(running)과 실제 enqueue 결과(queued 또는 steer)가 다르면 DB 슬롯도 동기화된다."""
        chat_db.get_or_create_room("room-drift-1", title="드리프트 방", db_path=self.db_path)
        opts, err = orchestrator_dispatch._parse_dispatch_options({
            "action": "send",
            "target": "room-drift-1",
            "message": "후속 작업",
            "parentAgentId": "__core__",
        })
        self.assertIsNone(err)
        tgt = {
            "room_id": "room-drift-1",
            "session_id": "sess-1",
            "room_title": "드리프트 방",
            "is_new_session": False,
            "reused_existing": False,
            "matched_similarity": None,
            "matched_summary": "",
            "user_msg_id": None,
            "is_orchestrator_target": False,
            "effective_message": "후속 작업",
            "clean_model": "gemini-helium",
            "clean_effort": "medium",
        }
        # 사전 생성 시점에는 유휴로 판단 -> slot_status = "running"
        with patch("bot.web.room_queue.is_room_busy", return_value=False):
            ctx = orchestrator_dispatch._create_dispatch_slot_and_task(opts, tgt, chat_db, "orch-drift-1")
        initial_row = chat_db.get_message(ctx["slot_msg_id"], db_path=self.db_path)
        self.assertEqual(initial_row["steps"][0]["status"], "running")

        # 실제 enqueue 시점에는 방이 바빠져 queued로 적재됨
        enqueue_queued = AsyncMock(return_value={
            "already_running": True,
            "queue_size": 2,
            "delivery_mode": "queue",
        })
        bcast = AsyncMock()
        resp = await orchestrator_dispatch._finalize_dispatch_response(
            opts, tgt, ctx, "orch-drift-1", enqueue_queued, bcast, current_chat_db=chat_db
        )
        self.assertEqual(resp.status, 200)
        synced_row = chat_db.get_message(ctx["slot_msg_id"], db_path=self.db_path)
        self.assertEqual(synced_row["steps"][0]["status"], "queued")
        self.assertIn("대기열", synced_row["steps"][0]["reason"])

    async def test_finalize_rolls_back_slot_and_task_on_enqueue_exception(self) -> None:
        """enqueue_room_turn 예외 시 사전 생성된 슬롯과 태스크 원장이 failed로 롤백된다."""
        chat_db.get_or_create_room("room-fail-1", title="실패 방", db_path=self.db_path)
        opts, _ = orchestrator_dispatch._parse_dispatch_options({
            "action": "send",
            "target": "room-fail-1",
            "message": "작업 지시",
            "parentAgentId": "__core__",
        })
        tgt = {
            "room_id": "room-fail-1",
            "session_id": None,
            "room_title": "실패 방",
            "is_new_session": False,
            "reused_existing": False,
            "matched_similarity": None,
            "matched_summary": "",
            "user_msg_id": None,
            "is_orchestrator_target": False,
            "effective_message": "작업 지시",
            "clean_model": "gemini-helium",
            "clean_effort": "medium",
        }
        ctx = orchestrator_dispatch._create_dispatch_slot_and_task(opts, tgt, chat_db, "orch-fail-1")
        orchestrator_dispatch._claim_spawn_room("room-fail-1")

        enqueue_boom = AsyncMock(side_effect=RuntimeError("queue exploded"))
        with self.assertRaises(RuntimeError):
            await orchestrator_dispatch._finalize_dispatch_response(
                opts, tgt, ctx, "orch-fail-1", enqueue_boom, AsyncMock(), current_chat_db=chat_db
            )

        # 선점 해제 + DB 슬롯 오류 전환 + 태스크 failed 확인
        self.assertNotIn("room-fail-1", orchestrator_dispatch._inflight_spawn_claims)
        rolled_slot = chat_db.get_message(ctx["slot_msg_id"], db_path=self.db_path)
        self.assertFalse(rolled_slot["steps"][0]["isSlotPlaceholder"])
        self.assertEqual(rolled_slot["steps"][0]["status"], "error")
        self.assertIn("queue exploded", rolled_slot["text"])
        task_rec = master_tasks.get_task(ctx["task_id"])
        self.assertEqual(task_rec["status"], "failed")
        self.assertIn("queue exploded", task_rec["error"])

    async def test_inflight_spawn_claims_block_concurrent_double_reuse(self) -> None:
        """첫 spawn이 유휴 방을 선점한 동안 동시 두 번째 spawn은 exclude_room_ids로 해당 방을 건너뛴다."""
        seen_excludes: list[set[str] | None] = []

        def fake_find_similar(_title, _msg, *, parent_agent_id=None, exclude_room_ids=None):
            seen_excludes.append(set(exclude_room_ids) if exclude_room_ids else set())
            if exclude_room_ids and "room-idle-shared" in exclude_room_ids:
                return None, 0.0
            return {"id": "room-idle-shared", "title": "공유 주제", "sessionId": "s1"}, 0.9

        opts, _ = orchestrator_dispatch._parse_dispatch_options({
            "action": "spawn",
            "title": "공유 주제",
            "message": "조사해줘",
            "parentAgentId": "__core__",
        })
        chat_db.get_or_create_room("room-idle-shared", title="공유 주제", db_path=self.db_path)
        with patch.object(orchestrator_dispatch, "_find_similar_orchestrator_room", side_effect=fake_find_similar), \
             patch("bot.web.rooms._append_room_message", return_value=10), \
             patch("bot.web.rooms._update_room_metadata"):
            tgt1 = await orchestrator_dispatch._prepare_spawn_target(
                {"title": "공유 주제"}, opts, chat_db, AsyncMock()
            )
            tgt2 = await orchestrator_dispatch._prepare_spawn_target(
                {"title": "공유 주제"}, opts, chat_db, AsyncMock()
            )

        self.assertEqual(tgt1["room_id"], "room-idle-shared")
        self.assertTrue(tgt1["reused_existing"])
        self.assertNotEqual(tgt2["room_id"], "room-idle-shared")
        self.assertFalse(tgt2["reused_existing"])
        self.assertIn("room-idle-shared", seen_excludes[1])

    async def test_spawn_db_creation_failure_returns_500_without_room_created_broadcast(self) -> None:
        """신규 방 DB 생성 실패 시 500을 반환하고 room_created 브로드캐스트·큐 적재를 실행하지 않는다."""
        bad_db = MagicMock()
        bad_db.get_or_create_room.side_effect = OSError("disk full")
        bcast = AsyncMock()
        enqueue = AsyncMock()

        req = make_mocked_request("POST", "/api/orchestrator/dispatch")
        req.json = AsyncMock(return_value={
            "action": "spawn",
            "title": "실패 테스트",
            "message": "내용",
            "forceNew": True,
        })

        with patch.object(orchestrator_dispatch, "_get_mod_attr", side_effect=lambda name, default=None: {
            "chat_db": bad_db,
            "broadcast_ws_json": bcast,
            "enqueue_room_turn": enqueue,
        }.get(name, default)):
            resp = await orchestrator_dispatch.handle_orchestrator_dispatch(req)

        self.assertEqual(resp.status, 500)
        bcast.assert_not_awaited()
        enqueue.assert_not_awaited()

    async def test_wait_mode_cancelled_error_distinguishes_future_cancel_vs_handler_cancel(self) -> None:
        """wait=True 에서 result_future 취소는 409를 반환하고, 외부 핸들러 취소는 CancelledError를 전파한다."""
        chat_db.get_or_create_room("room-wait-1", title="대기 방", db_path=self.db_path)
        opts, _ = orchestrator_dispatch._parse_dispatch_options({
            "action": "send",
            "target": "room-wait-1",
            "message": "동기 작업",
            "wait": True,
        })
        tgt = {
            "room_id": "room-wait-1",
            "session_id": None,
            "room_title": "대기 방",
            "is_new_session": False,
            "reused_existing": False,
            "matched_similarity": None,
            "matched_summary": "",
            "user_msg_id": None,
            "is_orchestrator_target": False,
            "effective_message": "동기 작업",
            "clean_model": None,
            "clean_effort": None,
        }

        # 케이스 1: result_future 자체가 취소됨 -> 409
        ctx1 = orchestrator_dispatch._create_dispatch_slot_and_task(opts, tgt, chat_db, "orch-w1")
        async def _cancel_future_enqueue(**kwargs):
            kwargs["result_future"].set_exception(asyncio.CancelledError("user cancelled"))
            return {"already_running": False, "queue_size": 0}

        resp1 = await orchestrator_dispatch._finalize_dispatch_response(
            opts, tgt, ctx1, "orch-w1", _cancel_future_enqueue, AsyncMock(), current_chat_db=chat_db
        )
        self.assertEqual(resp1.status, 409)

        # 케이스 2: result_future는 pending인데 HTTP 핸들러 태스크가 취소됨 -> CancelledError 전파
        ctx2 = orchestrator_dispatch._create_dispatch_slot_and_task(opts, tgt, chat_db, "orch-w2")
        started_evt = asyncio.Event()
        async def _pending_enqueue(**kwargs):
            started_evt.set()
            return {"already_running": False, "queue_size": 0}

        handler_task = asyncio.create_task(
            orchestrator_dispatch._finalize_dispatch_response(
                opts, tgt, ctx2, "orch-w2", _pending_enqueue, AsyncMock(), current_chat_db=chat_db
            )
        )
        await started_evt.wait()
        await asyncio.sleep(0)
        handler_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await handler_task

    async def test_send_allow_core_passes_payload_override_to_notify(self) -> None:
        """_prepare_send_target의 allowCore 리다이렉션은 request 재파싱 없이 payload_override를 전달한다."""
        opts, _ = orchestrator_dispatch._parse_dispatch_options({
            "action": "send",
            "target": "__core__",
            "message": "보고 내용",
            "allowCore": True,
        })
        req = make_mocked_request("POST", "/api/orchestrator/dispatch")
        req.json = AsyncMock(side_effect=AssertionError("request.json() must not be re-read"))

        mock_notify = AsyncMock(return_value=MagicMock(status=200))
        payload = {"target": "__core__", "message": "보고 내용", "allowCore": True}
        with patch.object(orchestrator_dispatch, "handle_orchestrator_notify", mock_notify):
            tgt, resp = await orchestrator_dispatch._prepare_send_target(req, payload, opts, chat_db)

        self.assertIsNone(tgt)
        self.assertEqual(resp.status, 200)
        mock_notify.assert_awaited_once_with(req, payload_override=payload)


class TestOrchestratorFanoutAndBatchHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "chat.db")
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.mem_path = os.path.join(self._tmp.name, "master_memory.json")
        self._patchers = [
            patch("bot.core.chat_db.CHAT_DB_FILE", self.db_path),
            patch("bot.master.master_tasks.MASTER_TASKS_FILE", self.tasks_path),
            patch("bot.master.master_memory.MASTER_MEMORY_FILE", self.mem_path),
        ]
        for p in self._patchers:
            p.start()
        chat_db.init_db(self.db_path)
        chat_db.get_or_create_room("__core__", title="마스터", db_path=self.db_path)
        orchestrator_dispatch._inflight_spawn_claims.clear()

    def tearDown(self) -> None:
        orchestrator_dispatch._inflight_spawn_claims.clear()
        for p in reversed(self._patchers):
            p.stop()
        self._tmp.cleanup()

    async def test_fanout_validates_send_targets_before_creating_any_spawn_room(self) -> None:
        """fanout 배치에 존재하지 않는 send 대상이 있으면 선행 spawn 방/메시지/브로드캐스트가 전혀 생성되지 않는다."""
        bcast = AsyncMock()
        enqueue = AsyncMock()
        payload = {
            "batchId": "batch-atomic-1",
            "tasks": [
                {"action": "spawn", "title": "먼저 오는 스폰", "prompt": "작업 1", "forceNew": True},
                {"action": "send", "target": "room-does-not-exist", "prompt": "작업 2"},
            ],
        }
        req = make_mocked_request("POST", "/api/orchestrator/fanout")
        req.json = AsyncMock(return_value=payload)

        with patch.object(orchestrator_dispatch, "chat_db", chat_db), \
             patch("bot.web.runtime_state.broadcast_ws_json", bcast), \
             patch("bot.web.room_queue.enqueue_room_turn", enqueue), \
             patch("bot.web.orchestrator_dispatch._resolve_orchestrator_target_room", return_value=None):
            resp = await orchestrator_dispatch.handle_orchestrator_fanout(req)

        self.assertEqual(resp.status, 404)
        bcast.assert_not_awaited()
        enqueue.assert_not_awaited()
        rooms = [r for r in chat_db.get_rooms(limit=50, db_path=self.db_path) if r["id"] != "__core__"]
        self.assertEqual(rooms, [])
        self.assertIsNone(master_tasks.get_batch("batch-atomic-1"))

    async def test_fanout_rejects_allow_core_redirect_item(self) -> None:
        """fanout 배치 내부에서 allowCore notify 리다이렉션 시도를 400으로 사전 차단한다."""
        payload = {
            "tasks": [
                {"action": "spawn", "title": "정상", "prompt": "작업", "forceNew": True},
                {"action": "send", "target": "__core__", "prompt": "알림", "allowCore": True},
            ]
        }
        req = make_mocked_request("POST", "/api/orchestrator/fanout")
        req.json = AsyncMock(return_value=payload)
        resp = await orchestrator_dispatch.handle_orchestrator_fanout(req)
        self.assertEqual(resp.status, 400)

    async def test_fanout_partial_enqueue_failure_converges_batch_without_deadlock(self) -> None:
        """fanout 중 1건이 enqueue 실패해도 정상 항목은 실행되고 실패 항목이 배치에 기록되어 집계 Wake-up이 교착되지 않는다."""
        bcast = AsyncMock()
        wake_calls: list[dict] = []

        async def _flaky_enqueue(**kwargs):
            if kwargs.get("channel") == "task_report":
                wake_calls.append(kwargs)
                return {"already_running": False, "queue_size": 0}
            if "실패 대상" in str(kwargs.get("user_text") or ""):
                raise RuntimeError("enqueue down")
            return {"already_running": False, "queue_size": 0, "delivery_mode": "immediate"}

        payload = {
            "batchId": "batch-partial-1",
            "aggregate": True,
            "aggregatePrompt": "부분 실패 포함 집계",
            "tasks": [
                {"title": "정상 작업", "prompt": "정상 대상 처리", "forceNew": True},
                {"title": "실패 작업", "prompt": "실패 대상 처리", "forceNew": True},
            ],
        }
        req = make_mocked_request("POST", "/api/orchestrator/fanout")
        req.json = AsyncMock(return_value=payload)

        with patch.object(orchestrator_dispatch, "chat_db", chat_db), \
             patch("bot.web.rooms.chat_db", chat_db), \
             patch("bot.web.runtime_state.broadcast_ws_json", bcast), \
             patch("bot.web.fanout_coordinator.broadcast_ws_json", bcast), \
             patch("bot.web.room_queue.enqueue_room_turn", side_effect=_flaky_enqueue):
            resp = await orchestrator_dispatch.handle_orchestrator_fanout(req)

            self.assertEqual(resp.status, 200)
            body = json.loads(resp.text)
            self.assertTrue(body["ok"])
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["failedCount"], 1)
            ok_task = next(t for t in body["tasks"] if t.get("ok"))
            fail_task = next(t for t in body["tasks"] if not t.get("ok"))
            self.assertEqual(fail_task["status"], "failed")

            # 실패 항목의 태스크는 이미 failed이고 배치에 1/2 기록되었으며 아직 allDone=False
            batch_mid = master_tasks.get_batch("batch-partial-1")
            self.assertFalse(batch_mid["allDone"])
            self.assertIn(fail_task["taskId"], batch_mid["results"])
            self.assertEqual(len(wake_calls), 0)

            # 정상 항목 완료 시 즉시 allDone=True -> 마스터 집계 Wake-up 1회 트리거!
            snap = await fanout_coordinator.on_batch_child_completed(
                batch_id="batch-partial-1",
                task_id=ok_task["taskId"],
                room_id=ok_task["roomId"],
                room_title="정상 작업",
                status="done",
                is_success=True,
                result_text="정상 완료 결과",
            )
            self.assertTrue(snap["allDone"])
            self.assertEqual(len(wake_calls), 1)
            self.assertEqual(wake_calls[0]["task_id"], "batch-partial-1")
            self.assertIn("정상 완료 결과", wake_calls[0]["user_text"])
            self.assertIn("enqueue down", wake_calls[0]["user_text"])

    async def test_batch_lifecycle_seal_prune_done_protection_and_room_deletion_wakeup(self) -> None:
        """봉인 시 allDone 재계산, 조기 claim 차단, done 보호, 활성 배치 prune 보존, 방 삭제 시 집계 Wake-up을 검증한다."""
        # 1. 미봉인 배치에 결과 선기록 후 봉인(sealed=True) 시 allDone=True로 전환
        master_tasks.create_batch(
            "b-seal",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["t-s1"],
            aggregate=True,
            expected_count=1,
            sealed=False,
        )
        master_tasks.record_batch_task_result(
            "b-seal", task_id="t-s1", room_id="r-s1", room_title="S1",
            status="done", is_success=True, result_text="done1",
        )
        # 미봉인 상태에서는 claim_batch_aggregation 차단
        self.assertFalse(master_tasks.claim_batch_aggregation("b-seal"))
        sealed = master_tasks.create_batch(
            "b-seal",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["t-s1"],
            aggregate=True,
            expected_count=1,
            sealed=True,
        )
        self.assertTrue(sealed["allDone"])
        self.assertTrue(master_tasks.claim_batch_aggregation("b-seal"))

        # 2. 이미 done인 하위 결과는 뒤늦은 cancelled/closed로 덮어써지지 않는다
        snap_keep = master_tasks.record_batch_task_result(
            "b-seal", task_id="t-s1", room_id="r-s1", room_title="S1",
            status="cancelled", is_success=False, result_text="", error_text="late cancel",
        )
        self.assertEqual(snap_keep["results"]["t-s1"]["status"], "done")
        self.assertTrue(snap_keep["results"]["t-s1"]["isSuccess"])

        # 3. _prune 는 100건 초과 완료 배치가 쌓여도 진행 중(allDone=False) 배치를 절대 삭제하지 않는다
        data = master_tasks._load()
        data["batches"]["b-active-keep"] = {
            "batchId": "b-active-keep",
            "taskIds": ["t-act"],
            "results": {},
            "expectedCount": 1,
            "sealed": True,
            "allDone": False,
            "aggregateOnComplete": True,
            "aggregationTriggered": False,
            "updatedAt": 1.0,
        }
        for i in range(120):
            data["batches"][f"b-old-{i}"] = {
                "batchId": f"b-old-{i}",
                "taskIds": [f"t-{i}"],
                "results": {f"t-{i}": {"isSuccess": True}},
                "expectedCount": 1,
                "sealed": True,
                "allDone": True,
                "aggregateOnComplete": False,
                "aggregationTriggered": False,
                "updatedAt": 100.0 + i,
            }
        master_tasks._prune(data)
        self.assertIn("b-active-keep", data["batches"])
        self.assertLessEqual(len(data["batches"]), 100)

        # 4. 방 삭제 시 해당 방이 속한 aggregate 배치의 마지막 미완료 태스크가 종결되고 집계 Wake-up이 트리거된다
        chat_db.get_or_create_room("room-del-1", title="삭제될 방", db_path=self.db_path)
        master_tasks.create_batch(
            "b-del-wake",
            origin_room_id="__core__",
            parent_agent_id="__core__",
            task_ids=["mt-ok-1", "mt-del-2"],
            aggregate=True,
            expected_count=2,
            sealed=True,
        )
        master_tasks.create_task(
            room_id="room-ok-1", instruction="완료작업", title="완료방",
            task_id="mt-ok-1", batch_id="b-del-wake", aggregate=True,
        )
        master_tasks.create_task(
            room_id="room-del-1", instruction="삭제작업", title="삭제될 방",
            task_id="mt-del-2", batch_id="b-del-wake", aggregate=True,
        )
        master_tasks.record_batch_task_result(
            "b-del-wake", task_id="mt-ok-1", room_id="room-ok-1", room_title="완료방",
            status="done", is_success=True, result_text="결과 1",
        )

        mock_enqueue = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        with patch("bot.web.rooms_lifecycle.chat_db", chat_db), \
             patch("bot.web.room_queue.enqueue_room_turn", mock_enqueue), \
             patch("bot.web.rooms_lifecycle._save_hidden_rooms"):
            await rooms_lifecycle.delete_rooms_and_sessions(
                target_room_ids=["room-del-1"],
                cancel_run_fn=MagicMock(),
                clear_session_fn=MagicMock(),
                delete_session_files_fn=MagicMock(return_value={"deleted": True}),
                broadcast_fn=AsyncMock(),
                vault_log_fn=MagicMock(),
            )

        batch_after = master_tasks.get_batch("b-del-wake")
        self.assertTrue(batch_after["allDone"])
        self.assertTrue(batch_after["aggregationTriggered"])
        self.assertEqual(batch_after["results"]["mt-del-2"]["status"], "closed")
        mock_enqueue.assert_awaited_once()
        self.assertEqual(mock_enqueue.await_args.kwargs["task_id"], "b-del-wake")


class TestOrchestratorEventsAndSessionCtlHardening(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tasks_path = os.path.join(self._tmp.name, "master_tasks.json")
        self.state_path = os.path.join(self._tmp.name, "master_state.json")
        self._p1 = patch.object(master_tasks, "MASTER_TASKS_FILE", self.tasks_path)
        self._p2 = patch.object(orchestrator_state, "MASTER_STATE_FILE", self.state_path)
        self._p1.start()
        self._p2.start()
        orchestrator_events_api._seen_task_event_keys.clear()
        agent_reporting._recent_reported_rooms.clear()

    def tearDown(self) -> None:
        orchestrator_events_api._seen_task_event_keys.clear()
        agent_reporting._recent_reported_rooms.clear()
        self._p1.stop()
        self._p2.stop()
        self._tmp.cleanup()

    async def test_notify_uses_custom_agent_namespace_and_dedups_taskless_reports(self) -> None:
        """커스텀 에이전트 notify는 coding_이 아닌 고유 네임스페이스를 조회하고, taskId 없는 중복 보고를 차단한다."""
        captured_ns: list[str] = []
        enqueue_mock = AsyncMock(return_value={"already_running": False, "queue_size": 0})
        bcast_fail = AsyncMock(side_effect=RuntimeError("ws glitch"))

        def _fake_get_session(ns: str = ""):
            captured_ns.append(ns)
            return f"sid-{ns}"

        payload = {
            "parentAgentId": "__custom_finance__",
            "roomId": "room-fin-1",
            "message": "정산 완료 보고",
            "channel": "task_report",
        }
        req = make_mocked_request("POST", "/api/orchestrator/notify")
        with patch.object(orchestrator_events_api, "_is_orchestrator_room_id", return_value=True), \
             patch.object(orchestrator_events_api, "get_session", side_effect=_fake_get_session), \
             patch.object(orchestrator_api, "_get_mod_attr", side_effect=lambda name, default=None: {
                 "enqueue_room_turn": enqueue_mock,
                 "broadcast_ws_json": bcast_fail,
             }.get(name, default)), \
             patch.object(orchestrator_events_api, "_record_notify_memory"):
            resp1 = await orchestrator_events_api.handle_orchestrator_notify(req, payload_override=payload)
            resp2 = await orchestrator_events_api.handle_orchestrator_notify(req, payload_override=payload)

        # 브로드캐스트 예외가 있어도 1차 요청은 200 성공, 커스텀 네임스페이스 사용, 2차 요청은 duplicate
        self.assertEqual(resp1.status, 200)
        self.assertEqual(captured_ns, ["custom_finance_"])
        self.assertEqual(enqueue_mock.await_args.kwargs["client_session_id"], "sid-custom_finance_")
        self.assertEqual(json.loads(resp2.text)["status"], "duplicate")
        self.assertEqual(enqueue_mock.await_count, 1)

    async def test_task_events_callback_rolls_back_idempotency_on_state_write_failure(self) -> None:
        """_record_master_state_event 실패 시에도 멱등 키를 해제해 재시도가 차단되지 않게 한다."""
        req = make_mocked_request("POST", "/v1/callbacks/task-events")
        req.json = AsyncMock(return_value={
            "task_id": "wrap-io-1",
            "event_type": "COMPLETED",
            "attempt": 1,
            "verdict": "PASS",
            "summary": "완료",
        })
        with patch.object(orchestrator_events_api, "_record_master_state_event", side_effect=OSError("io err")):
            with self.assertRaises(OSError):
                await orchestrator_events_api.handle_task_events_callback(req)

        self.assertNotIn(("wrap-io-1", "COMPLETED", 1), orchestrator_events_api._seen_task_event_keys)

    def test_session_ctl_cmd_spawn_forwards_batch_and_aggregate_flags(self) -> None:
        """session-ctl spawn CLI가 --batch-id/--group-id/--aggregate/--aggregate-prompt를 payload로 전달한다."""
        sc = _load_session_ctl()
        captured: dict = {}

        def _fake_api(method, path, payload=None, timeout=30):
            captured["method"] = method
            captured["path"] = path
            captured["payload"] = payload
            return {"ok": True, "status": "started", "roomId": "room-1", "title": "배치테스트"}

        args = types.SimpleNamespace(
            title="배치테스트",
            message="지시 내용",
            async_mode=True,
            notify=False,
            effort="medium",
            model="gemini-helium",
            force_new=True,
            container=None,
            parent="__core__",
            origin="__core__",
            batch_id="batch-spawn-1",
            group_id="grp-spawn-1",
            aggregate=True,
            aggregate_prompt="종합 정리",
            json=True,
        )
        with patch.object(sc, "_api_request", side_effect=_fake_api), patch("builtins.print"):
            rc = sc.cmd_spawn(args)

        self.assertEqual(rc, 0)
        self.assertEqual(captured["payload"]["batchId"], "batch-spawn-1")
        self.assertEqual(captured["payload"]["groupId"], "grp-spawn-1")
        self.assertTrue(captured["payload"]["aggregate"])
        self.assertEqual(captured["payload"]["aggregatePrompt"], "종합 정리")


if __name__ == "__main__":
    unittest.main()
