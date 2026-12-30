"""'/npay' 및 '/네이버페이' 선(先)파싱 커맨드 단위·통합 테스트."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import tempfile
import unittest
from unittest import mock

from bot.web import npay_command
from bot.web import turn_execution


SAMPLE_TEXT = """11월
합계
+100,000원
수입
+150,000원
지출
-50,000원
일별 수입지출 상세내역
13일 (금)총 사용금액-5,900원 ∙ 총 건수2건
이체
오승현
토스 → 토스뱅크
사용금액+100,000원
입금 (내 계좌 이체)
취미·여가
비바리퍼블리카
카드의정석2 SUPER
사용금액-5,900원
결제
"""


class TestNpayCommandParsing(unittest.TestCase):
    def test_extract_variants(self) -> None:
        self.assertIsNone(npay_command.extract_npay_command("오늘 날씨 어때?"))

        cmd, instr, body = npay_command.extract_npay_command(f"/npay\n{SAMPLE_TEXT}")
        self.assertEqual(cmd, "/npay")
        self.assertEqual(instr, "")
        self.assertIn("13일 (금)총 사용금액", body)

        cmd2, instr2, body2 = npay_command.extract_npay_command(
            f"/네이버페이 볼트에 저장해줘\n{SAMPLE_TEXT}"
        )
        self.assertEqual(cmd2, "/네이버페이")
        self.assertEqual(instr2, "볼트에 저장해줘")
        self.assertIn("비바리퍼블리카", body2)

        # long-paste가 앞에 결합된 폴백 케이스
        cmd3, instr3, body3 = npay_command.extract_npay_command(
            f"{SAMPLE_TEXT}\n\n/npay 식비만 요약"
        )
        self.assertEqual(cmd3, "/npay")
        self.assertEqual(instr3, "식비만 요약")
        self.assertIn("비바리퍼블리카", body3)

    def test_extract_auto_prefix_variants(self) -> None:
        for prefix in (
            "네이버페이수입지출뒤로가기",
            "네이버페이수입지출",
            "네이버페이 수입지출",
            "네이버페이 수입 지출",
            "  \n네이버페이  수입  지출 뒤로가기",
        ):
            raw = f"{prefix}\n{SAMPLE_TEXT}"
            extracted = npay_command.extract_npay_command(raw)
            self.assertIsNotNone(extracted, f"미감지: {prefix!r}")
            cmd, instr, body = extracted
            self.assertEqual(cmd, "/npay")
            self.assertEqual(instr, "")
            self.assertIn("비바리퍼블리카", body)

        # 본문 중간에만 등장하는 경우는 자동 감지하지 않음
        self.assertIsNone(
            npay_command.extract_npay_command("오늘 네이버페이수입지출 정리 방법 알려줘")
        )

    def test_prepare_auto_prefix_direct_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, \
                tempfile.TemporaryDirectory() as vault_dir:
            res = npay_command.prepare_npay_turn(
                f"네이버페이 수입 지출\n{SAMPLE_TEXT}",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res.mode, "direct")
            self.assertEqual(res.command, "/npay")
            self.assertEqual(res.month, 11)
            self.assertEqual(res.total_transactions, 2)
            self.assertEqual(res.effective_transactions, 1)

            # 파싱 가능한 내역이 없는 일반 질문은 None으로 일반 턴에 폴백
            fallback_res = npay_command.prepare_npay_turn(
                "네이버페이 수입 지출 어떻게 확인해?",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            self.assertIsNone(fallback_res)

    def test_prepare_direct_mode_and_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, \
                tempfile.TemporaryDirectory() as vault_dir:
            res = npay_command.prepare_npay_turn(
                f"/npay\n{SAMPLE_TEXT}",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res.mode, "direct")
            self.assertEqual(res.month, 11)
            self.assertEqual(res.total_transactions, 2)
            self.assertEqual(res.effective_transactions, 1)
            self.assertTrue(os.path.isfile(res.json_path))
            self.assertTrue(os.path.isfile(res.summary_path))
            self.assertTrue(os.path.isfile(res.vault_analysis_path))
            self.assertTrue(os.path.isfile(res.vault_ledger_path))
            self.assertIn("AGY 미호출", res.reply_text)
            self.assertIn("카드의정석2 SUPER", res.reply_text)
            self.assertIn("Obsidian 볼트 자동 저장 완료", res.reply_text)

            with open(res.vault_ledger_path, "r", encoding="utf-8") as lf:
                ledger_txt = lf.read()
            self.assertIn("비바리퍼블리카", ledger_txt)
            self.assertIn("➖ 제외(내계좌이체)", ledger_txt)
            self.assertIn("✅ 실지출", ledger_txt)

            # 멱등 재실행: 마커 구간만 갱신되고 .bak 생성 안 됨
            res2 = npay_command.prepare_npay_turn(
                f"/npay\n{SAMPLE_TEXT}",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            self.assertEqual(res2.vault_ledger_path, res.vault_ledger_path)
            baks = [f for f in os.listdir(vault_dir) if f.endswith(".bak")]
            self.assertEqual(baks, [])

            with open(res.json_path, "r", encoding="utf-8") as jf:
                data = json.load(jf)
            self.assertEqual(data["reconciliation"]["count_mismatches"], [])

    def test_vault_manual_note_backup_and_year_inference(self) -> None:
        self.assertEqual(
            npay_command._infer_statement_year(12, datetime.date(2027, 1, 5)),
            2026,
        )
        self.assertEqual(
            npay_command._infer_statement_year(11, datetime.date(2026, 12, 11)),
            2026,
        )
        with tempfile.TemporaryDirectory() as tmpdir, \
                tempfile.TemporaryDirectory() as vault_dir:
            year = npay_command._infer_statement_year(11)
            manual_path = os.path.join(vault_dir, f"{year}년 11월 거래내역.md")
            with open(manual_path, "w", encoding="utf-8") as mf:
                mf.write("# 수동 가계부 메모\n중요 메모 보존\n")

            res = npay_command.prepare_npay_turn(
                f"/npay\n{SAMPLE_TEXT}",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            with open(res.vault_ledger_path, "r", encoding="utf-8") as lf:
                content = lf.read()
            self.assertIn("중요 메모 보존", content)
            self.assertIn(npay_command.NPAY_AUTO_START, content)
            baks = [f for f in os.listdir(vault_dir) if f.endswith(".bak")]
            self.assertEqual(len(baks), 1)

    def test_prepare_agent_mode_compresses_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir, \
                tempfile.TemporaryDirectory() as vault_dir:
            res = npay_command.prepare_npay_turn(
                f"/npay 볼트에 11월 가계부 반영해줘\n{SAMPLE_TEXT}",
                output_dir=tmpdir,
                vault_dir=vault_dir,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res.mode, "agent")
            self.assertIn("볼트에 11월 가계부 반영해줘", res.agent_prompt)
            self.assertIn(res.json_path, res.agent_prompt)
            self.assertIn(res.vault_analysis_path, res.agent_prompt)
            self.assertNotIn("토스 → 토스뱅크", res.agent_prompt)

    def test_prepare_empty_or_attached_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            help_res = npay_command.prepare_npay_turn("/npay", output_dir=tmpdir)
            self.assertEqual(help_res.mode, "error_help")
            self.assertIn("사용법", help_res.reply_text)

            sample_file = os.path.join(tmpdir, "npay.txt")
            with open(sample_file, "w", encoding="utf-8") as sf:
                sf.write(SAMPLE_TEXT)
            file_res = npay_command.prepare_npay_turn(
                "/npay", attached_files=[sample_file], output_dir=tmpdir, vault_dir=""
            )
            self.assertEqual(file_res.mode, "direct")
            self.assertEqual(file_res.total_transactions, 2)


class TestTurnExecutionNpayHook(unittest.TestCase):
    def test_direct_mode_skips_spawn_agent(self) -> None:
        broadcasts: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            broadcasts.append(payload)

        fake_db = mock.MagicMock()
        fake_db.get_room.return_value = {"id": "room-test", "title": "테스트"}
        fake_db.get_messages.return_value = []
        fake_db.is_valid_session_id.return_value = False
        fake_db.add_message.return_value = 101

        with tempfile.TemporaryDirectory() as tmpdir, \
            tempfile.TemporaryDirectory() as vault_dir, \
            mock.patch.object(npay_command, "NPAY_PARSED_DIR", tmpdir), \
            mock.patch.object(npay_command, "WORKDIR", vault_dir), \
            mock.patch.object(turn_execution, "chat_db", fake_db), \
            mock.patch.object(turn_execution, "broadcast_ws_json", fake_broadcast), \
            mock.patch.object(turn_execution, "spawn_agent") as mock_spawn, \
            mock.patch.object(
                turn_execution,
                "_get_mod_attr",
                side_effect=lambda name, fallback=None: {
                    "chat_db": fake_db,
                    "broadcast_ws_json": fake_broadcast,
                    "spawn_agent": mock_spawn,
                }.get(name, fallback),
            ):
            res = asyncio.run(
                turn_execution.execute_chat_turn(
                    f"/npay\n{SAMPLE_TEXT}",
                    is_voice_mode=False,
                    room_id="room-test",
                    channel="web",
                )
            )
            mock_spawn.assert_not_called()
            self.assertTrue(res["ok"])
            self.assertIn("AGY 미호출", res["reply"])
            types = [b.get("type") for b in broadcasts]
            self.assertIn("started", types)
            self.assertIn("result", types)
            result_evt = next(b for b in broadcasts if b.get("type") == "result")
            self.assertEqual(result_evt["model"], "naverpay-parser")
            self.assertEqual(result_evt["cost"], 0.0)

    def test_auto_prefix_skips_spawn_agent(self) -> None:
        broadcasts: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            broadcasts.append(payload)

        fake_db = mock.MagicMock()
        fake_db.get_room.return_value = {"id": "room-test", "title": "테스트"}
        fake_db.get_messages.return_value = []
        fake_db.is_valid_session_id.return_value = False
        fake_db.add_message.return_value = 102

        with tempfile.TemporaryDirectory() as tmpdir, \
            tempfile.TemporaryDirectory() as vault_dir, \
            mock.patch.object(npay_command, "NPAY_PARSED_DIR", tmpdir), \
            mock.patch.object(npay_command, "WORKDIR", vault_dir), \
            mock.patch.object(turn_execution, "chat_db", fake_db), \
            mock.patch.object(turn_execution, "broadcast_ws_json", fake_broadcast), \
            mock.patch.object(turn_execution, "spawn_agent") as mock_spawn, \
            mock.patch.object(
                turn_execution,
                "_get_mod_attr",
                side_effect=lambda name, fallback=None: {
                    "chat_db": fake_db,
                    "broadcast_ws_json": fake_broadcast,
                    "spawn_agent": mock_spawn,
                }.get(name, fallback),
            ):
            res = asyncio.run(
                turn_execution.execute_chat_turn(
                    f"네이버페이수입지출뒤로가기\n{SAMPLE_TEXT}",
                    is_voice_mode=False,
                    room_id="room-test",
                    channel="web",
                )
            )
            mock_spawn.assert_not_called()
            self.assertTrue(res["ok"])
            self.assertIn("AGY 미호출", res["reply"])
            result_evt = next(b for b in broadcasts if b.get("type") == "result")
            self.assertEqual(result_evt["model"], "naverpay-parser")
            self.assertEqual(result_evt["cost"], 0.0)


if __name__ == "__main__":
    unittest.main()
