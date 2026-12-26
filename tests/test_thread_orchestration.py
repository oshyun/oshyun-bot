"""tests/test_thread_orchestration.py — 마스터 에이전트 스레드 오케스트레이션 패널 및 실시간 동기화 단위 테스트."""

from __future__ import annotations

import os
import sys
import tempfile
import shutil
import unittest
from unittest.mock import AsyncMock, patch

# src(패키지 루트) 경로 추가
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import bot.core.chat_db as chat_db
import bot.web.execution as web_execution


class TestThreadOrchestration(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_thread_orch_")
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        chat_db.init_db(self.db_path)

        # 루트 경로 및 static 파일 경로 확인
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.static_dir = os.path.join(self.repo_root, "src", "bot", "web", "static")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_thread_slide_panel_dom_integrity(self):
        """index.html 에 스레드 오케스트레이션 슬라이드 패널 및 필수 하위 요소들이 완전한지 검증."""
        index_path = os.path.join(self.static_dir, "index.html")
        self.assertTrue(os.path.isfile(index_path), "index.html 파일이 존재해야 함")

        with open(index_path, "r", encoding="utf-8") as f:
            html = f.read()

        # 스레드 패널 컨테이너
        self.assertIn('id="thread-slide-panel"', html)
        self.assertIn('class="thread-sidebar"', html)

        # 헤더 및 닫기 버튼
        self.assertIn('id="thread-panel-title"', html)
        self.assertIn('id="thread-panel-status"', html)
        self.assertIn('onclick="closeThreadPanel()"', html)

        # 본문 (읽기 전용 열람 유지, 입력/전송 푸터는 제거됨)
        self.assertIn('id="thread-panel-body"', html)
        self.assertNotIn('id="thread-panel-footer"', html)
        self.assertNotIn('id="thread-user-input"', html)
        self.assertNotIn('id="btn-thread-send"', html)
        self.assertNotIn('onclick="sendThreadMessage()"', html)

        # 백드롭
        self.assertIn('id="thread-drawer-backdrop"', html)

    def test_thread_slide_panel_css_tokens(self):
        """master-inspector.css 에 스레드 패널 레이아웃 및 상태 뱃지, 마크다운 스타일이 선언되었는지 검증."""
        css_path = os.path.join(self.static_dir, "css", "master-inspector.css")
        self.assertTrue(os.path.isfile(css_path), "master-inspector.css 파일이 존재해야 함")

        with open(css_path, "r", encoding="utf-8") as f:
            css = f.read()

        self.assertIn(".thread-sidebar", css)
        self.assertIn(".thread-sidebar.open", css)
        self.assertIn(".thread-status-badge", css)
        self.assertIn(".thread-status-badge.running", css)
        self.assertIn(".thread-status-badge.done", css)
        self.assertIn(".thread-steps-section", css)
        self.assertIn(".thread-msg-bubble", css)
        self.assertIn(".thread-msg-bubble.markdown-body", css)

    def test_thread_backdrop_no_blur(self):
        """스레드 백드롭 및 드로어 백드롭이 마스터 대화창을 블러 처리하지 않는지 검증."""
        css_path = os.path.join(self.static_dir, "css", "master-inspector.css")
        with open(css_path, "r", encoding="utf-8") as f:
            css = f.read()

        self.assertIn(".thread-drawer-backdrop", css)
        self.assertIn("backdrop-filter: none !important", css)
        self.assertIn("background: transparent", css)

        # master-drawer-backdrop 에서도 블러 완전 제거 검증
        self.assertIn(".master-drawer-backdrop", css)
        self.assertIn("backdrop-filter: none !important", css)

        # responsive.css 의 drawer-backdrop 에서도 블러 완전 제거 검증
        resp_css_path = os.path.join(self.static_dir, "css", "responsive.css")
        with open(resp_css_path, "r", encoding="utf-8") as f:
            resp_css = f.read()
        self.assertIn(".drawer-backdrop", resp_css)
        self.assertIn("backdrop-filter: none !important", resp_css)

    def test_thread_drawer_cleanup_on_open(self):
        """스레드 패널 진입 시 모바일 사이드바 드로어가 닫히는지 검증."""
        js_path = os.path.join(self.static_dir, "js", "rooms-ui.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js = f.read()

        self.assertIn("closeRoomDrawer", js)
        self.assertIn("toggleMasterSidebar", js)

    def test_subagent_silent_notification(self):
        """하위 에이전트 완료 결과가 마스터 방으로 바이패스될 때 중복 알림이 차단되는지 검증."""
        # 바이패스 보고 코드는 web_agent_reporting.py 로 분리됨 — 두 모듈을 모두 검사
        exec_code = ""
        for exec_py_name in ("execution.py", "agent_reporting.py", "job_recovery.py"):
            exec_py_path = os.path.join(self.repo_root, "src", "bot", "web", exec_py_name)
            with open(exec_py_path, "r", encoding="utf-8") as f:
                exec_code += f.read()
        self.assertIn('"silentNotification": bool(silent_notification)', exec_code)
        self.assertIn('"silentNotification": True', exec_code)

        ws_code = ""
        for ws_fname in ("ws.js", "ws-turn-events.js"):
            with open(os.path.join(self.static_dir, "js", ws_fname), "r", encoding="utf-8") as f:
                ws_code += f.read() + "\n"
        self.assertIn("silentNotification", ws_code)
        self.assertIn("isOrchestratorChild", ws_code)

        settings_code = ""
        for settings_fname in ("settings.js", "settings-notifications.js"):
            settings_js_path = os.path.join(self.static_dir, "js", settings_fname)
            with open(settings_js_path, "r", encoding="utf-8") as f:
                settings_code += f.read() + "\n"
        self.assertIn("isOrchestratorChild", settings_code)

    def test_thread_js_functions_defined(self):
        """thread-panel.js 에 스레드 패널 제어 함수들이 올바르게 정의되어 있는지 검증."""
        js_path = os.path.join(self.static_dir, "js", "thread-panel.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js = f.read()

        self.assertIn("function openThreadPanel(", js)
        self.assertIn("function closeThreadPanel(", js)
        self.assertIn("function renderThreadPanelBody(", js)
        self.assertNotIn("sendThreadMessage", js)
        self.assertNotIn("handleThreadInputKeyDown", js)

    def test_thread_escape_key_binding(self):
        """init.js 의 Escape 키 핸들러에 closeThreadPanel 연동이 등록되어 있는지 검증."""
        init_js_path = os.path.join(self.static_dir, "js", "init.js")
        with open(init_js_path, "r", encoding="utf-8") as f:
            js = f.read()

        self.assertIn("closeThreadPanel", js)

    def test_thread_ws_realtime_events_integration(self):
        """ws.js 에서 하위 작업 실시간 이벤트(agent_step, stream_delta, result 등) 수신 시 스레드 패널 갱신이 호출되는지 검증."""
        js = ""
        for ws_fname in ("ws.js", "ws-turn-events.js"):
            with open(os.path.join(self.static_dir, "js", ws_fname), "r", encoding="utf-8") as f:
                js += f.read() + "\n"

        self.assertIn("isThreadRoom", js)
        self.assertIn("renderThreadPanelBody()", js)


class TestThreadBackendExecution(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_thread_exec_")
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        chat_db.init_db(self.db_path)

        # 상위 마스터 및 하위 방 생성
        chat_db.get_or_create_room(
            "__core__",
            title="마스터 에이전트",
            channel="web",
            db_path=self.db_path
        )
        chat_db.get_or_create_room(
            "room-subtask-123",
            title="하위 데이터 분석 작업",
            channel="orchestrator",
            parent_agent_id="__core__",
            db_path=self.db_path
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    async def test_thread_completion_hook_reports_to_parent(self):
        """스레드 패널에서 channel='orchestrator'로 실행된 작업이 완료되면 부모에게 완료 보고가 트리거되는지 검증."""
        notify_mock = AsyncMock()

        with patch.object(web_execution, "_notify_master_agent", notify_mock), \
             patch.object(web_execution, "chat_db", chat_db):
            await web_execution._finalize_orchestrator_completion(
                room_id="room-subtask-123",
                task_id="task-sub-1",
                channel="orchestrator",
                is_orchestrator=False,
                is_success=True,
                result_text="데이터 분석 결과 완료되었습니다.",
                status="done",
                model="gemini-3.8-flash",
                effort="low",
            )

            notify_mock.assert_awaited_once_with(
                "room-subtask-123",
                "task-sub-1",
                "데이터 분석 결과 완료되었습니다.",
                is_success=True
            )

    def test_room_parent_preservation_in_chat_db(self):
        """하위 방의 parentAgentId와 isOrchestratorChild 속성이 chat_db 에 정확히 보존되는지 검증."""
        room = chat_db.get_room("room-subtask-123", db_path=self.db_path)
        self.assertIsNotNone(room)
        self.assertEqual(room.get("parentAgentId"), "__core__")
        self.assertTrue(room.get("isOrchestratorChild"))

    async def test_notify_master_agent_bypasses_direct_assistant_message(self):
        """_notify_master_agent 가 하위 작업 결과를 부모 방에 assistant 바이패스 메시지로 직접 영속화하는지 검증."""
        broadcast_mock = AsyncMock()
        with patch.object(chat_db, "CHAT_DB_FILE", self.db_path), \
             patch.object(web_execution, "chat_db", chat_db), \
             patch.object(web_execution, "broadcast_ws_json", broadcast_mock), \
             patch.object(web_execution.master_tasks, "claim_report", return_value=True), \
             patch.object(web_execution.master_memory, "add_memory"):
            await web_execution._notify_master_agent(
                room_id="room-subtask-123",
                task_id="task-sub-1",
                result_text="최종 바이패스 응답 본문입니다.",
                is_success=True,
                model="gemini-3.8-flash",
                effort="low",
            )

        # __core__ 방 메시지 확인
        msgs = chat_db.get_messages("__core__", db_path=self.db_path)
        asst_msgs = [m for m in msgs if m["role"] == "assistant"]
        self.assertEqual(len(asst_msgs), 1)
        self.assertEqual(asst_msgs[0]["text"], "최종 바이패스 응답 본문입니다.")
        self.assertEqual(asst_msgs[0]["channel"], "thread_bypass")
        self.assertEqual(asst_msgs[0]["model"], "gemini-3.8-flash")

        # steps 검증
        steps = asst_msgs[0].get("steps", [])
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].get("kind"), "subagent_bypass")
        self.assertEqual(steps[0].get("roomId"), "room-subtask-123")
        self.assertEqual(steps[0].get("status"), "done")

        # 웹소켓 브로드캐스트 검증
        broadcast_mock.assert_awaited_once()
        b_payload = broadcast_mock.call_args[0][0]
        self.assertEqual(b_payload["type"], "result")
        self.assertEqual(b_payload["roomId"], "__core__")
        self.assertEqual(b_payload["text"], "최종 바이패스 응답 본문입니다.")
        self.assertEqual(b_payload["bypassedFromRoomId"], "room-subtask-123")

    def test_thread_panel_autofocus_and_bypass_in_frontend_js(self):
        """rooms-ui.js에서 스레드 입력창 참조가 제거되었고, messages.js에 subagent_bypass 추출이 유지되는지 검증."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        rooms_ui_js = os.path.join(base_dir, "src", "bot", "web", "static", "js", "rooms-ui.js")
        with open(rooms_ui_js, "r", encoding="utf-8") as f:
            rooms_ui_content = f.read()

        # openThreadPanel 등에서 제거된 스레드 입력창 참조가 없는지 확인
        self.assertNotIn("thread-user-input", rooms_ui_content)

        messages_content = ""
        for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
            with open(os.path.join(base_dir, "src", "bot", "web", "static", "js", fname), "r", encoding="utf-8") as f:
                messages_content += f.read() + "\n"

        # extractDelegatedRoomsFromSteps 에서 subagent_bypass 지원 확인
        self.assertIn("s.kind === 'subagent_bypass'", messages_content)
        self.assertIn("bypassStep.agentName", messages_content)

    def test_thread_panel_layout_and_emoji_cleanliness(self):
        """스레드 패널에서 🧵 이모지가 제거되었고, 수신된 지시 프롬프트가 실행 단계보다 최상단에 우선 배치되는지 검증."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        index_html_path = os.path.join(base_dir, "src", "bot", "web", "static", "index.html")
        with open(index_html_path, "r", encoding="utf-8") as f:
            index_html = f.read()

        # index.html 에 🧵 이모지 제거 확인
        self.assertNotIn("🧵", index_html)

        rooms_ui_content = ""
        for fname in ("rooms-ui.js", "thread-panel.js"):
            with open(os.path.join(base_dir, "src", "bot", "web", "static", "js", fname), "r", encoding="utf-8") as f:
                rooms_ui_content += f.read() + "\n"

        # rooms-ui.js / thread-panel.js 에 🧵 이모지 제거 확인
        self.assertNotIn("🧵", rooms_ui_content)

        # 지시 프롬프트가 steps 및 나머지 메시지보다 먼저 push 되는지 순서 검증
        prompt_card_pos = rooms_ui_content.find("thread-prompt-card")
        steps_pos = rooms_ui_content.find("thread-steps-section")
        msgs_pos = rooms_ui_content.find("thread-messages-list")

        self.assertGreater(prompt_card_pos, 0, "thread-prompt-card 가 존재해야 함")
        self.assertGreater(steps_pos, 0, "thread-steps-section 이 존재해야 함")
        self.assertGreater(msgs_pos, 0, "thread-messages-list 가 존재해야 함")
        self.assertLess(prompt_card_pos, steps_pos, "지시 프롬프트가 실행 단계보다 상단에 위치해야 함")
        self.assertLess(steps_pos, msgs_pos, "실행 단계가 하위 메시지 목록보다 상단에 위치해야 함")

    def test_thread_panel_open_resilience_and_inline_button(self):
        """완료된 하위 작업에서도 패널이 즉시 열리고, steps 복원 및 인라인 스레드 버튼이 존재하는지 검증."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        rooms_ui_content = ""
        for fname in ("rooms-ui.js", "thread-panel.js"):
            with open(os.path.join(base_dir, "src", "bot", "web", "static", "js", fname), "r", encoding="utf-8") as f:
                rooms_ui_content += f.read() + "\n"

        # openThreadPanel 내부에서 패널이 비동기 fetch 전에 즉시 열리는지 확인
        open_fn_pos = rooms_ui_content.find("function openThreadPanel")
        self.assertGreater(open_fn_pos, 0)
        open_panel_pos = rooms_ui_content.find("panel.classList.add('open')", open_fn_pos)
        fetch_history_pos = rooms_ui_content.find("loadChatHistoryFromServer", open_fn_pos)
        self.assertGreater(open_panel_pos, 0)
        self.assertGreater(fetch_history_pos, 0)
        self.assertLess(open_panel_pos, fetch_history_pos, "패널 open 이 fetch 보다 먼저 실행되어야 함")

        # 완료 상태 steps 복원 확인
        self.assertIn("rawSteps = m.steps", rooms_ui_content)

        # 마스터 방에서 좌측 트리 클릭 시 openThreadPanel 연동 확인
        self.assertIn("openThreadPanel(null, roomId", rooms_ui_content)

        messages_content = ""
        for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
            with open(os.path.join(base_dir, "src", "bot", "web", "static", "js", fname), "r", encoding="utf-8") as f:
                messages_content += f.read() + "\n"

        # 바이패스 메시지 헤더 인라인 스레드 출처 링크 확인
        self.assertIn("subagent-source-pill", messages_content)
        self.assertIn("openThreadPanel(", messages_content)

    def test_thread_panel_loading_freeze_prevention_and_safe_format(self):
        """thread-panel.js 및 rooms-sync.js에서 로딩 고착 방지, safe formatTime, 마크다운 렌더링 및 예외 방어가 완전한지 검증."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        rooms_ui_js = os.path.join(base_dir, "src", "bot", "web", "static", "js", "thread-panel.js")
        with open(rooms_ui_js, "r", encoding="utf-8") as f:
            rooms_ui_content = f.read()

        # 1. formatTime ReferenceError 방지 함수 및 window 폴백 존재 확인
        self.assertIn("function _safeFormatThreadTime(", rooms_ui_content)
        self.assertIn("window.formatTime = _safeFormatThreadTime", rooms_ui_content)
        self.assertIn("function _safeRenderMarkdown(", rooms_ui_content)

        # 2. 미정의 formatTime 직접 호출이 없고 _safeFormatThreadTime을 사용하는지 확인
        self.assertIn("_safeFormatThreadTime(firstUserMsg.timestamp", rooms_ui_content)
        self.assertIn("_safeFormatThreadTime(m.timestamp", rooms_ui_content)

        # 3. 마크다운 렌더링 시 _safeRenderMarkdown 사용 확인
        self.assertIn("_safeRenderMarkdown(rawPrompt)", rooms_ui_content)
        self.assertIn("_safeRenderMarkdown(rawText)", rooms_ui_content)

        # 4. openThreadPanel 레이스 컨디션 방어 및 title 기반 fallback 매칭 확인
        self.assertIn("_threadReqCounter", rooms_ui_content)
        self.assertIn("findChatRoom(title)", rooms_ui_content)

        # 5. renderThreadPanelBody 예외 방어 및 에러 시 로딩 해제 보장
        self.assertIn("try {", rooms_ui_content)
        self.assertIn("스레드 패널 렌더링 실패:", rooms_ui_content)
        self.assertIn("하위 대화방 정보를 찾을 수 없습니다.", rooms_ui_content)

        # 6. rooms-sync.js 에서 스레드 패널 동기화 연동 확인
        rooms_sync_js = os.path.join(base_dir, "src", "bot", "web", "static", "js", "rooms-sync.js")
        with open(rooms_sync_js, "r", encoding="utf-8") as f:
            rooms_sync_content = f.read()

        self.assertIn("currentThreadRoomId", rooms_sync_content)
        self.assertIn("renderThreadPanelBody()", rooms_sync_content)
