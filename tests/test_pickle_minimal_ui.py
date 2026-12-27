"""피클(Pickle) 미니멀 화이트톤 UI 리디자인 및 비개발 작업 단순 로딩 검증 테스트."""

import os
import shutil
import subprocess
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STATIC_DIR = os.path.join(_REPO_ROOT, "src", "bot", "web", "static")


class TestPickleMinimalWhiteUI(unittest.TestCase):
    def _read(self, *parts):
        with open(os.path.join(_STATIC_DIR, *parts), "r", encoding="utf-8") as f:
            content = f.read()
        if parts == ("css", "chat.css"):
            for extra in ("chat-composer.css", "chat-turns.css"):
                with open(os.path.join(_STATIC_DIR, "css", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        elif parts == ("css", "layout.css"):
            for extra in ("layout-master-tree.css", "layout-topbar.css"):
                with open(os.path.join(_STATIC_DIR, "css", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        elif parts == ("js", "messages.js"):
            for extra in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
                with open(os.path.join(_STATIC_DIR, "js", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        return content

    def test_pure_light_ssot_no_dark_mode_or_dark_hardcoding(self):
        """전역 CSS에 다크모드 미디어쿼리 및 임의 다크 배경색 하드코딩이 없는지 검증."""
        for css_name in (
            "base.css", "layout.css", "layout-master-tree.css", "layout-topbar.css",
            "chat.css", "chat-composer.css", "chat-turns.css", "views-modals.css", "master-inspector.css"
        ):
            css = self._read("css", css_name)
            self.assertNotIn("@media (prefers-color-scheme: dark)", css, f"Dark media query found in {css_name}")
            for forbidden in ("#161B26", "#0F1F1C", "#231416", "#1e293b", "#121215"):
                self.assertNotIn(forbidden, css, f"Forbidden dark color {forbidden} found in {css_name}")

        base_css = self._read("css", "base.css")
        self.assertIn("color-scheme: light;", base_css)
        self.assertIn("--bg: #FFFFFF;", base_css)
        self.assertIn(".btn.primary { background: var(--accent);", base_css)

    def test_non_dev_simple_loading_styles_and_hooks(self):
        """비개발 작업의 Thinking 상세 숨김 및 단순 로딩 칩 스타일·JS 분기 검증."""
        chat_css = self._read("css", "chat.css")
        self.assertIn(".msg.assistant:not(.live-generating) > .steps", chat_css)
        self.assertNotIn("#live-assistant-row", chat_css)
        self.assertIn(".msg.assistant.is-non-dev-live > .steps", chat_css)
        self.assertIn(".msg.assistant.is-non-dev-live .thinking-line", chat_css)

        messages_js = self._read("js", "messages.js")
        self.assertIn("isDevTaskRoom(room)", messages_js)
        self.assertIn("liveRow.classList.add('is-non-dev-live')", messages_js)

        markdown_js = self._read("js", "markdown.js")
        self.assertIn("!isDevTaskRoom(curRoom)", markdown_js)

        ws_js = self._read("js", "ws.js") + "\n" + self._read("js", "ws-turn-events.js")
        self.assertIn("isDevTaskRoom(targetRoom)", ws_js)
        self.assertIn("getSimpleLoadingFeed", ws_js)

    def test_is_dev_task_room_runtime_behavior(self):
        """Node.js 런타임에서 isDevTaskRoom 및 getSimpleLoadingFeed 동작 검증."""
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")

        script = r"""
const fs = require('fs');
const vm = require('vm');
const coreSrc = fs.readFileSync(process.argv[1], 'utf8') + '\n' + fs.readFileSync(process.argv[2], 'utf8');
const rooms = [
  { id: '__core__', title: '마스터' },
  { id: '__expert_coding__', title: '봇개발', parentAgentId: '__core__' },
  { id: '__expert_vault__', title: '세컨브레인', parentAgentId: '__core__' },
  { id: 'room-code-child', title: 'UI 작업', parentAgentId: '__expert_coding__' },
  { id: 'room-code-grandchild', title: '하위 테스트', parentRoomId: 'room-code-child' },
  { id: 'room-vault-child', title: '노트 정리', parentAgentId: '__expert_vault__' },
  { id: 'room-general', title: '일상 질문' },
];
const ctx = {
  console,
  URLSearchParams,
  navigator: { userAgent: '' },
  window: { location: { search: '', hostname: 'localhost', protocol: 'http:' }, addEventListener() {}, removeEventListener() {} },
  document: { documentElement: { style: { setProperty() {} } }, addEventListener() {}, querySelector() { return null; } },
  localStorage: { getItem() { return null; }, setItem() {} },
  masterTasksData: [],
  getRoomById(id) { return rooms.find(r => r.id === id) || null; },
};
vm.createContext(ctx);
vm.runInContext(coreSrc, ctx);

const assert = (cond, msg) => { if (!cond) { console.error('FAIL:', msg); process.exit(1); } };
assert(ctx.isDevTaskRoom(rooms[1]) === true, '__expert_coding__ must be dev');
assert(ctx.isDevTaskRoom(rooms[3]) === true, 'child of __expert_coding__ must be dev');
assert(ctx.isDevTaskRoom(rooms[4]) === true, 'grandchild of __expert_coding__ must be dev');
assert(ctx.isDevTaskRoom(rooms[0]) === false, '__core__ must be non-dev');
assert(ctx.isDevTaskRoom(rooms[2]) === false, '__expert_vault__ must be non-dev');
assert(ctx.isDevTaskRoom(rooms[5]) === false, 'child of __expert_vault__ must be non-dev');
assert(ctx.isDevTaskRoom(rooms[6]) === false, 'regular room must be non-dev');
assert(ctx.getSimpleLoadingFeed('read_file: foo.md', false) === '답변을 준비하고 있어요…', 'simple feed hides raw tool name');
assert(ctx.getSimpleLoadingFeed('내용 분석 및 답변 정리 중…', false) === '답변을 정리하고 있어요…', 'simple feed handles wrapping stage');
assert(ctx.getSimpleLoadingFeed('anything', true) === '답변 작성 중…', 'simple feed handles streaming');
console.log('OK');
"""
        res = subprocess.run(
            [node_bin, "-e", script, os.path.join(_STATIC_DIR, "js", "core-icons.js"), os.path.join(_STATIC_DIR, "js", "core.js")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("OK", res.stdout)

    def test_sidebar_declutter_minimal_pickle_rules(self):
        """사이드바 세그먼트 플랫 리스트(컨테이너 그룹 제거) 검증."""
        layout_css = self._read("css", "layout.css")
        self.assertIn(".sb-agent-chip-bar", layout_css)
        self.assertIn(".sb-pinned-agent-wrap", layout_css)
        self.assertIn(".sb-flat-room-list", layout_css)
        self.assertIn(".sb-tree-time {\n  display: inline-block;", layout_css)
        self.assertIn("border-bottom: none;", layout_css)

        rooms_ui_js = self._read("js", "rooms-ui.js")
        self.assertNotIn("sb-topic-container", rooms_ui_js)
        self.assertNotIn("sb-inline-topic-tag", rooms_ui_js)
        self.assertIn("is-flat-item", rooms_ui_js)


if __name__ == "__main__":
    unittest.main()
