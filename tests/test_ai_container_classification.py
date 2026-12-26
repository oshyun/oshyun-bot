"""AI 기반 전문가 채팅 컨테이너·턴 그룹 소속 판별 및 분배 체계 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import make_mocked_request

from bot.core import chat_db
from bot.web import container_classifier, orchestrator, rooms


class TestChatDbContainers(unittest.TestCase):
    def test_room_and_message_container_metadata_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path, migrate_legacy=False)

            r1 = chat_db.get_or_create_room(
                "room-ctr-1",
                title="결제 웹훅 디버깅",
                parent_agent_id="__expert_coding__",
                container_id="ctr-pay001",
                container_title="결제 모듈 개선",
                container_meta={"source": "ai", "confidence": 0.91},
                db_path=db_path,
            )
            self.assertEqual(r1.get("container_id"), "ctr-pay001")

            chat_db.get_or_create_room(
                "room-ctr-2",
                title="멱등성 키 설계",
                parent_agent_id="__expert_coding__",
                container_id="ctr-pay001",
                container_title="결제 모듈 개선",
                db_path=db_path,
            )
            chat_db.add_message("room-ctr-1", "user", "웹훅 재시도 오류 확인", group_id="grp-1", db_path=db_path)
            chat_db.add_message(
                "room-ctr-2",
                "user",
                "멱등성 키 TTL 설정",
                group_id="grp-2",
                group_locked=True,
                classification_meta={"source": "manual"},
                db_path=db_path,
            )

            fetched = chat_db.get_room("room-ctr-1", db_path=db_path)
            self.assertEqual(fetched["containerId"], "ctr-pay001")
            self.assertEqual(fetched["containerTitle"], "결제 모듈 개선")
            self.assertEqual(fetched["containerMeta"]["confidence"], 0.91)

            all_rooms = chat_db.get_rooms(limit=20, db_path=db_path)
            by_id = {r["id"]: r for r in all_rooms}
            self.assertEqual(by_id["room-ctr-1"]["containerId"], "ctr-pay001")
            self.assertEqual(by_id["room-ctr-2"]["containerTitle"], "결제 모듈 개선")

            containers = chat_db.list_expert_containers(parent_agent_id="__expert_coding__", db_path=db_path)
            self.assertEqual(len(containers), 1)
            self.assertEqual(containers[0]["containerId"], "ctr-pay001")
            self.assertEqual(containers[0]["roomCount"], 2)

            # 통합 컨테이너 API (containers 테이블 + list_containers + assign_container) 검증
            u_lazy = chat_db.add_message("room-ctr-1", "user", "지연 병합 테스트", container_id=None, db_path=db_path)
            self.assertIsNone(chat_db.get_message(u_lazy, db_path=db_path)["containerId"])
            assigned_cnt = chat_db.assign_container(
                "turn",
                [u_lazy],
                "grp-1",
                owner_id="room-ctr-1",
                title="결제 웹훅",
                meta={"source": "ai", "confidence": 0.88},
                db_path=db_path,
            )
            self.assertEqual(assigned_cnt, 1)
            m_lazy = chat_db.get_message(u_lazy, db_path=db_path)
            self.assertEqual(m_lazy["containerId"], "grp-1")
            self.assertEqual(m_lazy["groupId"], "grp-1")
            turn_ctrs = chat_db.list_containers("turn", "room-ctr-1", db_path=db_path)
            self.assertTrue(any(c["containerId"] == "grp-1" and c["containerTitle"] == "결제 웹훅" for c in turn_ctrs))

            msgs_2 = chat_db.get_messages("room-ctr-2", db_path=db_path)
            self.assertTrue(msgs_2[0]["groupLocked"])
            self.assertEqual(msgs_2[0]["classificationMeta"], {"source": "manual"})

    def test_list_turn_groups_and_reassign_respects_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path, migrate_legacy=False)

            rid = "__expert_vault__"
            t0 = time.time() - 7200
            chat_db.add_message(rid, "user", "스킨케어 루틴 정리해줘", group_id="grp-skin", created_at=t0, db_path=db_path)
            chat_db.add_message(rid, "assistant", "저녁 루틴 안내입니다.", group_id="grp-skin", created_at=t0 + 5, db_path=db_path)
            chat_db.set_turn_title("grp-skin", rid, "스킨케어 루틴 정리", db_path=db_path)

            chat_db.add_message(rid, "user", "[정기 스케줄 실행 요청]\n일일 브리핑", group_id="grp-sched", created_at=t0 + 100, db_path=db_path)

            u_unlock = chat_db.add_message(rid, "user", "세라마이드 크림 추가해도 돼?", group_id="grp-temp", created_at=t0 + 5000, db_path=db_path)
            u_lock = chat_db.add_message(rid, "user", "고정된 답장", group_id="grp-fixed", group_locked=True, created_at=t0 + 5100, db_path=db_path)

            groups = chat_db.list_turn_groups(rid, exclude_group_id="grp-temp", db_path=db_path)
            gids = [g["groupId"] for g in groups]
            self.assertIn("grp-skin", gids)
            self.assertNotIn("grp-sched", gids)
            self.assertNotIn("grp-temp", gids)

            moved = chat_db.reassign_messages_group(
                [u_unlock, u_lock],
                "grp-skin",
                classification_meta={"source": "ai", "confidence": 0.92},
                force_unlocked_only=True,
                db_path=db_path,
            )
            self.assertEqual(moved, 1)
            m_unlock = chat_db.get_message(u_unlock, db_path=db_path)
            m_lock = chat_db.get_message(u_lock, db_path=db_path)
            self.assertEqual(m_unlock["groupId"], "grp-skin")
            self.assertEqual(m_lock["groupId"], "grp-fixed")


class TestContainerClassifier(unittest.IsolatedAsyncioTestCase):
    def test_deterministic_guards(self):
        self.assertTrue(container_classifier.is_short_continuation_text("응"))
        self.assertTrue(container_classifier.is_short_continuation_text("계속해줘"))
        self.assertFalse(container_classifier.is_short_continuation_text("스킨케어 루틴 다시 봐줘"))
        self.assertTrue(container_classifier.should_skip_turn_classification("새 주제", is_new_session=True))
        self.assertTrue(container_classifier.should_skip_turn_classification("답장", explicit_reply_gid="grp-1"))
        self.assertTrue(container_classifier.should_skip_turn_classification("[정기 스케줄 실행 요청] 브리핑"))
        self.assertFalse(container_classifier.should_skip_turn_classification("지난번 스킨케어 크림 성분 확인해줘"))

    def test_classify_turn_container_mocked_attach_and_low_confidence_fallback(self):
        candidates = [
            {
                "groupId": "grp-skin",
                "title": "스킨케어 루틴 정리",
                "firstUserText": "저녁 스킨케어 루틴 알려줘",
                "lastText": "레티놀 후 보습 크림을 바르세요",
                "lastCreatedAt": time.time() - 5400,
            },
            {
                "groupId": "grp-tax",
                "title": "연말정산 서류 확인",
                "firstUserText": "연말정산 공제 항목 뭐야",
                "lastText": "의료비 및 신용카드 공제",
                "lastCreatedAt": time.time() - 600,
            },
        ]

        # 1. 고신뢰도 attach -> 과거 grp-skin 컨테이너 매칭
        attach_json = json.dumps({
            "action": "attach",
            "targetGroupId": "grp-skin",
            "confidence": 0.91,
            "suggestedTitle": "스킨케어 루틴 정리",
            "reason": "동일 스킨케어 주제",
        })
        with mock.patch.object(
            container_classifier,
            "_call_gemini_flash_json",
            return_value=json.loads(attach_json),
        ):
            res = container_classifier.classify_turn_container_sync(
                "아까 말한 레티놀 크림 대체품 추천해줘",
                candidates,
                latest_group_id="grp-tax",
                inactivity_gap=600.0,
            )
        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "attach")
        self.assertEqual(res["targetGroupId"], "grp-skin")

        # 2. 저신뢰도(<0.65) -> None 반환해 기존 시간순 폴백 유지
        with mock.patch.object(
            container_classifier,
            "_call_gemini_flash_json",
            return_value={"action": "attach", "targetGroupId": "grp-skin", "confidence": 0.42},
        ):
            res_low = container_classifier.classify_turn_container_sync("그거 다시 확인", candidates)
        self.assertIsNone(res_low)

        # 3. API 키 없음 -> None 폴백
        with mock.patch.object(container_classifier, "resolve_gemini_api_key", return_value=None):
            res_nokey = container_classifier.classify_turn_container_sync("레티놀 질문", candidates)
        self.assertIsNone(res_nokey)

    async def test_schedule_turn_container_classification_reanchors_db_and_broadcasts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path, migrate_legacy=False)

            with mock.patch("bot.core.paths.CHAT_DB_FILE", db_path), \
                 mock.patch("bot.core.chat_db.CHAT_DB_FILE", db_path):
                rid = "__expert_vault__"
                old_t = time.time() - 5000
                chat_db.add_message(rid, "user", "스킨케어 루틴", group_id="grp-skin", created_at=old_t, db_path=db_path)
                chat_db.set_turn_title("grp-skin", rid, "스킨케어 루틴", db_path=db_path)

                u_id = chat_db.add_message(rid, "user", "레티놀 대체 크림 알려줘", group_id="grp-opt", db_path=db_path)
                a_id = chat_db.add_message(rid, "assistant", "", group_id="grp-opt", db_path=db_path)

                turn_group_state = {"group_id": "grp-opt", "locked": False}
                room_group_ids = {rid: "grp-opt"}
                live_snapshots = {rid: {"jobId": "job-1", "groupId": "grp-opt"}}
                broadcasts = []

                async def fake_broadcast(evt):
                    broadcasts.append(evt)

                with mock.patch.object(
                    container_classifier,
                    "classify_turn_container_sync",
                    return_value={
                        "action": "attach",
                        "targetGroupId": "grp-skin",
                        "confidence": 0.94,
                        "reason": "스킨케어 주제 연결",
                        "suggestedTitle": "스킨케어 루틴",
                        "source": "ai",
                    },
                ):
                    container_classifier.schedule_turn_container_classification(
                        room_key=rid,
                        user_text="레티놀 대체 크림 알려줘",
                        optimistic_group_id="grp-opt",
                        was_merged_into_latest=False,
                        latest_existing_group_id="grp-skin",
                        inactivity_gap=5000.0,
                        user_msg_id=u_id,
                        asst_msg_id=a_id,
                        job_id="job-1",
                        turn_group_state=turn_group_state,
                        chat_db_mod=chat_db,
                        broadcast_fn=fake_broadcast,
                        room_group_ids_map=room_group_ids,
                        live_snapshots_map=live_snapshots,
                    )
                    await asyncio.sleep(0.05)

                self.assertEqual(turn_group_state["group_id"], "grp-skin")
                self.assertEqual(room_group_ids[rid], "grp-skin")
                self.assertEqual(live_snapshots[rid]["groupId"], "grp-skin")
                self.assertEqual(live_snapshots[rid]["containerId"], "grp-skin")
                self.assertEqual(chat_db.get_message(u_id, db_path=db_path)["groupId"], "grp-skin")
                self.assertEqual(chat_db.get_message(u_id, db_path=db_path)["containerId"], "grp-skin")
                self.assertEqual(chat_db.get_message(a_id, db_path=db_path)["groupId"], "grp-skin")
                self.assertTrue(
                    any(
                        e.get("type") == "container_assigned"
                        and e.get("scope") == "turn"
                        and e.get("newContainerId") == "grp-skin"
                        and e.get("isMerge") is True
                        for e in broadcasts
                    )
                )

    async def test_lazy_grouping_starts_null_and_merges_in_background(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path, migrate_legacy=False)
            rid = "__expert_vault__"
            t0 = time.time() - 1800
            chat_db.add_message(rid, "user", "스킨케어 루틴 정리해줘", group_id="grp-skin", created_at=t0, db_path=db_path)
            chat_db.set_turn_title("grp-skin", rid, "스킨케어 루틴", db_path=db_path)

            # 최초 인입 시 container_id/group_id = None 으로 즉시 저장
            u_id = chat_db.add_message(rid, "user", "수분 크림도 같이 볼래?", group_id=None, db_path=db_path)
            a_id = chat_db.add_message(rid, "assistant", "", group_id=None, db_path=db_path)
            self.assertIsNone(chat_db.get_message(u_id, db_path=db_path)["containerId"])

            broadcasts: list[dict] = []
            async def fake_broadcast(ev: dict):
                broadcasts.append(ev)

            turn_group_state = {"group_id": None, "locked": False}
            room_group_ids: dict[str, str] = {}
            live_snapshots = {rid: {"jobId": "job-lazy-1", "groupId": None}}

            with mock.patch("bot.core.paths.CHAT_DB_FILE", db_path), \
                 mock.patch("bot.core.chat_db.CHAT_DB_FILE", db_path), \
                 mock.patch.object(
                     container_classifier,
                     "classify_turn_container_sync",
                     return_value={
                         "action": "attach",
                         "targetGroupId": "grp-skin",
                         "confidence": 0.91,
                         "reason": "같은 스킨케어 주제",
                         "source": "ai",
                     },
                 ):
                container_classifier.schedule_turn_container_classification(
                    room_key=rid,
                    user_text="수분 크림도 같이 볼래?",
                    optimistic_group_id=None,
                    was_merged_into_latest=False,
                    latest_existing_group_id="grp-skin",
                    inactivity_gap=1800.0,
                    user_msg_id=u_id,
                    asst_msg_id=a_id,
                    job_id="job-lazy-1",
                    turn_group_state=turn_group_state,
                    chat_db_mod=chat_db,
                    broadcast_fn=fake_broadcast,
                    room_group_ids_map=room_group_ids,
                    live_snapshots_map=live_snapshots,
                )
                await asyncio.sleep(0.05)

            self.assertEqual(turn_group_state["group_id"], "grp-skin")
            self.assertEqual(chat_db.get_message(u_id, db_path=db_path)["containerId"], "grp-skin")
            self.assertEqual(chat_db.get_message(a_id, db_path=db_path)["containerId"], "grp-skin")
            self.assertTrue(
                any(
                    e.get("type") == "container_assigned"
                    and e.get("scope") == "turn"
                    and e.get("oldContainerId") is None
                    and e.get("newContainerId") == "grp-skin"
                    and e.get("isMerge") is True
                    for e in broadcasts
                )
            )

    def test_classify_room_container_and_fallback(self):
        containers = [
            {"containerId": "ctr-auth", "containerTitle": "인증 및 OAuth", "sampleTitles": "Gmail 권한 추가"},
        ]
        # 1. AI 신규 컨테이너 생성
        with mock.patch.object(
            container_classifier,
            "_call_gemini_flash_json",
            return_value={
                "decision": "new_container",
                "containerTitle": "캘린더 일정 동기화",
                "confidence": 0.89,
                "reason": "신규 캘린더 주제",
            },
        ):
            res = container_classifier.classify_room_container_sync(
                "구글 캘린더 동기화 오류",
                "iCal 파싱 실패 수정",
                parent_agent_id="__expert_coding__",
                existing_containers=containers,
            )
        self.assertEqual(res["decision"], "new_container")
        self.assertTrue(res["containerId"].startswith("ctr-"))
        self.assertEqual(res["containerTitle"], "캘린더 일정 동기화")

        # 2. 키워드 폴백 (sampleTitles 매칭 + 신규 폴백 생성)
        fb = container_classifier.fallback_room_container("OAuth 인증 토큰 갱신", "인증 만료 오류", containers)
        self.assertIsNotNone(fb)
        self.assertEqual(fb["containerId"], "ctr-auth")
        self.assertEqual(fb["source"], "fallback")

        fb_sample = container_classifier.fallback_room_container(
            "Gmail 권한 만료 확인",
            "권한 갱신 필요",
            containers,
        )
        self.assertIsNotNone(fb_sample)
        self.assertEqual(fb_sample["containerId"], "ctr-auth")

        fb_new = container_classifier.fallback_room_container(
            "완전히 새로운 주제의 작업",
            "기존 컨테이너와 무관한 내용",
            containers,
            allow_new_fallback=True,
        )
        self.assertIsNotNone(fb_new)
        self.assertEqual(fb_new["decision"], "new_container")
        self.assertEqual(fb_new["source"], "fallback_new")
        self.assertTrue(fb_new["containerId"].startswith("ctr-"))

    async def test_reconcile_unclassified_rooms_once_excludes_orchestrators(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            chat_db.init_db(db_path, migrate_legacy=False)
            chat_db.get_or_create_room("__expert_vault__", title="세컨브레인 에이전트", parent_agent_id="__core__", db_path=db_path)
            chat_db.get_or_create_room(
                "room-unclassified-1",
                title="인터넷 500메가 비용 조사",
                parent_agent_id="__expert_vault__",
                db_path=db_path,
            )
            chat_db.add_message("room-unclassified-1", "user", "국내 인터넷 500Mbps 요금 비교", db_path=db_path)

            broadcasts: list[dict] = []
            async def fake_broadcast(ev: dict):
                broadcasts.append(ev)

            with mock.patch("bot.core.paths.CHAT_DB_FILE", db_path), \
                 mock.patch("bot.core.chat_db.CHAT_DB_FILE", db_path), \
                 mock.patch.object(
                     container_classifier,
                     "classify_room_container_sync",
                     return_value={
                         "decision": "new_container",
                         "targetRoomId": None,
                         "containerId": "ctr-net-1",
                         "containerTitle": "통신 및 인터넷 요금",
                         "confidence": 0.91,
                         "reason": "인터넷 요금 조사",
                         "source": "ai",
                     },
                 ):
                container_classifier._reconcile_failures.clear()
                updated = await container_classifier.reconcile_unclassified_rooms_once(
                    chat_db_mod=chat_db,
                    is_orchestrator_fn=lambda rid: bool(rid and rid.startswith("__")),
                    broadcast_fn=fake_broadcast,
                )
            self.assertEqual(len(updated), 1)
            self.assertEqual(updated[0]["roomId"], "room-unclassified-1")
            self.assertEqual(updated[0]["containerId"], "ctr-net-1")
            self.assertIsNone(chat_db.get_room("__expert_vault__", db_path=db_path)["containerId"])
            self.assertEqual(chat_db.get_room("room-unclassified-1", db_path=db_path)["containerId"], "ctr-net-1")
            self.assertTrue(any(e.get("type") == "container_assigned" and e.get("scope") == "room_topic" for e in broadcasts))


class TestOrchestratorAndRoomsContainerIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_spawn_assigns_ai_container_and_manual_update_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "chat.db")
            tasks_path = os.path.join(tmp, "tasks.json")
            memory_path = os.path.join(tmp, "master_memory.json")
            chat_db.init_db(db_path, migrate_legacy=False)

            with mock.patch("bot.core.paths.CHAT_DB_FILE", db_path), \
                 mock.patch("bot.core.chat_db.CHAT_DB_FILE", db_path), \
                 mock.patch("bot.core.paths.MASTER_TASKS_FILE", tasks_path), \
                 mock.patch("bot.master.master_tasks.MASTER_TASKS_FILE", tasks_path), \
                 mock.patch("bot.core.paths.MASTER_MEMORY_FILE", memory_path), \
                 mock.patch("bot.master.master_memory.MASTER_MEMORY_FILE", memory_path), \
                 mock.patch("bot.web.orchestrator.chat_db", chat_db), \
                 mock.patch("bot.web.rooms.chat_db", chat_db), \
                 mock.patch("bot.web.rooms._append_room_message", return_value=1), \
                 mock.patch("bot.web.room_queue.enqueue_room_turn", return_value={"already_running": False, "queue_size": 1}), \
                 mock.patch("bot.web.turn_title.resolve_gemini_api_key", return_value="AIzaFakeKey12345678901234567890123"), \
                 mock.patch(
                     "bot.web.container_classifier.classify_room_container_sync",
                     return_value={
                         "decision": "new_container",
                         "targetRoomId": None,
                         "containerId": "ctr-ui-container",
                         "containerTitle": "컨테이너 UI 개선",
                         "confidence": 0.9,
                         "reason": "ai_new_container",
                         "source": "ai",
                     },
                 ):
                payload = {
                    "action": "spawn",
                    "title": "사이드바 그룹 렌더링",
                    "message": "전문가 하위 방을 주제 컨테이너별로 묶어 렌더링",
                    "parentAgentId": "__expert_coding__",
                    "wait": False,
                }
                req = make_mocked_request("POST", "/api/orchestrator/dispatch")
                async def _json():
                    return payload
                req.json = _json

                resp = await orchestrator.handle_orchestrator_dispatch(req)
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.text)
                self.assertTrue(body["ok"])
                # 지연 병합: 스폰 즉시 응답에서는 containerId=None 이며 백그라운드 태스크가 분류를 완료한다
                self.assertIsNone(body["containerId"])

                await asyncio.sleep(0.08)
                created_rid = body["roomId"]
                db_room = chat_db.get_room(created_rid, db_path=db_path)
                self.assertEqual(db_room["containerId"], "ctr-ui-container")
                self.assertEqual(db_room["containerTitle"], "컨테이너 UI 개선")

                # 수동 컨테이너 변경 API 검증
                req_upd = make_mocked_request("POST", "/api/chat/room/container")
                async def _upd_json():
                    return {"roomId": created_rid, "containerTitle": "수동 지정 컨테이너"}
                req_upd.json = _upd_json
                resp_upd = await rooms.handle_api_room_container(req_upd)
                self.assertEqual(resp_upd.status, 200)
                upd_body = json.loads(resp_upd.text)
                self.assertEqual(upd_body["containerTitle"], "수동 지정 컨테이너")
                self.assertTrue(upd_body["containerId"].startswith("ctr-"))


class TestFrontendContainerRendering(unittest.TestCase):
    def test_static_assets_have_ai_container_support_and_light_theme(self):
        static_dir = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"
        ws_js = (static_dir / "js" / "ws.js").read_text(encoding="utf-8") + "\n" + (static_dir / "js" / "ws-turn-events.js").read_text(encoding="utf-8")
        rooms_ui_js = (static_dir / "js" / "rooms-ui.js").read_text(encoding="utf-8")
        rooms_sync_js = (static_dir / "js" / "rooms-sync.js").read_text(encoding="utf-8")
        messages_js = "\n".join(
            (static_dir / "js" / fname).read_text(encoding="utf-8")
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
        )
        layout_css = "\n".join(
            (static_dir / "css" / fname).read_text(encoding="utf-8")
            for fname in ("layout.css", "layout-master-tree.css", "layout-topbar.css")
        )
        chat_css = "\n".join(
            (static_dir / "css" / fname).read_text(encoding="utf-8")
            for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
        )

        self.assertIn("data.type === 'container_assigned'", ws_js)
        self.assertIn("handleRoomTopicContainerAssigned", ws_js)
        self.assertIn("handleTurnContainerAssigned", ws_js)
        self.assertIn("sb-topic-container", rooms_ui_js)
        self.assertIn("is-merging-room", rooms_ui_js)
        self.assertIn("toggleTopicContainerCollapsed", rooms_ui_js)
        self.assertIn("containerId: sRoom.containerId", rooms_sync_js)
        self.assertIn("turn-ai-badge", messages_js)
        self.assertIn("is-pending-container", messages_js)
        self.assertIn("is-merging-container", messages_js)
        self.assertIn("is-merging-msg", messages_js)
        self.assertIn(".sb-topic-container", layout_css)
        self.assertIn(".sb-core-tree > .sb-topic-container::before", layout_css)
        self.assertIn(".sb-core-tree > .sb-topic-container::after", layout_css)
        self.assertIn(".sb-topic-items > .sb-tree-item-wrap::before", layout_css)
        self.assertIn(".turn-ai-badge", chat_css)

        topic_css = layout_css[layout_css.find("/* AI 주제 컨테이너 그룹"):]
        ai_badge_css = chat_css[chat_css.find(".turn-ai-badge"):]
        for dark in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(dark.lower(), topic_css.lower())
            self.assertNotIn(dark.lower(), ai_badge_css.lower())

        composer_js = (static_dir / "js" / "composer.js").read_text(encoding="utf-8")
        self.assertIn("hasPriorMessages", composer_js)


def _make_chat_db_proxy(db_path: str):
    class _ChatDbProxy:
        def __getattr__(self, name):
            fn = getattr(chat_db, name)
            if callable(fn):
                def _wrapped(*args, **kwargs):
                    kwargs.setdefault("db_path", db_path)
                    return fn(*args, **kwargs)
                return _wrapped
            return fn
    return _ChatDbProxy()


class TestAabaRegressionAndShortAttachGuard(unittest.IsolatedAsyncioTestCase):
    def test_short_continuation_rejects_questions(self):
        self.assertTrue(container_classifier.is_short_continuation_text("응"))
        self.assertTrue(container_classifier.is_short_continuation_text("계속해줘"))
        self.assertFalse(container_classifier.is_short_continuation_text("효과는?"))
        self.assertFalse(container_classifier.is_short_continuation_text("뭐야?"))
        self.assertFalse(container_classifier.is_short_continuation_text("그럼 얜?"))
        self.assertFalse(container_classifier.is_short_continuation_text("세라마이드는 효과가 뭐야?"))

    async def test_skip_ai_does_not_force_attach_when_disallowed_or_question(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            chat_db.init_db(db_path=db_path)
            chat_db.get_or_create_room("room-guard", title="화장품 에이전트", db_path=db_path)
            chat_db.add_message("room-guard", "user", "디오디너리에는 HA가 뭐야?", group_id="grp-ha", db_path=db_path)
            chat_db.add_message("room-guard", "assistant", "HA는 히알루론산입니다.", group_id="grp-ha", db_path=db_path)
            u2 = chat_db.add_message("room-guard", "user", "세라마이드는 효과가 뭐야?", group_id=None, db_path=db_path)
            a2 = chat_db.add_message("room-guard", "assistant", "", group_id=None, db_path=db_path)

            proxy = _make_chat_db_proxy(db_path)
            turn_state = {"group_id": None}
            group_map = {"room-guard": "grp-ha"}
            snaps = {}
            broadcasts = []

            async def _broadcast(ev):
                broadcasts.append(ev)

            # allow_short_continuation_attach=False 이면 skip_ai=True 여도 직전 컨테이너에 붙지 않고 새 컨테이너 생성
            container_classifier.schedule_turn_container_classification(
                room_key="room-guard",
                user_text="세라마이드는 효과가 뭐야?",
                optimistic_group_id=None,
                latest_existing_group_id="grp-ha",
                inactivity_gap=20.0,
                user_msg_id=u2,
                asst_msg_id=a2,
                job_id="job-1",
                turn_group_state=turn_state,
                chat_db_mod=proxy,
                broadcast_fn=_broadcast,
                room_group_ids_map=group_map,
                live_snapshots_map=snaps,
                skip_ai_attach_fallback=True,
                allow_short_continuation_attach=False,
            )
            await asyncio.sleep(0.05)
            msgs = {m["id"]: m for m in chat_db.get_messages("room-guard", db_path=db_path)}
            self.assertNotEqual(msgs[u2]["groupId"], "grp-ha")
            self.assertEqual(msgs[u2]["classificationMeta"]["reason"], "lazy_new_container")

    async def test_aaba_reattaches_to_earlier_topic_container(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            chat_db.init_db(db_path=db_path)
            chat_db.get_or_create_room("room-aaba", title="화장품 에이전트", db_path=db_path)

            # A1 + A2 (세라마이드)
            chat_db.add_message("room-aaba", "user", "아토베리어에 세라마이드가 들어있다는데 어떻게 생각해?", group_id="grp-cera", db_path=db_path)
            chat_db.add_message("room-aaba", "assistant", "더마온 캡슐 세라마이드로 장벽 회복에 좋습니다.", group_id="grp-cera", db_path=db_path)
            chat_db.add_message("room-aaba", "user", "집에있는 세라마이드랑 겹치는거아냐? 21%", group_id="grp-cera", db_path=db_path)
            chat_db.add_message("room-aaba", "assistant", "집에 있는 21%는 나이아신 히알루론 제품이라 겹치지 않습니다.", group_id="grp-cera", db_path=db_path)
            chat_db.set_turn_title("grp-cera", "room-aaba", "아토베리어 성분과 보유 화장품 중복 여부 확인", db_path=db_path)

            # B (디오디너리 HA)
            chat_db.add_message("room-aaba", "user", "디오디너리에는 HA가 뭐야?", group_id="grp-ha", db_path=db_path)
            chat_db.add_message("room-aaba", "assistant", "HA는 히알루론산의 약자입니다.", group_id="grp-ha", db_path=db_path)
            chat_db.set_turn_title("grp-ha", "room-aaba", "디오디너리 HA 성분 의미", db_path=db_path)

            # A3 (세라마이드 재등장)
            u4 = chat_db.add_message("room-aaba", "user", "세라마이드는 효과가 뭐야?", group_id=None, db_path=db_path)
            a4 = chat_db.add_message("room-aaba", "assistant", "", group_id=None, db_path=db_path)

            proxy = _make_chat_db_proxy(db_path)
            captured_prompts = []

            def _fake_gemini(system_prompt, user_prompt, **kwargs):
                captured_prompts.append(user_prompt)
                return {
                    "action": "attach",
                    "targetGroupId": "grp-cera",
                    "confidence": 0.92,
                    "suggestedTitle": "아토베리어·세라마이드 효능 및 중복 확인",
                    "reason": "과거 세라마이드 주제 연장",
                }

            turn_state = {"group_id": None}
            group_map = {"room-aaba": "grp-ha"}
            snaps = {}
            broadcasts = []

            async def _broadcast(ev):
                broadcasts.append(ev)

            with mock.patch.object(container_classifier, "_call_gemini_flash_json", side_effect=_fake_gemini):
                container_classifier.schedule_turn_container_classification(
                    room_key="room-aaba",
                    user_text="세라마이드는 효과가 뭐야?",
                    optimistic_group_id=None,
                    latest_existing_group_id="grp-ha",
                    inactivity_gap=20.0,
                    user_msg_id=u4,
                    asst_msg_id=a4,
                    job_id="job-a3",
                    turn_group_state=turn_state,
                    chat_db_mod=proxy,
                    broadcast_fn=_broadcast,
                    room_group_ids_map=group_map,
                    live_snapshots_map=snaps,
                    skip_ai_attach_fallback=False,
                    allow_short_continuation_attach=True,
                )
                await asyncio.sleep(0.05)

            msgs = {m["id"]: m for m in chat_db.get_messages("room-aaba", db_path=db_path)}
            self.assertEqual(msgs[u4]["groupId"], "grp-cera")
            self.assertEqual(msgs[a4]["groupId"], "grp-cera")
            self.assertEqual(turn_state["group_id"], "grp-cera")
            self.assertTrue(captured_prompts and "질문들=" in captured_prompts[0])
            self.assertTrue(any(ev.get("newGroupId") == "grp-cera" and ev.get("isMerge") is True for ev in broadcasts))


class TestAdjacentTurnMergeAndComprehensiveTitle(unittest.IsolatedAsyncioTestCase):
    def test_init_db_preserves_uuid_session_id_and_is_new_session_false_with_messages(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            chat_db.init_db(db_path=db_path, migrate_legacy=False)

            valid_sid = "bdb7210e-15be-4c85-9196-33de1f4aa3ae"
            chat_db.get_or_create_room("room-uuid-1", title="정상 세션 방", session_id=valid_sid, db_path=db_path)
            chat_db.add_message("room-uuid-1", "user", "질문", session_id=valid_sid, db_path=db_path)
            chat_db.get_or_create_room("room-msg-nosid", title="메시지 보유 방", session_id=None, db_path=db_path)
            chat_db.add_message("room-msg-nosid", "user", "기존 질문", session_id=None, db_path=db_path)

            # 오염된 예약어 session_id는 정제 대상이어야 함
            with chat_db.get_connection(db_path) as conn:
                conn.execute("INSERT INTO rooms (id, session_id, title, created_at, updated_at) VALUES ('room-dirty', '__core__', '오염방', 1.0, 1.0);")
                conn.commit()

            chat_db.init_db(db_path=db_path, migrate_legacy=False)

            r_valid = chat_db.get_room("room-uuid-1", db_path=db_path)
            self.assertEqual(r_valid["sessionId"], valid_sid)
            self.assertFalse(r_valid["isNewSession"])
            msgs_valid = chat_db.get_messages("room-uuid-1", db_path=db_path)
            self.assertEqual(msgs_valid[0]["sessionId"], valid_sid)

            r_dirty = chat_db.get_room("room-dirty", db_path=db_path)
            self.assertIsNone(r_dirty["sessionId"])

            all_rooms = {r["id"]: r for r in chat_db.get_rooms(limit=20, db_path=db_path)}
            self.assertFalse(all_rooms["room-msg-nosid"]["isNewSession"])

    async def test_adjacent_followup_merges_and_updates_turn_container_title(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            chat_db.init_db(db_path=db_path, migrate_legacy=False)
            rid = "__expert_coding__"
            chat_db.get_or_create_room(rid, title="봇개발 에이전트", db_path=db_path)

            t0 = time.time() - 120
            chat_db.add_message(
                rid,
                "user",
                "화장품에이전트한테 이렇게 질문했더니 직접 대답하던데 시스템 프롬프트 확인해줘",
                group_id="grp-prev",
                created_at=t0,
                db_path=db_path,
            )
            chat_db.add_message(
                rid,
                "assistant",
                "workdir 내부에 AGENTS.md가 직접 존재해 위임 지침이 배제되고 있었습니다.",
                group_id="grp-prev",
                created_at=t0 + 20,
                db_path=db_path,
            )
            chat_db.set_turn_title("grp-prev", rid, "화장품 에이전트 시스템 프롬프트 확인", db_path=db_path)

            u2 = chat_db.add_message(
                rid,
                "user",
                "이상한게 봇개발 경로에도 AGENTS.md 가있는데 너는 스폰 잘하잖아",
                group_id=None,
                db_path=db_path,
            )
            a2 = chat_db.add_message(rid, "assistant", "", group_id=None, db_path=db_path)

            proxy = _make_chat_db_proxy(db_path)
            captured_prompts = []

            def _fake_gemini(system_prompt, user_prompt, **kwargs):
                captured_prompts.append(user_prompt)
                return {
                    "action": "attach",
                    "targetGroupId": "grp-prev",
                    "confidence": 0.94,
                    "suggestedTitle": "화장품·봇개발 AGENTS.md 스폰 차이 분석",
                    "reason": "직전 답변 AGENTS.md 후속 반문",
                }

            turn_state = {"group_id": None}
            group_map = {rid: "grp-prev"}
            snaps = {}
            broadcasts = []

            async def _broadcast(ev):
                broadcasts.append(ev)

            with mock.patch.object(container_classifier, "_call_gemini_flash_json", side_effect=_fake_gemini):
                container_classifier.schedule_turn_container_classification(
                    room_key=rid,
                    user_text="이상한게 봇개발 경로에도 AGENTS.md 가있는데 너는 스폰 잘하잖아",
                    optimistic_group_id=None,
                    latest_existing_group_id="grp-prev",
                    inactivity_gap=100.0,
                    user_msg_id=u2,
                    asst_msg_id=a2,
                    job_id="job-adj-1",
                    turn_group_state=turn_state,
                    chat_db_mod=proxy,
                    broadcast_fn=_broadcast,
                    room_group_ids_map=group_map,
                    live_snapshots_map=snaps,
                    skip_ai_attach_fallback=False,
                    allow_short_continuation_attach=True,
                )
                await asyncio.sleep(0.05)

            self.assertTrue(captured_prompts)
            self.assertIn("[바로 앞(직전) 대화 컨테이너", captured_prompts[0])
            self.assertIn("AGENTS.md", captured_prompts[0])

            msgs = {m["id"]: m for m in chat_db.get_messages(rid, db_path=db_path)}
            self.assertEqual(msgs[u2]["groupId"], "grp-prev")
            self.assertEqual(msgs[a2]["groupId"], "grp-prev")
            self.assertEqual(msgs[u2]["turnTitle"], "화장품·봇개발 AGENTS.md 스폰 차이 분석")
            self.assertTrue(
                any(
                    ev.get("type") == "container_assigned"
                    and ev.get("newGroupId") == "grp-prev"
                    and ev.get("containerTitle") == "화장품·봇개발 AGENTS.md 스폰 차이 분석"
                    and ev.get("isMerge") is True
                    for ev in broadcasts
                )
            )

    def test_turn_title_transcript_preserves_all_user_questions(self):
        from bot.web import turn_title

        msgs = [
            {"role": "user", "text": "첫 번째 질문: 화장품 에이전트 프롬프트 확인해줘"},
            {"role": "assistant", "text": "중간 응답 1"},
            {"role": "assistant", "text": "중간 응답 2"},
            {"role": "assistant", "text": "중간 응답 3"},
            {"role": "assistant", "text": "중간 응답 4"},
            {"role": "assistant", "text": "중간 응답 5"},
            {"role": "user", "text": "두 번째 질문: 봇개발 경로에도 AGENTS.md 있는데 스폰 잘하잖아"},
            {"role": "assistant", "text": "최종 비교 답변"},
        ]
        transcript = turn_title._build_turn_transcript(msgs)
        self.assertIn("첫 번째 질문: 화장품 에이전트 프롬프트 확인해줘", transcript)
        self.assertIn("두 번째 질문: 봇개발 경로에도 AGENTS.md 있는데 스폰 잘하잖아", transcript)
        self.assertIn("최종 비교 답변", transcript)

    async def test_room_container_merge_updates_sibling_titles_with_parent_context(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            chat_db.init_db(db_path=db_path, migrate_legacy=False)

            parent_id = "__expert_coding__"
            chat_db.get_or_create_room(parent_id, title="봇개발 에이전트", db_path=db_path)
            t0 = time.time() - 60
            chat_db.add_message(
                parent_id,
                "user",
                "화장품 에이전트 시스템 프롬프트 확인해줘",
                group_id="grp-p1",
                created_at=t0,
                db_path=db_path,
            )
            chat_db.add_message(
                parent_id,
                "user",
                "이상한게 봇개발 경로에도 AGENTS.md 있는데 너는 스폰 잘하잖아",
                group_id="grp-p1",
                created_at=t0 + 30,
                db_path=db_path,
            )
            chat_db.set_turn_title("grp-p1", parent_id, "화장품·봇개발 AGENTS.md 스폰 차이 분석", db_path=db_path)

            chat_db.get_or_create_room(
                "room-worker-1",
                title="화장품 에이전트 시스템 프롬프트 확인",
                parent_agent_id=parent_id,
                container_id="ctr-prev1",
                container_title="화장품 에이전트 시스템 프롬프트 검증",
                db_path=db_path,
            )
            chat_db.get_or_create_room(
                "room-worker-2",
                title="봇개발 vs 커스텀 AGENTS.md 비교",
                parent_agent_id=parent_id,
                db_path=db_path,
            )

            proxy = _make_chat_db_proxy(db_path)
            captured_prompts = []

            def _fake_room_gemini(system_prompt, user_prompt, **kwargs):
                captured_prompts.append(user_prompt)
                return {
                    "decision": "existing_container",
                    "targetRoomId": None,
                    "containerId": "ctr-prev1",
                    "containerTitle": "화장품·봇개발 지침 주입 및 스폰 비교",
                    "confidence": 0.93,
                    "reason": "직전 작업방과 연속 주제",
                }

            broadcasts = []

            async def _broadcast(ev):
                broadcasts.append(ev)

            with mock.patch.object(container_classifier, "_call_gemini_flash_json", side_effect=_fake_room_gemini):
                info = await container_classifier.classify_and_assign_room_container(
                    "room-worker-2",
                    title="봇개발 vs 커스텀 AGENTS.md 비교",
                    message="__expert_coding__과 커스텀 에이전트 지침 주입 경로 비교",
                    parent_agent_id=parent_id,
                    chat_db_mod=proxy,
                    broadcast_fn=_broadcast,
                )

            self.assertIsNotNone(info)
            self.assertEqual(info["containerId"], "ctr-prev1")
            self.assertEqual(info["containerTitle"], "화장품·봇개발 지침 주입 및 스폰 비교")
            self.assertTrue(info["isMerge"])
            self.assertTrue(captured_prompts)
            self.assertIn("[상위 에이전트 최근 질문 흐름]", captured_prompts[0])
            self.assertIn("[직전 하위 작업방]", captured_prompts[0])

            r1 = chat_db.get_room("room-worker-1", db_path=db_path)
            r2 = chat_db.get_room("room-worker-2", db_path=db_path)
            self.assertEqual(r1["containerTitle"], "화장품·봇개발 지침 주입 및 스폰 비교")
            self.assertEqual(r2["containerTitle"], "화장품·봇개발 지침 주입 및 스폰 비교")

            ctrs = chat_db.list_expert_containers(parent_agent_id=parent_id, db_path=db_path)
            self.assertEqual(ctrs[0]["containerTitle"], "화장품·봇개발 지침 주입 및 스폰 비교")


if __name__ == "__main__":
    unittest.main()
