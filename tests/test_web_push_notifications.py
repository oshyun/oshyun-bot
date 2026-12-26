"""Web Push 및 마스터/위임/정기스케줄 브라우저 알림 트리거 단위 테스트."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from bot.web import push


class TestWebPushModule(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._vapid_file = os.path.join(self._tmp.name, "vapid_keys.json")
        self._subs_file = os.path.join(self._tmp.name, "push_subscriptions.json")
        self._patches = [
            mock.patch.object(push, "VAPID_KEYS_FILE", self._vapid_file),
            mock.patch.object(push, "PUSH_SUBSCRIPTIONS_FILE", self._subs_file),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_vapid_key_generation_and_persistence(self) -> None:
        pub1 = push.get_vapid_public_key()
        self.assertTrue(pub1)
        self.assertEqual(len(pub1), 87)
        self.assertTrue(os.path.isfile(self._vapid_file))
        pub2 = push.get_vapid_public_key()
        self.assertEqual(pub1, pub2)

    def test_subscription_crud(self) -> None:
        sub = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
            "keys": {"p256dh": "p256dh-key-1", "auth": "auth-key-1"},
        }
        self.assertTrue(push.upsert_subscription(sub, user_agent="TestUA/1.0"))
        self.assertEqual(len(push.list_subscriptions()), 1)

        # 동일 endpoint 갱신
        sub_updated = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
            "keys": {"p256dh": "p256dh-key-2", "auth": "auth-key-2"},
        }
        self.assertTrue(push.upsert_subscription(sub_updated))
        subs = push.list_subscriptions()
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["keys"]["p256dh"], "p256dh-key-2")

        # 잘못된 구독 거부
        self.assertFalse(push.upsert_subscription({"endpoint": "https://example.com"}))

        # 삭제
        self.assertTrue(push.remove_subscription("https://fcm.googleapis.com/fcm/send/abc123"))
        self.assertEqual(push.list_subscriptions(), [])

    def test_should_push_for_payload_filtering(self) -> None:
        with mock.patch("bot.core.chat_db.get_room") as mock_get_room:
            mock_get_room.side_effect = lambda rid: (
                {"id": rid, "title": "하위 방", "parentAgentId": "__core__"}
                if rid == "room-child"
                else {"id": rid, "title": "마스터 에이전트"}
            )

            self.assertFalse(push.should_push_for_payload({"type": "progress", "roomId": "__core__"}))
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "notifyLevel": "silent",
                "silentNotification": True,
            }))
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "room-child",
                "turnType": "direct_answer",
                "notifyLevel": "alert",
            }))
            self.assertTrue(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "delegation_result",
                "bypassedFromRoomId": "room-child",
                "notifyLevel": "alert",
                "silentNotification": False,
            }))
            self.assertTrue(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "schedule_report",
                "notifyLevel": "alert",
                "silentNotification": False,
            }))
            self.assertTrue(push.should_push_for_payload({
                "type": "error",
                "roomId": "__core__",
                "message": "오류 발생",
            }))
            # 마스터 위임 안내 턴(delegation_ack)은 notifyLevel이 alert로 잘못 전달되어도 푸시 제외
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "delegation_ack",
                "notifyLevel": "alert",
                "silentNotification": False,
            }))
            # 내부 보고 턴도 푸시 제외
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "internal_report",
                "notifyLevel": "alert",
            }))
            # 바이패스가 아닌데 활성 delegatedRooms가 연결된 경우 이중 방어로 푸시 제외
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "direct_answer",
                "notifyLevel": "alert",
                "delegatedRooms": [{"roomId": "room-child", "title": "하위 방", "status": "running"}],
            }))
            # 위임이 실패(error)만 한 경우 마스터가 에러 안내를 하므로 푸시 발송
            self.assertTrue(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "direct_answer",
                "notifyLevel": "alert",
                "delegatedRooms": [{"roomId": "room-child", "title": "하위 방", "status": "error"}],
            }))
            # 바이패스 완료 보고(delegation_result)는 delegatedRooms가 있어도 푸시 발송
            self.assertTrue(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "turnType": "delegation_result",
                "notifyLevel": "alert",
                "delegatedRooms": [{"roomId": "room-child", "title": "하위 방", "status": "done"}],
            }))

    def test_build_push_notification_formats_title_and_tag(self) -> None:
        with mock.patch("bot.core.chat_db.get_room", return_value={"id": "__core__", "title": "마스터 에이전트"}):
            notif = push.build_push_notification({
                "type": "result",
                "roomId": "__core__",
                "msgId": 999,
                "turnType": "delegation_result",
                "agentName": "세컨브레인",
                "subagentTitle": "운동 기록 관리 시작 및 12/14 푸시업 50개 기록",
                "text": "### 오늘 요약\n- **중요 메일** 2건 [확인](https://example.com)",
                "isSuccess": True,
            })
        self.assertEqual(notif["title"], "마스터 · 세컨브레인")
        self.assertEqual(notif["tag"], "msg-999")
        self.assertEqual(notif["url"], "/?room=__core__")
        self.assertEqual(notif["body"], "오늘 요약\n• 중요 메일 2건 확인")
        self.assertNotIn("운동 기록 관리", notif["body"])
        self.assertNotIn("**", notif["body"])

    def test_build_push_notification_strips_legacy_parenthetical_chat_name(self) -> None:
        with mock.patch("bot.core.chat_db.get_room", return_value={"id": "__core__", "title": "마스터 오케스트레이터"}):
            notif = push.build_push_notification({
                "type": "result",
                "roomId": "__core__",
                "msgId": 1001,
                "turnType": "delegation_result",
                "agentName": "세컨브레인 (아주 긴 하위 채팅방 이름)",
                "subagentTitle": "아주 긴 하위 채팅방 이름",
                "text": "완료되었습니다.",
                "isSuccess": True,
            })
        self.assertEqual(notif["title"], "마스터 · 세컨브레인")
        self.assertEqual(notif["body"], "완료되었습니다.")

        # 마스터 직접 응답, 제네릭 하위 에이전트 보고 및 오류 표기 확인
        with mock.patch("bot.core.chat_db.get_room", return_value={"id": "__core__", "title": "마스터 오케스트레이터"}):
            direct = push.build_push_notification({
                "type": "result",
                "roomId": "__core__",
                "text": "오늘 일정 2건입니다.",
                "isSuccess": True,
            })
            generic_bypass = push.build_push_notification({
                "type": "result",
                "roomId": "__core__",
                "turnType": "delegation_result",
                "agentName": "하위 에이전트",
                "text": "2026-12-26 master-dreaming 분석을 완료했습니다.\n\n### 1. 패턴 분석 요약\n- 집계 모수: chat.db",
                "isSuccess": True,
            })
            err_bypass = push.build_push_notification({
                "type": "error",
                "roomId": "__core__",
                "turnType": "delegation_result",
                "agentName": "봇개발",
                "message": "타임아웃",
                "isSuccess": False,
            })
        self.assertEqual(direct["title"], "마스터")
        self.assertEqual(direct["body"], "오늘 일정 2건입니다.")
        self.assertEqual(generic_bypass["title"], "마스터 · 작업 완료")
        self.assertEqual(
            generic_bypass["body"],
            "2026-12-26 master-dreaming 분석을 완료했습니다.\n1. 패턴 분석 요약\n• 집계 모수: chat.db",
        )
        self.assertEqual(err_bypass["title"], "마스터 · 봇개발 오류")
        self.assertEqual(err_bypass["body"], "타임아웃")

        # 비마스터 전문가 방 직접 알림
        with mock.patch("bot.core.chat_db.get_room", return_value={"id": "__expert_vault__", "title": "세컨브레인"}):
            vault_notif = push.build_push_notification({
                "type": "result",
                "roomId": "__expert_vault__",
                "text": "노트 정리 완료",
                "isSuccess": True,
            })
        self.assertEqual(vault_notif["title"], "세컨브레인")
        self.assertEqual(vault_notif["body"], "노트 정리 완료")

    def test_clean_push_body_extracts_a2ui_tables_and_strips_error_boilerplate(self) -> None:
        a2ui_text = (
            "```a2ui\n"
            '{"c":"callout","d":{"t":"tip","title":"분석 완료","m":"핵심 패턴 2건을 반영했습니다."}}\n'
            "```\n"
            "```a2ui\n"
            '{"c":"kv","d":{"items":[{"k":"대상","v":"chat.db"},{"k":"상태","v":"정상"}]}}\n'
            "```"
        )
        cleaned_a2ui = push.clean_push_body(a2ui_text)
        self.assertEqual(
            cleaned_a2ui,
            "분석 완료\n핵심 패턴 2건을 반영했습니다.\n• 대상: chat.db\n• 상태: 정상",
        )

        table_text = "| 항목 | 결과 |\n| --- | --- |\n| 테스트 | 통과 |"
        self.assertEqual(push.clean_push_body(table_text), "• 항목: 결과\n• 테스트: 통과")

        err_text = (
            "⚠️ **[긴 하위 채팅방 제목]** 하위 작업이 중단되었거나 오류가 발생했습니다.\n\n"
            "API 요청 시간이 초과되었습니다.\n\n"
            "👉 상단 칩을 클릭하여 스레드 패널에서 세부 로그를 확인하거나 추가 지시를 전달할 수 있습니다."
        )
        self.assertEqual(push.clean_push_body(err_text), "API 요청 시간이 초과되었습니다.")

    def test_should_push_suppresses_internal_recovery_noise(self) -> None:
        with mock.patch("bot.core.chat_db.get_room", return_value={"id": "__core__", "title": "마스터"}):
            self.assertFalse(push.should_push_for_payload({
                "type": "error",
                "roomId": "__core__",
                "message": "서버 재시작으로 작업 중단됨",
            }))
            self.assertFalse(push.should_push_for_payload({
                "type": "result",
                "roomId": "__core__",
                "text": "⚠️ 서버 재시작으로 답변이 중단되었습니다.",
            }))
            self.assertFalse(push.should_push_for_payload({
                "type": "error",
                "roomId": "test-room-dead-pid",
                "message": "⚠️ 비정상 종료 감지 및 자동 회수되었습니다. (프로세스 비정상 종료 (PID 99999999 부재))",
            }))
            self.assertFalse(push.should_push_for_payload({
                "type": "error",
                "roomId": "__core__",
                "turnType": "system_recovery",
                "message": "내부 복구",
            }))
            self.assertTrue(push.should_push_for_payload({
                "type": "error",
                "roomId": "__core__",
                "message": "API 요청 시간이 초과되었습니다.",
            }))

    def test_is_live_push_suppressed_and_duplicate_dedup(self) -> None:
        default_file = push._DEFAULT_PUSH_SUBSCRIPTIONS_FILE
        self.assertTrue(push.is_live_push_suppressed(default_file, default_file))
        self.assertFalse(push.is_live_push_suppressed("/tmp/other_push_subs.json", default_file))

        push._recent_push_sent.clear()
        notif = {"roomId": "__core__", "title": "마스터", "body": "동일 메시지"}
        self.assertFalse(push._is_duplicate_push(notif))
        self.assertTrue(push._is_duplicate_push(notif))
        self.assertFalse(push._is_duplicate_push({"roomId": "__core__", "title": "마스터", "body": "다른 메시지"}))

    def test_clean_push_body_skips_interim_narration_for_final_response(self) -> None:
        # 1. 중간 진행 문구 + 최종 A2UI 블록 (첨부 스크린샷 재현 케이스)
        mixed_a2ui = (
            "단위 테스트와 schedules.json 유효성 검증을 백그라운드에서 실행 중입니다. "
            "완료되면 결과를 확인해 /simplify 점검, 병합, 재시작 및 푸시를 이어서 진행하겠습니다.\n"
            "```a2ui\n"
            '[{"c":"callout","d":{"t":"tip","title":"A2UI 체크박스 선택 제출 기능 반영 완료",'
            '"m":"격리 워크트리 구현 → 단위 테스트 → 정리(/simplify) → main 병합(c80ef4e) 완료"}}]\n'
            "```"
        )
        cleaned = push.clean_push_body(mixed_a2ui)
        self.assertNotIn("백그라운드에서 실행 중", cleaned)
        self.assertNotIn("이어서 진행하겠습니다", cleaned)
        self.assertTrue(cleaned.startswith("A2UI 체크박스 선택 제출 기능 반영 완료"))

        # 2. A2UI가 없는 일반 응답에서도 중간 안내 문구는 제외하고 최종 문장만 유지
        plain_mixed = (
            "전체 단위 테스트를 실행 중입니다. 완료되면 결과를 확인해 이어서 진행하겠습니다.\n\n"
            "모든 테스트 통과 및 병합을 완료했습니다."
        )
        self.assertEqual(push.clean_push_body(plain_mixed), "모든 테스트 통과 및 병합을 완료했습니다.")

    async def test_send_push_notification_and_prune_gone_subscription(self) -> None:
        push.upsert_subscription({
            "endpoint": "https://push.example/valid",
            "keys": {"p256dh": "p1", "auth": "a1"},
        })
        push.upsert_subscription({
            "endpoint": "https://push.example/expired",
            "keys": {"p256dh": "p2", "auth": "a2"},
        })

        def _fake_webpush(*, subscription_info, **_kwargs):
            if subscription_info["endpoint"].endswith("/expired"):
                raise push.WebPushException("Gone", response=SimpleNamespace(status_code=410))
            return None

        with mock.patch.object(push, "webpush", side_effect=_fake_webpush):
            res = await push.send_push_notification({
                "title": "테스트",
                "body": "본문",
                "roomId": "__core__",
                "tag": "msg-1",
                "url": "/?room=__core__",
            })

        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["removed"], 1)
        self.assertEqual(res["failed"], 0)
        remaining = push.list_subscriptions()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["endpoint"], "https://push.example/valid")

    async def test_send_push_notification_parses_generated_pem_through_real_pywebpush(self) -> None:
        """ensure_vapid_keys()가 생성한 PEM 키가 실제 pywebpush.webpush()에서 ASN.1 오류 없이 서명되는지 검증한다."""
        if not push._WEBPUSH_AVAILABLE:
            self.skipTest("pywebpush가 설치되어 있지 않습니다.")

        push.upsert_subscription({
            "endpoint": "https://fcm.googleapis.com/fcm/send/test-endpoint",
            "keys": {"p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlUls0VJXg7A8u-Ts1XbjhazAkj7I99e8QcYP7DkM", "auth": "tBHItJI5svbpez7KI4CCXg"},
        })

        with mock.patch("pywebpush.WebPusher.send", return_value=SimpleNamespace(status_code=201)) as mocked_send:
            res = await push.send_push_notification({
                "title": "스킨케어",
                "body": "오늘 저녁 루틴",
                "roomId": "room-test",
                "tag": "msg-1",
                "url": "/?room=room-test",
            })

        self.assertEqual(res["sent"], 1)
        self.assertEqual(res["failed"], 0)
        mocked_send.assert_called_once()
        call_headers = mocked_send.call_args.kwargs.get("headers")
        if call_headers is None and len(mocked_send.call_args.args) > 1:
            call_headers = mocked_send.call_args.args[1]
        call_headers = {str(k).lower(): v for k, v in (call_headers or {}).items()}
        self.assertIn("authorization", call_headers)
        self.assertTrue(str(call_headers["authorization"]).startswith("vapid "))


class TestNotificationTriggerFixes(unittest.IsolatedAsyncioTestCase):
    async def test_notify_master_agent_emits_alert_delegation_result(self) -> None:
        from bot.web import agent_reporting

        captured: list[dict] = []

        async def _fake_broadcast(payload: dict) -> None:
            captured.append(payload)

        fake_db = SimpleNamespace(
            get_room=lambda rid: {"id": rid, "title": "스킨케어 루틴", "parentAgentId": "__core__"},
            add_message=lambda **_kw: 4321,
        )
        with (
            mock.patch.object(agent_reporting, "chat_db", fake_db),
            mock.patch.object(agent_reporting, "broadcast_ws_json", _fake_broadcast),
            mock.patch.object(agent_reporting, "_get_mod_attr", side_effect=lambda name, default=None: _fake_broadcast if name == "broadcast_ws_json" else default),
            mock.patch("bot.master.master_tasks.claim_report", return_value=True),
            mock.patch("bot.master.master_tasks.get_task", return_value={"id": "mt-1", "originRoomId": "__core__"}),
            mock.patch("bot.master.master_memory.add_memory"),
            mock.patch("bot.web.bypass_summary.schedule_bypass_summary_update"),
            mock.patch.object(agent_reporting, "poke_master_supervisor"),
        ):
            await agent_reporting._notify_master_agent(
                room_id="room-sub-1",
                task_id="mt-1",
                result_text="아침 루틴 정리 완료",
                is_success=True,
            )

        self.assertTrue(captured)
        payload = captured[0]
        self.assertEqual(payload["type"], "result")
        self.assertEqual(payload["roomId"], "__core__")
        self.assertEqual(payload["turnType"], "delegation_result")
        self.assertEqual(payload["agentName"], "하위 에이전트")
        self.assertEqual(payload["subagentTitle"], "스킨케어 루틴")
        self.assertEqual(payload["notifyLevel"], "alert")
        self.assertFalse(payload["silentNotification"])

    def test_classify_turn_notification_for_delegation_and_direct_answer(self) -> None:
        from bot.web.orchestrator import classify_turn_notification

        turn_type, notify_level, is_silent, delegated = classify_turn_notification(
            "web",
            [{"kind": "tool"}],
            "세컨브레인 에이전트에서 확인 중입니다.",
            extract_fn=lambda *_args, **_kw: [{"roomId": "room-1", "title": "세컨브레인", "status": "running"}],
        )
        self.assertEqual(turn_type, "delegation_ack")
        self.assertEqual(notify_level, "silent")
        self.assertTrue(is_silent)
        self.assertEqual(len(delegated), 1)

        # 위임 실패(error)만 있는 경우 일반 알림(alert)으로 복원
        turn_type, notify_level, is_silent, _ = classify_turn_notification(
            "web",
            [{"kind": "tool"}],
            "하위 위임에 실패해 직접 안내합니다.",
            extract_fn=lambda *_args, **_kw: [{"roomId": "room-1", "title": "세컨브레인", "status": "error"}],
        )
        self.assertEqual(turn_type, "direct_answer")
        self.assertEqual(notify_level, "alert")
        self.assertFalse(is_silent)

        # 위임 없이 직접 응답
        turn_type, notify_level, is_silent, delegated = classify_turn_notification(
            "web",
            [],
            "오늘 일정은 없습니다.",
            extract_fn=lambda *_args, **_kw: [],
        )
        self.assertEqual(turn_type, "direct_answer")
        self.assertEqual(notify_level, "alert")
        self.assertFalse(is_silent)
        self.assertEqual(delegated, [])

        # 정기 스케줄 직접 응답
        turn_type, notify_level, is_silent, _ = classify_turn_notification(
            "schedule_trigger",
            [],
            "아침 브리핑입니다.",
            extract_fn=lambda *_args, **_kw: [],
        )
        self.assertEqual(turn_type, "schedule_report")
        self.assertEqual(notify_level, "alert")
        self.assertFalse(is_silent)

        # 내부 보고 턴
        turn_type, notify_level, is_silent, _ = classify_turn_notification(
            "task_report",
            [],
            "내부 보고",
            extract_fn=lambda *_args, **_kw: [{"roomId": "room-1", "status": "running"}],
        )
        self.assertEqual(turn_type, "internal_report")
        self.assertEqual(notify_level, "silent")
        self.assertTrue(is_silent)


if __name__ == "__main__":
    unittest.main()
