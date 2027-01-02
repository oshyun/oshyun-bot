"""test_minimal_ui_polish — 웹/모바일 UI 미니멀 정리 및 라이트 테마 SSOT 회귀 검증."""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_STATIC_DIR = _REPO_ROOT / "src" / "bot" / "web" / "static"


class TestMinimalUiPolish(unittest.TestCase):
    def test_index_html_minimal_cleanup_and_no_btn_primary(self) -> None:
        html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")

        # 1. 중복 배너·버튼·불필요 문구 제거 확인
        self.assertNotIn('id="popover-section-shortcut"', html)
        self.assertNotIn("이 대화방에만 독립 적용됩니다", html)
        self.assertNotIn("AGY 단일 엔진 체계로 고정 실행됩니다", html)
        self.assertNotIn('<span class="core-agent-role">메인 대화</span>', html)
        self.assertNotIn("빠른 이동 · 도구", html)

        # 2. 아이콘 전용 원형 맨 아래로 버튼 (텍스트 라벨 제거 + aria-label 유지)
        self.assertIn('id="btn-scroll-bottom"', html)
        self.assertIn('aria-label="맨 아래로"', html)
        self.assertNotIn("<span>맨 아래로</span>", html)

        # 3. 우측 빠른 패널 중복 네비게이션 버튼 제거 (고유 3종 도구만 유지)
        ws_start = html.index('id="msb-panel-workspace"')
        ws_end = html.index('id="msb-panel-vault"')
        ws_section = html[ws_start:ws_end]
        self.assertIn("openPromptsCenterModal()", ws_section)
        self.assertIn("openExpertProfilesHub()", ws_section)
        self.assertIn("openAllUsageModal()", ws_section)
        self.assertNotIn("switchView('vault')", ws_section)
        self.assertNotIn("switchView('automation')", ws_section)
        self.assertNotIn("switchView('settings')", ws_section)

        # 4. 라이트 테마 SSOT: .btn primary 남발 금지 (.btn accent / .btn danger-solid 사용)
        self.assertNotIn('class="btn primary', html)
        self.assertIn('class="btn danger-solid"', html)

    def test_css_light_ssot_and_dead_rules_removed(self) -> None:
        forbidden_dark = ("#18181b", "#09090b", "#121215", "#161b26", "#1c1c1e", "#1e293b")
        for css_path in sorted((_STATIC_DIR / "css").glob("*.css")):
            css = css_path.read_text(encoding="utf-8")
            low = css.lower()
            for token in forbidden_dark:
                self.assertNotIn(token, low, f"{css_path.name} contains dark color {token}")

        chat_css = (_STATIC_DIR / "css" / "chat.css").read_text(encoding="utf-8")
        topbar_css = (_STATIC_DIR / "css" / "layout-topbar.css").read_text(encoding="utf-8")
        turns_css = (_STATIC_DIR / "css" / "chat-turns.css").read_text(encoding="utf-8")
        self.assertNotIn(".empty-master-pill", chat_css)
        self.assertNotIn(".popover-subtitle", topbar_css)
        self.assertIn("background: transparent;", turns_css)

    def test_js_minimal_status_and_syntax(self) -> None:
        rooms_sync = (_STATIC_DIR / "js" / "rooms-sync.js").read_text(encoding="utf-8")
        messages_turns = (_STATIC_DIR / "js" / "messages-turns.js").read_text(encoding="utf-8")
        thread_js = (_STATIC_DIR / "js" / "thread-panel.js").read_text(encoding="utf-8")
        automation_js = (_STATIC_DIR / "js" / "automation.js").read_text(encoding="utf-8")

        self.assertNotIn('<span class="core-agent-role">메인 대화</span>', rooms_sync)
        self.assertNotIn("empty-master-pill", messages_turns)
        self.assertNotIn("일을 시작했어요", thread_js)
        self.assertNotIn("auto-btn primary", automation_js)

        node_bin = shutil.which("node")
        if node_bin:
            for js_path in sorted((_STATIC_DIR / "js").glob("*.js")):
                res = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"JS syntax error in {js_path.name}: {res.stderr}")


if __name__ == "__main__":
    unittest.main()
