"""test_prompt_suggestions — 시간대(KST)별 예상 프롬프트 추천 API 단위 테스트."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from bot.web.prompt_suggestions import (
    KST,
    _extract_a2ui_context,
    _is_usable_user_prompt,
    extract_time_slot_suggestions,
    generate_followup_suggestions,
    register_prompt_suggestions_routes,
    resolve_kst_time_slot,
)


def _kst_ts(hour: int, days_ago: int = 0) -> float:
    base = datetime(2026, 12, 27, hour, 15, 0, tzinfo=KST) - timedelta(days=days_ago)
    return base.timestamp()


def _create_temp_chat_db(rows: list[tuple[str, str, float]]) -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = Path(tmp.name)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, text TEXT NOT NULL, created_at REAL NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO messages (role, text, created_at) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


class PromptSuggestionsUnitTests(unittest.TestCase):
    def test_resolve_kst_time_slot_boundaries(self) -> None:
        self.assertEqual(resolve_kst_time_slot(5), ("morning", "아침"))
        self.assertEqual(resolve_kst_time_slot(10), ("morning", "아침"))
        self.assertEqual(resolve_kst_time_slot(11), ("lunch", "점심"))
        self.assertEqual(resolve_kst_time_slot(14), ("afternoon", "오후"))
        self.assertEqual(resolve_kst_time_slot(18), ("evening", "저녁"))
        self.assertEqual(resolve_kst_time_slot(22), ("night", "밤"))
        self.assertEqual(resolve_kst_time_slot(2), ("night", "밤"))

    def test_is_usable_user_prompt_filters_noise(self) -> None:
        self.assertFalse(_is_usable_user_prompt(""))
        self.assertFalse(_is_usable_user_prompt("응"))
        self.assertFalse(_is_usable_user_prompt("[런타임 작업 메타데이터] 내부 지시"))
        self.assertFalse(_is_usable_user_prompt("https://example.com"))
        self.assertTrue(_is_usable_user_prompt("오늘 저녁 스킨케어 루틴 추천해줘"))
        self.assertTrue(_is_usable_user_prompt("내일 일정 알려줘"))

    def test_fallback_defaults_when_db_empty_or_missing(self) -> None:
        missing = Path("/tmp/nonexistent-prompt-suggestions-db-xyz.db")
        res = extract_time_slot_suggestions(hour=8, limit=4, db_path=missing)
        self.assertTrue(res["ok"])
        self.assertEqual(res["slot"], "morning")
        self.assertEqual(res["slotLabel"], "아침")
        self.assertEqual(res["sampleCount"], 0)
        self.assertEqual(len(res["suggestions"]), 4)
        self.assertTrue(all(s["source"] == "default" for s in res["suggestions"]))

    def test_extract_prioritizes_history_then_pattern_then_default(self) -> None:
        now_ts = _kst_ts(23)
        db_path = _create_temp_chat_db([
            ("user", "오늘 저녁 루틴 알려줘", _kst_ts(23, days_ago=1)),
            ("user", "오늘 저녁 루틴 알려줘?", _kst_ts(22, days_ago=2)),
            ("user", "안 읽은 메일 정리하자", _kst_ts(23, days_ago=1)),
            ("user", "지메일 수신함 확인해줘", _kst_ts(22, days_ago=3)),
            ("user", "[런타임 작업 메타데이터] 제외", _kst_ts(23, days_ago=0)),
            ("assistant", "응답은 제외", _kst_ts(23, days_ago=0)),
            ("user", "아침에만 물어본 카드 혜택", _kst_ts(8, days_ago=0)),
        ])
        try:
            res = extract_time_slot_suggestions(hour=23, limit=4, db_path=db_path, now_ts=now_ts)
        finally:
            db_path.unlink(missing_ok=True)

        self.assertTrue(res["ok"])
        self.assertEqual(res["slot"], "night")
        self.assertEqual(res["timezone"], "Asia/Seoul")
        self.assertEqual(res["sampleCount"], 4)
        self.assertEqual(len(res["suggestions"]), 4)
        self.assertEqual(res["suggestions"][0]["source"], "history")
        self.assertEqual(res["suggestions"][0]["count"], 2)
        sources = [s["source"] for s in res["suggestions"]]
        self.assertIn("pattern", sources)


class PromptSuggestionsApiTests(AioHTTPTestCase):
    async def get_application(self) -> web.Application:
        app = web.Application()
        register_prompt_suggestions_routes(app)
        return app

    async def test_api_returns_suggestions(self) -> None:
        db_path = _create_temp_chat_db([
            ("user", "오늘 스킨케어 루틴 알려줘", _kst_ts(23, days_ago=1)),
            ("user", "오늘 스킨케어 루틴 알려줘", _kst_ts(22, days_ago=2)),
        ])
        try:
            with patch("bot.web.prompt_suggestions.chat_db.CHAT_DB_FILE", db_path):
                resp = await self.client.get("/api/prompts/suggestions?hour=23&limit=3")
        finally:
            db_path.unlink(missing_ok=True)
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["slot"], "night")
        self.assertEqual(len(data["suggestions"]), 3)
        self.assertEqual(data["suggestions"][0]["source"], "history")

    async def test_api_rejects_invalid_params(self) -> None:
        resp_hour = await self.client.get("/api/prompts/suggestions?hour=25")
        self.assertEqual(resp_hour.status, 400)
        resp_limit = await self.client.get("/api/prompts/suggestions?limit=abc")
        self.assertEqual(resp_limit.status, 400)

    def test_extract_a2ui_context_strips_blocks_and_collects_hints(self) -> None:
        raw = (
            "핵심 요약입니다.\n"
            "```a2ui\n"
            '{"c":"steps","d":{"title":"미열람 메일","selectable":true,'
            '"items":[{"k":"영수증 안내"}],"actions":[{"lbl":"선택 삭제"}]}}\n'
            "```\n"
            "진행할까요?"
        )
        ctx = _extract_a2ui_context(raw)
        self.assertNotIn("```a2ui", ctx["plain_text"])
        self.assertIn("핵심 요약입니다.", ctx["plain_text"])
        self.assertTrue(ctx["has_selectable_steps"])
        self.assertTrue(ctx["has_actions"])
        self.assertIn("미열람 메일", ctx["titles"])
        self.assertIn("영수증 안내", ctx["titles"])
        self.assertIn("선택 삭제", ctx["action_labels"])

    def test_generate_followup_suggestions_empty_and_domain_matching(self) -> None:
        empty_res = generate_followup_suggestions([])
        self.assertTrue(empty_res["ok"])
        self.assertEqual(empty_res["mode"], "followup")
        self.assertEqual(empty_res["suggestions"], [])

        skincare_res = generate_followup_suggestions([
            {"role": "user", "text": "오늘 저녁 PM 스킨케어 루틴 추천해줘"},
            {"role": "assistant", "text": "약콩 토너 -> 바쿠치올 5% -> 에스트라 크림 순서입니다."},
        ], limit=4)
        self.assertTrue(skincare_res["ok"])
        self.assertEqual(skincare_res["label"], "")
        self.assertGreaterEqual(len(skincare_res["suggestions"]), 2)
        self.assertLessEqual(len(skincare_res["suggestions"]), 4)
        self.assertEqual(skincare_res["suggestions"][0]["tag"], "스킨케어")

    def test_generate_followup_suggestions_interleaves_context_actions(self) -> None:
        res = generate_followup_suggestions([
            {"role": "user", "text": "이번 달 카드 혜택이랑 지출 정리해줘"},
            {
                "role": "assistant",
                "text": (
                    "실적 대비 혜택 비교 결과입니다.\n"
                    "- A카드: 실적 충족\n"
                    "- B카드: 5만원 부족\n"
                    "추가로 중복 항목도 점검할까요?"
                ),
            },
        ], limit=4)
        self.assertTrue(res["ok"])
        self.assertEqual(res["label"], "")
        self.assertEqual(len(res["suggestions"]), 4)
        sources = [s["source"] for s in res["suggestions"]]
        self.assertIn("followup", sources)
        self.assertIn("context", sources)
        # 도메인 1순위와 맥락 추천 액션이 교차 배치됨
        self.assertEqual(sources[0], "followup")
        self.assertEqual(sources[1], "context")

        # A2UI 액션 버튼 라벨도 맥락 액션으로 섞임
        a2ui_action_res = generate_followup_suggestions([
            {"role": "user", "text": "카드 내역 정리해줘"},
            {
                "role": "assistant",
                "text": (
                    "정리 완료.\n"
                    "```a2ui\n"
                    '{"c":"actions","d":{"btns":[{"lbl":"고정지출 요약"},{"lbl":"중복 결제 확인"}]}}\n'
                    "```"
                ),
            },
        ], limit=4)
        self.assertEqual(a2ui_action_res["label"], "")
        titles = [s["title"] for s in a2ui_action_res["suggestions"]]
        self.assertIn("고정지출 요약", titles)

    def test_generate_followup_suggestions_a2ui_and_error_signals(self) -> None:
        a2ui_res = generate_followup_suggestions([
            {"role": "user", "text": "안 읽은 메일 정리하자"},
            {
                "role": "assistant",
                "text": '```a2ui\n{"c":"steps","d":{"title":"미열람 메일","selectable":true,"items":[{"k":"광고"}]}}\n```',
            },
        ], limit=3)
        self.assertEqual(len(a2ui_res["suggestions"]), 3)
        self.assertEqual(a2ui_res["suggestions"][0]["source"], "a2ui")

        err_res = generate_followup_suggestions([
            {"role": "user", "text": "테스트 실행해줘"},
            {"role": "assistant", "text": "단위 테스트 중 AssertionError 오류가 발생했습니다."},
        ], limit=4)
        self.assertEqual(err_res["suggestions"][0]["tag"], "오류 대응")

    async def test_api_followups_post_and_validation(self) -> None:
        resp = await self.client.post(
            "/api/prompts/followups",
            json={
                "roomId": "room-test",
                "limit": 3,
                "turns": [
                    {"role": "user", "text": "카드 혜택 알려줘"},
                    {"role": "assistant", "text": "이번 달 카드 실적은 80% 달성했습니다. 더 볼까요?"},
                ],
            },
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "followup")
        self.assertEqual(len(data["suggestions"]), 3)

        bad_resp = await self.client.post(
            "/api/prompts/followups",
            json={"limit": "bad", "turns": []},
        )
        self.assertEqual(bad_resp.status, 400)

    async def test_api_followups_get_from_db(self) -> None:
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        db_path = Path(tmp.name)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "CREATE TABLE messages (room_id TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            conn.executemany(
                "INSERT INTO messages (room_id, role, text, created_at) VALUES (?, ?, ?, ?)",
                [
                    ("room-1", "user", "오늘 운동 기록 보여줘", _kst_ts(20, days_ago=0)),
                    ("room-1", "assistant", "푸시업 30개 기록 확인했습니다.", _kst_ts(20, days_ago=0) + 1),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        try:
            with patch("bot.web.prompt_suggestions.chat_db.CHAT_DB_FILE", db_path):
                resp = await self.client.get("/api/prompts/followups?room_id=room-1&limit=3")
        finally:
            db_path.unlink(missing_ok=True)
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["suggestions"]), 3)
        self.assertEqual(data["suggestions"][0]["tag"], "운동")


if __name__ == "__main__":
    unittest.main()
