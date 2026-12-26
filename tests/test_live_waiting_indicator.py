"""
웹 UI 대기 중 인디케이터(#live-thinking-line)와 실시간 스트리밍 영역(#live-stream-md)의
배치 및 상호 전환 로직 검증 테스트.
"""
import os
import unittest


class TestLiveWaitingIndicatorTransition(unittest.TestCase):
    def setUp(self):
        self.static_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "src", "bot", "web", "static")
        )

    def _read(self, *parts):
        path = os.path.join(self.static_dir, *parts)
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        if parts == ("js", "messages.js"):
            for extra in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
                with open(os.path.join(self.static_dir, "js", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        return content

    def test_messages_js_hides_thinking_line_when_streaming(self):
        js = self._read("js", "messages.js")
        self.assertIn('id="live-thinking-line"', js)
        self.assertIn("const hasStream = Boolean(streamHtml);", js)
        self.assertIn("live-stream-md${hasStream ? ' is-streaming' : ''}", js)
        self.assertIn("id=\"live-thinking-line\" ${hasStream ? 'style=\"display:none\"' : ''}", js)

    def test_markdown_js_syncs_thinking_visibility_and_cursor(self):
        js = self._read("js", "markdown.js")
        self.assertIn("function syncLiveThinkingVisibility(isStreaming)", js)
        self.assertIn("function _applyLiveStreamDom(streamEl, text, isStreaming)", js)
        self.assertIn("streamEl.classList.toggle('is-streaming', Boolean(isStreaming && hasText))", js)
        self.assertIn("syncLiveThinkingVisibility(hasText)", js)
        self.assertIn("streamEl.classList.remove('is-streaming')", js)

    def test_ws_js_update_live_feed_respects_streaming_state(self):
        js = self._read("js", "ws-live-state.js")
        self.assertIn("const thinkingEl = document.getElementById('live-thinking-line');", js)
        self.assertIn("thinkingEl.style.display = hasStream ? 'none' : '';", js)

    def test_rooms_ui_thread_panel_mutually_exclusive_waiting_and_streaming(self):
        js = self._read("js", "thread-panel.js")
        self.assertIn("const hasLiveStream = Boolean(live && live.streamText);", js)
        self.assertIn("하위 전문가 (작성 중…)", js)
        self.assertIn("하위 전문가 (작업 수행 중…)", js)

    def test_chat_css_has_streaming_cursor_animation(self):
        css = self._read("css", "chat.css")
        self.assertIn(".live-stream-md.is-streaming", css)
        self.assertIn("@keyframes streamCursorBlink", css)


if __name__ == "__main__":
    unittest.main()
