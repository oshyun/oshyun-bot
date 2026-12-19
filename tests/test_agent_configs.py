import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.core.paths as paths
import bot.master.master_memory as master_memory
import bot.master.master_tasks as master_tasks
import bot.web.orchestrator as web_orchestrator


class DummyRequest:
    def __init__(self, body=None, query=None, match_info=None, method="POST"):
        self._body = body or {}
        self.query = query or {}
        self.match_info = match_info or {}
        self.method = method

    async def json(self):
        return self._body


class TestAgentConfigsSystem(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.vault_dir = self.tmp_path / "vault"
        self.code_dir = self.tmp_path / "code"
        self.state_dir = self.tmp_path / "state"
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.code_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)

        self.cfg_file = self.state_dir / "agent_configs.json"
        self.runtime_instr_dir = self.state_dir / "agent_instructions"
        self.db_file = self.state_dir / "chat.db"
        self.tasks_file = self.state_dir / "master_tasks.json"
        self.memory_file = self.state_dir / "master_memory.json"

        self.patchers = [
            mock.patch.object(paths, "WORKDIR", str(self.vault_dir)),
            mock.patch.object(paths, "CODEDIR", str(self.code_dir)),
            mock.patch.object(paths, "STATE_DIR", str(self.state_dir)),
            mock.patch.object(paths, "AGENT_CONFIGS_FILE", str(self.cfg_file)),
            mock.patch.object(paths, "RUNTIME_INSTRUCTIONS_DIR", str(self.runtime_instr_dir)),
            mock.patch.object(paths, "CHAT_DB_FILE", str(self.db_file)),
            mock.patch.object(paths, "MASTER_TASKS_FILE", str(self.tasks_file)),
            mock.patch.object(paths, "MASTER_MEMORY_FILE", str(self.memory_file)),
            mock.patch.object(agent_configs, "WORKDIR", str(self.vault_dir)),
            mock.patch.object(agent_configs, "CODEDIR", str(self.code_dir)),
            mock.patch.object(agent_configs, "AGENT_CONFIGS_FILE", str(self.cfg_file)),
            mock.patch.object(agent_configs, "RUNTIME_INSTRUCTIONS_DIR", str(self.runtime_instr_dir)),
            mock.patch.object(chat_db, "CHAT_DB_FILE", str(self.db_file)),
            mock.patch.object(master_tasks, "MASTER_TASKS_FILE", str(self.tasks_file)),
            mock.patch.object(master_memory, "MASTER_MEMORY_FILE", str(self.memory_file)),
        ]
        for p in self.patchers:
            p.start()
        chat_db.init_db()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp_dir.cleanup()

    def test_builtin_agents_loaded_and_customizable(self):
        configs = agent_configs.list_agent_configs()
        ids = [c["id"] for c in configs]
        # 초기 빈 상태에서는 __core__만 자동 생성되고 나머지 에이전트 시드는 없음
        self.assertEqual(ids, ["__core__"])

        # 세컨브레인 하위 프롬프트 템플릿 및 모델 수정
        updated = agent_configs.upsert_agent_config(
            {
                "id": "__expert_vault__",
                "name": "세컨브레인 커스텀",
                "roleDescription": "볼트 및 가계부 심층 관리",
                "childModel": "gemini-3.8-flash",
                "childEffort": "high",
                "childPromptTemplate": "[세컨브레인 워커 특별 규칙]\n- 반드시 표로 요약할 것",
                "injectChildTemplate": True,
            }
        )
        self.assertEqual(updated["name"], "세컨브레인 커스텀")
        self.assertEqual(updated["childEffort"], "high")
        self.assertIn("표로 요약할 것", updated["childPromptTemplate"])

        # 하위 프롬프트 조립 확인
        assembled = agent_configs.compose_child_dispatch_prompt(
            "__expert_vault__", "오늘 식재료 재고 정리해줘"
        )
        self.assertIn("[세컨브레인 워커 특별 규칙]", assembled)
        self.assertIn("[작업 지시]\n오늘 식재료 재고 정리해줘", assembled)

        # 주입 비활성화(raw_prompt=True) 시 원문만 전달
        raw_only = agent_configs.compose_child_dispatch_prompt(
            "__expert_vault__", "오늘 식재료 재고 정리해줘", raw_prompt=True
        )
        self.assertEqual(raw_only, "오늘 식재료 재고 정리해줘")

        # 초기 기본값 복원 확인
        reset_cfg = agent_configs.reset_builtin_agent_config("__expert_vault__")
        self.assertEqual(reset_cfg["name"], "세컨브레인")
        self.assertEqual(reset_cfg["childEffort"], "medium")

    def test_custom_agent_lifecycle_and_workdir_resolution(self):
        # 볼트 하위 상대 경로로 신규 커스텀 에이전트 생성
        created = agent_configs.upsert_agent_config(
            {
                "name": "가계부 분석가",
                "emoji": "💰",
                "parentAgentId": "__expert_vault__",
                "roleDescription": "월간 지출 및 예산 분석 전담",
                "workdir": "금융/가계부",
                "model": "gemini-3.8-flash",
                "effort": "medium",
                "childModel": "gemini-3.8-flash",
                "childEffort": "low",
                "childPromptTemplate": "[가계부 워커 규칙]\n1. 금액 단위를 명확히 표기한다.",
                "systemPrompt": "# 가계부 분석가 지침\n항상 예산 대비 지출 비율을 계산한다.",
            }
        )
        custom_id = created["id"]
        self.assertTrue(custom_id.startswith("__custom_"))
        self.assertTrue(custom_id.endswith("__"))
        self.assertFalse(created["builtin"])
        expected_workdir = os.path.abspath(str(self.vault_dir / "금융/가계부"))
        self.assertEqual(created["workdir"], expected_workdir)

        # 런타임 AGENTS.md 동기화 확인
        runtime_dir = agent_configs.get_runtime_instruction_dir(custom_id)
        self.assertIsNotNone(runtime_dir)
        agents_md = Path(runtime_dir) / "AGENTS.md"
        self.assertTrue(agents_md.exists())
        self.assertIn("가계부 분석가 지침", agents_md.read_text(encoding="utf-8"))

        # child_default_workdir 연동 확인
        self.assertEqual(
            paths.child_default_workdir(custom_id),
            expected_workdir,
        )

        # 프롬프트 투명성 미리보기 검증
        preview = agent_configs.build_agent_prompt_preview(
            custom_id, sample_task="이번 달 카드값 합계 계산해줘"
        )
        self.assertEqual(preview["agentId"], custom_id)
        self.assertTrue(preview["injectChildTemplate"])
        self.assertIn("[가계부 워커 규칙]", preview["assembledChildUserPrompt"])
        self.assertIn("이번 달 카드값 합계 계산해줘", preview["assembledChildUserPrompt"])
        self.assertIn(f"--parent {custom_id}", preview["spawnCliExample"])

        # 최상위 마스터(__core__)만 삭제 불가
        with self.assertRaises(ValueError):
            agent_configs.delete_custom_agent_config("__core__")

        # 비-마스터 기본 에이전트(__expert_general__) 및 커스텀 에이전트 모두 삭제 가능
        agent_configs.upsert_agent_config({"id": "__expert_general__", "name": "일반 대화"})
        self.assertTrue(agent_configs.delete_custom_agent_config("__expert_general__"))
        self.assertIsNone(agent_configs.get_agent_config("__expert_general__"))

        # 커스텀 에이전트 삭제 확인
        deleted = agent_configs.delete_custom_agent_config(custom_id)
        self.assertTrue(deleted)
        self.assertIsNone(agent_configs.get_agent_config(custom_id))

    async def test_api_handlers_and_dispatch_prompt_injection(self):
        # 1. POST /api/orchestrator/agents (신규 에이전트 생성)
        req_create = DummyRequest(
            body={
                "action": "upsert",
                "name": "독서 비서",
                "emoji": "📚",
                "parentAgentId": "__core__",
                "roleDescription": "독서 노트 요약 및 인사이트 정리",
                "childModel": "gemini-3.8-flash",
                "childEffort": "low",
                "childPromptTemplate": "[독서 비서 워커 규칙]\n- 핵심 문장 3개를 인용할 것",
                "injectChildTemplate": True,
            }
        )
        with mock.patch("bot.web.execution.broadcast_ws_json", new=mock.AsyncMock()):
            resp_create = await web_orchestrator.handle_orchestrator_agent_upsert(req_create)
        data_create = json.loads(resp_create.text)
        self.assertTrue(data_create["ok"])
        custom_agent = data_create["agent"]
        custom_id = custom_agent["id"]
        self.assertIn(custom_id, data_create["orchestratorRoomIds"])

        # 2. POST /api/orchestrator/agents/preview
        req_prev = DummyRequest(
            body={
                "agentId": custom_id,
                "sampleTask": "최근 읽은 책 요약해줘",
            }
        )
        resp_prev = await web_orchestrator.handle_orchestrator_agent_preview(req_prev)
        data_prev = json.loads(resp_prev.text)
        self.assertTrue(data_prev["ok"])
        self.assertIn("[독서 비서 워커 규칙]", data_prev["preview"]["assembledChildUserPrompt"])

        # 3. POST /api/orchestrator/dispatch — 커스텀 에이전트를 부모로 스폰 시 childPromptTemplate 자동 주입 및 childEffort 적용 검증
        captured_enqueue = {}

        async def fake_enqueue_room_turn(**kwargs):
            captured_enqueue.update(kwargs)
            return {"already_running": False, "queue_size": 0}

        req_dispatch = DummyRequest(
            body={
                "action": "spawn",
                "parentAgentId": custom_id,
                "title": "독서 요약 워커",
                "prompt": "사피엔스 노트 요약해줘",
                "wait": False,
            }
        )
        import contextlib

        patches = [
            mock.patch("bot.web.execution.broadcast_ws_json", new=mock.AsyncMock()),
            mock.patch("bot.web.execution.enqueue_room_turn", side_effect=fake_enqueue_room_turn),
        ]

        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            resp_disp = await web_orchestrator.handle_orchestrator_dispatch(req_dispatch)
        data_disp = json.loads(resp_disp.text)
        self.assertTrue(data_disp["ok"])
        self.assertEqual(data_disp["parentAgentId"], custom_id)
        self.assertIn("[독서 비서 워커 규칙]", captured_enqueue["user_text"])
        self.assertIn("사피엔스 노트 요약해줘", captured_enqueue["user_text"])
        self.assertEqual(captured_enqueue["effort"], "low")

        # 4. POST /api/orchestrator/agents/delete
        req_del = DummyRequest(body={"agentId": custom_id, "deleteRoom": True})
        with mock.patch("bot.web.execution.broadcast_ws_json", new=mock.AsyncMock()):
            resp_del = await web_orchestrator.handle_orchestrator_agent_delete(req_del)
        data_del = json.loads(resp_del.text)
        self.assertTrue(data_del["ok"])
        self.assertNotIn(custom_id, data_del["orchestratorRoomIds"])

    def test_nested_agent_hierarchy_and_parent_reassignment(self):
        """세컨브레인 산하 에이전트 및 중첩 하위 에이전트 생성, 부모 삭제 시 마스터 재배치 검증."""
        # 1. 세컨브레인 산하 화장품 에이전트 생성
        cosmetics = agent_configs.upsert_agent_config(
            {
                "name": "화장품 분석가",
                "emoji": "💄",
                "parentAgentId": "__expert_vault__",
                "roleDescription": "화장품 성분 및 재고 관리",
            }
        )
        cosmetics_id = cosmetics["id"]
        self.assertEqual(cosmetics["parentAgentId"], "__expert_vault__")

        # 2. 화장품 에이전트 산하 스킨케어 에이전트 생성 (N-Level 중첩 계층)
        skincare = agent_configs.upsert_agent_config(
            {
                "name": "스킨케어 루틴",
                "emoji": "🧴",
                "parentAgentId": cosmetics_id,
                "roleDescription": "스킨케어 루틴 최적화",
            }
        )
        skincare_id = skincare["id"]
        self.assertEqual(skincare["parentAgentId"], cosmetics_id)

        # 3. 중간 부모(화장품 에이전트) 삭제 시 하위(스킨케어)가 __core__로 안전하게 재배치되는지 확인
        deleted = agent_configs.delete_custom_agent_config(cosmetics_id)
        self.assertTrue(deleted)
        reloaded_skincare = agent_configs.get_agent_config(skincare_id)
        self.assertIsNotNone(reloaded_skincare)
        self.assertEqual(reloaded_skincare["parentAgentId"], "__core__")

    def test_cycle_prevention_in_agent_hierarchy(self):
        """에이전트 계층 설정 시 순환 참조(A->B->A, 자기자신 등) 방지 및 마스터 폴백 검증."""
        # 1. 에이전트 A 생성 (부모: 마스터)
        agent_a = agent_configs.upsert_agent_config(
            {"name": "에이전트A", "parentAgentId": "__core__"}
        )
        id_a = agent_a["id"]

        # 2. 에이전트 B 생성 (부모: A)
        agent_b = agent_configs.upsert_agent_config(
            {"name": "에이전트B", "parentAgentId": id_a}
        )
        id_b = agent_b["id"]
        self.assertEqual(agent_b["parentAgentId"], id_a)

        # 3. A의 부모를 B로 변경 시도 (A -> B -> A 순환)
        updated_a = agent_configs.upsert_agent_config(
            {"id": id_a, "parentAgentId": id_b}
        )
        # 순환 감지되어 마스터(__core__)로 안전하게 유지/폴백됨
        self.assertEqual(updated_a["parentAgentId"], "__core__")

        # 4. 자기 자신을 부모로 지정 시도
        self_parent = agent_configs.upsert_agent_config(
            {"id": id_b, "parentAgentId": id_b}
        )
        self.assertEqual(self_parent["parentAgentId"], "__core__")

    def test_custom_agent_subchat_spawn_instruction_enforcement(self):
        """커스텀 전문가 에이전트가 systemPrompt 유무와 무관하게 하위 채팅 스폰(session-ctl spawn) 프로토콜을 탑재하는지 검증."""
        import bot.engine.engine_drivers as engine_drivers
        from bot.engine.engine_drivers import get_system_prompt

        # 1. systemPrompt가 비어 있는 화장품 전문가 에이전트 생성
        cosmetics = agent_configs.upsert_agent_config(
            {
                "name": "화장품",
                "emoji": "💄",
                "parentAgentId": "__expert_vault__",
                "roleDescription": "화장품 성분 분석 및 루틴 추천",
                "systemPrompt": "",
                "childModel": "gemini-3.8-flash",
                "childEffort": "medium",
            }
        )
        cosmetics_id = cosmetics["id"]

        eff_prompt = agent_configs.get_effective_agent_system_prompt(cosmetics_id)
        self.assertIn("session-ctl spawn", eff_prompt)
        self.assertIn(f"--parent {cosmetics_id}", eff_prompt)
        self.assertIn("~시켜", eff_prompt)
        self.assertIn("사전 탐색 제로", eff_prompt)
        self.assertIn("--wait", eff_prompt)

        # get_agent_instruction_content 호환성 검증
        content = agent_configs.get_agent_instruction_content(cosmetics_id)
        self.assertIsNotNone(content)
        self.assertIn("session-ctl spawn", content)

        # 런타임 AGENTS.md 파일 동기화 내용 검증
        rt_dir = agent_configs.get_runtime_instruction_dir(cosmetics_id)
        self.assertIsNotNone(rt_dir)
        agents_md_text = (Path(rt_dir) / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents_md_text.strip(), eff_prompt.strip())

        # engine_drivers._resolve_system_prompt 및 get_system_prompt 호출 시 실효 프롬프트 반영 검증
        engine_sys = get_system_prompt(agent_id=cosmetics_id)
        self.assertIn("session-ctl spawn", engine_sys)
        self.assertIn(f"--parent {cosmetics_id}", engine_sys)
        resolved_sys = engine_drivers._resolve_system_prompt(agent_id=cosmetics_id)
        self.assertEqual(engine_sys, resolved_sys)

        # 2. 사용자가 도메인 특화 systemPrompt를 입력한 경우 (프로토콜 + 도메인 지침 결합)
        updated = agent_configs.upsert_agent_config(
            {
                "id": cosmetics_id,
                "systemPrompt": "# 화장품 전문가 도메인 수칙\n- 레티날과 비타민C는 동시 사용을 금지한다.",
            }
        )
        eff_prompt_domain = agent_configs.get_effective_agent_system_prompt(cosmetics_id)
        self.assertIn("화장품 전문가 도메인 수칙", eff_prompt_domain)
        self.assertIn("레티날과 비타민C", eff_prompt_domain)
        self.assertIn("session-ctl spawn", eff_prompt_domain)
        self.assertIn("~시켜", eff_prompt_domain)
        self.assertIn(f"--parent {cosmetics_id}", eff_prompt_domain)

    async def test_room_settings_default_inheritance_and_reset(self):
        """대화방 설정에서 모델/Effort 복원 시 에이전트 계층의 기본값이 올바르게 계산·적용되는지 검증."""
        import bot.web.rooms as web_rooms

        # 1. 커스텀 코딩 하위 에이전트 생성 (상위: __expert_coding__)
        custom_coder = agent_configs.upsert_agent_config({
            "name": "고난도코더",
            "parentAgentId": "__expert_coding__",
            "model": "gemini-4-neon",
            "effort": "high",
            "childModel": "gemini-4-hydrogen",
            "childEffort": "xhigh",
        })
        coder_id = custom_coder["id"]

        # 2. chat.db에 방 생성 (오케스트레이터 방 & 자식 방)
        chat_db.get_or_create_room(coder_id, title="고난도코더 에이전트")
        chat_db.get_or_create_room(
            "room-sub-task",
            title="고난도 작업 서브챗",
            parent_agent_id=coder_id,
            model="gemini-3.8-flash",
            effort="low",
        )

        # 3. _load_chat_rooms_index() 호출 시 defaultModel/defaultEffort 확인
        rooms = web_rooms._load_chat_rooms_index()
        coder_room = next(r for r in rooms if r["id"] == coder_id)
        sub_room = next(r for r in rooms if r["id"] == "room-sub-task")

        # 에이전트 본체 방의 기본값은 해당 에이전트의 model/effort
        self.assertEqual(coder_room["defaultModel"], "gemini-4-neon")
        self.assertEqual(coder_room["defaultEffort"], "high")

        # 자식 방의 기본값은 부모 에이전트의 childModel/childEffort
        self.assertEqual(sub_room["defaultModel"], "gemini-4-hydrogen")
        self.assertEqual(sub_room["defaultEffort"], "xhigh")

        # 4. 자식 방 설정 초기화(복원) API 호출 시 (model="", effort="")
        req = DummyRequest(body={"roomId": "room-sub-task", "model": "", "effort": ""})
        resp = await web_rooms.handle_api_room_settings(req)
        data = json.loads(resp.text)
        self.assertTrue(data["ok"])
        self.assertIsNone(data["model"])
        self.assertIsNone(data["effort"])
        self.assertEqual(data["defaultModel"], "gemini-4-hydrogen")
        self.assertEqual(data["defaultEffort"], "xhigh")

        # 5. DB에서 모델 오버라이드가 제거되었는지 확인
        sub_db = chat_db.get_room("room-sub-task")
        self.assertIsNone(sub_db.get("model"))
        self.assertIsNone(sub_db.get("effort"))

    def test_master_and_cosmetics_native_agents_md_and_prompt_isolation(self):
        """마스터 에이전트의 볼트 마운트 제외 및 화장품 에이전트 workdir 내 AGENTS.md 존재 시에도
        전용 런타임 지침(agent_instructions)과 스폰 프로토콜·전용 systemPrompt가 보존·주입되는지 검증한다.
        """
        import bot.engine.engine_drivers as engine_drivers
        from bot.core.paths import INSTRUCTIONS_DIR, WORKDIR

        # 1. 마스터 에이전트 기본 workdir가 전용 인스트럭션 디렉토리인지 확인
        core_cfg = agent_configs.get_agent_config(agent_configs.CORE_ORCHESTRATOR_ROOM_ID)
        self.assertIsNotNone(core_cfg)
        orch_dir = os.path.join(INSTRUCTIONS_DIR, "orchestrator")
        self.assertEqual(core_cfg.get("workdir"), orch_dir)

        # 2. 화장품 에이전트 볼트 전용 디렉토리 및 AGENTS.md 보장 검증
        cosm_dir = agent_configs.ensure_cosmetics_agent_directory()
        self.assertTrue(os.path.isdir(cosm_dir))
        agents_md_path = os.path.join(cosm_dir, "AGENTS.md")
        self.assertTrue(os.path.isfile(agents_md_path))
        with open(agents_md_path, "r", encoding="utf-8") as f:
            md_text = f.read()
        self.assertIn("맞춤형 스킨케어", md_text)

        # 3. 화장품 에이전트 설정 등록 (전용 systemPrompt + workdir 자동 지정 확인, workdir/AGENTS.md 덮어쓰기 금지)
        custom_body_prompt = "# 화장품 전문가 본체 전용 지침\n- 레티날/리들샷 문의는 스킨케어 워커로 위임하라."
        cosm_agent = agent_configs.upsert_agent_config({
            "name": "화장품",
            "emoji": "💄",
            "parentAgentId": "__expert_vault__",
            "roleDescription": "맞춤 스킨케어 전문 에이전트",
            "childModel": "gemini-4-hydrogen",
            "childEffort": "medium",
            "systemPrompt": custom_body_prompt,
        })
        cosm_id = cosm_agent["id"]
        self.assertEqual(cosm_agent.get("workdir"), cosm_dir)
        self.assertEqual(cosm_agent.get("systemPrompt"), custom_body_prompt)

        # 4. get_runtime_instruction_dir는 workdir/AGENTS.md가 있더라도 전용 agent_instructions 디렉토리를 반환해야 함
        rt_dir = agent_configs.get_runtime_instruction_dir(cosm_id)
        self.assertIsNotNone(rt_dir)
        self.assertNotEqual(os.path.realpath(rt_dir), os.path.realpath(cosm_dir))
        self.assertTrue(rt_dir.startswith(str(self.runtime_instr_dir)))
        eff_prompt = agent_configs.get_effective_agent_system_prompt(cosm_id)
        self.assertIn("화장품 전문가 본체 전용 지침", eff_prompt)
        self.assertIn("session-ctl spawn", eff_prompt)
        self.assertIn(f"--parent {cosm_id}", eff_prompt)

        # 5. AGYEngine에서 workdir은 cosm_dir로 설정되고 전용 런타임 지침이 --add-dir로 마운트되는지 확인
        agy_engine = engine_drivers.AGYEngine()
        agy_cmd = agy_engine.build_cmd(
            "오늘 저녁 루틴 추천해줘",
            session_id=None,
            workdir=cosm_dir,
            model="gemini-4-hydrogen",
            effort="medium",
            extra_args=None,
            slash_commands=False,
            sandbox=False,
            coding=False,
            agent_id=cosm_id,
        )
        self.assertEqual(agy_cmd["workdir"], cosm_dir)
        add_dir_indices = [i for i, arg in enumerate(agy_cmd["cmd"]) if arg == "--add-dir"]
        mounted = [os.path.realpath(agy_cmd["cmd"][i + 1]) for i in add_dir_indices]
        self.assertIn(os.path.realpath(rt_dir), mounted)

        # 마스터 에이전트는 거대 볼트 디렉토리를 workdir로 마운트하지 않음을 재확인
        master_agy_cmd = agy_engine.build_cmd(
            "마스터 브리핑",
            session_id=None,
            workdir=orch_dir,
            model="gemini-4-hydrogen",
            effort="medium",
            extra_args=None,
            slash_commands=False,
            sandbox=False,
            coding=False,
            orchestrator=True,
            agent_id=agent_configs.CORE_ORCHESTRATOR_ROOM_ID,
        )
        self.assertEqual(master_agy_cmd["workdir"], orch_dir)
        master_add_dir_indices = [i for i, arg in enumerate(master_agy_cmd["cmd"]) if arg == "--add-dir"]
        master_mounted = [master_agy_cmd["cmd"][i + 1] for i in master_add_dir_indices]
        self.assertNotIn(WORKDIR, master_mounted)

    def test_global_model_inheritance_and_add_dirs_deletion(self):
        """에이전트 기본 모델이 None(글로벌 따름)으로 상속되고, addDirs 수정 및 빈 배열 저장이 정상 동작하는지 검증."""
        # 1. 초기 기본값 검증: model과 childModel은 None
        cfg = agent_configs.get_agent_config(agent_configs.CORE_ORCHESTRATOR_ROOM_ID)
        self.assertIsNone(cfg.get("model"))
        self.assertIsNone(cfg.get("childModel"))

        # resolve_agent_model이 글로벌 모델(기본 fallback)을 반환하는지 확인
        resolved = agent_configs.resolve_agent_model(agent_configs.CORE_ORCHESTRATOR_ROOM_ID, default_model="gemini-3.8-flash")
        self.assertEqual(resolved, "gemini-3.8-flash")

        # 2. 세컨브레인 addDirs 추가 및 삭제 검증
        test_dir1 = str(self.vault_dir / "sub1")
        os.makedirs(test_dir1, exist_ok=True)
        updated = agent_configs.upsert_agent_config({
            "id": agent_configs.EXPERT_VAULT_ROOM_ID,
            "addDirs": [test_dir1, test_dir1],  # 중복 포함
        })
        # 중복 제거 확인
        self.assertEqual(updated["addDirs"], [test_dir1])

        # addDirs 빈 배열 전달 시 정상 삭제 확인
        cleared = agent_configs.upsert_agent_config({
            "id": agent_configs.EXPERT_VAULT_ROOM_ID,
            "addDirs": [],
        })
        self.assertEqual(cleared["addDirs"], [])
        reloaded = agent_configs.get_agent_config(agent_configs.EXPERT_VAULT_ROOM_ID)
        self.assertEqual(reloaded["addDirs"], [])

        # 3. 모델을 명시적으로 설정 후 다시 빈 문자열/None 전달 시 '글로벌 모델 따름'(None)으로 복원 확인
        with_model = agent_configs.upsert_agent_config({
            "id": agent_configs.EXPERT_VAULT_ROOM_ID,
            "model": "gemini-4-neon",
        })
        self.assertEqual(with_model["model"], "gemini-4-neon")

        back_to_global = agent_configs.upsert_agent_config({
            "id": agent_configs.EXPERT_VAULT_ROOM_ID,
            "model": "",
            "childModel": None,
        })
        self.assertIsNone(back_to_global["model"])
        self.assertIsNone(back_to_global["childModel"])

    def test_expert_coding_strict_delegation_overrides_repo_agents_md(self) -> None:
        """__expert_coding__은 workdir(리포 루트)의 AGENTS.md가 아닌 일원화된 런타임 지침 디렉토리와 무예외 위임 원칙을 사용한다."""
        import bot.core.agent_configs as agent_configs
        import bot.engine.engine_drivers as engine_drivers

        agent_configs.upsert_agent_config({
            "id": agent_configs.EXPERT_CODING_ROOM_ID,
            "name": "봇개발",
        })

        rt_dir = agent_configs.get_runtime_instruction_dir(agent_configs.EXPERT_CODING_ROOM_ID)
        self.assertIsNotNone(rt_dir)
        self.assertTrue(rt_dir.startswith(str(self.runtime_instr_dir)))

        eff_prompt = agent_configs.get_effective_agent_system_prompt(agent_configs.EXPERT_CODING_ROOM_ID)
        self.assertIn("예외 조항 0개", eff_prompt)
        self.assertIn("직접 파일 읽기·검색 전면 금지", eff_prompt)
        self.assertIn("최종 출력 전 자기 검증", eff_prompt)
        self.assertIn("session-ctl spawn", eff_prompt)

        fallback_prompt = engine_drivers._FALLBACK_EXPERT_CODING_PROMPT
        self.assertIn("예외 조항 0개", fallback_prompt)
        self.assertIn("최종 재확인", fallback_prompt)
        self.assertIn("--parent __expert_coding__", fallback_prompt)

    def test_hierarchical_dynamic_routing_and_ancestor_sync(self) -> None:
        """상위 에이전트(__core__, __expert_vault__)가 하위 전문가 목록을 동적 라우팅 맵으로 자동 인지·갱신하는지 검증."""
        agent_configs.upsert_agent_config({"id": "__expert_vault__", "name": "세컨브레인"})
        agent_configs.upsert_agent_config({"id": "__expert_coding__", "name": "봇개발"})
        cosm = agent_configs.upsert_agent_config({
            "id": "__custom_ebb5f245__",
            "name": "화장품",
            "emoji": "💄",
            "parentAgentId": "__expert_vault__",
            "roleDescription": "25종 스킨케어 루틴 및 성분 안전성 전담",
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
            "childPromptTemplate": "[화장품 워커 규칙]\n1. 쿨타임 원장을 확인하라.",
        })
        self.assertEqual(cosm["delegationMode"], "pure_orchestrator")
        self.assertTrue(cosm["canSpawnChildren"])

        # 세컨브레인은 직속 하위 전문가 __custom_ebb5f245__ 를 동적 라우팅 맵으로 인지해야 함
        vault_prompt = agent_configs.get_effective_agent_system_prompt("__expert_vault__")
        self.assertIn("하위 전문가 동적 라우팅 맵", vault_prompt)
        self.assertIn("__custom_ebb5f245__", vault_prompt)
        self.assertIn("25종 스킨케어 루틴 및 성분 안전성 전담", vault_prompt)

        # 마스터(__core__)도 계층 트리 내 세컨브레인 및 산하 화장품 전문가를 동적 인지해야 함
        core_prompt = agent_configs.get_effective_agent_system_prompt("__core__")
        self.assertIn("__expert_vault__", core_prompt)
        self.assertIn("__custom_ebb5f245__", core_prompt)

        # 하위 전문가 삭제 시 상위 라우팅 맵에서도 즉시 제거됨
        self.assertTrue(agent_configs.delete_custom_agent_config("__custom_ebb5f245__"))
        vault_prompt_after = agent_configs.get_effective_agent_system_prompt("__expert_vault__")
        self.assertNotIn("__custom_ebb5f245__", vault_prompt_after)

    def test_legacy_agent_configs_v1_to_v2_migration(self) -> None:
        """구버전(v1) agent_configs.json 로드 시 delegationMode/canSpawnChildren/모델/stale 프롬프트가 자연스럽게 마이그레이션되는지 검증."""
        legacy_payload = {
            "version": 1,
            "updatedAt": 1700000000.0,
            "agents": {
                "__core__": {
                    "id": "__core__",
                    "name": "마스터 오케스트레이터",
                    "workdir": str(self.vault_dir),
                    "model": "gemini-3.8-flash",
                    "childModel": "gemini-4-argon",
                    "systemPrompt": "오래된 지침 (12/31까지 Flash 50% 할인)",
                },
                "__expert_vault__": {
                    "id": "__expert_vault__",
                    "name": "세컨브레인",
                    "systemPrompt": "구버전 세컨브레인 (gemini-3.8-flash)",
                },
                "__custom_ebb5f245__": {
                    "id": "__custom_ebb5f245__",
                    "name": "화장품",
                    "parentAgentId": "__expert_vault__",
                    "roleDescription": "스킨케어 전담",
                    "workdir": str(self.vault_dir / "개인/생활정보/화장품"),
                    "systemPrompt": "# 화장품 본체 고유 지침",
                    "childPromptTemplate": "[화장품 워커 규칙]\n- 금기 성분 확인",
                },
            },
        }
        self.cfg_file.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

        agents = {a["id"]: a for a in agent_configs.list_agent_configs()}
        self.assertEqual(agents["__core__"]["delegationMode"], "pure_orchestrator")
        self.assertTrue(agents["__core__"]["canSpawnChildren"])
        self.assertEqual(agents["__core__"]["model"], "gemini-4-hydrogen")
        self.assertEqual(agents["__core__"]["childModel"], "gemini-4-hydrogen")
        self.assertNotIn("12/31까지 Flash 50% 할인", agents["__core__"]["systemPrompt"])
        self.assertNotIn("gemini-3.8-flash", agents["__expert_vault__"]["systemPrompt"])

        # 커스텀 화장품 에이전트 고유 프롬프트와 하위 템플릿 보존 + 새 필드 부여 검증
        cosm = agents["__custom_ebb5f245__"]
        self.assertEqual(cosm["systemPrompt"], "# 화장품 본체 고유 지침")
        self.assertIn("금기 성분 확인", cosm["childPromptTemplate"])
        self.assertEqual(cosm["delegationMode"], "pure_orchestrator")
        self.assertTrue(cosm["canSpawnChildren"])

        migrated_disk = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(migrated_disk["version"], agent_configs.CONFIG_SCHEMA_VERSION)

    async def test_hierarchical_expert_send_delegation_and_uniform_pure_orchestrator_guardrail(self) -> None:
        """상위 -> 하위 전문가 send/delegate 허용, 역방향/자기재귀 차단, 그리고 pure_orchestrator 일원화 가드레일 검증."""
        import contextlib
        import bot.web.execution as web_execution

        agent_configs.upsert_agent_config({"id": "__expert_vault__", "name": "세컨브레인"})
        cosm = agent_configs.upsert_agent_config({
            "id": "__custom_ebb5f245__",
            "name": "화장품",
            "parentAgentId": "__expert_vault__",
            "roleDescription": "스킨케어 전담",
            "delegationMode": "pure_orchestrator",
            "canSpawnChildren": True,
        })
        hybrid = agent_configs.upsert_agent_config({
            "name": "가벼운요약가",
            "parentAgentId": "__core__",
            "delegationMode": "hybrid",
            "canSpawnChildren": True,
        })

        # 1. 세컨브레인 -> 하위 전문가(__custom_ebb5f245__) send 위임 허용
        captured_enqueue = {}

        async def fake_enqueue(**kwargs):
            captured_enqueue.update(kwargs)
            return {"already_running": False, "queue_size": 0}

        req_ok = DummyRequest(
            body={
                "action": "send",
                "target": "__custom_ebb5f245__",
                "originRoomId": "__expert_vault__",
                "prompt": "오늘 저녁 스킨케어 루틴 조율해줘",
                "wait": False,
            }
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("bot.web.execution.broadcast_ws_json", new=mock.AsyncMock()))
            stack.enter_context(mock.patch("bot.web.execution.enqueue_room_turn", side_effect=fake_enqueue))
            resp_ok = await web_orchestrator.handle_orchestrator_dispatch(req_ok)
        data_ok = json.loads(resp_ok.text)
        self.assertTrue(data_ok["ok"])
        self.assertEqual(data_ok["roomId"], "__custom_ebb5f245__")
        self.assertEqual(captured_enqueue["room_id"], "__custom_ebb5f245__")
        self.assertEqual(captured_enqueue["user_text"], "오늘 저녁 스킨케어 루틴 조율해줘")

        # 2. 하위 전문가 -> 상위(__expert_vault__) 또는 마스터(__core__) 역방향 일반 send 차단 (400)
        for bad_target in ("__expert_vault__", "__core__"):
            req_bad = DummyRequest(
                body={
                    "action": "send",
                    "target": bad_target,
                    "originRoomId": "__custom_ebb5f245__",
                    "prompt": "역방향 호출 시도",
                    "wait": False,
                }
            )
            resp_bad = await web_orchestrator.handle_orchestrator_dispatch(req_bad)
            self.assertEqual(resp_bad.status, 400)

        # 3. turn_execution에서 pure_orchestrator(__custom_ebb5f245__)는 일원화 강제 제약을 받고, hybrid는 받지 않음
        captured_spawn_prompts: list[str] = []

        def fake_spawn(prompt, session_id, **kwargs):
            captured_spawn_prompts.append(prompt)
            proc = mock.MagicMock()
            proc.pid = 88881
            proc.poll.return_value = 0
            return proc

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("bot.web.execution.spawn_agent", side_effect=fake_spawn))
            stack.enter_context(mock.patch("bot.web.turn_execution.spawn_agent", side_effect=fake_spawn))
            stack.enter_context(mock.patch("bot.web.turn_execution.watch_agent", new=mock.AsyncMock(return_value={"result": "확인", "session_id": "s1"})))
            stack.enter_context(mock.patch("bot.web.turn_execution.broadcast_ws_json", new=mock.AsyncMock()))
            await web_execution.execute_chat_turn(
                "레티날 루틴 추천해줘",
                is_voice_mode=False,
                room_id=cosm["id"],
            )
            await web_execution.execute_chat_turn(
                "간단히 요약해줘",
                is_voice_mode=False,
                room_id=hybrid["id"],
            )

        self.assertEqual(len(captured_spawn_prompts), 2)
        self.assertIn("순수 위임 오케스트레이터다", captured_spawn_prompts[0])
        self.assertIn(f"--parent {cosm['id']}", captured_spawn_prompts[0])
        self.assertNotIn("순수 위임 오케스트레이터다", captured_spawn_prompts[1])

    async def test_workdir_change_resets_stale_session_for_schedule_and_turn(self) -> None:
        """에이전트 workdir 변경 시 기존 AGY session_id가 자동 무효화되어 구 디렉토리에 묶이지 않는다."""
        import contextlib
        import bot.engine.engine_settings as engine_settings
        import bot.web.execution as web_execution
        import bot.web.orchestrator_agents as orchestrator_agents
        import bot.web.runtime_state as runtime_state
        import bot.web.server as web_server

        old_dir = str(self.vault_dir / "개인/생활정보/화장품")
        new_dir = str(self.vault_dir / "개인/스킨케어")
        os.makedirs(old_dir, exist_ok=True)
        os.makedirs(new_dir, exist_ok=True)
        settings_file = str(self.state_dir / "bot_settings.json")

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(engine_settings, "_SETTINGS_FILE", settings_file))
            stack.enter_context(mock.patch.object(engine_settings, "_settings", dict(engine_settings._DEFAULTS)))

            cosm = agent_configs.upsert_agent_config(
                {
                    "id": "__custom_skincare__",
                    "name": "스킨케어",
                    "parentAgentId": "__expert_vault__",
                    "workdir": old_dir,
                    "systemPrompt": "# 스킨케어 지침",
                }
            )
            ns = cosm["sessionNamespace"]
            chat_db.get_or_create_room(
                cosm["id"],
                session_id="stale-sid-old-dir",
                title=cosm["name"],
                channel="orchestrator",
                workdir=old_dir,
            )
            engine_settings.set_session("stale-sid-old-dir", ns=ns)
            engine_settings.set_session_workdir(old_dir, ns=ns)
            runtime_state._room_session_ids[cosm["id"]] = "stale-sid-old-dir"
            web_server._room_session_ids[cosm["id"]] = "stale-sid-old-dir"

            # 1. API upsert 로 workdir 변경 시 활성 세션 즉시 초기화 검증
            stack.enter_context(mock.patch("bot.web.orchestrator_agents.clear_session", side_effect=engine_settings.clear_session))
            stack.enter_context(mock.patch("bot.web.runtime_state.broadcast_ws_json", new=mock.AsyncMock()))
            resp = await orchestrator_agents.handle_orchestrator_agent_upsert(
                DummyRequest(body={"id": cosm["id"], "workdir": new_dir})
            )
            self.assertEqual(resp.status, 200)

            self.assertIsNone(engine_settings.get_session(ns=ns))
            self.assertIsNone(engine_settings.get_session_workdir(ns=ns))
            self.assertNotIn(cosm["id"], web_server._room_session_ids)
            self.assertIsNone(chat_db.get_room(cosm["id"])["sessionId"])

            # 2. 외부에서 agent_configs.json 만 변경되었을 때도 _trigger_schedule_in_master 는 항상 마스터(__core__)로 라우팅하고,
            #    마스터 세션의 workdir 불일치 감지 + execute_chat_turn 의 하위 에이전트 stale session_workdir 정리를 검증
            engine_settings.set_session("stale-sid-core", ns="core_")
            engine_settings.set_session_workdir(old_dir, ns="core_")
            chat_db.get_or_create_room("__core__", title="마스터 오케스트레이터", channel="orchestrator")
            chat_db.update_room("__core__", session_id="stale-sid-core")
            web_server._room_session_ids["__core__"] = "stale-sid-core"

            captured_enqueue: dict = {}

            async def fake_enqueue(**kwargs):
                captured_enqueue.update(kwargs)
                return {"already_running": False, "queue_size": 1, "delivery_mode": "immediate"}

            with contextlib.ExitStack() as sched_stack:
                sched_stack.enter_context(mock.patch.object(web_server, "chat_db", chat_db))
                sched_stack.enter_context(mock.patch.object(web_server, "get_session", side_effect=engine_settings.get_session))
                sched_stack.enter_context(mock.patch.object(web_server, "get_session_workdir", side_effect=engine_settings.get_session_workdir))
                sched_stack.enter_context(mock.patch.object(web_server, "clear_session", side_effect=engine_settings.clear_session))
                sched_stack.enter_context(mock.patch.object(web_server, "enqueue_room_turn", side_effect=fake_enqueue))
                sched_stack.enter_context(mock.patch.object(web_server, "broadcast_ws_json", new=mock.AsyncMock()))
                await web_server._trigger_schedule_in_master(
                    {"id": "539f77", "description": "아침 스킨케어", "target_agent": cosm["id"]},
                    "[정기 스케줄 실행 요청]\n테스트",
                )

            self.assertEqual(captured_enqueue["room_id"], "__core__")
            self.assertIsNone(captured_enqueue["client_session_id"])
            self.assertIsNone(engine_settings.get_session(ns="core_"))

            # 3. execute_chat_turn 직접 호출 경로에서도 stale session_workdir 자동 초기화 + 새 workdir 기록 검증
            engine_settings.set_session("stale-sid-turn", ns=ns)
            engine_settings.set_session_workdir(old_dir, ns=ns)
            seen_spawn_sessions: list[str | None] = []
            seen_spawn_workdirs: list[str | None] = []

            def fake_spawn(prompt, session_id, **kwargs):
                seen_spawn_sessions.append(session_id)
                seen_spawn_workdirs.append(kwargs.get("workdir"))
                proc = mock.MagicMock()
                proc.pid = 77771
                proc.poll.return_value = 0
                return proc

            with contextlib.ExitStack() as turn_stack:
                turn_stack.enter_context(mock.patch("bot.web.execution.spawn_agent", side_effect=fake_spawn))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.spawn_agent", side_effect=fake_spawn))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.get_session", side_effect=engine_settings.get_session))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.get_session_workdir", side_effect=engine_settings.get_session_workdir))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.set_session", side_effect=engine_settings.set_session))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.set_session_workdir", side_effect=engine_settings.set_session_workdir))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.clear_session", side_effect=engine_settings.clear_session))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.watch_agent", new=mock.AsyncMock(return_value={"result": "완료", "session_id": "fresh-sid-new-dir"})))
                turn_stack.enter_context(mock.patch("bot.web.turn_execution.broadcast_ws_json", new=mock.AsyncMock()))
                await web_execution.execute_chat_turn(
                    "아침 스킨케어 루틴 알려줘",
                    is_voice_mode=False,
                    room_id=cosm["id"],
                )

            self.assertEqual(seen_spawn_sessions, [None])
            self.assertEqual(seen_spawn_workdirs, [new_dir])
            self.assertEqual(engine_settings.get_session(ns=ns), "fresh-sid-new-dir")
            self.assertEqual(engine_settings.get_session_workdir(ns=ns), os.path.realpath(new_dir))

    def test_no_agent_emojis_in_ui_and_defaults(self):
        """웹 UI JS 및 기본 에이전트 설정에 이모지 렌더링/기본값이 남아있지 않은지 검증."""
        for ag in agent_configs.list_agent_configs():
            if ag.get("builtin"):
                self.assertEqual(ag.get("emoji"), "")

        base_dir = os.path.dirname(os.path.dirname(__file__))
        js_dir = os.path.join(base_dir, "src", "bot", "web", "static", "js")
        forbidden_emojis = ("👑", "🧠", "💻", "🤖", "💬", "🎼")
        for fname in ("agent-config-modal.js", "rooms-sync.js", "messages.js", "automation.js"):
            fpath = os.path.join(js_dir, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
            for em in forbidden_emojis:
                self.assertNotIn(em, content, f"{fname} 에 금지된 이모지({em})가 남아있음")


if __name__ == "__main__":
    unittest.main()
