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
    _is_usable_user_prompt,
    extract_time_slot_suggestions,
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


if __name__ == "__main__":
    unittest.main()
