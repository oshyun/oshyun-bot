"""채팅창 내용 검색 및 결과 클릭 시 말풍선 이동(스크롤·강조) 정적 에셋 무결성 테스트."""

import os
import re
import unittest

BASE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src", "bot", "web", "static")
)


def _read(rel_path: str) -> str:
    with open(os.path.join(BASE_DIR, rel_path), "r", encoding="utf-8") as f:
        return f.read()


class TestChatSearch(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.css = _read("css/chat-search.css")
        self.js = _read("js/chat-search.js")
        self.init_js = _read("js/init.js")
        self.rooms_ui_js = _read("js/rooms-ui.js")
        self.flat_render_js = _read("js/messages-flat-render.js")
        self.flat_timeline_js = _read("js/messages-flat-timeline.js")

    def test_index_html_includes_assets_and_markup(self):
        self.assertIn('/css/chat-search.css', self.html)
        self.assertIn('/js/chat-search.js', self.html)
        self.assertIn('id="btn-topbar-chat-search"', self.html)
        self.assertIn('id="chat-search-bar"', self.html)
        self.assertIn('id="chat-search-input"', self.html)
        self.assertIn('id="chat-search-count"', self.html)
        self.assertIn('id="btn-chat-search-prev"', self.html)
        self.assertIn('id="btn-chat-search-next"', self.html)
        self.assertIn('id="btn-chat-search-close"', self.html)
        self.assertIn('id="chat-search-results"', self.html)
        self.assertIn('id="chat-search-results-inner"', self.html)

    def test_css_uses_light_theme_tokens_only(self):
        dark_hexes = ("#18181b", "#09090b", "#121215", "#161b26")
        lower_css = self.css.lower()
        for hx in dark_hexes:
            self.assertNotIn(hx, lower_css)
        self.assertIn("var(--bg)", self.css)
        self.assertIn("var(--border)", self.css)
        self.assertIn("var(--text)", self.css)
        self.assertIn("var(--accent)", self.css)
        self.assertIn(".is-search-focus", self.css)
        self.assertIn(".is-search-jump-highlight", self.css)
        self.assertIn("mark.chat-search-hit", self.css)

    def test_js_core_functions_and_safe_highlighting(self):
        required_fns = (
            "function openChatSearch(",
            "function closeChatSearch(",
            "function clearChatSearch(",
            "function onChatSearchInput(",
            "function onChatSearchKeyDown(",
            "function runChatSearch(",
            "function selectChatSearchResult(",
            "function navigateChatSearchResult(",
            "function loadFullHistoryForChatSearch(",
        )
        for fn in required_fns:
            self.assertIn(fn, self.js, f"Missing function: {fn}")
        # 한글 IME 조합 중 Enter 무시
        self.assertIn("e.isComposing", self.js)
        # 하이라이트 스크롤 및 복원
        self.assertIn("scrollIntoView({ behavior: 'smooth', block: 'center' })", self.js)
        self.assertIn("parent.normalize()", self.js)
        self.assertIn("OverlayHistoryManager.open('chat-search-bar'", self.js)
        self.assertIn("escapeHtml(", self.js)
        # 통합 말풍선 본문 타겟팅 지원
        self.assertIn(".consolidated-section-body", self.js)
        # 검색어 마크업에 innerHTML 원본 삽입 금지
        self.assertIsNone(re.search(r"innerHTML\s*=\s*.*item\.snippet", self.js))

    def test_keyboard_and_room_switch_integration(self):
        self.assertIn("openChatSearch()", self.init_js)
        self.assertIn("closeChatSearch()", self.init_js)
        self.assertIn("e.key.toLowerCase() === 'f'", self.init_js)
        self.assertIn("closeChatSearch({ skipHistoryBack: true })", self.rooms_ui_js)

    def test_consolidated_section_and_jump_fallback(self):
        self.assertIn("section.setAttribute('data-msg-idx', String(item.entry.idx));", self.flat_render_js)
        self.assertIn('[data-msg-idx="${targetIdx}"]', self.flat_timeline_js)

    def test_chronological_direction_and_compact_counter(self):
        # 채팅 시간순(위: 1/N → 아래: N/N) 유지로 ▲/▼ 방향과 번호 일치
        self.assertNotIn("found.reverse()", self.js)
        self.assertIn("found.length - 1", self.js)
        # 간결한 현재/전체 카운터
        self.assertIn("`${displayPos}/${total}`", self.js)
        self.assertIn("'0/0'", self.js)
        # 단일 결과 이하일 때 화살표 비활성화 및 ↑/↓ 키보드 탐색
        self.assertIn("total <= 1", self.js)
        self.assertIn("e.key === 'ArrowUp'", self.js)
        self.assertIn("e.key === 'ArrowDown'", self.js)
        # 직관적 버튼 툴팁 및 캐시 버스팅
        self.assertIn('title="이전(위) 메시지 (Enter / ↑)"', self.html)
        self.assertIn('title="다음(아래) 메시지 (Shift+Enter / ↓)"', self.html)
        self.assertIn('/js/chat-search.js?v=4', self.html)
        # DOM 수직 순서 정렬 및 처음↔끝 순환(wrap-around) 지원
        self.assertIn("compareDocumentPosition", self.js)
        self.assertIn("(current + delta + total) % total", self.js)


if __name__ == "__main__":
    unittest.main()
