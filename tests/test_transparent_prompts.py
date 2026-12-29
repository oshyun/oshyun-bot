"""시스템 프롬프트 및 인스트럭션 투명 조회/수정/복원 통합 관리 체계 단위 테스트."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

import bot.core.agent_configs as agent_configs
import bot.core.paths as paths
from bot.web.orchestrator import (
    handle_prompt_detail,
    handle_prompt_reset,
    handle_prompt_save,
    handle_prompts_list,
)


class TestTransparentSystemPrompts(AioHTTPTestCase):
    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp(prefix="test_prompts_")
        self.state_dir = os.path.join(self.test_dir, "state")
        self.custom_dir = os.path.join(self.state_dir, "custom_instructions")
        self.runtime_dir = os.path.join(self.state_dir, "agent_instructions")
        self.configs_file = os.path.join(self.state_dir, "agent_configs.json")
        os.makedirs(self.custom_dir, exist_ok=True)
        os.makedirs(self.runtime_dir, exist_ok=True)

        self._patchers = [
            patch("bot.core.paths.STATE_DIR", self.state_dir),
            patch("bot.core.paths.CUSTOM_INSTRUCTIONS_DIR", self.custom_dir),
            patch("bot.core.paths.RUNTIME_INSTRUCTIONS_DIR", self.runtime_dir),
            patch("bot.core.paths.AGENT_CONFIGS_FILE", self.configs_file),
            patch("bot.core.agent_configs.CUSTOM_INSTRUCTIONS_DIR", self.custom_dir),
            patch("bot.core.agent_configs.RUNTIME_INSTRUCTIONS_DIR", self.runtime_dir),
            patch("bot.core.agent_configs.AGENT_CONFIGS_FILE", self.configs_file),
        ]
        for p in self._patchers:
            p.start()

        super().setUp()

    def tearDown(self) -> None:
        super().tearDown()
        for p in reversed(self._patchers):
            p.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def get_application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/prompts", handle_prompts_list)
        app.router.add_get("/api/prompts/detail", handle_prompt_detail)
        app.router.add_post("/api/prompts/save", handle_prompt_save)
        app.router.add_post("/api/prompts/reset", handle_prompt_reset)
        return app

    async def test_list_all_prompt_layers(self) -> None:
        """전체 프롬프트 레이어(공통/채널/에이전트) 목록 조회가 정상 동작하는지 검증."""
        import bot.core.agent_configs as agent_configs
        agent_configs.upsert_agent_config({"id": "__expert_vault__", "name": "세컨브레인"})
        agent_configs.upsert_agent_config({"id": "__expert_coding__", "name": "봇개발"})

        resp = await self.client.get("/api/prompts")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data.get("ok"))
        prompts = data.get("prompts", [])
        self.assertGreaterEqual(len(prompts), 4)

        ids = [p["id"] for p in prompts]
        self.assertIn("common", ids)
        self.assertIn("web", ids)
        self.assertIn("__core__", ids)
        self.assertIn("__expert_vault__", ids)
        self.assertIn("__expert_coding__", ids)

    async def test_get_prompt_layer_detail_and_assembly(self) -> None:
        """특정 프롬프트(common 및 __expert_vault__)의 상세 조회 및 결합 프롬프트 분해 검증."""
        resp = await self.client.get("/api/prompts/detail?id=common")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        detail = data["detail"]
        self.assertEqual(detail["id"], "common")
        self.assertIn("assembledSystemPrompt", detail)
        self.assertGreater(detail["assembledCharCount"], 0)

        # 에이전트 상세 조회
        resp_ag = await self.client.get("/api/prompts/detail?id=__expert_vault__&sampleTask=식재료점검")
        self.assertEqual(resp_ag.status, 200)
        data_ag = await resp_ag.json()
        self.assertTrue(data_ag["ok"])
        detail_ag = data_ag["detail"]
        self.assertEqual(detail_ag["id"], "__expert_vault__")
        self.assertIn("layers", detail_ag)
        self.assertGreaterEqual(len(detail_ag["layers"]), 2)
        self.assertIn("childPreview", detail_ag)
        self.assertIn("식재료점검", detail_ag["childPreview"]["assembledChildUserPrompt"])

    async def test_custom_save_and_reset_global_instruction(self) -> None:
        """공통 지침(common) 커스텀 저장 시 런타임 파일 생성 및 기본값 복원 검증."""
        custom_content = "# 사용자 정의 공통 시스템 지침\n1. 핵심 요약부터 보고하라."
        save_resp = await self.client.post(
            "/api/prompts/save",
            json={"id": "common", "content": custom_content},
        )
        self.assertEqual(save_resp.status, 200)
        save_data = await save_resp.json()
        self.assertTrue(save_data["ok"])
        self.assertTrue(save_data["detail"]["isCustomized"])
        self.assertEqual(save_data["detail"]["currentContent"], custom_content)

        # 커스텀 파일이 실제로 기록되었는지 확인
        custom_file = Path(self.custom_dir) / "common" / "AGENTS.md"
        self.assertTrue(custom_file.is_file())
        self.assertEqual(custom_file.read_text(encoding="utf-8").strip(), custom_content)

        # 기본값으로 복원
        reset_resp = await self.client.post("/api/prompts/reset", json={"id": "common"})
        self.assertEqual(reset_resp.status, 200)
        reset_data = await reset_resp.json()
        self.assertTrue(reset_data["ok"])
        self.assertFalse(reset_data["detail"]["isCustomized"])
        self.assertFalse(custom_file.is_file())

    async def test_custom_save_and_reset_agent_instruction(self) -> None:
        """에이전트 지침(__expert_coding__) 수정 저장 및 초기화 검증."""
        import bot.core.agent_configs as agent_configs
        agent_configs.upsert_agent_config({"id": "__expert_coding__", "name": "봇개발"})
        custom_agent_sys = "# 봇개발 전용 커스텀 지침\n- 워크트리 규칙을 철저히 준수하라."
        custom_child_tpl = "[하위 워커 지침]\n1. 테스트 전수 통과 확인"
        save_resp = await self.client.post(
            "/api/prompts/save",
            json={
                "id": "__expert_coding__",
                "content": custom_agent_sys,
                "childPromptTemplate": custom_child_tpl,
            },
        )
        self.assertEqual(save_resp.status, 200)
        save_data = await save_resp.json()
        self.assertTrue(save_data["ok"])
        detail = save_data["detail"]
        self.assertEqual(detail["currentContent"], custom_agent_sys)
        self.assertEqual(detail["childPreview"]["childPromptTemplate"], custom_child_tpl)

        # 복원
        reset_resp = await self.client.post("/api/prompts/reset", json={"id": "__expert_coding__"})
        self.assertEqual(reset_resp.status, 200)
        reset_data = await reset_resp.json()
        self.assertTrue(reset_data["ok"])
        self.assertFalse(reset_data["detail"]["isCustomized"])

    def test_engine_drivers_uses_custom_instruction(self) -> None:
        """커스텀 지침 파일 존재 시 engine_drivers.get_instruction_dir가 커스텀 경로를 반환하는지 검증."""
        from bot.engine.engine_drivers import get_instruction_dir

        # 커스텀 없을 때는 리포지토리 기본 경로
        default_dir = get_instruction_dir("common")
        self.assertIn("src/bot/instructions/common", default_dir)

        # 커스텀 파일 생성
        custom_target = Path(self.custom_dir) / "common"
        custom_target.mkdir(parents=True, exist_ok=True)
        (custom_target / "AGENTS.md").write_text("# Custom common", encoding="utf-8")

        custom_dir = get_instruction_dir("common")
        self.assertEqual(custom_dir, str(custom_target))


class TestPromptDefaultsAndRuntimeMetadata(unittest.IsolatedAsyncioTestCase):
    def test_core_defaults_inherit_helium_and_low_effort(self) -> None:
        from bot.core.agent_defaults import CORE_ORCHESTRATOR_ROOM_ID, _builtin_defaults
        from bot.engine.engine_drivers import AGY_DEFAULT_MODEL

        core = _builtin_defaults()[CORE_ORCHESTRATOR_ROOM_ID]
        self.assertEqual(AGY_DEFAULT_MODEL, "gemini-helium")
        self.assertIsNone(core["model"])
        self.assertEqual(core["effort"], "low")
        self.assertIsNone(core["childModel"])
        self.assertEqual(core["childEffort"], "medium")
        self.assertFalse(core["injectChildTemplate"])

    async def test_subagent_runtime_metadata_injected(self) -> None:
        """하위 작업 세션(parentAgentId 및 taskId 보유) 실행 시 필수 동적 메타데이터가 주입되는지 검증."""
        import contextlib
        from unittest.mock import MagicMock
        import bot.web.execution as web_execution
        import bot.web.rooms as web_rooms
        import bot.web.turn_execution as web_turn_execution
        try:
            import bot.web.server as web_server
        except Exception:
            web_server = None

        captured_prompts: list[str] = []
        captured_kwargs: list[dict] = []

        def mock_spawn(prompt, session_id, **kwargs):
            captured_prompts.append(prompt)
            captured_kwargs.append(kwargs)
            fake_proc = MagicMock()
            fake_proc.pid = 99999
            fake_proc.poll.return_value = 0
            return fake_proc

        mock_db = MagicMock()
        mock_db.get_room.return_value = {
            "id": "child-room-1",
            "parentAgentId": "__expert_coding__",
            "title": "기능 구현 작업",
            "sessionId": "sess-child-1",
        }
        mock_db.add_message.return_value = 101
        mock_db.get_message.return_value = None

        mods = [web_execution]
        if web_server is not None:
            mods.append(web_server)

        with contextlib.ExitStack() as stack:
            for mod in mods:
                stack.enter_context(patch.object(mod, "spawn_agent", side_effect=mock_spawn))
                stack.enter_context(patch.object(mod, "chat_db", mock_db))
                stack.enter_context(patch.object(mod, "watch_agent", return_value={"result": "성공", "session_id": "sess-child-1"}))
                stack.enter_context(patch.object(mod, "broadcast_ws_json", return_value=None))
            stack.enter_context(patch.object(web_rooms, "chat_db", mock_db))
            stack.enter_context(patch.object(web_turn_execution, "_save_web_job", MagicMock()))
            stack.enter_context(patch.object(web_turn_execution, "_remove_web_job", MagicMock()))

            await web_execution.execute_chat_turn(
                user_text="[테스트: test_transparent_prompts] 하위 코딩 세션 메타데이터 주입 검증 — 버그를 수정해줘.",
                is_voice_mode=False,
                room_id="child-room-1",
                channel="orchestrator",
                task_id="task-test-777",
            )

        self.assertTrue(len(captured_prompts) > 0)
        injected_prompt = captured_prompts[0]
        self.assertIn("[런타임 작업 메타데이터]", injected_prompt)
        self.assertIn("부모 에이전트(보고 대상): __expert_coding__", injected_prompt)
        self.assertIn("작업 ID: task-test-777", injected_prompt)
        self.assertIn("버그를 수정해줘.", injected_prompt)

        extra_env = captured_kwargs[0].get("extra_env", {})
        self.assertEqual(extra_env.get("OSHYUN_PARENT_AGENT_ID"), "__expert_coding__")
        self.assertEqual(extra_env.get("OSHYUN_TASK_ID"), "task-test-777")
        self.assertEqual(extra_env.get("OSHYUN_AGENT_ROOM_ID"), "child-room-1")


if __name__ == "__main__":
    unittest.main()
