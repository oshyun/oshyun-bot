"""test_master_routing_config — 벤치마크로 확정된 마스터 기본 모델/지침 및 라우팅 데이터셋 검증."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from bot.core.agent_defaults import CORE_ORCHESTRATOR_ROOM_ID, _builtin_defaults
from bot.core.agent_instructions import build_agent_runtime_instruction
from bot.engine.engine_drivers import _load_instruction_file

ROOT_DIR = Path(__file__).resolve().parent.parent


class TestMasterRoutingConfig(unittest.TestCase):
    def test_core_defaults_inherit_helium_and_low_effort(self) -> None:
        from bot.engine.engine_drivers import AGY_DEFAULT_MODEL
        core = _builtin_defaults()[CORE_ORCHESTRATOR_ROOM_ID]
        self.assertEqual(AGY_DEFAULT_MODEL, "gemini-helium")
        self.assertIsNone(core["model"])
        self.assertEqual(core["effort"], "low")
        self.assertIsNone(core["childModel"])
        self.assertEqual(core["childEffort"], "medium")
        self.assertFalse(core["injectChildTemplate"])

    def test_core_runtime_instruction_avoids_self_parent_and_inactive_template(self) -> None:
        defaults = _builtin_defaults()
        rendered = build_agent_runtime_instruction(defaults[CORE_ORCHESTRATOR_ROOM_ID], agents_map=defaults)
        self.assertIn("--parent <전문가ID>", rendered)
        self.assertNotIn("--parent __core__ --model gemini-helium --effort low", rendered)
        self.assertNotIn("자동 주입 비활성", rendered)
        self.assertIn("내부 ID 노출 금지", rendered)

    def test_orchestrator_instruction_uses_table_fewshot_and_post_consolidation_map(self) -> None:
        orch = _load_instruction_file("orchestrator")
        self.assertIn("고속 라우팅", orch)
        self.assertIn("Few-Shot", orch)
        self.assertIn("스킨케어", orch)
        self.assertIn("악보", orch)
        self.assertIn("__expert_vault__", orch)
        self.assertIn("__expert_coding__", orch)
        self.assertIn("session-ctl fanout", orch)
        self.assertIn("정적 규칙 복사 금지", orch)
        self.assertIn("과업 목표·첨부 경로·파라미터만 간결히 전달", orch)
        self.assertIn("--wait", orch)

    def test_benchmark_dataset_post_consolidation_schema(self) -> None:
        cases_path = ROOT_DIR / "scripts" / "bench_master_routing_cases.json"
        data = json.loads(cases_path.read_text(encoding="utf-8"))
        cases = data["cases"]
        self.assertGreaterEqual(len(cases), 40)
        self.assertLessEqual(len(cases), 60)
        legacy = {"__custom_skincare__", "__custom_sheet_music__", "__expert_general__"}
        for c in cases:
            self.assertTrue(c.get("id"))
            self.assertTrue(c.get("text"))
            self.assertTrue(c.get("expected_actions"))
            for p in c.get("expected_parents", []):
                self.assertNotIn(p, legacy, f"Legacy agent ID in {c['id']}: {p}")


if __name__ == "__main__":
    unittest.main()
