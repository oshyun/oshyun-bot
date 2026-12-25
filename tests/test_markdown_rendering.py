"""
프론트엔드 formatMarkdown() 중첩 리스트·혼합 목록·이어쓰기·줄바꿈·CSS 검증 테스트.
"""
import json
import os
import shutil
import subprocess
import unittest


class TestMarkdownRendering(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.markdown_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "markdown.js")
        self.chat_css = os.path.join(self.repo_root, "src", "bot", "web", "static", "css", "chat.css")
        self.node_bin = shutil.which("node")

    def _render_markdown(self, text: str) -> str:
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const code = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const sandbox = {\n"
            "  escapeHtml: s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;'),\n"
            "  ICONS: { link: '', file: '', globe: '', externalLink: '' },\n"
            "  findChatRoom: () => null,\n"
            "  buildChatRoomChipHtml: () => '',\n"
            "  decodeSafeUrlPart: s => s,\n"
            "  vaultTreeCache: [],\n"
            "  URL,\n"
            "};\n"
            "vm.createContext(sandbox);\n"
            "vm.runInContext(code, sandbox);\n"
            "const input = JSON.parse(process.argv[2]);\n"
            "process.stdout.write(sandbox.formatMarkdown(input));\n"
        )
        res = subprocess.run(
            [self.node_bin, "-e", script, self.markdown_js, json.dumps(text)],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    def test_nested_ul_and_ol_hierarchy(self):
        md = (
            "**결론**: 정리 완료.\n\n"
            "- **변경점 및 이유**:\n"
            "  - **원칙 수립**: 재고 0개 제외\n"
            "  - **루틴 확정**: 2단계 구성\n"
            "    1. 클렌징: 약산성 폼 (`완두콩 1알`)\n"
            "    2. 토너: 약콩 토너 (`500원`)\n"
            "- **대상/경로**:\n"
            "  - `개인/스킨케어/스킨케어 루틴.md`\n"
        )
        html = self._render_markdown(md)
        self.assertIn("<p><strong>결론</strong>: 정리 완료.</p>", html)
        # 중첩 ul과 그 안의 중첩 ol 이 평탄화되지 않고 계층을 유지해야 함
        self.assertIn("<ul><li><strong>변경점 및 이유</strong>:<ul><li><strong>원칙 수립</strong>:", html)
        self.assertIn("<li><strong>루틴 확정</strong>: 2단계 구성<ol><li>클렌징:", html)
        self.assertIn("<li>토너: 약콩 토너 (<code>500원</code>)</li></ol></li></ul></li>", html)
        self.assertIn("<li><strong>대상/경로</strong>:<ul><li><code>개인/스킨케어/스킨케어 루틴.md</code></li></ul></li></ul>", html)

    def test_same_indent_ul_to_ol_switch(self):
        md = "- 항목 A\n1. 순서 1\n2. 순서 2"
        html = self._render_markdown(md)
        self.assertEqual(html, "<ul><li>항목 A</li></ul><ol><li>순서 1</li><li>순서 2</li></ol>")

    def test_list_blank_line_and_indented_continuation(self):
        md = (
            "- 첫째 항목\n"
            "  이어지는 설명 줄\n"
            "\n"
            "- 둘째 항목"
        )
        html = self._render_markdown(md)
        self.assertEqual(html, "<ul><li>첫째 항목<br>이어지는 설명 줄</li><li>둘째 항목</li></ul>")

    def test_inline_italic_and_bold(self):
        md = "1. **클렌징폼 (`완두콩 1~2알`)** — 저자극 *(선크림 시 `2~3펌프` 선행)*"
        html = self._render_markdown(md)
        self.assertIn("<strong>클렌징폼 (<code>완두콩 1~2알</code>)</strong>", html)
        self.assertIn("<em>(선크림 시 <code>2~3펌프</code> 선행)</em>", html)

    def test_apk_download_link_renders_clickable_chip_even_in_backticks(self):
        md = "- 웹 OTA 다운로드: `https://oshyun.duckdns.org:58392/api/app/download`"
        html = self._render_markdown(md)
        self.assertIn('href="https://oshyun.duckdns.org:58392/api/app/download"', html)
        self.assertIn("앱 APK 설치/다운로드", html)
        self.assertNotIn("<code>https://oshyun.duckdns.org:58392/api/app/download</code>", html)

    def test_css_nested_list_and_code_wrap_rules(self):
        with open(self.chat_css, "r", encoding="utf-8") as f:
            css = f.read()
        self.assertIn(".md ul ul { list-style-type: circle; }", css)
        self.assertIn(".md ol ol { list-style-type: lower-alpha; }", css)
        self.assertIn(".sub-agent-summary li > ul,", css)
        self.assertIn("overflow-wrap: anywhere;", css)


if __name__ == "__main__":
    unittest.main()
