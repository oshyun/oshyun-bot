"""A2UI 선언적 UI 렌더러·스트리밍 스켈레톤·XSS 방어·TTS 요약 테스트."""

import json
import os
import shutil
import subprocess
import unittest

from bot.web.speech import clean_text_for_speech


class TestA2uiRendering(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.a2ui_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "a2ui.js")
        self.markdown_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "markdown.js")
        self.a2ui_css = os.path.join(self.repo_root, "src", "bot", "web", "static", "css", "a2ui.css")
        self.index_html = os.path.join(self.repo_root, "src", "bot", "web", "static", "index.html")
        self.node_bin = shutil.which("node")

    def _render_markdown(self, text: str) -> str:
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const a2uiCode = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const mdCode = fs.readFileSync(process.argv[2], 'utf8');\n"
            "const sandbox = {\n"
            "  escapeHtml: s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;').replace(/'/g,'&#39;'),\n"
            "  ICONS: { link: '', file: '', globe: '', externalLink: '' },\n"
            "  findChatRoom: () => null,\n"
            "  buildChatRoomChipHtml: () => '',\n"
            "  decodeSafeUrlPart: s => s,\n"
            "  vaultTreeCache: [],\n"
            "};\n"
            "vm.createContext(sandbox);\n"
            "vm.runInContext(a2uiCode, sandbox);\n"
            "vm.runInContext(mdCode, sandbox);\n"
            "const input = JSON.parse(process.argv[3]);\n"
            "process.stdout.write(sandbox.formatMarkdown(input));\n"
        )
        res = subprocess.run(
            [self.node_bin, "-e", script, self.a2ui_js, self.markdown_js, json.dumps(text)],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    def test_renders_all_core_components(self):
        payload = [
            {"c": "callout", "d": {"t": "tip", "title": "AM 루틴", "m": "**비타민C** 직행", "tags": ["바쿠치올 5%"]}},
            {"c": "steps", "d": {"title": "단계별 루틴", "checkable": True, "items": [{"k": "포밍 클렌저", "badge": "1펌프", "sub": "세라마이드", "v": "자극 없이 세안"}]}},
            {"c": "metrics", "d": {"title": "쿼터", "items": [{"k": "Gemini 5h", "v": "96%", "p": 96, "sub": "13:00 초기화"}]}},
            {"c": "kv", "d": {"items": [{"k": "결제", "v": "70,000원", "badge": "완료"}]}},
            {"c": "accordion", "d": {"title": "제외 성분", "content": "나이아신 21% 제외"}},
            {"c": "actions", "d": {"btns": [{"lbl": "루틴 완료", "payload": "오늘 루틴 완료", "style": "accent"}]}},
        ]
        md = f"```a2ui\n{json.dumps(payload, ensure_ascii=False)}\n```"
        html = self._render_markdown(md)
        self.assertIn("a2ui-callout is-tip", html)
        self.assertIn("<strong>비타민C</strong> 직행", html)
        self.assertIn("a2ui-step-item is-checkable", html)
        self.assertIn("1펌프", html)
        self.assertIn("a2ui-progress-fill is-warn", html)
        self.assertIn("70,000원", html)
        self.assertIn("<details class=\"a2ui-card a2ui-accordion\"", html)
        self.assertIn('data-a2ui-payload="오늘 루틴 완료"', html)

    def test_streaming_unclosed_a2ui_shows_skeleton(self):
        md = '요약입니다.\n\n```a2ui\n{"c":"steps","d":{"items":[{"k":"1단계"'
        html = self._render_markdown(md)
        self.assertIn("a2ui-skeleton", html)
        self.assertIn("UI 카드 구성 중", html)
        self.assertNotIn("SyntaxError", html)

    def test_invalid_json_falls_back_to_code_block(self):
        md = "```a2ui\n{not valid json}\n```"
        html = self._render_markdown(md)
        self.assertIn("<pre>", html)
        self.assertIn("not valid json", html)

    def test_xss_payload_is_escaped(self):
        payload = {
            "c": "callout",
            "d": {
                "title": '<script>alert(1)</script>',
                "m": '<img src=x onerror="alert(2)">',
            },
        }
        md = f"```a2ui\n{json.dumps(payload)}\n```"
        html = self._render_markdown(md)
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_speech_summarizes_a2ui_block(self):
        md = (
            "루틴 안내입니다.\n\n"
            '```a2ui\n{"c":"steps","d":{"title":"아침 루틴","items":[{"k":"클렌저","v":"1펌프 세안"}]}}\n```'
        )
        spoken = clean_text_for_speech(md)
        self.assertIn("아침 루틴", spoken)
        self.assertIn("클렌저: 1펌프 세안", spoken)
        self.assertNotIn("```", spoken)

    def test_index_and_light_theme_tokens(self):
        with open(self.index_html, "r", encoding="utf-8") as f:
            index_src = f.read()
        self.assertIn('/css/a2ui.css', index_src)
        self.assertIn('/js/a2ui.js', index_src)
        with open(self.a2ui_css, "r", encoding="utf-8") as f:
            css_src = f.read()
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden.lower(), css_src.lower())


if __name__ == "__main__":
    unittest.main()
