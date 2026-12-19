"""입력창(composer) placeholder 단순화 및 한 줄 말줄임 CSS 검증 테스트."""
from pathlib import Path
import unittest


STATIC_DIR = Path(__file__).resolve().parent.parent / "src" / "bot" / "web" / "static"


class TestComposerPlaceholder(unittest.TestCase):
    def test_master_room_long_placeholder_removed(self):
        rooms_ui = (STATIC_DIR / "js" / "rooms-ui.js").read_text(encoding="utf-8")
        self.assertNotIn("마스터 에이전트에게 지시하세요", rooms_ui)
        self.assertNotIn("하위 에이전트 자동 위임", rooms_ui)
        self.assertIn("setChatInputPlaceholder('무엇이든 물어보세요')", rooms_ui)

    def test_composer_placeholder_single_line_css(self):
        chat_css = (
            (STATIC_DIR / "css" / "chat.css").read_text(encoding="utf-8")
            + "\n"
            + (STATIC_DIR / "css" / "chat-composer.css").read_text(encoding="utf-8")
        )
        marker = ".composer .chat-input:empty::before {"
        self.assertIn(marker, chat_css)
        block = chat_css.split(marker, 1)[1].split("}", 1)[0]
        self.assertIn("white-space: nowrap;", block)
        self.assertIn("overflow: hidden;", block)
        self.assertIn("text-overflow: ellipsis;", block)


if __name__ == "__main__":
    unittest.main()
