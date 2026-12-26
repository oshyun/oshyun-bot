"""
스레드 패널 헤더 모델·에포트 표시 UI 및 해석 로직 단위 테스트.
"""
import json
import os
import shutil
import subprocess
import unittest


class TestThreadModelEffortUI(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.index_html = os.path.join(self.repo_root, "src", "bot", "web", "static", "index.html")
        self.css_path = os.path.join(self.repo_root, "src", "bot", "web", "static", "css", "master-inspector.css")
        self.rooms_ui_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "rooms-ui.js")
        self.room_config_bar_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "room-config-bar.js")
        self.thread_panel_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "thread-panel.js")
        self.ws_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "ws.js")
        self.node_bin = shutil.which("node")

    def test_index_html_has_thread_model_effort_elements(self):
        with open(self.index_html, "r", encoding="utf-8") as f:
            html = f.read()
        for marker in (
            'class="thread-sidebar-header-top"',
            'class="thread-sidebar-meta"',
            'id="thread-panel-model-pill"',
            'id="thread-panel-model"',
            'id="thread-panel-effort"',
        ):
            self.assertIn(marker, html)

    def test_css_uses_light_theme_tokens_only(self):
        with open(self.css_path, "r", encoding="utf-8") as f:
            css = f.read()
        self.assertIn(".thread-model-pill {", css)
        self.assertIn(".thread-model-effort {", css)
        self.assertIn("var(--bg-subtle)", css)
        self.assertIn("var(--border)", css)
        for dark_hex in ("#18181b", "#09090b", "#121215", "#161B26", "#161b26"):
            self.assertNotIn(dark_hex, css)

    def test_ws_syncs_thread_header_on_room_settings_updated(self):
        with open(self.ws_js, "r", encoding="utf-8") as f:
            ws_code = f.read()
        self.assertIn("currentThreadRoomId === targetId", ws_code)
        self.assertIn("_syncThreadPanelHeaderStatus", ws_code)

    def test_resolve_thread_model_and_effort_logic(self):
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const code = fs.readFileSync(process.argv[1], 'utf8') + '\\n' + fs.readFileSync(process.argv[2], 'utf8') + '\\n' + fs.readFileSync(process.argv[3], 'utf8');\n"
            "const sandbox = {\n"
            "  console,\n"
            "  document: { getElementById: () => null, addEventListener: () => {}, querySelectorAll: () => [] },\n"
            "  window: { addEventListener: () => {} },\n"
            "  serverStatus: { model: 'gemini-4-hydrogen', effort: 'medium', availableModels: [] },\n"
            "  getAgentConfigById: () => null,\n"
            "  roomLiveStates: {},\n"
            "  currentThreadRoomId: null,\n"
            "  currentThreadTaskId: null,\n"
            "  chatRooms: [],\n"
            "  getRoomById: () => null,\n"
            "};\n"
            "vm.createContext(sandbox);\n"
            "vm.runInContext(code, sandbox);\n"
            "const cases = [\n"
            "  // 1. 실행 중 liveState 최우선\n"
            "  sandbox.resolveThreadModelAndEffort(\n"
            "    { id: 'r1', model: 'gemini-4-carbon', effort: 'low', messages: [{ role: 'assistant', model: 'gemini-4-helium', effort: 'high' }] },\n"
            "    { isRunning: true, model: 'gemini-4-neon', effort: 'xhigh' }\n"
            "  ),\n"
            "  // 2. 유휴 상태에서 room 명시 설정이 이전 메시지보다 우선\n"
            "  sandbox.resolveThreadModelAndEffort(\n"
            "    { id: 'r2', model: 'gemini-4-carbon', effort: 'high', messages: [{ role: 'assistant', model: 'gemini-4-helium', effort: 'low' }] },\n"
            "    { isRunning: false }\n"
            "  ),\n"
            "  // 3. room 명시 설정 없으면 마지막 assistant 메시지 사용\n"
            "  sandbox.resolveThreadModelAndEffort(\n"
            "    { id: 'r3', defaultModel: 'gemini-4-hydrogen', defaultEffort: 'medium', messages: [{ role: 'user', text: 'hi' }, { role: 'assistant', model: 'gemini-4-neon', effort: 'high' }] },\n"
            "    null\n"
            "  ),\n"
            "  // 4. 모두 없으면 defaultModel/defaultEffort 폴백\n"
            "  sandbox.resolveThreadModelAndEffort(\n"
            "    { id: 'r4', defaultModel: 'gemini-4-hydrogen', defaultEffort: 'low', messages: [] },\n"
            "    null\n"
            "  ),\n"
            "  // 5. 비-추론 모델(orchestrator)은 effort 숨김\n"
            "  sandbox.resolveThreadModelAndEffort(\n"
            "    { id: 'r5', model: 'gemini-pro-orchestrator', effort: 'high', messages: [] },\n"
            "    null\n"
            "  ),\n"
            "];\n"
            "process.stdout.write(JSON.stringify(cases));\n"
        )
        res = subprocess.run(
            [self.node_bin, "-e", script, self.rooms_ui_js, self.room_config_bar_js, self.thread_panel_js],
            capture_output=True,
            text=True,
            check=True,
        )
        cases = json.loads(res.stdout)
        self.assertEqual(cases[0], {"model": "gemini-4-neon", "effort": "xhigh", "customized": True})
        self.assertEqual(cases[1], {"model": "gemini-4-carbon", "effort": "high", "customized": True})
        self.assertEqual(cases[2], {"model": "gemini-4-neon", "effort": "high", "customized": False})
        self.assertEqual(cases[3], {"model": "gemini-4-hydrogen", "effort": "low", "customized": False})
        self.assertEqual(cases[4], {"model": "gemini-pro-orchestrator", "effort": "", "customized": True})


if __name__ == "__main__":
    unittest.main()
