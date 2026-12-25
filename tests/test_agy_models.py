"""agy_models 동적 모델 목록 파싱·캐시·백그라운드 갱신 단위 테스트."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from unittest import mock

import bot.engine.agy_models as agy_models
import bot.engine.engine_settings as engine_settings
from bot.engine.engine_drivers import AGYEngine


SAMPLE_AGY_MODELS_OUTPUT = (
    "\r\x1b[2K⠋ Fetching available models...\r\x1b[2K⠙ Fetching available models...\n"
    "gemini-5-alpha-high            Gemini 5 Alpha (High)\n"
    "gemini-5-alpha-xhigh           Gemini 5 Alpha (XHigh)\n"
    "gemini-5-alpha-low             Gemini 5 Alpha (Low)\n"
    "gemini-pro-orchestrator-neon   Orchestrator (Neon)\n"
    "claude-sonnet-6-0-medium       Claude Sonnet 6.0 (Medium)\n"
    "claude-sonnet-6-0-high         Claude Sonnet 6.0 (High)\n"
)


class TestAgyModelsParsing(unittest.TestCase):
    def test_parse_realistic_output_with_spinner_and_efforts(self) -> None:
        parsed = agy_models.parse_agy_models_output(SAMPLE_AGY_MODELS_OUTPUT)
        self.assertIsNotNone(parsed)
        models, efforts = parsed  # type: ignore[misc]

        self.assertEqual(
            models,
            {
                "gemini-5-alpha": "Gemini 5 Alpha",
                "gemini-pro-orchestrator-neon": "Orchestrator (Neon)",
                "claude-sonnet-6-0": "Claude Sonnet 6.0",
            },
        )
        self.assertEqual(efforts["gemini-5-alpha"], ("low", "high", "xhigh"))
        self.assertEqual(efforts["gemini-pro-orchestrator-neon"], ())
        self.assertEqual(efforts["claude-sonnet-6-0"], ("medium", "high"))

    def test_parse_tab_separated_non_tty_output(self) -> None:
        raw = (
            "gemini-4-neon-high\tGemini 4 Neon (High)\n"
            "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
            "gemini-pro-orchestrator\tOrchestrator (Carbon)\n"
        )
        parsed = agy_models.parse_agy_models_output(raw)
        self.assertIsNotNone(parsed)
        models, efforts = parsed  # type: ignore[misc]
        self.assertEqual(
            models,
            {
                "gemini-4-neon": "Gemini 4 Neon",
                "gemini-pro-orchestrator": "Orchestrator (Carbon)",
            },
        )
        self.assertEqual(efforts["gemini-4-neon"], ("low", "high"))
        self.assertEqual(efforts["gemini-pro-orchestrator"], ())

    def test_parse_empty_or_garbage_returns_none(self) -> None:
        self.assertIsNone(agy_models.parse_agy_models_output(""))
        self.assertIsNone(
            agy_models.parse_agy_models_output("\r⠋ Fetching available models...\n")
        )


class TestAgyModelsCacheAndEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache_file = os.path.join(self.tmpdir.name, "agy_models_cache.json")
        self.env_patch = mock.patch.dict(
            os.environ, {"AGY_MODELS_CACHE_FILE": self.cache_file}
        )
        self.env_patch.start()
        agy_models._reset_memory_cache_for_tests()

    def tearDown(self) -> None:
        agy_models._reset_memory_cache_for_tests()
        self.env_patch.stop()
        self.tmpdir.cleanup()

    def test_fallback_when_no_cache_exists(self) -> None:
        models = agy_models.get_agy_models(allow_refresh=False)
        self.assertEqual(models, agy_models.FALLBACK_AGY_MODELS)
        self.assertIn("gemini-helium", models)
        for mid, lbl in models.items():
            self.assertNotIn("hydrogen", mid.lower())
            self.assertNotIn("hydrogen", lbl.lower())
        self.assertEqual(
            agy_models.get_agy_supported_efforts("gemini-helium", allow_refresh=False),
            ("low", "medium", "high", "xhigh"),
        )

    def test_filter_hydrogen_when_present_and_ignore_when_absent(self) -> None:
        # 1) hydrogen 포함 시 ID·표시명 대소문자 무관 제거, helium 및 타 모델 보존
        raw_with_hydrogen = (
            "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n"
            "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
            "Gemini-Experimental-Hydrogen-medium\tExperimental (Medium)\n"
            "gemini-custom-x-high\tCustom HYDROGEN Preview (High)\n"
            "gemini-helium-low\tGemini Helium (Low)\n"
            "gemini-helium-high\tGemini Helium (High)\n"
            "gemini-4-neon-medium\tGemini 4 Neon (Medium)\n"
        )
        parsed = agy_models.parse_agy_models_output(raw_with_hydrogen)
        self.assertIsNotNone(parsed)
        models, efforts = parsed  # type: ignore[misc]
        self.assertEqual(
            models,
            {
                "gemini-helium": "Gemini Helium",
                "gemini-4-neon": "Gemini 4 Neon",
            },
        )
        self.assertEqual(efforts["gemini-helium"], ("low", "high"))
        self.assertEqual(efforts["gemini-4-neon"], ("medium",))

        # 2) hydrogen 미포함 시 에러 없이 무시하고 전체 보존
        raw_without_hydrogen = (
            "gemini-helium-medium\tGemini Helium (Medium)\n"
            "gemini-4-carbon-low\tGemini 4 Carbon (Low)\n"
        )
        parsed_clean = agy_models.parse_agy_models_output(raw_without_hydrogen)
        self.assertIsNotNone(parsed_clean)
        clean_models, clean_efforts = parsed_clean  # type: ignore[misc]
        self.assertEqual(
            clean_models,
            {
                "gemini-helium": "Gemini Helium",
                "gemini-4-carbon": "Gemini 4 Carbon",
            },
        )
        self.assertEqual(clean_efforts["gemini-helium"], ("medium",))

        # 3) 디스크 캐시에 과거 hydrogen이 남아있어도 로드 시 필터링
        agy_models._save_cached_models(
            {
                "gemini-4-hydrogen": "Gemini 4 Hydrogen",
                "gemini-helium": "Gemini Helium",
                "gemini-4-carbon": "Gemini 4 Carbon",
            },
            {
                "gemini-4-hydrogen": ("low", "medium"),
                "gemini-helium": ("low", "medium", "high"),
            },
            cache_file=self.cache_file,
        )
        agy_models._reset_memory_cache_for_tests()
        loaded = agy_models.get_agy_models(allow_refresh=False)
        self.assertEqual(
            loaded,
            {
                "gemini-helium": "Gemini Helium",
                "gemini-4-carbon": "Gemini 4 Carbon",
            },
        )

    def test_settings_maps_hydrogen_to_helium(self) -> None:
        agy_models._save_cached_models(
            {"gemini-helium": "Gemini Helium", "gemini-4-carbon": "Gemini 4 Carbon"},
            {"gemini-helium": ("low", "medium", "high", "xhigh")},
            cache_file=self.cache_file,
        )
        normalized = engine_settings._normalize_settings(
            {"engine": "agy", "agy_model": "gemini-4-hydrogen-high"}
        )
        self.assertEqual(normalized["agy_model"], "gemini-helium")
        self.assertEqual(normalized["model"], "gemini-helium")

        eng = AGYEngine()
        self.assertEqual(
            eng.resolve_model_and_effort("gemini-4-hydrogen", "medium"),
            ("gemini-helium", "medium"),
        )
        self.assertEqual(
            eng.resolve_model_and_effort("Gemini-4-Hydrogen-high", "high"),
            ("gemini-helium", "high"),
        )

    def test_refresh_persists_disk_cache_and_updates_engine(self) -> None:
        async def _fake_exec(*_args, **_kwargs):
            proc = mock.MagicMock()
            proc.returncode = 0
            proc.communicate = mock.AsyncMock(
                return_value=(SAMPLE_AGY_MODELS_OUTPUT.encode("utf-8"), b"")
            )
            return proc

        with mock.patch("bot.engine.agy_models._resolve_agy_bin", return_value="/usr/local/bin/agy"):
            with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                ok = asyncio.run(agy_models.refresh_agy_models_cache())

        self.assertTrue(ok)
        self.assertTrue(os.path.exists(self.cache_file))

        eng = AGYEngine()
        self.assertIn("gemini-5-alpha", eng.get_models())
        self.assertEqual(eng.get_supported_efforts("gemini-5-alpha"), ("low", "high", "xhigh"))
        self.assertEqual(eng.get_supported_efforts("gemini-pro-orchestrator-neon"), ())

        # 인메모리 캐시를 비워도 디스크 캐시에서 복원된다.
        agy_models._reset_memory_cache_for_tests()
        self.assertIn("claude-sonnet-6-0", eng.get_models())
        self.assertEqual(eng.get_supported_efforts("claude-sonnet-6-0"), ("medium", "high"))

    def test_refresh_timeout_keeps_existing_cache(self) -> None:
        agy_models._save_cached_models(
            {"gemini-helium": "Gemini Helium"},
            {"gemini-helium": ("low", "medium")},
            cache_file=self.cache_file,
        )

        proc = mock.MagicMock()
        proc.returncode = None
        proc.kill = mock.MagicMock()
        proc.wait = mock.AsyncMock(return_value=None)

        async def _slow_comm():
            await asyncio.sleep(0.2)
            return (b"", b"")

        proc.communicate = _slow_comm

        async def _fake_exec(*_args, **_kwargs):
            return proc

        with mock.patch("bot.engine.agy_models._resolve_agy_bin", return_value="/usr/local/bin/agy"):
            with mock.patch("asyncio.create_subprocess_exec", side_effect=_fake_exec):
                ok = asyncio.run(agy_models.refresh_agy_models_cache(timeout=0.02))

        self.assertFalse(ok)
        proc.kill.assert_called_once()
        models = agy_models.get_agy_models(allow_refresh=False)
        self.assertEqual(models, {"gemini-helium": "Gemini Helium"})

    def test_settings_accepts_dynamically_refreshed_model(self) -> None:
        agy_models._save_cached_models(
            {"gemini-5-alpha": "Gemini 5 Alpha"},
            {"gemini-5-alpha": ("low", "high", "xhigh")},
            cache_file=self.cache_file,
        )
        normalized = engine_settings._normalize_settings(
            {"engine": "agy", "agy_model": "gemini-5-alpha-xhigh"}
        )
        self.assertEqual(normalized["agy_model"], "gemini-5-alpha")
        self.assertEqual(normalized["model"], "gemini-5-alpha")


if __name__ == "__main__":
    unittest.main()
