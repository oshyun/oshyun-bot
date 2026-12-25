import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import bot.master.master_memory as master_memory


class TestMasterMemoryExtensions(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._tmp_file = os.path.join(self._tmp_dir.name, "master_memory.json")
        self._patcher = patch("bot.master.master_memory.MASTER_MEMORY_FILE", self._tmp_file)
        self._patcher.start()
        master_memory.clear_memory("all")

    def tearDown(self):
        try:
            self._patcher.stop()
        except Exception:
            pass
        self._tmp_dir.cleanup()

    def test_rebalance_and_move_flow(self):
        # 1. 항목 추가
        s1 = master_memory.add_memory("첫번째 메모리 내용입니다.", title="첫번째", tier="hot")
        item1 = s1["addedItem"]
        self.assertIsNotNone(item1)
        self.assertEqual(item1["tier"], "hot")

        s2 = master_memory.add_memory("두번째 메모리 내용입니다.", title="두번째", tier="warm")
        item2 = s2["addedItem"]
        self.assertEqual(item2["tier"], "warm")

        # 2. 개별 항목 자유 이동 (hot -> freeze)
        moved_snap = master_memory.move_memory_item(item1["id"], "freeze")
        self.assertEqual(moved_snap["lastOperation"]["action"], "move")
        self.assertEqual(moved_snap["lastOperation"]["toTier"], "freeze")

        # freeze 계층에 이동되었는지 확인
        freeze_items = moved_snap["tiers"]["freeze"]["items"]
        self.assertTrue(any(it["id"] == item1["id"] for it in freeze_items))

        # 3. 개별 항목 자유 이동 (freeze -> hot 승격)
        promoted_snap = master_memory.move_memory_item(item1["id"], "hot")
        self.assertEqual(promoted_snap["lastOperation"]["toTier"], "hot")
        hot_items = promoted_snap["tiers"]["hot"]["items"]
        self.assertTrue(any(it["id"] == item1["id"] for it in hot_items))

        # 4. 상위 승격 (warm -> hot)
        prom_snap = master_memory.promote_tier("warm")
        self.assertEqual(prom_snap["lastOperation"]["action"], "promote")
        self.assertEqual(prom_snap["lastOperation"]["toTier"], "hot")

        # 5. 리밸런싱 실행
        reb_snap = master_memory.rebalance_memory()
        self.assertEqual(reb_snap["lastOperation"]["action"], "rebalance")

        # 6. 삭제 실행
        del_snap = master_memory.delete_memory_item(item1["id"])
        self.assertEqual(del_snap["lastOperation"]["action"], "delete")
        self.assertFalse(any(it["id"] == item1["id"] for it in del_snap["tiers"]["hot"]["items"]))

    def test_dispatch_summarization_strips_instructions_and_paths(self):
        long_prompt = (
            "현재 날짜(2026년 11월 16일) 기준으로 주요 증권사별 연금저축펀드(연저펀) 신규 입금/순입금 이벤트의 "
            "혜택 금액과 정확한 이벤트 기간을 웹 검색으로 조사해 주세요.\n"
            "[세부 지시]\n"
            "1. 먼저 볼트 내 `/Users/user/obsidian/oshyun/개인/금융/계좌.md` 를 확인하세요.\n"
            "2. 미래에셋, 삼성, 한국투자 증권 이벤트를 조사하세요.\n"
            "[원본 데이터 파일 경로]\n"
            "- /Users/user/repos/oshyun-bot/data/attached_files/1794792794_sample.jpg"
        )
        formatted = master_memory.format_dispatch_memory(
            action="spawn",
            room_title="연저펀 신규금액 이벤트 조사",
            room_id="room-1794798536167-97ca",
            task_id="mt-7d342cf2",
            message=long_prompt,
        )
        snap = master_memory.add_memory(
            formatted,
            title="연저펀 신규금액 이벤트 조사",
            kind="dispatch",
            room_id="room-1794798536167-97ca",
            task_id="mt-7d342cf2",
        )
        added = snap["addedItem"]
        self.assertLessEqual(len(added["text"]), master_memory.AUTO_SUMMARY_MAX_CHARS)
        self.assertEqual(added["roomId"], "room-1794798536167-97ca")
        self.assertEqual(added["taskId"], "mt-7d342cf2")
        self.assertNotIn("room-1794798536167-97ca", added["text"])
        self.assertIn("연금저축펀드", added["text"])
        self.assertNotIn("[세부 지시]", added["text"])
        self.assertNotIn("/Users/user/", added["text"])
        self.assertNotIn("현재 날짜(", added["text"])

    def test_notify_and_task_report_turn_merge_without_duplication(self):
        raw_result = (
            "✅ **2026년 5월 네이버페이 수입·지출 전체 내역(31일, 271건)** 교차 검증 및 "
            "실가계부 정산을 완료하여 볼트에 반영했습니다.\n\n"
            "### 📌 1. 1원 단위 교차 검증 결과\n"
            "- **원본 집계**: 수입 `+60,975,502원` / 지출 `-13,556,718원` / 합계 `+47,418,784원`\n"
            "- 반영 파일: [[개인/금융 💰/가계부/가계부 대시보드|가계부 대시보드.md]]"
        )
        notify_text = master_memory.format_notify_memory(
            status_label="성공",
            room_id="room-1794759775709-8b29",
            task_id="mt-f67f6443",
            result_text=raw_result,
        )
        snap1 = master_memory.add_memory(
            notify_text,
            title="보고: mt-f67f6443",
            kind="notify",
            room_id="room-1794759775709-8b29",
            task_id="mt-f67f6443",
        )
        item1 = snap1["addedItem"]
        self.assertLessEqual(len(item1["text"]), master_memory.AUTO_SUMMARY_MAX_CHARS)
        self.assertEqual(item1["taskId"], "mt-f67f6443")
        self.assertNotIn("mt-f67f6443", item1["text"])
        self.assertIn("+60,975,502원", item1["text"])
        self.assertNotIn("**", item1["text"])
        self.assertNotIn("###", item1["text"])

        # 이어서 _notify_master_agent 가 트리거한 task_report 턴이 들어와도 중복 적재 대신 병합되어야 함
        report_prompt = (
            "[하위 작업 완료 보고] [네이버페이 정산] 세션 작업 완료\n"
            "• 대상 방: 네이버페이 정산 (Room ID: room-1794759775709-8b29)\n"
            "• 작업 ID: mt-f67f6443 (상태: done)\n"
            "• 상태: 정상 완료 (원장 자동 검토 완료)\n"
            "• 하위 에이전트 응답 요약:\n2026년 5월 정산 완료\n\n"
            "※ 마스터 지침: 작업 원장은 자동 완료 처리되었으므로 별도 호출 없이 확인하세요."
        )
        master_reply = (
            "**2026년 5월 네이버페이 가계부 정산**(`mt-f67f6443`) 완료되었습니다.\n"
            "- 순수 생활 지출: `-4,120,000원` 확정 반영"
        )
        snap2 = master_memory.record_orchestrator_turn_memory(
            user_text=report_prompt,
            reply_text=master_reply,
            channel="task_report",
            task_id="mt-f67f6443",
        )
        self.assertIsNotNone(snap2)
        self.assertTrue(snap2["lastOperation"].get("merged"))
        self.assertEqual(snap2["tiers"]["hot"]["itemCount"], 1)
        merged_txt = snap2["tiers"]["hot"]["items"][0]["text"]
        self.assertLessEqual(len(merged_txt), master_memory.AUTO_SUMMARY_MAX_CHARS)
        self.assertEqual(snap2["tiers"]["hot"]["items"][0]["taskId"], "mt-f67f6443")
        self.assertNotIn("mt-f67f6443", merged_txt)
        self.assertNotIn("하위 작업 완료 보고", merged_txt)
        self.assertNotIn("※ 마스터 지침", merged_txt)

    def test_turn_ui_paste_cleanup_and_delegation_merge(self):
        # 1. UI 복붙 노이즈 제거
        ui_query = (
            "15일 포인트 보정해 현재 11월 날짜 선택하기 이전 달 보기다음 달 보기 "
            "전체내역 NPay결제내역만 보기 결제수단 선택 전체 카드 계좌 네이버페이포인트"
        )
        cleaned_q = master_memory.summarize_user_query(ui_query)
        self.assertEqual(cleaned_q, "15일 포인트 보정해 (11월)")

        # 2. 직전 dispatch 와 동일 방 단순 위임 응답 병합
        master_memory.add_memory(
            "[위임:send|room-1794759775709-8b29|mt-93c1530c] 11월 15일 포인트 보정",
            title="네이버페이 정산",
            kind="dispatch",
            room_id="room-1794759775709-8b29",
            task_id="mt-93c1530c",
        )
        delegation_reply = (
            "하위 에이전트(**네이버페이 정산**, `room-1794759775709-8b29`)에게 "
            "**2026년 11월 15일 포인트 보정** 작업을 비동기로 위임했습니다.\n"
            "### 📌 위임 내용\n- 하나머니 상계 반영"
        )
        snap = master_memory.record_orchestrator_turn_memory(
            user_text=ui_query,
            reply_text=delegation_reply,
            channel="web",
        )
        self.assertIsNotNone(snap)
        self.assertTrue(snap["lastOperation"].get("merged"))
        self.assertEqual(snap["tiers"]["hot"]["itemCount"], 1)
        self.assertIn("15일 포인트 보정해", snap["tiers"]["hot"]["items"][0]["text"])

        # 3. 정기 점검의 단순 이상 없음 응답은 노이즈 적재를 생략
        patrol_res = master_memory.record_orchestrator_turn_memory(
            user_text="[마스터 에이전트 정기 점검 — 2026-11-16]\n■ 조치 지침\n1. 확인...",
            reply_text="이상 없음 (모든 작업 정상).",
            channel="master_patrol",
        )
        self.assertIsNone(patrol_res)

    def test_task_event_collapses_repeated_garbage_and_preserves_reason(self):
        ev_text = master_memory.format_task_event_memory(
            event_type="FAILED",
            verdict="FAIL",
            task_id="task_98a7f6",
            summary="S" * 240,
            missing_reason="필수 산출물 누락",
        )
        self.assertLessEqual(len(ev_text), master_memory.AUTO_SUMMARY_MAX_CHARS)
        self.assertIn("task_98a7f6", ev_text)
        self.assertIn("S×240", ev_text)
        self.assertIn("필수 산출물 누락", ev_text)

    def test_v1_legacy_migration_and_compact_memory(self):
        legacy_payload = {
            "version": 1,
            "tiers": {
                "hot": [
                    {
                        "id": "mm-1",
                        "tier": "hot",
                        "kind": "dispatch",
                        "title": "네이버페이 정산",
                        "text": "[디스패치:spawn] 네이버페이 정산 (room-1794759775709-8b29) — "
                                "9월·11월 내역 분석. [세부 지시] 1. /Users/user/repos/oshyun-bot/data/a.txt 읽기 " + ("상세내용 " * 40),
                        "chars": 400,
                        "roomId": "room-1794759775709-8b29",
                        "taskId": "mt-1111aaaa",
                        "createdAt": 1000.0,
                        "updatedAt": 1000.0,
                    },
                    {
                        "id": "mm-2",
                        "tier": "hot",
                        "kind": "notify",
                        "title": "보고: mt-1111aaaa",
                        "text": "[성공 보고 · room-1794759775709-8b29] ✅ **9월 정산(269건)** 완료 · 수입 `+11,275,499원` / 지출 `-4,756,121원` " + ("부가설명 " * 30),
                        "chars": 300,
                        "roomId": "room-1794759775709-8b29",
                        "taskId": "mt-1111aaaa",
                        "createdAt": 1010.0,
                        "updatedAt": 1010.0,
                    },
                    {
                        "id": "mm-3",
                        "tier": "hot",
                        "kind": "turn",
                        "title": "[하위 작업 완료 보고] [네이버페이 정산",
                        "text": "Q: [하위 작업 완료 보고] [네이버페이 정산] 세션 작업 완료 • 대상 방: 네이버페이 정산 (Room ID: room-1794759775709-8b29) • 작업 ID: mt-1111aaaa → A: **9월 정산 완료**(`mt-1111aaaa`) · 실수지 `+6,519,378원` 확정",
                        "chars": 240,
                        "roomId": "__core__",
                        "taskId": "",
                        "createdAt": 1020.0,
                        "updatedAt": 1020.0,
                    },
                ],
                "warm": [],
                "cold": [],
                "freeze": [],
            },
            "limits": {
                "hot": {"maxChars": 1500, "maxItems": 8, "itemMaxChars": 400},
                "warm": {"maxChars": 3000, "maxItems": 16, "itemMaxChars": 300},
                "cold": {"maxChars": 6000, "maxItems": 32, "itemMaxChars": 220},
                "freeze": {"maxChars": 15000, "maxItems": 100, "itemMaxChars": 180},
            },
            "stats": {"totalAdded": 3, "cascadeCount": 0, "droppedCount": 0},
        }
        with open(self._tmp_file, "w", encoding="utf-8") as f:
            json.dump(legacy_payload, f, ensure_ascii=False)

        snap = master_memory.get_memory_snapshot()
        self.assertEqual(snap["version"], 6)
        # 동일 taskId 의 dispatch + notify + task_report turn 3건이 1건으로 통합되고 주제는 dispatch 주제를 상속해야 함
        self.assertEqual(snap["tiers"]["hot"]["itemCount"], 1)
        self.assertLess(snap["tiers"]["hot"]["charCount"], 200)
        self.assertEqual(snap["limits"]["hot"]["itemMaxChars"], 220)
        it = snap["tiers"]["hot"]["items"][0]
        self.assertEqual(it.get("topic"), "네이버페이 정산")
        self.assertNotIn("title", it)
        self.assertLessEqual(len(it["text"]), master_memory.AUTO_SUMMARY_MAX_CHARS)
        self.assertNotIn("[세부 지시]", it["text"])
        self.assertNotIn("하위 작업 완료 보고", it["text"])

        compact_snap = master_memory.compact_memory()
        self.assertEqual(compact_snap["lastOperation"]["action"], "compact")
        self.assertEqual(compact_snap["tiers"]["hot"]["itemCount"], 1)

    def test_v3_table_boilerplate_cleanup_and_dispatch_notify_folding(self):
        # 1. 마크다운 표와 상투적 AGENTS.md 서론 제거 검증
        noisy_report = (
            "oshyun-bot 리포지토리의 AGENTS.md 워크트리 규칙에 따라 작업을 완료하고 웹 서버에 성공적으로 반영했습니다.\n"
            "### 발생 상황 요약\n"
            "| 항목 | 상세 내용 |\n"
            "| :--- | :--- |\n"
            "| 발생 대화방 | 웹 앱 폰트 사이즈 |\n"
            "| 원인 | cleanup_duplicate_rooms() 세션 ID 비교 누락 |\n"
            "- 단위 테스트: 294/294 passed"
        )
        notify_text = master_memory.format_notify_memory(
            status_label="성공",
            room_id="room-1794886018671-5926",
            task_id="mt-3fe68cbb",
            result_text=noisy_report,
        )
        self.assertNotIn(":---", notify_text)
        self.assertNotIn("항목 | 상세 내용", notify_text)
        self.assertNotIn("AGENTS.md 워크트리 규칙에 따라", notify_text)
        self.assertIn("cleanup_duplicate_rooms()", notify_text)

        # 2. dispatch -> notify 도착 시 동일 taskId 의 dispatch 를 흡수·병합하고 제목 상속
        long_dispatch = (
            "방금 턴이 빈 응답으로 종료되었습니다. 다시 한 번 네이버페이 가계부 정산 내역 동기화를 진행해 주세요: "
            "oshyun-bot 리포지토리(oshyun-bot)의 AGENTS.md 워크트리 규칙을 준수하여, "
            "다음 작업을 수행하세요: 1) 볼트 반영 2) 합계 대조"
        )
        disp_text = master_memory.format_dispatch_memory(
            action="send",
            room_title="네이버페이 가계부 정산 동기화",
            room_id="room-1794886018671-5926",
            task_id="mt-b93c5034",
            message=long_dispatch,
        )
        self.assertNotIn("방금 턴이 빈 응답으로 종료되었습니다", disp_text)
        self.assertNotIn("AGENTS.md 워크트리 규칙", disp_text)
        self.assertIn("네이버페이 가계부 정산", disp_text)

        master_memory.add_memory(
            disp_text,
            title="네이버페이 가계부 정산 동기화",
            kind="dispatch",
            room_id="room-1794886018671-5926",
            task_id="mt-b93c5034",
        )
        # inline room_id 없이 위임한 응답도 직전 dispatch 와 병합되어야 함
        turn_snap = master_memory.record_orchestrator_turn_memory(
            user_text="가계부 정산 마저 처리해줘",
            reply_text="네이버페이 가계부 정산 작업을 하위 에이전트에게 위임했습니다.",
            channel="web",
        )
        self.assertIsNotNone(turn_snap)
        self.assertTrue(turn_snap["lastOperation"].get("merged"))
        self.assertEqual(turn_snap["tiers"]["hot"]["itemCount"], 1)

        # 완료 notify 가 도착하면 dispatch 항목을 대체·통합하여 1건으로 유지하고 제목을 상속해야 함
        snap_done = master_memory.add_memory(
            master_memory.format_notify_memory(
                status_label="성공",
                room_id="room-1794886018671-5926",
                task_id="mt-b93c5034",
                result_text="첨부해주신 스크린샷과 로그를 정밀 분석한 결과입니다.\n- 11월 가계부 지출 합계 1,250,000원 볼트 동기화 완료",
            ),
            title="보고: mt-b93c5034",
            kind="notify",
            room_id="room-1794886018671-5926",
            task_id="mt-b93c5034",
        )
        self.assertEqual(snap_done["tiers"]["hot"]["itemCount"], 1)
        folded = snap_done["tiers"]["hot"]["items"][0]
        self.assertEqual(folded.get("topic"), "네이버페이 가계부 정산 동기화")
        self.assertNotIn("title", folded)
        self.assertIn("1,250,000원", folded["text"])
        self.assertNotIn("정밀 분석한 결과입니다", folded["text"])

    def test_compact_prompt_context_strips_noise_and_duplicates(self):
        """프롬프트 주입 시 ID 태그 축약, Q/title 중복 제거, 제안형 꼬리 질문 필터링을 검증한다."""
        master_memory.add_memory(
            "[보고:성공|room-1794971854263-5dd5|mt-a85416de] 서버 재시작: ./scripts/restart.sh web 실행 완료 · 299개 단위 테스트 통과 후 main 병합",
            title="웹 UI 폰트 크기 슬라이더 개편 및 실시간 반영",
            kind="notify",
            summarize=False,
        )
        master_memory.add_memory(
            "Q: 토큰버닝탭이 왜필요한지 모르겠어 → A: [스케줄], [토큰 버닝] 탭 전환 UI 삭제 · 현재 잔여 쿼터(%) 뱃지 표시 · 원하시면 불필요한 '토큰 버닝' 서브탭을 즉시 제거해 드릴까요?",
            title="토큰버닝탭이 왜필요한지 모르겠어",
            kind="turn",
            summarize=False,
        )
        turn_snap = master_memory.record_orchestrator_turn_memory(
            user_text="🎨 1. 이번 달 카드 혜택 어떻게 됐어?",
            reply_text="신한카드 이번 달 할인 한도 15,000원 확인 완료되었습니다. 필요하시면 추가 점검도 진행할까요?",
            channel="web",
        )
        self.assertIsNotNone(turn_snap)
        added_turn = turn_snap["addedItem"]
        self.assertNotIn("🎨", added_turn.get("topic", ""))

        ctx = master_memory.build_memory_prompt_context()
        self.assertIn("[사실/웹 UI 폰트 크기 슬라이더 개편", ctx)
        self.assertNotIn("room-1794971854263-5dd5", ctx)
        self.assertNotIn("mt-a85416de", ctx)
        self.assertNotIn("Q: 토큰버닝탭이", ctx)
        self.assertNotIn("Q: 1. 이번 달 카드 혜택", ctx)
        self.assertNotIn("즉시 제거해 드릴까요", ctx)
        self.assertNotIn("진행할까요", ctx)

    def test_delta_prompt_context_injects_only_changes_per_session(self):
        """동일 세션에서는 변경분이 있을 때만 HOT 변경분만 주입하고 변경이 없으면 빈 문자열을 반환하는지 검증."""
        master_memory.add_memory("초기 HOT 기억 1", title="초기항목1")
        master_memory.add_memory("초기 WARM 기억", title="워밍업", tier="warm")

        # 1. 새 세션은 전체 컨텍스트 주입
        ctx_first = master_memory.build_memory_prompt_context(session_key="sess-alpha")
        self.assertIn("HOT (핵심 활성 기억)", ctx_first)
        self.assertIn("초기항목1", ctx_first)
        self.assertIn("워밍업", ctx_first)

        # 2. 체크포인트 커밋 후 변경이 없으면 빈 문자열
        master_memory.commit_memory_prompt_checkpoint("sess-alpha")
        ctx_no_change = master_memory.build_memory_prompt_context(session_key="sess-alpha")
        self.assertEqual(ctx_no_change, "")

        # 3. HOT에 새 기억이 추가되면 해당 변경분만 주입 (기존 항목 및 WARM 제외)
        master_memory.add_memory("새로운 하위 작업 완료 보고", title="신규보고")
        ctx_delta = master_memory.build_memory_prompt_context(session_key="sess-alpha")
        self.assertIn("HOT 변경분", ctx_delta)
        self.assertIn("신규보고", ctx_delta)
        self.assertNotIn("초기항목1", ctx_delta)
        self.assertNotIn("워밍업", ctx_delta)

        # 4. 다른 세션은 체크포인트가 없으므로 전체 컨텍스트 주입
        ctx_other = master_memory.build_memory_prompt_context(session_key="sess-beta")
        self.assertIn("HOT (핵심 활성 기억)", ctx_other)
        self.assertIn("초기항목1", ctx_other)
        self.assertIn("신규보고", ctx_other)

    def test_flash_low_async_llm_refine_updates_memory_item(self):
        """flash low 경량 LLM 백그라운드 요약이 완료되면 해당 항목의 본문이 깔끔한 1문장으로 갱신되는지 검증."""
        import asyncio
        from types import SimpleNamespace

        snap = master_memory.add_memory(
            "[보고:성공|room-1794846261696-f7fa|mt-3b2623e2] 장황한 원문 보고입니다. " + ("세부 내역 " * 12),
            title="택시비 할인카드 확인",
            kind="notify",
            summarize=True,
        )
        item_id = snap["addedItem"]["id"]
        existing_text = snap["addedItem"]["text"]

        async def fake_run_agy_cli(prompt, timeout_sec=20, extra_args=None, cwd=None, env=None):
            self.assertIn("gemini-helium", extra_args)
            self.assertIn("low", extra_args)
            return SimpleNamespace(
                exit_status="NORMAL",
                return_code=0,
                stdout="택시 10% 할인 카드 2종 보유 확인 및 비교 완료",
                stderr="",
            )

        with patch("bot.engine.agy_wrapper.run_agy_cli", side_effect=fake_run_agy_cli):
            asyncio.run(
                master_memory._refine_memory_item_bg(
                    item_id,
                    "장황한 원문 보고입니다. " + ("세부 내역 " * 12),
                    kind="notify",
                    title="택시비 할인카드 확인",
                    existing_text=existing_text,
                )
            )

        updated_snap = master_memory.get_memory_snapshot(tier="hot")
        updated_item = next(it for it in updated_snap["tiers"]["hot"]["items"] if it["id"] == item_id)
        self.assertTrue(updated_item.get("llmSummarized"))
        self.assertIn("택시 10% 할인 카드 2종 보유 확인 및 비교 완료", updated_item["text"])

    def test_rebalance_memory_with_llm_summarizes_promotes_and_demotes(self):
        """rebalance_memory_with_llm 호출 시 LLM 요약과 함께 적정 계층 승격/강등이 적용되는지 검증."""
        import asyncio
        import json
        from types import SimpleNamespace

        s_hot_done = master_memory.add_memory(
            "Q: 옛날 날씨 어땠어 → A: 어제는 맑았습니다. " + ("부가설명 " * 10),
            title="옛날 날씨",
            kind="turn",
            tier="hot",
            summarize=False,
        )
        id_hot_done = s_hot_done["addedItem"]["id"]

        s_warm_active = master_memory.add_memory(
            "[보고:성공|room-1794846261696-f7fa|mt-3b2623e2] 현재 진행 중인 미완결 버그 수정 작업 및 후속 검증 필요",
            title="미완결 버그 수정",
            kind="notify",
            tier="warm",
            summarize=False,
        )
        id_warm_active = s_warm_active["addedItem"]["id"]

        async def fake_run_agy_cli(prompt, timeout_sec=30, extra_args=None, cwd=None, env=None):
            self.assertIn("gemini-helium", extra_args)
            self.assertIn("low", extra_args)
            payload = [
                {
                    "id": id_hot_done,
                    "tier": "cold",
                    "summary": "어제 날씨 맑음 확인(일회성 조회)",
                },
                {
                    "id": id_warm_active,
                    "tier": "hot",
                    "summary": "미완결 버그 수정 진행 중 및 후속 검증 필요",
                },
            ]
            return SimpleNamespace(
                exit_status="NORMAL",
                return_code=0,
                stdout=json.dumps(payload, ensure_ascii=False),
                stderr="",
            )

        with patch.object(master_memory, "LLM_SUMMARY_ENABLED", True), \
             patch("bot.engine.agy_wrapper.run_agy_cli", side_effect=fake_run_agy_cli):
            snap = asyncio.run(master_memory.rebalance_memory_with_llm())

        op = snap["lastOperation"]
        self.assertEqual(op["summarized"], 2)
        self.assertEqual(op["promoted"], 1)
        self.assertEqual(op["demoted"], 1)

        hot_ids = {it["id"]: it for it in snap["tiers"]["hot"]["items"]}
        cold_ids = {it["id"]: it for it in snap["tiers"]["cold"]["items"]}
        self.assertIn(id_warm_active, hot_ids)
        self.assertIn(id_hot_done, cold_ids)
        self.assertIn("미완결 버그 수정 진행 중 및 후속 검증 필요", hot_ids[id_warm_active]["text"])
        self.assertIn("어제 날씨 맑음 확인", cold_ids[id_hot_done]["text"])

    def test_apply_memory_batch_deletes_updates_and_moves(self):
        """apply_memory_batch로 delete, update(요약+이동), move를 일괄 원자적 적용하는지 검증."""
        s1 = master_memory.add_memory("무가치한 일회성 인사", title="인사", tier="hot")
        s2 = master_memory.add_memory("장황한 완료 보고 원문", title="보고", tier="warm")
        s3 = master_memory.add_memory("과거 종결 작업", title="종결", tier="hot")
        id1 = s1["addedItem"]["id"]
        id2 = s2["addedItem"]["id"]
        id3 = s3["addedItem"]["id"]

        snap = master_memory.apply_memory_batch([
            {"action": "delete", "id": id1},
            {"action": "update", "id": id2, "text": "[성공] 핵심 1문장 요약", "tier": "hot"},
            {"action": "move", "id": id3, "tier": "cold"},
        ])

        op = snap["lastOperation"]
        self.assertEqual(op["deleted"], 1)
        self.assertEqual(op["updated"], 1)
        self.assertEqual(op["moved"], 2)

        hot_ids = {it["id"]: it for it in snap["tiers"]["hot"]["items"]}
        cold_ids = {it["id"]: it for it in snap["tiers"]["cold"]["items"]}
        self.assertNotIn(id1, hot_ids)
        self.assertIn(id2, hot_ids)
        self.assertEqual(hot_ids[id2]["text"], "[성공] 핵심 1문장 요약")
        self.assertTrue(hot_ids[id2].get("llmSummarized"))
        self.assertIn(id3, cold_ids)

    def test_internal_dev_noise_filtered_on_ingest_and_rebalance(self):
        """내부 개발/버그픽스/테스트/스케줄 패스 잡음은 자동 적재 시 배제되고 rebalance 시 일괄 삭제되는지 검증."""
        # 1. 자동 적재 시 내부 개발 잡음은 스킵되어야 함
        skip1 = master_memory.add_memory(
            "[성공] index.html renderInline(str) 토큰 보호 단계 추가로 span 태그 렌더링 실패 버그 수정 완료.",
            title="웹 UI span 태그 렌더링 실패 버그 수정",
            kind="notify",
            summarize=True,
        )
        self.assertIsNone(skip1["addedItem"])
        self.assertEqual(skip1["lastOperation"]["action"], "skip")

        skip2 = master_memory.record_orchestrator_turn_memory(
            user_text="[정기 스케줄 실행 요청]\n- 설명: 자동 토큰 버닝",
            reply_text="주간 리셋까지 161시간 남아 발동 기준(6시간 미만) 미달로 자동 토큰 버닝을 패스하고 대기 상태를 유지함.",
            channel="schedule_trigger",
        )
        self.assertIsNone(skip2)

        # 2. 가치 있는 기억(사용자 규칙, 볼트 지식/가계부/차량)은 정상 저장되어야 함
        keep1 = master_memory.add_memory(
            "내부 개발 변경사항 메모리는 영구 삭제하고, 도구 남발을 지양하며 내장 단일 명령어로 간결히 완결하도록 작업 방식을 개선함.",
            title="[규칙] 메모리 관리 원칙",
            kind="turn",
            summarize=True,
        )
        self.assertIsNotNone(keep1["addedItem"])

        keep2 = master_memory.add_memory(
            "[성공] 하나손해보험 자동차보험 상세 계약 정보 및 차량 고정지출 볼트 동기화 완료.",
            title="자동차보험 관리",
            kind="notify",
            summarize=True,
        )
        self.assertIsNotNone(keep2["addedItem"])

        # 3. 이미 디스크에 수동/과거 경로로 들어와 있던 내부 개발 잡음은 rebalance_memory()에서 일괄 삭제되어야 함
        master_memory.add_memory(
            "[성공] 서버 동기화 시 도구 호출 유실 버그 수정 (test_preserve_active_steps 통과).",
            title="버그 수정",
            kind="note",
            tier="warm",
            summarize=False,
        )
        master_memory.add_memory(
            "4계층 메모리 리밸런싱으로 중복·실패 턴 58건을 삭제하고 32건을 재배치 완료함.",
            title="리밸런싱 완료",
            kind="note",
            tier="cold",
            summarize=False,
        )

        reb = master_memory.rebalance_memory()
        self.assertGreaterEqual(reb["lastOperation"]["purged"], 2)
        all_texts = [
            it["text"]
            for t in master_memory.TIERS
            for it in reb["tiers"][t]["items"]
        ]
        self.assertTrue(any("자동차보험" in txt for txt in all_texts))
        self.assertTrue(any("작업 방식" in txt for txt in all_texts))
        self.assertFalse(any("test_preserve_active_steps" in txt for txt in all_texts))
        self.assertFalse(any("58건을 삭제하고" in txt for txt in all_texts))

    def test_rebalance_memory_with_llm_deletes_noise_and_keeps_valuable(self):
        """rebalance_memory_with_llm 호출 시 LLM이 delete로 판정한 잡음을 제거하고 purged 건수를 반환하는지 검증."""
        import asyncio
        from types import SimpleNamespace

        s_noise = master_memory.add_memory(
            "세션 제목 자동 갱신 로직 검증",
            title="제목 로직",
            kind="note",
            tier="hot",
            summarize=False,
        )
        id_noise = s_noise["addedItem"]["id"]

        s_keep = master_memory.add_memory(
            "11월 네이버페이 가계부 지출 합계 1,420,000원 확정",
            title="11월 가계부",
            kind="note",
            tier="warm",
            summarize=False,
        )
        id_keep = s_keep["addedItem"]["id"]

        async def fake_run_agy_cli(prompt, timeout_sec=30, extra_args=None, cwd=None, env=None):
            payload = [
                {"id": id_noise, "tier": "delete", "summary": ""},
                {"id": id_keep, "tier": "hot", "summary": "11월 네이버페이 지출 1,420,000원 확정"},
            ]
            return SimpleNamespace(
                exit_status="NORMAL",
                return_code=0,
                stdout=json.dumps(payload, ensure_ascii=False),
                stderr="",
            )

        with patch.object(master_memory, "LLM_SUMMARY_ENABLED", True), \
             patch("bot.engine.agy_wrapper.run_agy_cli", side_effect=fake_run_agy_cli):
            snap = asyncio.run(master_memory.rebalance_memory_with_llm())

        op = snap["lastOperation"]
        self.assertEqual(op["purged"], 1)
        self.assertEqual(op["promoted"], 1)
        all_ids = {it["id"] for t in master_memory.TIERS for it in snap["tiers"][t]["items"]}
        self.assertNotIn(id_noise, all_ids)
        self.assertIn(id_keep, all_ids)

    def test_hot_memory_status_lifecycle_and_natural_delegation_dedup(self):
        """자연어 위임 응답 중복 차단, 상태 태그([진행중]->[완료]/[실패]) 전환, 단순 잡담 필터링을 검증."""
        # 1. 단순 잡담 발화는 HOT에 적재하지 않음
        trivial = master_memory.record_orchestrator_turn_memory(
            user_text="고마워!",
            reply_text="네, 언제든 말씀하세요.",
            channel="web",
        )
        self.assertIsNone(trivial)

        # 2. dispatch 등록 시 [진행중] 상태 부여
        disp_text = master_memory.format_dispatch_memory(
            action="send",
            room_title="2026년 12월 카드테크 전략 보고",
            room_id="room-1796459441574-2127",
            task_id="mt-430c26b6",
            message="이번 달 주력 카드 전략을 정리해 주세요.",
        )
        self.assertTrue(disp_text.startswith("[진행중|"))
        master_memory.add_memory(
            disp_text,
            title="2026년 12월 카드테크 전략 보고",
            kind="dispatch",
            room_id="room-1796459441574-2127",
            task_id="mt-430c26b6",
        )

        # 3. 자연어 위임 응답('하위 작업을 기존 작업방에 이어서 시작함')이 와도 고아 turn 대신 dispatch에 병합
        turn_snap = master_memory.record_orchestrator_turn_memory(
            user_text="이번달 카드테크 전략",
            reply_text="2026년 12월 카드테크 전략 보고 하위 작업을 기존 카드테크 작업방에 이어서 시작했으며 완료 시 결과가 연결된다.",
            channel="web",
            delegated_rooms=[{"roomId": "room-1796459441574-2127", "title": "2026년 12월 카드테크 전략 보고", "status": "running"}],
        )
        self.assertIsNotNone(turn_snap)
        self.assertTrue(turn_snap["lastOperation"].get("merged"))
        self.assertEqual(turn_snap["tiers"]["hot"]["itemCount"], 1)
        self.assertEqual(turn_snap["tiers"]["hot"]["items"][0]["status"], "진행중")

        ctx_running = master_memory.build_memory_prompt_context()
        self.assertIn("(진행중)", ctx_running)

        # 4. 완료 보고가 오면 [진행중] dispatch를 [완료]로 대체하고 원 작업 제목/목표를 보존
        done_notify = master_memory.format_notify_memory(
            status_label="성공",
            room_id="room-1796459441574-2127",
            task_id="mt-430c26b6",
            result_text="우리 카드의정석2 SUPER(2.0% 무실적)를 주력 설정함.",
        )
        self.assertTrue(done_notify.startswith("[완료|"))
        snap_done = master_memory.add_memory(
            done_notify,
            title="보고: mt-430c26b6",
            kind="notify",
            room_id="room-1796459441574-2127",
            task_id="mt-430c26b6",
        )
        self.assertEqual(snap_done["tiers"]["hot"]["itemCount"], 1)
        done_item = snap_done["tiers"]["hot"]["items"][0]
        self.assertEqual(done_item["status"], "완료")
        self.assertEqual(done_item.get("topic"), "2026년 12월 카드테크 전략 보고")
        self.assertNotIn("title", done_item)

        ctx_done = master_memory.build_memory_prompt_context()
        self.assertIn("2026년 12월 카드테크 전략 보고", ctx_done)
        self.assertNotIn("(진행중)", ctx_done)

    def test_hot_pins_in_progress_tasks_and_reconciles_with_master_tasks(self):
        """HOT 초과 시 [진행중] 작업은 우선 보존되고, master_tasks 원장 완료/실패 시 자동 갱신되는지 검증."""
        # 1. [진행중] 작업 1건을 먼저 HOT에 추가
        disp = master_memory.format_dispatch_memory(
            action="spawn",
            room_title="장기 분석 작업",
            room_id="room-1796485030961-7ce1",
            task_id="mt-9999aaaa",
            message="DB 스키마 응답 시간 분석",
        )
        master_memory.add_memory(
            disp,
            title="장기 분석 작업",
            kind="dispatch",
            room_id="room-1796485030961-7ce1",
            task_id="mt-9999aaaa",
        )
        # 2. 이후 8건의 일반 완료/노트 항목을 추가해 HOT(maxItems=8) 초과 유발
        for i in range(8):
            master_memory.add_memory(f"완료된 일반 노트 항목 {i} 결과 100원", title=f"일반{i}", kind="note")

        snap = master_memory.get_memory_snapshot(tier="hot")
        hot_tids = [it.get("taskId") for it in snap["tiers"]["hot"]["items"]]
        self.assertIn("mt-9999aaaa", hot_tids)

        # 3. master_tasks 원장에서 실패(failed)로 전환된 경우 build_memory_prompt_context 시 [실패]로 자동 동기화
        fake_task = {
            "taskId": "mt-9999aaaa",
            "roomId": "room-1796485030961-7ce1",
            "status": "failed",
            "error": "실행 타임아웃",
        }
        with patch("bot.master.master_tasks.get_task", return_value=fake_task):
            ctx = master_memory.build_memory_prompt_context()

        self.assertIn("(실패)", ctx)
        self.assertIn("실행 타임아웃", ctx)
        after_snap = master_memory.get_memory_snapshot(tier="hot")
        target = next(it for it in after_snap["tiers"]["hot"]["items"] if it.get("taskId") == "mt-9999aaaa")
        self.assertEqual(target["status"], "실패")
        self.assertEqual(target["kind"], "notify")

    def test_pure_delegation_status_replies_dropped_and_compound_preserved(self):
        """'~에이전트에서 확인/검토/진행 중입니다' 1줄 위임 안내는 차단하고, 실질 분석·질문이 있으면 보존한다."""
        for u, r in (
            ("ui ux 모바일웹 전반적으로 검토해", "봇개발 에이전트에서 확인 및 검토 중입니다."),
            ("레티날말고 다른거해줘 토너발랐어", "스킨케어 에이전트에서 확인 중입니다."),
            ("30분전에 턱걸이 5개함", "세컨브레인 에이전트에서 운동 기록을 추가 중입니다."),
        ):
            res = master_memory.record_orchestrator_turn_memory(user_text=u, reply_text=r, channel="web")
            self.assertIsNone(res, f"순수 위임 안내는 적재되지 않아야 함: {r}")

        sched_res = master_memory.record_orchestrator_turn_memory(
            user_text="[정기 스케줄 실행 요청]\n- 설명: 매일 오전 5:00 — 문서 고도화(드리밍)",
            reply_text="매일 오전 5시 스케줄에 따라 세컨브레인 에이전트에서 문서 고도화(드리밍) 작업을 진행 중이다.",
            channel="schedule_trigger",
        )
        self.assertIsNone(sched_res)

        # 복합 응답(실질 원인 분석 포함) 또는 사용자 질문(?) 포함 응답은 보존
        compound_res = master_memory.record_orchestrator_turn_memory(
            user_text="클러스터링 원인 확인",
            reply_text="원인은 cleanup_duplicate_rooms()의 세션 ID 비교 누락이며, 봇개발 에이전트에서 수정을 진행 중입니다.",
            channel="web",
        )
        self.assertIsNotNone(compound_res)
        self.assertIn("cleanup_duplicate_rooms()", compound_res["addedItem"]["text"])

        question_res = master_memory.record_orchestrator_turn_memory(
            user_text="저녁 스킨케어 조율",
            reply_text="스킨케어 에이전트에서 확인 중입니다. 레티날 대신 바쿠치올로 변경하시겠어요?",
            channel="web",
        )
        self.assertIsNotNone(question_res)
        self.assertIn("바쿠치올", question_res["addedItem"]["text"])

        # 기존 디스크에 이미 남아 있던 오염 turn 항목도 compact/rebalance 시 일괄 정화
        master_memory.add_memory(
            "Q: 메모리 개선 필요 → A: 봇개발 에이전트에서 확인 및 개선 중입니다.",
            title="메모리 개선",
            kind="turn",
            summarize=False,
            filter_noise=False,
        )
        master_memory.add_memory(
            "[스케줄:문서 고도화] 세컨브레인 에이전트가 매일 오전 8시 수신 메일 사전 정리 작업을 진행 중이다.",
            title="스케줄: 수신 메일",
            kind="turn",
            tier="warm",
            summarize=False,
            filter_noise=False,
        )
        master_memory.add_memory(
            "Q: 아침 스킨케어 루틴 알려줘 → A: 완료",
            title="아침 스킨케어",
            kind="turn",
            tier="warm",
            summarize=False,
            filter_noise=False,
        )

        reb = master_memory.rebalance_memory()
        self.assertGreaterEqual(reb["lastOperation"]["purged"], 3)
        all_texts = [it["text"] for t in master_memory.TIERS for it in reb["tiers"][t]["items"]]
        self.assertFalse(any("확인 및 개선 중입니다" in txt for txt in all_texts))
        self.assertFalse(any("작업을 진행 중이다" in txt for txt in all_texts))
        self.assertFalse(any("→ A: 완료" in txt for txt in all_texts))

    def test_duplicate_dispatch_upserts_and_reconciles_zombies_across_tiers(self):
        """동일 작업 반복 dispatch는 1건으로 합쳐지고, lost/cancelled/orphan 좀비는 전 계층에서 정리된다."""
        for idx, tid in enumerate(("mt-aaa11111", "mt-bbb22222", "mt-ccc33333")):
            disp = master_memory.format_dispatch_memory(
                action="spawn",
                room_title="화장품 에이전트",
                room_id="__custom_ebb5f245__",
                task_id=tid,
                message="오늘 저녁 스킨케어 루틴 조율해줘",
            )
            master_memory.add_memory(
                disp,
                title="화장품 에이전트",
                kind="dispatch",
                room_id="__custom_ebb5f245__",
                task_id=tid,
            )

        snap = master_memory.get_memory_snapshot(tier="hot")
        self.assertEqual(snap["tiers"]["hot"]["itemCount"], 1)
        self.assertEqual(snap["tiers"]["hot"]["items"][0]["taskId"], "mt-ccc33333")

        # WARM 티어에 cancelled, 오래된 lost, 고아(6시간 초과) dispatch가 있는 경우 자동 정리 검증
        now_ts = master_memory._now()
        with master_memory._lock:
            data = master_memory._load_unlocked("master")
            data["tiers"]["warm"].extend([
                {
                    "id": "mm-canc1",
                    "tier": "warm",
                    "kind": "dispatch",
                    "status": "진행중",
                    "title": "합주 PDF",
                    "text": "[진행중|room-1|mt-canc1111] PDF 변환",
                    "chars": 32,
                    "roomId": "room-1",
                    "taskId": "mt-canc1111",
                    "createdAt": now_ts - 100,
                    "updatedAt": now_ts - 100,
                },
                {
                    "id": "mm-lost1",
                    "tier": "warm",
                    "kind": "dispatch",
                    "status": "진행중",
                    "title": "오래된 유실",
                    "text": "[진행중|room-2|mt-lost1111] 오래된 작업",
                    "chars": 34,
                    "roomId": "room-2",
                    "taskId": "mt-lost1111",
                    "createdAt": now_ts - 7200,
                    "updatedAt": now_ts - 7200,
                },
                {
                    "id": "mm-orph1",
                    "tier": "warm",
                    "kind": "dispatch",
                    "status": "진행중",
                    "title": "고아 작업",
                    "text": "[진행중|room-3|mt-orph1111] 원장 누락 고아",
                    "chars": 36,
                    "roomId": "room-3",
                    "taskId": "mt-orph1111",
                    "createdAt": now_ts - (7 * 3600),
                    "updatedAt": now_ts - (7 * 3600),
                },
            ])
            master_memory._save_unlocked(data, now=now_ts, agent_id="master")

        fake_tasks = {
            "mt-ccc33333": {"id": "mt-ccc33333", "status": "cancelled", "roomId": "__custom_ebb5f245__"},
            "mt-canc1111": {"id": "mt-canc1111", "status": "cancelled", "roomId": "room-1"},
            "mt-lost1111": {"id": "mt-lost1111", "status": "lost", "roomId": "room-2", "updatedAt": now_ts - 7200},
        }
        with patch("bot.master.master_tasks.get_task", side_effect=lambda tid: fake_tasks.get(tid)):
            after = master_memory.get_memory_snapshot()

        self.assertEqual(after["tiers"]["hot"]["itemCount"], 0)
        self.assertEqual(after["tiers"]["warm"]["itemCount"], 0)

    def test_recurring_schedule_dedup_and_agent_scope_normalization(self):
        """정기 스케줄 notify는 동일 방 최신 1건으로 교체되고, expert_custom_* 스코프도 정상 정규화된다."""
        for day, tid in (("12/15", "mt-sched111"), ("12/16", "mt-sched222")):
            txt = master_memory.format_notify_memory(
                status_label="완료",
                room_id="room-1796587208759-5372",
                task_id=tid,
                result_text=f"{day} dreaming-log.md 기록 완료 및 인박스 0건 유지.",
            )
            master_memory.add_memory(
                txt,
                title="매일 오전 5:00 — 문서 고도화(드리밍)",
                kind="notify",
                room_id="room-1796587208759-5372",
                task_id=tid,
            )

        snap = master_memory.get_memory_snapshot(tier="hot")
        self.assertEqual(snap["tiers"]["hot"]["itemCount"], 1)
        self.assertIn("12/16", snap["tiers"]["hot"]["items"][0]["text"])

        self.assertEqual(master_memory.normalize_agent_id("expert_custom_skincare"), "custom_skincare")
        self.assertEqual(master_memory.normalize_agent_id("__custom_skincare__"), "custom_skincare")

    def test_unittest_guard_blocks_production_state_dir_write(self):
        """패치가 없는 unittest 환경에서도 실운영 STATE_DIR 경로를 반환하지 않고 격리한다."""
        import bot.core.paths as paths
        import bot.master.master_tasks as master_tasks
        import bot.master.memory_store as memory_store

        with patch.object(memory_store, "MASTER_MEMORY_FILE", memory_store._INITIAL_MASTER_MEMORY_FILE), \
             patch.object(paths, "MASTER_MEMORY_FILE", memory_store._INITIAL_MASTER_MEMORY_FILE):
            resolved_mem = master_memory._get_memory_file("master")
            self.assertFalse(resolved_mem.startswith(paths._INITIAL_STATE_DIR))

        with patch.object(master_tasks, "MASTER_TASKS_FILE", master_tasks._INITIAL_MASTER_TASKS_FILE), \
             patch.object(paths, "MASTER_TASKS_FILE", master_tasks._INITIAL_MASTER_TASKS_FILE):
            resolved_tasks = master_tasks._get_tasks_file()
            self.assertFalse(resolved_tasks.startswith(paths._INITIAL_STATE_DIR))

    def test_context_centered_memory_storage_injection_and_legacy_compat(self):
        """질문-조치 맥락 중심 저장, 최근 사용자 관심사 요약 주입, 레거시 데이터 하위 호환을 검증한다."""
        # 1. 신규 턴 기록 시 기계적 'Q:/A:' 대신 자연스러운 맥락 서술 및 구조화 필드 저장
        turn_snap = master_memory.record_orchestrator_turn_memory(
            user_text="이번 주 저녁 스킨케어 루틴에서 레티놀 빈도 어떻게 조정할까?",
            reply_text="레티놀은 주 2회로 줄이고 나머지 날은 세라마이드 보습제를 바르도록 루틴을 조정했습니다.",
            channel="web",
        )
        self.assertIsNotNone(turn_snap)
        item = turn_snap["addedItem"]
        self.assertNotIn("Q:", item["text"])
        self.assertNotIn("→ A:", item["text"])
        self.assertNotIn("title", item)
        self.assertNotIn("userIntent", item)
        self.assertNotIn("actionTaken", item)
        self.assertIn("레티놀", item["text"])
        self.assertTrue(item.get("category"))
        self.assertIn("recentInterests", turn_snap)
        self.assertTrue(any("스킨케어" in t for t in turn_snap["recentInterests"]))

        # 2. 레거시 포맷('Q: ... → A: ...' 및 구조화 필드 없는 일반 노트) 혼합
        master_memory.add_memory(
            "Q: 자동차보험 마일리지 특약 환급 조건 확인 → A: 연 10,000km 이하 주행 시 22% 환급 안내",
            title="자동차보험 마일리지",
            kind="turn",
            tier="warm",
            summarize=False,
        )

        # 3. 프롬프트 주입 시 '[제목] 내용' 대신 최근 사용자 관심사 + 자연스러운 맥락 문장으로 출력
        ctx = master_memory.build_memory_prompt_context()
        self.assertIn("최근 사용자 관심사:", ctx)
        self.assertIn("스킨케어", ctx)
        self.assertIn("자동차보험", ctx)
        self.assertNotIn("[자동차보험 마일리지]", ctx)
        self.assertNotIn("Q:", ctx)
        self.assertIn("22% 환급 안내", ctx)

    def test_v4_migration_clears_legacy_qa_and_stale_action_taken(self):
        """v3->v4 마이그레이션, update_memory_item_text의 actionTaken 정리, 위임상태 노이즈 차단을 검증한다."""
        # 1. '제거 중입니다' 등 중간 위임 상태 안내는 turn 메모리에 저장되지 않아야 함
        filler_res = master_memory.record_orchestrator_turn_memory(
            user_text="이 허접한 이모지 없애라고 했잖아",
            reply_text="봇개발 에이전트에서 해당 이모지 위치를 확인해 제거 중입니다.",
            channel="web",
        )
        self.assertIsNone(filler_res)

        # 2. update_memory_item_text 호출 시 낡은 actionTaken이 제거되고 프롬프트 주입에 중복이 없어야 함
        snap = master_memory.record_orchestrator_turn_memory(
            user_text="스킨케어 루틴에서 레티놀 빈도는?",
            reply_text="주 2회 사용 후 보습제를 충분히 발라주세요.",
            channel="web",
        )
        item_id = snap["addedItem"]["id"]
        ok = master_memory.update_memory_item_text(
            item_id,
            "스킨케어 레티놀 빈도 문의에 주 2회 사용 및 보습 병행을 안내했음.",
            llm_summarized=True,
        )
        self.assertTrue(ok)
        after = master_memory.get_memory_snapshot()["tiers"]["hot"]["items"][0]
        self.assertTrue(after.get("llmSummarized"))
        self.assertNotIn("actionTaken", after)
        ctx = master_memory.build_memory_prompt_context()
        self.assertIn("스킨케어 레티놀 빈도 문의에 주 2회 사용 및 보습 병행을 안내했음.", ctx)
        self.assertNotIn("스킨케어 루틴에서 레티놀 빈도는? — 스킨케어 레티놀 빈도 문의에", ctx)

        # 3. v3 레거시 파일의 'Q: ... → A: ...' 항목이 v4 로드 시 자동 변환됨
        v3_payload = {
            "version": 3,
            "tiers": {
                "hot": [{
                    "id": "mm-legacy3",
                    "tier": "hot",
                    "kind": "turn",
                    "title": "에이전트 메모리를",
                    "text": "Q: 에이전트 메모리를 → A: 메모리 구조를 관심사·맥락 중심으로 개편함.",
                    "chars": 45,
                    "createdAt": 1000.0,
                    "updatedAt": 1000.0,
                }],
                "warm": [], "cold": [], "freeze": [],
            },
        }
        with open(self._tmp_file, "w", encoding="utf-8") as f:
            json.dump(v3_payload, f, ensure_ascii=False)
        migrated = master_memory.get_memory_snapshot()
        self.assertEqual(migrated["version"], 6)
        m_item = migrated["tiers"]["hot"]["items"][0]
        self.assertNotIn("Q:", m_item["text"])
        self.assertNotIn("→ A:", m_item["text"])
        self.assertNotIn("title", m_item)
        self.assertNotIn("userIntent", m_item)
        self.assertNotIn("actionTaken", m_item)

    def test_v5_migration_clears_title_content_across_all_tiers(self):
        """v4 레거시 파일의 HOT/WARM/COLD/FREEZE 전 계층에서 title/userIntent/actionTaken/[완료|room-...]이 제거됨을 검증."""
        v4_payload = {
            "version": 4,
            "tiers": {
                "hot": [{
                    "id": "mm-h1", "tier": "hot", "kind": "turn",
                    "title": "커피 취향", "userIntent": "커피 취향", "actionTaken": "커피는 아이스 아메리카노만 마심.",
                    "text": "커피는 아이스 아메리카노만 마심.", "chars": 19, "createdAt": 100.0, "updatedAt": 100.0,
                }],
                "warm": [{
                    "id": "mm-w1", "tier": "warm", "kind": "notify",
                    "title": "12/7 오전 8시 수신 메일… · 12/16 오전 8시",
                    "text": "[완료|room-1796598022189-facc|mt-c8a55637] 불필요 메일 7건을 휴지통으로 이동함.",
                    "chars": 60, "createdAt": 100.0, "updatedAt": 100.0,
                }],
                "cold": [{
                    "id": "mm-c1", "tier": "cold", "kind": "notify",
                    "title": "12/14 운동 기록",
                    "text": "[완료|room-1797238210020-9499|mt-93d0a041] 푸시업 20개 운동 일지를 추가함.",
                    "chars": 50, "createdAt": 100.0, "updatedAt": 100.0,
                }],
                "freeze": [{
                    "id": "mm-f1", "tier": "freeze", "kind": "notify",
                    "title": "약 복용 기록",
                    "text": "[완료|room-1797056543862-4f56|mt-1be1bd06] 비타민C 3000mg 식후 복용 루틴 정리함.",
                    "chars": 50, "createdAt": 100.0, "updatedAt": 100.0,
                }],
            },
        }
        with open(self._tmp_file, "w", encoding="utf-8") as f:
            json.dump(v4_payload, f, ensure_ascii=False)

        snap = master_memory.get_memory_snapshot()
        self.assertEqual(snap["version"], 6)
        for tier_name in ("hot", "warm", "cold", "freeze"):
            items = snap["tiers"][tier_name]["items"]
            self.assertEqual(len(items), 1)
            it = items[0]
            self.assertNotIn("title", it)
            self.assertNotIn("userIntent", it)
            self.assertNotIn("actionTaken", it)
            self.assertNotIn("[완료|", it["text"])
            self.assertNotIn("room-", it["text"])
            self.assertIn(it.get("category"), master_memory.MEMORY_CATEGORIES)
            self.assertTrue(it.get("topic"))

    def test_semantic_extraction_and_upsert_replaces_1chat_1memory(self):
        """LLM 의미 추출이 단순 잡담을 스킵(0건)하고, 선호/규칙을 추출하며, 상반 선호는 덮어쓰기 갱신하는지 검증."""
        import asyncio
        from types import SimpleNamespace

        responses = [
            # 1) 단순 인사/확인 턴 -> 빈 배열(0건 스킵)
            "[]",
            # 2) 선호 추출 턴
            json.dumps([{
                "action": "add",
                "category": "preference",
                "topic": "커피 취향",
                "summary": "커피는 아이스 라떼를 가장 선호함.",
                "status": "",
                "tier": "hot",
            }], ensure_ascii=False),
            # 3) 상반 선호 변경 턴 -> 기존 targetId 덮어쓰기
        ]

        async def fake_run_agy_cli(prompt, timeout_sec=25, extra_args=None, cwd=None, env=None):
            if responses:
                out = responses.pop(0)
            else:
                snap_now = master_memory.get_memory_snapshot(tier="hot")
                tid = snap_now["tiers"]["hot"]["items"][0]["id"]
                out = json.dumps([{
                    "action": "update",
                    "targetId": tid,
                    "category": "preference",
                    "topic": "커피 취향",
                    "summary": "앞으로 라떼 대신 아이스 아메리카노만 마심.",
                    "status": "",
                    "tier": "hot",
                }], ensure_ascii=False)
            return SimpleNamespace(exit_status="NORMAL", return_code=0, stdout=out, stderr="")

        with patch.object(master_memory, "LLM_SUMMARY_ENABLED", True), \
             patch("bot.engine.agy_wrapper.run_agy_cli", side_effect=fake_run_agy_cli):
            c1 = asyncio.run(master_memory.extract_and_upsert_turn_memories(
                user_text="오늘 날씨 어때?", reply_text="서울은 맑고 5도입니다.",
            ))
            self.assertEqual(c1, 0)
            self.assertEqual(master_memory.get_memory_snapshot()["totalItems"], 0)

            c2 = asyncio.run(master_memory.extract_and_upsert_turn_memories(
                user_text="나는 커피는 아이스 라떼만 마셔", reply_text="아이스 라떼 선호를 기억하겠습니다.",
            ))
            self.assertEqual(c2, 1)

            c3 = asyncio.run(master_memory.extract_and_upsert_turn_memories(
                user_text="앞으로 라떼 안 마시고 아이스 아메리카노만 마실래", reply_text="아이스 아메리카노 선호로 변경했습니다.",
            ))
            self.assertEqual(c3, 1)

        snap = master_memory.get_memory_snapshot(tier="hot")
        self.assertEqual(snap["tiers"]["hot"]["itemCount"], 1)
        item = snap["tiers"]["hot"]["items"][0]
        self.assertEqual(item["category"], "preference")
        self.assertEqual(item["topic"], "커피 취향")
        self.assertIn("아메리카노만 마심", item["text"])
        self.assertNotIn("라떼를 가장 선호", item["text"])

    def test_v6_blocks_empty_tag_leaks_a2ui_extraction_and_dev_progress_noise(self):
        """빈 메타태그([완료|room-...|mt-...]) 유출 차단, A2UI 본문 추출, 동일 방 중복 병합, 내부 개발 진행중 잡음 필터링을 검증."""
        # 1. 빈 메타태그만 있는 notify는 저장되지 않고 스킵되어야 함
        skip_empty = master_memory.add_memory(
            "[완료|room-1798229268448-e5d2|mt-e7e578a4]",
            title="음성 모드 수동 전송('전송' 키워드/버튼)",
            kind="notify",
            room_id="room-1798229268448-e5d2",
            task_id="mt-e7e578a4",
            summarize=True,
        )
        self.assertIsNone(skip_empty["addedItem"])
        self.assertEqual(skip_empty["lastOperation"]["action"], "skip")

        # 2. A2UI 블록만 있는 응답도 title/m 핵심 텍스트가 자연스럽게 추출되어야 함
        a2ui_reply = (
            "```a2ui\n"
            '{"c":"callout","d":{"t":"info","title":"스킨케어 루틴 확정","m":"12/26 밤 레티날 300ppm 직도포 진행","tags":["테마 A-1"]}}\n'
            "```"
        )
        formatted = master_memory.format_notify_memory(
            status_label="성공",
            room_id="room-1798229268448-abcd",
            task_id="mt-12345678",
            result_text=a2ui_reply,
        )
        self.assertIn("스킨케어 루틴 확정", formatted)
        self.assertIn("레티날 300ppm", formatted)

        # 3. 마스터 turn의 내부 개발 '진행 중이다' 중계 잡음은 필터링되어야 함
        skip_dev_chatter = master_memory.add_memory(
            "봇개발 에이전트에서 speech.py에 도메인 고유명사 오인식 보정 사전을 추가하는 작업을 진행 중이다.",
            kind="turn",
            topic="음성 오인식 보정 사전",
            status="진행중",
            summarize=True,
            agent_id="master",
        )
        self.assertIsNone(skip_dev_chatter["addedItem"])

        # 4. v5 레거시 마이그레이션 시 빈 태그 파편·동일 방 중복 notify가 제거되어야 함
        v5_payload = {
            "version": 5,
            "tiers": {
                "hot": [
                    {
                        "id": "mm-bad1", "tier": "hot", "kind": "notify", "category": "task", "status": "완료",
                        "topic": "음성 모드 수동 전송", "roomId": "room-1798229268448-e5d2", "taskId": "mt-e7e578a4",
                        "text": "[완료|room-1798229268448-e5d2|mt-e7e578a4]", "chars": 40,
                        "createdAt": 100.0, "updatedAt": 100.0,
                    },
                    {
                        "id": "mm-bad2", "tier": "hot", "kind": "turn", "category": "task", "status": "진행중",
                        "topic": "음성 오인식 보정 사전",
                        "text": "봇개발 에이전트에서 speech.py에 도메인 고유명사 오인식 보정 사전을 추가하는 작업을 진행 중이다.",
                        "chars": 58, "createdAt": 100.0, "updatedAt": 100.0,
                    },
                    {
                        "id": "mm-good1", "tier": "hot", "kind": "turn", "category": "rule", "status": "",
                        "topic": "메모리 저장 방식",
                        "text": "메모리는 최근 대화 흐름과 핵심 관심사 및 결정을 중심으로 hot과 warm으로 깔끔하게 관리한다.",
                        "chars": 52, "createdAt": 100.0, "updatedAt": 100.0,
                    },
                ],
                "warm": [
                    {
                        "id": "mm-dup1", "tier": "warm", "kind": "notify", "category": "fact",
                        "topic": "건강검진 요약", "roomId": "room-1798111111111-aaaa",
                        "text": "건강검진 1차 요약 완료", "chars": 15, "createdAt": 100.0, "updatedAt": 100.0,
                    },
                    {
                        "id": "mm-dup2", "tier": "warm", "kind": "notify", "category": "fact",
                        "topic": "건강검진 요약", "roomId": "room-1798111111111-aaaa",
                        "text": "건강검진 최종 결과 정상 판정", "chars": 18, "createdAt": 200.0, "updatedAt": 200.0,
                    },
                ],
                "cold": [],
                "freeze": [],
            },
        }
        with open(self._tmp_file, "w", encoding="utf-8") as f:
            json.dump(v5_payload, f, ensure_ascii=False)

        snap = master_memory.get_memory_snapshot()
        self.assertEqual(snap["version"], 6)
        hot_texts = [it["text"] for it in snap["tiers"]["hot"]["items"]]
        self.assertEqual(len(hot_texts), 1)
        self.assertIn("메모리는 최근 대화 흐름", hot_texts[0])
        warm_texts = [it["text"] for it in snap["tiers"]["warm"]["items"]]
        self.assertEqual(len(warm_texts), 1)
        self.assertIn("최종 결과 정상 판정", warm_texts[0])


if __name__ == "__main__":
    unittest.main()
