"""하위 세션의 기본 effort(medium) 및 send/재사용 시 기존 모델·effort 보존 회귀 테스트."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from bot.core.agent_defaults import CORE_ORCHESTRATOR_ROOM_ID, _builtin_defaults
from bot.web.orchestrator_dispatch import _parse_dispatch_options, _prepare_send_target


class TestSubsessionEffortPreservation(unittest.IsolatedAsyncioTestCase):
    def test_core_child_effort_defaults_to_medium_while_router_stays_low(self) -> None:
        core = _builtin_defaults()[CORE_ORCHESTRATOR_ROOM_ID]
        self.assertEqual(core["effort"], "low")
        self.assertEqual(core["childEffort"], "medium")

    async def test_send_without_effort_preserves_existing_child_room_model_and_effort(self) -> None:
        existing_room = {
            "id": "room-coding-123",
            "title": "앱 네이티브 당겨서 새로고침 전환",
            "sessionId": "sess-1",
            "parentAgentId": "__expert_coding__",
            "model": "gemini-4-neon",
            "effort": "medium",
        }
        mock_db = MagicMock()
        core_low_cfg = {
            "id": CORE_ORCHESTRATOR_ROOM_ID,
            "effort": "low",
            "childModel": None,
            "childEffort": "low",
        }

        with patch("bot.web.orchestrator_dispatch.agent_configs.get_agent_config", return_value=core_low_cfg), \
             patch("bot.web.orchestrator_dispatch.agent_configs.compose_child_dispatch_prompt", side_effect=lambda _p, m, **_kw: m), \
             patch("bot.web.orchestrator_dispatch._get_mod_attr", return_value=lambda _t: existing_room):
            opts, err = _parse_dispatch_options({"action": "send", "target": "room-coding-123", "message": "후속 지시"})
            self.assertIsNone(err)
            assert opts is not None
            tgt, err2 = await _prepare_send_target(MagicMock(), {"target": "room-coding-123"}, opts, mock_db)
            self.assertIsNone(err2)
            assert tgt is not None

        # explicit_model/explicit_effort가 없으면 기존 방 DB model/effort를 덮어쓰지 않아야 함
        mock_db.update_room.assert_not_called()
        self.assertEqual(tgt["clean_model"], "gemini-4-neon")
        self.assertEqual(tgt["clean_effort"], "medium")

    async def test_send_with_explicit_effort_updates_existing_room(self) -> None:
        existing_room = {
            "id": "room-coding-123",
            "title": "테스트 방",
            "sessionId": "sess-1",
            "parentAgentId": "__expert_coding__",
            "model": "gemini-helium",
            "effort": "medium",
        }
        mock_db = MagicMock()
        core_cfg = {
            "id": CORE_ORCHESTRATOR_ROOM_ID,
            "effort": "low",
            "childModel": None,
            "childEffort": "medium",
        }

        with patch("bot.web.orchestrator_dispatch.agent_configs.get_agent_config", return_value=core_cfg), \
             patch("bot.web.orchestrator_dispatch.agent_configs.compose_child_dispatch_prompt", side_effect=lambda _p, m, **_kw: m), \
             patch("bot.web.orchestrator_dispatch._get_mod_attr", return_value=lambda _t: existing_room):
            opts, err = _parse_dispatch_options({
                "action": "send",
                "target": "room-coding-123",
                "message": "심층 분석",
                "effort": "high",
            })
            self.assertIsNone(err)
            assert opts is not None
            tgt, err2 = await _prepare_send_target(MagicMock(), {"target": "room-coding-123"}, opts, mock_db)
            self.assertIsNone(err2)
            assert tgt is not None

        mock_db.update_room.assert_called_once_with("room-coding-123", model=None, effort="high")
        self.assertEqual(tgt["clean_effort"], "high")


if __name__ == "__main__":
    unittest.main()
