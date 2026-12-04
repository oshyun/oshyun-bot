import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

BOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if BOT_DIR not in sys.path:
    sys.path.insert(0, BOT_DIR)

import bot.engine.agent_engine as agent_engine
import bot.engine.engine_drivers as engine_drivers


class TestQuotaAlertInjection(unittest.TestCase):
    def _write_cache(self, path: str, weekly_pct: float, five_pct: float) -> None:
        payload = {
            "timestamp": 9999999999.0,
            "cached_at": "2026-11-19 02:20:00",
            "ttl": 300,
            "data": {
                "Gemini Models": {
                    "Weekly Limit Remaining": {
                        "pct": weekly_pct,
                        "window": "weekly",
                        "reset_time": "2026-11-25T00:00:06Z",
                    },
                    "Five Hour Limit Remaining": {
                        "pct": five_pct,
                        "window": "5h",
                        "reset_time": "2026-11-18T20:00:06Z",
                    },
                }
            },
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def test_get_quota_alert_prompt_below_and_above_threshold(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "agy_quota_cache.json")

            # 캐시 없음 -> 잔여 쿼터 수치 없이 상시 지침 반환
            alert_no_cache = engine_drivers.get_quota_alert_prompt(cache_file=cache_path)
            self.assertIn("[GEMINI CONSULT 상시 적극 오프로드 지침]", alert_no_cache)
            self.assertIn("gemini-consult", alert_no_cache)
            self.assertIn("~/.local/bin/gemini-consult", alert_no_cache)

            # 50% 이상 -> 잔여량 조건 없이 상시 반환하며 쿼터 정보 표기
            self._write_cache(cache_path, weekly_pct=62.0, five_pct=80.0)
            alert_high = engine_drivers.get_quota_alert_prompt(cache_file=cache_path)
            self.assertIn("[GEMINI CONSULT 상시 적극 오프로드 지침", alert_high)
            self.assertIn("62.0%", alert_high)
            self.assertIn("gemini-consult", alert_high)

            # 50% 미만 -> 상시 반환하며 쿼터 정보 표기
            self._write_cache(cache_path, weekly_pct=18.3, five_pct=73.5)
            alert_low = engine_drivers.get_quota_alert_prompt(cache_file=cache_path)
            self.assertIn("[GEMINI CONSULT 상시 적극 오프로드 지침", alert_low)
            self.assertIn("18.3%", alert_low)
            self.assertIn("gemini-consult", alert_low)
            self.assertIn("~/.local/bin/gemini-consult", alert_low)

    def test_agy_single_engine_registry(self):
        self.assertEqual(engine_drivers.ENGINES, ("agy",))
        self.assertEqual(engine_drivers.DEFAULT_ENGINE, "agy")
        self.assertFalse(hasattr(engine_drivers, "ClaudeEngine"))
        self.assertEqual(engine_drivers.get_engine_instance("claude").name, "agy")
        self.assertEqual(engine_drivers.get_engine_instance().name, "agy")

    def test_engine_settings_migrates_legacy_claude_keys_to_agy(self):
        import bot.engine.engine_settings as engine_settings

        legacy_stored = {
            "engine": "claude",
            "model": "sonnet",
            "claude_model": "sonnet",
            "claude_session_id": "old-claude-sid",
            "agy_model": "gemini-3.8-flash",
            "agy_session_id": "agy-sid-1",
            "effort": "medium",
        }
        normalized = engine_settings._normalize_settings(legacy_stored)
        self.assertEqual(normalized["engine"], "agy")
        self.assertEqual(normalized["agy_model"], "gemini-4-hydrogen")
        self.assertEqual(normalized["model"], "gemini-4-hydrogen")
        self.assertEqual(normalized["agy_session_id"], "agy-sid-1")
        self.assertFalse(any(k.startswith("claude_") for k in normalized))

    def test_agy_inject_quota_alert_for_workers_only(self):
        fake_alert = "[QUOTA ALERT] 테스트 알림"
        agy = engine_drivers.AGYEngine()
        with (
            patch.object(agent_engine, "get_engine_instance", return_value=agy),
            patch.object(agent_engine, "get_quota_alert_prompt", return_value=fake_alert),
        ):
            # 일반 워커 프롬프트 -> 주입됨
            injected = agent_engine._inject_quota_alert_for_agy("코드 원인 분석해줘")
            self.assertTrue(injected.startswith(fake_alert))
            self.assertTrue(injected.endswith("코드 원인 분석해줘"))

            # 슬래시 명령어 -> 미주입
            self.assertEqual(agent_engine._inject_quota_alert_for_agy("/usage"), "/usage")
            self.assertEqual(
                agent_engine._inject_quota_alert_for_agy("일반", slash_commands=True),
                "일반",
            )

            # 마스터(오케스트레이터) -> 미주입
            self.assertEqual(
                agent_engine._inject_quota_alert_for_agy("위임", orchestrator=True),
                "위임",
            )
            # 전문가/실무 세션 -> 상시 주입됨
            injected_coding = agent_engine._inject_quota_alert_for_agy("위임", expert_coding=True)
            self.assertTrue(injected_coding.startswith(fake_alert))
            injected_vault = agent_engine._inject_quota_alert_for_agy("위임", expert_vault=True)
            self.assertTrue(injected_vault.startswith(fake_alert))


if __name__ == "__main__":
    unittest.main()
